"""The journal: the events worth a line, kept across restarts, with no path and no title."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lantern_bridge import history as history_file
from lantern_bridge.admin import _FOLLOWED, words
from lantern_bridge.admin.i18n import FR, counter, translator
from lantern_bridge.history import KEEP_DAYS, History
from lantern_bridge.outbox import Postman
from lantern_bridge.runtime import Runtime, SourceState
from lantern_bridge.updates import Updates
from test_admin import _admin, _client, _csrf
from test_observer import _with_observer


def _runtime(client: TestClient) -> Runtime:
    runtime: Runtime = client.app.state.runtime  # type: ignore[attr-defined]
    return runtime


def test_events_are_kept_newest_first_and_cut_by_kind(tmp_path: Path) -> None:
    history = History(tmp_path / "a.sqlite3")
    base = time.time() - 1000
    history.event("scan", "games", "+1 ~0 -0", now=base + 100)
    history.event("settings", detail="saved", now=base + 200)
    history.event("scan", "games", "+0 ~2 -0", now=base + 300)
    assert [e.detail for e in history.events()] == ["+0 ~2 -0", "saved", "+1 ~0 -0"]
    assert [e.ts for e in history.events(kind="scan")] == [base + 300, base + 100]
    assert len(history.events(limit=1)) == 1
    history.close()
    assert [e.kind for e in History(tmp_path / "a.sqlite3").events()] == ["scan", "settings", "scan"]  # across restarts


def test_the_same_line_for_many_is_written_at_once_and_heard_one_by_one(tmp_path: Path) -> None:
    history = History(tmp_path / "a.sqlite3")
    heard: list[str] = []
    history.listeners.append(lambda line: heard.append(line.subject))
    history.event_each("request_answered", ["lea", "zoe"], "declined", actor="boss")
    history.event_each("request_answered", [])
    assert heard == ["lea", "zoe"]
    assert sorted((e.subject, e.detail, e.actor) for e in history.events()) == [
        ("lea", "declined", "boss"),
        ("zoe", "declined", "boss"),
    ]
    history.close()


def test_old_and_surplus_events_are_dropped_and_a_long_detail_is_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(history_file, "MAX_EVENTS", 1000)
    path = tmp_path / "a.sqlite3"
    history = History(path)
    history.event("scan", "x" * 200, "y" * 500, now=time.time() - (KEEP_DAYS + 1) * 86400)
    history.event("scan", "x" * 200, "y" * 500)
    history.close()
    again = History(path)  # opening prunes
    kept = again.events()
    assert len(kept) == 1 and len(kept[0].subject) == 64 and len(kept[0].detail) == 300
    for n in range(1005):
        again.event("scan", detail=str(n), now=time.time() - 1 + n * 1e-6)
    again.close()
    assert len(History(path).events(limit=5000)) == 1000


def test_a_file_of_a_newer_schema_is_left_alone(tmp_path: Path) -> None:
    path = tmp_path / "a.sqlite3"
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 99")
    db.commit()
    db.close()
    history = History(path)
    history.event("scan")  # nothing happens, no error
    assert not history.usable and history.events() == []


def test_the_bridge_writes_its_turning_points_not_every_pass(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    runtime = _runtime(client)  # not started: no thread reads the source behind the test's back
    (tmp_path / "games" / "Calm Tide [0100CCCC00000000][v0].nsp").write_bytes(b"fine")
    runtime.cycle(batch=10)
    state = runtime.stats.sources["games"]
    runtime._reach("games", state, OSError(2, "No such file or directory", "/secret/place/games"))
    runtime._reach("games", state, OSError(2, "No such file or directory", "/secret/place/games"))  # still down
    runtime._reach("games", state, None)
    runtime._reach("games", state, None)  # still up
    kinds = [e.kind for e in reversed(runtime.history.events())]
    assert kinds.count("source_down") == 1 and kinds.count("source_up") == 1 and "scan" in kinds
    assert all("/secret" not in e.detail and "Calm Tide" not in e.detail for e in runtime.history.events())
    down = next(e for e in runtime.history.events() if e.kind == "source_down")
    assert down.subject == "games" and down.detail == "No such file or directory"


def test_starting_the_bridge_leaves_a_line(tmp_path: Path) -> None:
    runtime = _runtime(_client(tmp_path, sources=True))
    runtime.start()
    runtime._stop.set()
    started = [e for e in runtime.history.events() if e.kind == "started"]
    assert len(started) == 1 and started[0].detail


def test_a_shop_that_does_not_answer_is_told_by_its_own_message(tmp_path: Path) -> None:
    from lantern_bridge.sources.tinfoil import UpstreamError

    client = _admin(_client(tmp_path, sources=True))
    runtime = _runtime(client)
    runtime._reach("games", SourceState(), UpstreamError("the shop answered 502"))
    assert runtime.history.events()[0].detail == "the shop answered 502"


def test_a_newer_release_is_noted_once(tmp_path: Path) -> None:
    import httpx

    seen: list[str] = []
    client = httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"tag_name": "v9.0.0"})))
    updates = Updates(current="0.1.0", client=client, notify=seen.append)
    updates.check()
    updates.check()  # the same release again: nothing new
    assert seen == ["v9.0.0"]
    quiet = Updates(current="99.0.0", client=client, notify=seen.append)
    quiet.check()  # not newer than what runs
    assert seen == ["v9.0.0"]


def test_the_page_lists_events_and_the_settings_leave_a_line(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    empty = client.get("/admin/activity")
    assert empty.status_code == 200 and "Account added" in empty.text and "Roles changed" in empty.text  # the setup
    csrf = _csrf(client.get("/admin/config").text)
    form = {"csrf": csrf, "remote_rate": "10", "admin_lan_only": "on"}
    client.post("/admin/config/general", data={**form, "name": "One"})
    client.post("/admin/config/general", data={**form, "name": "Two"})
    client.post("/admin/config/undo", data={"csrf": csrf})
    page = client.get("/admin/activity").text
    assert page.count("Settings saved") == 3  # a line for each save and for the undo
    assert "saved" in page and "undone" in page
    only = client.get("/admin/activity?kind=consoles").text
    assert "Nothing of this kind." in only
    assert "Nothing of this kind." not in client.get("/admin/activity?kind=bogus").text  # an unknown kind: all


def test_the_list_of_the_journal_follows_the_server_as_a_fragment(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    page = client.get("/admin/activity?kind=bridge").text
    assert 'data-live="/admin/activity?kind=bridge&amp;fragment=journal"' in page
    fragment = client.get("/admin/activity?fragment=journal")
    assert fragment.status_code == 200 and "<html" not in fragment.text and "Roles changed" in fragment.text
    _runtime(client).history.event("settings", detail="saved")
    assert "Settings saved" in client.get("/admin/activity?fragment=journal").text
    # the stream may follow it, with the same checks as the page
    assert "/admin/activity" in _FOLLOWED


def test_the_journal_is_for_the_administrator_only(tmp_path: Path) -> None:
    boss, eye = _with_observer(tmp_path)
    assert boss.get("/admin/activity").status_code == 200
    page = eye.get("/admin/activity")
    assert page.status_code == 200 and "Nothing is happening right now." in page.text and "timeline" not in page.text
    assert eye.get("/admin/activity?fragment=journal").status_code == 403
    assert "Journal" not in eye.get("/admin/").text


def test_the_journal_texts_have_their_french() -> None:
    for text in (
        "Journal",
        "Bridge started",
        "Files changed",
        "Source down",
        "Source back",
        "Newer version out",
        "Settings saved",
        "Device paired",
        "Pairing refused",
        "Device revoked",
        "Nothing of this kind.",
    ):
        assert text in FR


def test_every_kind_is_in_one_of_the_six_families() -> None:
    held = [kind for _, _, kinds in words.FAMILIES for kind in kinds]
    assert len(words.FAMILIES) == 6
    assert sorted(held) == sorted(words.EVENTS)  # none forgotten, none twice


def test_a_family_filters_the_page_and_the_download(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    history = _runtime(client).history
    history.event("paired", "mia", "Kids room", actor="boss")
    history.event("revoked", "mia", "Kids room", actor="boss")
    history.event("signin_blocked", detail="too many wrong passwords")
    page = client.get("/admin/activity?kind=consoles").text
    assert "Device paired" in page and "Device revoked" in page and "Sign-ins blocked" not in page
    assert "format=csv&amp;kind=consoles" in page
    kept = client.get("/admin/activity/export?format=json&kind=consoles").json()["events"]
    assert {e["kind"] for e in kept} == {"paired", "revoked"}
    assert len(client.get("/admin/activity/export?format=json").json()["events"]) == 5  # with the two of the setup
    assert client.get("/admin/events").status_code == 404


def test_the_details_are_read_in_the_language_of_the_page() -> None:
    def said(kind: str, detail: str, lang: str = "fr") -> str:
        return str(words.happened(kind, detail, translator(lang), counter(lang)))

    assert said("signin_blocked", "too many wrong passwords") == "trop de mots de passe erronés"
    assert said("session_ended", "3 session(s)") == "3 sessions" and said("session_ended", "1 session") == "1 session"
    assert said("session_ended", "3 session(s)", "ru") == "3 сеанса"
    assert said("account_changed", "app backups erased: 2") == "2 sauvegardes d'app effacées"
    assert said("device_changed", "Living room: suspended") == "Living room: suspendu"
    assert said("paired", "active") == "active"  # a console may have any name
    sent = said(
        "message_sent", "to consoles chosen by telemetry, accounts: 4, then to those that come later, until 2027-01-30"
    )
    assert sent.startswith("aux consoles que vous avez choisies · 4 comptes · continue jusqu&#39;au <time")
    planned = said("message_scheduled", "to everyone, for 2027-01-30 18:00 UTC")
    assert planned.startswith("à tout le monde · <time") and "2027-01-30T18:00" in planned
    assert said("message_scheduled", "for 2027-01-30 18:00 UTC").startswith("<time")
    assert said("message_missed", Postman.OFF) != Postman.OFF  # in French
    assert said("message_sent", "<b>, accounts: 4") == "<b>, accounts: 4"  # not the bridge's words: left as they are


def test_a_search_finds_a_file_of_a_scan_and_keeps_the_six_filters(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    runtime = _runtime(client)
    runtime.stats.changes.appendleft((1_900_000_000.0, "games", "added", "Moss Garden.nsp"))
    runtime.history.event("scan", "games", "+1 ~0 -0", now=1_900_000_000.0)
    runtime.history.event("paired", "mia", "Kids room")
    page = client.get("/admin/activity?q=moss").text
    assert '<details id="files-1900000000000" open>' in page and "Device paired" not in page
    filters = page.split('aria-label="Kind"', 1)[1].split("</nav>", 1)[0]
    assert filters.count("<a ") == 7  # all, and the six, also with nothing in them
    wrong = client.get("/admin/activity?q=moss&kind=consoles").text
    assert "Search without the filter" in wrong and 'href="/admin/activity?q=moss#journal"' in wrong
    assert client.get("/admin/activity?q=1%20file%20added").text.count('class="ev scan"') == 1  # as it is read
