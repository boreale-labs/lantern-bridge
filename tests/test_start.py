"""The setup guide: its steps, one open at a time, that follow the bridge."""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest

from lantern_bridge import folders, secure_address
from lantern_bridge.admin import attention
from lantern_bridge.admin.i18n import FR
from lantern_bridge.folders import Found
from test_admin import PASSWORD, _admin, _client, _csrf


def _add(client: Any, where: str, kind: str = "folder", **more: str) -> Any:
    csrf = _csrf(client.get("/admin/start").text)
    return client.post(
        "/admin/config/sources", data={"csrf": csrf, "back": "start", "kind": kind, "where": where, **more}
    )


def _choose(client: Any, *picked: str) -> Any:
    """Answers the first step of the guide, with everything it ticks by itself unless told otherwise."""
    page = client.get("/admin/start").text
    ticked = picked or re.findall(r'name="on_(\w+)" checked', page)
    return client.post("/admin/start/services", data={"csrf": _csrf(page), **{f"on_{k}": "on" for k in ticked}})


def _open(text: str) -> str:
    """The step to do."""
    found = re.findall(r'<li aria-current="step"[^>]*>.*?<h2[^>]*>([^<]+)', text, re.DOTALL)
    assert len(found) <= 1
    return found[0] if found else ""


@pytest.fixture(autouse=True)
def _nothing_around(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(folders, "look", lambda *_: [])


def test_a_folder_the_bridge_sees_is_one_gesture_away(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    games = tmp_path / "games"
    client = _admin(_client(tmp_path))
    assert "Start the setup" in client.get("/admin/").text
    assert _open(client.get("/admin/start").text) == "What should this bridge do?"
    assert _choose(client).headers["location"].startswith("/admin/start")
    monkeypatch.setattr(folders, "look", lambda *_: [Found(str(games), 2), Found("/mnt/locked", readable=False)])
    page = client.get("/admin/start").text
    assert _open(page) == "Choose where your games are"
    assert "2 game files" in page and "Use this folder" in page and "not allowed to open /mnt/locked" in page
    assert '<details class="more">' in page  # the form is there, closed
    added = _add(client, str(games))
    assert added.status_code == 303 and added.headers["location"].startswith("/admin/start")
    assert [x.id for x in client.app.state.runtime.config.sources] == ["games"]  # type: ignore[attr-defined]
    assert _open(client.get("/admin/start").text) == "Let the bridge read them"


def test_a_container_is_told_to_mount_its_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(tmp_path)
    assert "docker compose logs" not in client.get("/admin/setup").text
    monkeypatch.setattr(folders, "in_container", lambda: True)
    assert "docker compose logs" in client.get("/admin/setup").text
    _choose(_admin(client))
    page = client.get("/admin/start").text
    assert "volumes" in page and '<details class="more"' not in page  # nothing to offer: the form is open
    assert "the path it has inside" in _add(client, "/nope").text


def test_what_cannot_be_read_is_not_saved_and_is_said_in_the_step(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    _choose(client)
    missing = _add(client, "/nope")
    assert missing.status_code == 400 and _open(missing.text) == "Choose where your games are"
    assert f"cannot find {Path('/nope')}" in missing.text and 'value="/nope"' in missing.text
    silent = _add(client, "http://127.0.0.1:9/", kind="tinfoil")
    assert silent.status_code == 400 and "could not read http://127.0.0.1:9/" in silent.text
    assert "ConnectError" not in silent.text
    tried = client.post(
        "/admin/config/sources/probe",
        data={"csrf": _csrf(silent.text), "back": "start", "kind": "folder", "where": str(tmp_path / "games")},
    ).text
    assert _open(tried) == "Choose where your games are" and "The folder is there and can be read." in tried
    assert client.app.state.runtime.config.sources == []  # type: ignore[attr-defined]


def test_a_source_without_games_can_be_told_again(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    _add(client, str(tmp_path / "games"))
    client.app.state.runtime.cycle(batch=100)  # type: ignore[attr-defined]
    page = client.get("/admin/start").text
    assert "There is no game file in this source." in page and 'href="/admin/start?change=1"' in page
    again = client.get("/admin/start?change=1").text
    assert _open(again) == "Choose where your games are" and 'name="replace" value="games"' in again
    (tmp_path / "other").mkdir()
    assert _add(client, str(tmp_path / "other"), replace="games").status_code == 303
    assert [x.id for x in client.app.state.runtime.config.sources] == ["other"]  # type: ignore[attr-defined]


def test_the_form_of_the_sources_leads_to_the_sources(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    page = client.get("/admin/sources")
    assert 'name="back" value="start"' not in page.text
    fields = {"csrf": _csrf(page.text), "kind": "folder", "id": "games", "back": "elsewhere"}
    wrong = client.post("/admin/config/sources", data={**fields, "where": "/nope"})
    assert (
        wrong.status_code == 400
        and f"cannot find {Path('/nope')}" in wrong.text
        and "Setup guide</h1>" not in wrong.text
    )
    added = client.post("/admin/config/sources", data={**fields, "where": str(tmp_path / "games")})
    assert added.headers["location"].startswith("/admin/sources")  # only the guide is a way back


def _source(**seen: Any) -> dict[str, Any]:
    return {"reachable": True, "scanned": 1.0, "error": None, **seen}


@pytest.mark.parametrize(
    ("state", "more", "step", "reading"),
    [
        ({"sources": []}, {"saved": False}, attention.SOURCE, "empty"),
        ({"sources": []}, {"saved": False, "chosen": False}, attention.CHOOSE, "empty"),
        ({"sources": []}, {"saved": False, "games": False}, attention.ADDRESS, "empty"),  # no source is asked
        ({"sources": []}, {"saved": False, "games": False, "https": True}, attention.CONSOLE, "empty"),
        ({"sources": []}, {"saved": False, "games": False, "paired": 1}, attention.BACKUP, "empty"),
        ({"sources": []}, {"saved": False, "games": False, "paired": 1, "backed": True}, 0, "empty"),
        ({"sources": [_source(reachable=None, scanned=None)]}, {}, attention.READ, "waiting"),
        (
            {"sources": [_source(reachable=None, scanned=None, error="no answer")]},
            {},
            attention.READ,
            "down",
        ),  # at the first try
        ({"sources": [_source(reachable=False, error="no answer")]}, {}, attention.READ, "down"),
        ({"sources": [_source()], "pending": 3, "total": 3}, {}, attention.READ, "reading"),
        ({"sources": [_source()]}, {}, attention.READ, "empty"),
        ({"sources": [_source()]}, {"ignored": 2}, attention.READ, "unknown"),
        (
            {"sources": [_source()], "titles": 1, "pending": 900, "total": 901},
            {},
            attention.ADDRESS,
            "ok",
        ),  # the first game is enough
        ({"sources": [_source()], "titles": 1}, {"held": True}, attention.READ, "held"),
        ({"sources": [_source()], "titles": 1}, {"https": True}, attention.CONSOLE, "ok"),
        (
            {"sources": [_source()], "titles": 1},
            {"paired": 1},
            attention.BACKUP,
            "ok",
        ),  # no console is asked for https again
        ({"sources": [_source()], "titles": 1}, {"public": True}, attention.BACKUP, "ok"),
        ({"sources": [_source()], "titles": 1}, {"paired": 1, "backed": True}, 0, "ok"),
    ],
)
def test_the_steps_follow_the_bridge(state: dict[str, Any], more: dict[str, Any], step: int, reading: str) -> None:
    told = {
        "paired": 0,
        "saved": True,
        "held": False,
        "public": False,
        "ignored": 0,
        "https": False,
        "backed": False,
        **more,
    }
    found = attention.guide({"titles": 0, "pending": 0, "total": 0, **state}, **told)
    assert (found.step, found.reading) == (step, reading)
    assert bool(found.trouble) == (reading == "down")


def _ready(tmp_path: Path, **server: Any) -> Any:
    client = _client(tmp_path, sources=True, **server)
    (tmp_path / "games" / "Frost Garden [0100ABCD00010000][v0].nsp").write_bytes(b"x" * 4096)
    client.app.state.runtime.cycle(batch=100)  # type: ignore[attr-defined]
    return _admin(client)


def test_a_console_needs_https_and_the_guide_says_it(tmp_path: Path) -> None:
    client = _ready(tmp_path)
    page = client.get("/admin/start").text
    assert _open(page) == "Give it a secure address" and "HTTPS is the safer way." in page
    assert 'start/#https" rel="noreferrer"' in page and '<svg class="qr"' not in page
    assert "Allow consoles without HTTPS" in page and 'href="/admin/config/access"' in page
    client.base_url = "https://bridge.lan"
    assert client.get("/admin/start").headers["location"] == "/admin/login?to=start"  # another address: a sign-in
    signed = client.post("/admin/login?to=start", data={"name": "boss", "password": PASSWORD})
    assert signed.headers["location"] == "/admin/start"
    page = client.get("/admin/start").text
    assert _open(page) == "Connect a console"
    assert 'data-copy-text="https://bridge.lan"' in page and '<svg class="qr"' in page


def test_the_request_of_a_console_is_approved_in_the_guide(tmp_path: Path) -> None:
    client = _ready(tmp_path)
    ask = {"schema": 1, "device": "Kitchen Switch", "scopes": ["library"]}
    client.post("/api/lantern/v1/pairing", json=ask)
    block = client.get("/admin/start?fragment=1").text
    assert "<html" not in block and "Kitchen Switch" in block
    where = re.search(r'action="(/admin/pairings/pr_[^"]+)"', block)
    assert where
    fields = {"csrf": _csrf(block), "back": "start", "decision": "approve", "user": "sam", "preset": "full"}
    done = client.post(where.group(1), data=fields)
    assert done.headers["location"].startswith("/admin/start")
    client.post("/api/lantern/v1/pairing", json=ask)
    page = client.get("/admin/start").text
    assert _open(page) == "Keep a backup" and "All set." in page and "Another console asks to connect." in page


def test_every_text_of_the_guide_has_its_french() -> None:
    texts = [text for text, _ in attention.READING.values() if text]
    assert len(texts) >= 6 and all(t in FR for t in texts), [t for t in texts if t not in FR]


def test_a_proxy_the_bridge_does_not_know_is_named(tmp_path: Path) -> None:
    client = _ready(tmp_path)
    page = client.get("/admin/start", headers={"X-Forwarded-Proto": "https"}).text
    assert _open(page) == "Give it a secure address" and 'trusted_proxies = ["127.0.0.1"]' in page


def test_an_address_is_tried_from_the_guide(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _ready(tmp_path)
    asked: list[str] = []

    def look(address: str, uid: str) -> str:
        asked.append(address)
        return secure_address.OWN if address else secure_address.NOT_HTTPS

    monkeypatch.setattr(secure_address, "look", look)
    csrf = _csrf(client.get("/admin/start").text)
    page = client.post("/admin/start/address", data={"csrf": csrf, "address": "bridge.lan/admin"}).text
    assert asked == ["https://bridge.lan"] and "This address leads to this bridge." in page
    assert 'href="https://bridge.lan/admin/start"' in page and "whether you recognise its key" in page
    page = client.post("/admin/start/address", data={"csrf": csrf, "address": "http://bridge.lan"}).text
    assert "This is not an https:// address." in page and 'value="http://bridge.lan"' in page


@pytest.mark.parametrize(
    ("typed", "origin"),
    [
        ("bridge.lan", "https://bridge.lan"),
        (" https://bridge.lan:8443/admin/ ", "https://bridge.lan:8443"),
        ("https://[fd00::1]:443", "https://[fd00::1]"),
        ("http://bridge.lan", ""),
        ("https://sam:secret@bridge.lan", ""),
        ("https://bridge.lan:no", ""),
        ("", ""),
    ],
)
def test_what_is_typed_is_an_https_origin_or_nothing(typed: str, origin: str) -> None:
    assert secure_address.origin(typed) == origin


def test_only_this_bridge_is_recognised_at_an_address() -> None:
    def answers(reply: httpx.Response | None) -> str:
        def handle(request: httpx.Request) -> httpx.Response:
            assert str(request.url) == "https://bridge.lan/.well-known/lantern-bridge"
            if reply is None:
                raise httpx.ConnectError("nothing there")
            return reply

        return secure_address.look("https://bridge.lan", "me", transport=httpx.MockTransport(handle))

    assert answers(httpx.Response(200, json={"uid": "me"})) == secure_address.OK
    assert answers(httpx.Response(200, json={"uid": "another"})) == secure_address.OTHER
    assert answers(httpx.Response(404)) == secure_address.OTHER
    assert answers(httpx.Response(200, text="<html>a router</html>")) == secure_address.OTHER
    assert answers(None) == secure_address.SILENT


def test_a_certificate_of_ones_own_is_told_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    said = {True: secure_address.SILENT, False: secure_address.OK}
    monkeypatch.setattr(secure_address, "_ask", lambda address, uid, *, verify, transport: said[verify])
    assert secure_address.look("https://bridge.lan", "me") == secure_address.OWN


def test_the_arrival_folder_is_offered_beside_the_steps(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    assert "aside-step" not in client.get("/admin/start").text  # nothing to file into yet
    games = tmp_path / "games"
    games.mkdir(exist_ok=True)
    _add(client, str(games))
    page = client.get("/admin/start").text
    assert "aside-step" in page and "Optional" in page
    assert _open(page) == "Let the bridge read them"  # it is not a step
    assert "aside-step" in client.get("/admin/start?fragment=1").text


def test_the_last_step_turns_the_backups_on(tmp_path: Path) -> None:
    client = _ready(tmp_path)
    client.base_url = "https://bridge.lan"
    client.post("/admin/login?to=start", data={"name": "boss", "password": PASSWORD})
    client.post("/api/lantern/v1/pairing", json={"schema": 1, "device": "Kitchen Switch", "scopes": ["library"]})
    block = client.get("/admin/start?fragment=1").text
    where = re.search(r'action="(/admin/pairings/pr_[^"]+)"', block)
    assert where
    fields = {"csrf": _csrf(block), "back": "start", "decision": "approve", "user": "sam", "preset": "full"}
    client.post(where.group(1), data=fields)
    page = client.get("/admin/start").text
    assert _open(page) == "Keep a backup" and "Turn on daily backups" in page
    done = client.post("/admin/start/backup", data={"csrf": _csrf(page)})
    assert done.status_code == 303 and done.headers["location"].startswith("/admin/start")
    archiver = client.app.state.runtime.archiver
    for thread in threading.enumerate():
        if thread.name == "lantern-bridge-backup-asked":
            thread.join(30)
    assert archiver.last() is not None
    client.app.state.runtime.cycle(batch=100)
    page = client.get("/admin/start").text
    assert _open(page) == "" and "Backups are on." in page


def _config(client: Any) -> Any:
    return client.app.state.runtime.config


def test_a_new_bridge_is_asked_what_it_is_for(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    page = client.get("/admin/start").text
    assert _open(page) == "What should this bridge do?"
    ticked = set(re.findall(r'name="on_(\w+)" checked', page))
    assert ticked == {"games", "homebrew", "saves", "app_backups", "family", "messages", "telemetry"}
    assert "play_time" not in ticked  # off until somebody turns it on
    empty = client.post("/admin/start/services", data={"csrf": _csrf(page)})
    assert empty.status_code == 400 and "Tick at least one." in empty.text and not _config(client).chosen
    # what was ticked already changes nothing but the note that it was answered
    _choose(client)
    config = _config(client)
    assert config.chosen and config.switches == {"chosen": True}
    assert config.saves.enabled and config.app_backups.enabled and not config.play_time.enabled


def test_a_bridge_without_games_is_set_up_to_the_end(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    _choose(client, "saves", "play_time")
    config = _config(client)
    assert not config.offers("games") and not config.offers("homebrew")
    assert config.offers("household") and not config.offers("family")
    assert config.saves.enabled and config.play_time.enabled
    assert not config.app_backups.enabled and not config.messages.enabled and not config.telemetry.enabled
    page = client.get("/admin/start").text
    assert _open(page) == "Give it a secure address"
    assert "Choose where your games are" not in page and "Let the bridge read them" not in page
    assert '<span class="mark" aria-hidden="true">2</span>' in page  # the numbers have no hole
    home = client.get("/admin/").text
    assert "Tell it where your games are." not in home and "Start the setup" not in home
    client.base_url = "https://bridge.lan"
    client.post("/admin/login?to=start", data={"name": "boss", "password": PASSWORD})
    client.post("/api/lantern/v1/pairing", json={"schema": 1, "device": "Kitchen Switch", "scopes": ["saves"]})
    block = client.get("/admin/start?fragment=1").text
    where = re.search(r'action="(/admin/pairings/pr_[^"]+)"', block)
    assert where
    fields = {"csrf": _csrf(block), "back": "start", "decision": "approve", "user": "sam", "preset": "full"}
    client.post(where.group(1), data=fields)
    page = client.get("/admin/start").text
    assert _open(page) == "Keep a backup" and "Your bridge is ready for your consoles." in page
    assert "Open the library" not in page


def test_the_choice_can_be_taken_back_until_a_console_is_paired(tmp_path: Path) -> None:
    client = _ready(tmp_path)
    assert _open(client.get("/admin/start").text) != "What should this bridge do?"  # it has a source: not asked
    assert _open(client.get("/admin/start?choose=1").text) == "What should this bridge do?"
    client.post("/api/lantern/v1/pairing", json={"schema": 1, "device": "Kitchen Switch", "scopes": ["library"]})
    block = client.get("/admin/start?fragment=1").text
    where = re.search(r'action="(/admin/pairings/pr_[^"]+)"', block) or re.search(
        r'action="(/admin/pairings/pr_[^"]+)"', client.get("/admin/pairings").text
    )
    assert where
    csrf = _csrf(client.get("/admin/pairings").text)
    client.post(where.group(1), data={"csrf": csrf, "decision": "approve", "user": "sam", "preset": "full"})
    page = client.get("/admin/start?choose=1").text
    assert _open(page) != "What should this bridge do?" and 'href="/admin/config/services"' in page
    refused = client.post("/admin/start/services", data={"csrf": _csrf(page), "on_saves": "on"})
    assert refused.headers["location"].startswith("/admin/config/services")
    assert _config(client).offers("games")  # nothing was turned off


def test_a_bridge_that_takes_consoles_without_https_asks_for_none(tmp_path: Path) -> None:
    client = _ready(tmp_path, plain=True)
    client.base_url = "http://bridge.lan"
    client.post("/admin/login?to=start", data={"name": "boss", "password": PASSWORD})
    page = client.get("/admin/start").text
    assert _open(page) == "Connect a console" and 'data-copy-text="http://bridge.lan"' in page
    assert "Consoles on your network may come over http://." in page
