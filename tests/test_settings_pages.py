# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The settings, one page a topic: the first page and its search, what a refusal says and where, who may change what."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from lantern_bridge import age
from lantern_bridge.admin import settings
from lantern_bridge.admin.i18n import FR, counter, translator
from lantern_bridge.admin.words import browser
from lantern_bridge.config import Config, TelemetryPlan, load, save
from test_admin import _admin, _client, _csrf


def _plain(text: str, **values: object) -> str:
    return text.format(**values)


def _post(client: TestClient, topic: str, **fields: str) -> Any:
    path = "backup/schedule" if topic == "backup" else topic
    return client.post(f"/admin/config/{path}", data={"csrf": _csrf(client.get("/admin/config").text), **fields})


def _found(asked: str, lang: str = "en") -> list[str]:
    topics = list(settings.TOPICS.values())
    return [
        f"{x.topic.key}:{x.field.name if x.field else ''}" for x in settings.search(asked, topics, translator(lang))
    ]


# -- the registry and its words ---------------------------------------------------------------------------------


def test_every_text_of_the_settings_has_its_french() -> None:
    texts = {one.label for one in settings.SUBJECTS}
    for topic in settings.TOPICS.values():
        texts |= {topic.label, topic.what}
        texts |= {text for field in topic.fields for text in (field.label, field.hint) if text}
    source = Path(settings.__file__).read_text(encoding="utf-8")
    texts |= set(re.findall(r'Refused\(\s*"[a-z_]+", "([^"]+)"', source))
    texts |= set(re.findall(r'^[A-Z_]+ = "([^"]+)"', source, re.MULTILINE))
    texts |= set(re.findall(r'\bt\("([^"]+)"', source))
    texts |= {text for _, who, risk, _ in settings.LEVELS for text in (who, risk)}
    assert len(texts) > 120 and sorted(texts - set(FR)) == []


@pytest.fixture
def _all(monkeypatch: pytest.MonkeyPatch) -> None:
    """A bridge where every setting counts: none is hidden."""
    monkeypatch.setattr(settings, "needless", lambda *_args, **_more: frozenset())


def _title(topic: settings.Topic) -> str:
    """What stands above a page: its subject, unless it is alone in it."""
    subject = next(one for one in settings.SUBJECTS if topic in one.topics)
    return topic.label if len(subject.topics) == 1 else subject.label


@pytest.mark.usefixtures("_all")
def test_a_page_has_a_control_for_each_of_its_fields_with_its_words(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True, key=age.public_of(age.new_key())))
    for topic in settings.TOPICS.values():
        page = client.get(topic.href).text
        assert (
            f"<h1>{_title(topic)}</h1>" in page
            and f"<title>{topic.label}" in page
            and f'href="{topic.href}" aria-current="page"' in page
        )
        for field in topic.fields:
            assert f'id="f-{field.name}"' in page, field.name
            described = re.findall(rf'id="f-{field.name}"[^>]*aria-describedby="([^"]+)"', page)
            if field.hint:
                assert f"h-{field.name}" in described[0].split(), field.name
        assert len(re.findall(r'\bid="([^"]+)"', page)) == len(set(re.findall(r'\bid="([^"]+)"', page))), topic.key


@pytest.mark.usefixtures("_all")
def test_the_first_page_says_how_each_topic_stands(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    page = client.get("/admin/config").text
    assert all(f'href="{x.href}"' in page for x in settings.TOPICS.values())
    assert "Paired consoles only" in page or "paired consoles only" in page
    config = Config(uid="a" * 32, name="Shelf", public=True, hash_threads=2)
    said = settings.states(config, operators=1, sessions=3, failed=True, t=_plain, n=counter("en"))
    assert said["access"][1] == said["backup"][1] == "wait"
    assert said["speed"][0] == "2 files at once" and said["operators"][0] == "1 operator"


# -- finding a setting ------------------------------------------------------------------------------------------


def test_the_search_reads_names_explanations_and_keys_without_accents() -> None:
    assert _found("backup")[0] == "backup:"  # the page of that name comes before what only speaks of it
    assert "integrations:host" in _found("mqtt.host") and "integrations:port" in _found("port")
    assert _found("reseau", "fr") and _found("RÉSEAU", "fr") == _found("reseau", "fr")
    assert _found("network", "fr"), "the English words are found in every language"
    assert _found("  ") == [] and _found("no such thing") == []
    assert _found("messages")[0] == "messages:" and "messages:messages" not in _found("messages")


def test_what_would_change_nothing_is_not_offered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _admin(_client(tmp_path, sources=True))  # its only source is a folder of the machine
    home = client.get("/admin/config").text
    assert "/admin/config/cache" not in home and "f-remote_rate" not in client.get("/admin/config/speed").text
    assert _found("remote_rate") and "f-remote_rate" not in client.get("/admin/config?q=remote_rate").text
    page = client.get("/admin/config/cache")  # an address somebody kept: the page still answers, and says why
    assert page.status_code == 200 and "there is nothing to keep here" in page.text
    monkeypatch.setattr(type(client.app.state.runtime), "far", True)  # type: ignore[attr-defined]
    assert "/admin/config/cache" in client.get("/admin/config").text
    assert "f-remote_rate" in client.get("/admin/config/speed").text
    silent = Config(uid="a" * 32, telemetry=TelemetryPlan(enabled=False))
    assert "telemetry_rankings" in settings.needless(silent, far=True)


def test_a_form_without_a_hidden_field_keeps_what_the_file_holds(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    config = client.app.state.runtime.config  # type: ignore[attr-defined]
    config.remote_rate = 12.0
    config.save(tmp_path / "state" / "config.toml") if hasattr(config, "save") else None
    _post(client, "speed", hash_threads="2", compress_threads="0", min_free_mib="500", line_mbps="0")
    text = (tmp_path / "state" / "config.toml").read_text(encoding="utf-8")
    assert "hash_threads = 2" in text and "remote_rate = 12" in text


def test_the_search_answers_without_script_and_only_offers_what_the_role_may_open(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    page = client.get("/admin/config?q=broker").text
    assert 'href="/admin/config/integrations#f-host"' in page and 'value="broker"' in page
    assert "No setting matches." in client.get("/admin/config?q=zzz").text
    assert "<script>x" not in client.get("/admin/config?q=<script>x").text


# -- a refusal --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("topic", "fields", "wrong", "says"),
    [
        ("general", {"name": " "}, "name", "Write a name."),
        ("speed", {"hash_threads": "65"}, "hash_threads", "Write a whole number from 0 to 64."),
        ("speed", {"remote_rate": "fast"}, "remote_rate", "Write a number from 0 to 1000."),
        ("about", {"website": "http://shelf.example.org"}, "website", "starts with https://"),
        ("notifications", {"notify": "ftp://nope"}, "notify", "starts with http:// or https://"),
        ("integrations", {"host": "", "user": "me", "password_env": "P"}, "host", "the address of the broker too"),
        ("integrations", {"host": "b", "user": "me"}, "password_env", "the variable that holds the password"),
        ("integrations", {"host": "b", "password_env": "P"}, "user", "the user this password is for"),
        ("integrations", {"host": "b", "user": "me", "password_env": "a b"}, "password_env", "letters, digits"),
        ("integrations", {"host": "b", "prefix": "a/#"}, "prefix", "without + or #"),
        ("app-backups", {"app_backup_size_mib": "60", "app_backup_device_mib": "32"}, "app_backup_device_mib", "60"),
        ("app-backups", {"app_backup_account_mib": "100"}, "app_backup_account_mib", "Write 128 at least"),
        ("telemetry", {"telemetry": "on"}, "telemetry_sections", "Choose at least one of them"),
        ("rankings", {"telemetry_rankings": "on"}, "telemetry_rankings_kinds", "Choose at least one ranking"),
        (
            "rankings",
            {"telemetry_rankings_accounts": "other", "telemetry_rankings_other": "0"},
            "telemetry_rankings_accounts",
            "Write a whole number from 1 to 1000.",
        ),
        ("backup", {"enabled": "on", "hour": "30"}, "hour", "Write a whole number from 0 to 23."),
        ("cache", {"cache": "on", "cache_gib": "-1"}, "cache_gib", "Write a whole number from 0 to"),
        ("cache", {"cache": "on", "cache_directory": "games"}, "cache_directory", "the whole path of a folder"),
    ],
)
def test_a_refusal_is_said_beside_its_field_and_what_was_typed_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, topic: str, fields: dict[str, str], wrong: str, says: str
) -> None:
    client = _admin(_client(tmp_path, sources=True))
    monkeypatch.setattr(settings, "needless", lambda *_args, **_more: frozenset())
    reply = _post(client, topic, **fields)
    assert reply.status_code == 400 and not (tmp_path / "state" / "config.toml").exists()
    assert "Nothing is saved yet: put right what is marked below." in reply.text
    error = re.search(rf'id="e-{wrong}">([^<]+)<', reply.text)
    assert error and says in error[1].replace("&#39;", "'")
    assert re.search(rf'id="f-{wrong}"[^>]*aria-describedby="e-{wrong}', reply.text) and "data-unsaved" in reply.text
    for name, value in fields.items():
        if value.strip() and value != "on":
            assert re.search(rf'name="{name}"[^>]*value="{re.escape(value)}"', reply.text), name


def test_a_backup_folder_that_cannot_be_written_is_refused(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    (tmp_path / "file").write_text("x")
    form = {"every": "daily", "hour": "4", "keep": "5"}
    refused = _post(client, "backup", enabled="on", directory=str(tmp_path / "file" / "in"), **form)
    assert refused.status_code == 400 and "The bridge cannot write in this folder" in refused.text
    assert _post(client, "backup", enabled="on", directory=str(tmp_path / "kept"), **form).status_code == 303
    assert (tmp_path / "kept").is_dir()


def test_the_kept_games_take_the_room_and_the_folder_they_are_given(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    cache = client.app.state.cache  # type: ignore[attr-defined]
    page = client.get("/admin/config/cache").text
    assert 'href="/admin/library/kept"' in page and 'name="cache_ahead_from"' in page
    hours = _post(client, "cache", cache="on", cache_ahead="on", cache_ahead_from="25", cache_ahead_to="7")
    assert hours.status_code == 400
    (tmp_path / "file").write_text("x")
    refused = _post(client, "cache", cache="on", cache_gib="3", cache_directory=str(tmp_path / "file" / "in"))
    assert refused.status_code == 400 and "The bridge cannot write in this folder" in refused.text
    disk = tmp_path / "disk"
    form = {"cache_ahead_from": "22", "cache_ahead_to": "5", "cache_directory": str(disk)}
    assert _post(client, "cache", cache="on", cache_gib="3", **form).status_code == 303
    assert (cache.plan.ahead, cache.plan.ahead_from, cache.plan.ahead_to) == (False, 22, 5)
    assert cache.plan.gib == 3 and cache.folder == disk / "lantern-bridge-cache"
    assert "data-moves=" in client.get("/admin/config/cache").text  # another folder: what is kept goes
    assert _post(client, "cache").status_code == 303 and not cache.plan.enabled
    assert "Nothing is kept: each game is read at its shop, every time." in client.get("/admin/library/kept").text


def test_nobody_closes_the_pages_to_themselves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _admin(_client(tmp_path, sources=True))
    config = tmp_path / "state" / "config.toml"
    assert _post(client, "access").status_code == 303 and not load(config).admin_lan_only
    pages = client.app.state.admin_pages  # type: ignore[attr-defined]
    monkeypatch.setattr(pages, "reachable", lambda request: False)
    refused = _post(client, "access", admin_lan_only="on")
    assert refused.status_code == 400 and "this would close these pages to you" in refused.text
    assert not load(config).admin_lan_only


# -- a change, and what it erases ---------------------------------------------------------------------------------


def test_a_page_only_changes_its_own_settings(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    config = tmp_path / "state" / "config.toml"
    assert _post(client, "general", name="Shelf", motd="Hello", announce="on").status_code == 303
    before = load(config)
    assert _post(client, "speed", hash_threads="2", remote_rate="0.5").status_code == 303
    after = load(config)
    assert (after.hash_threads, after.remote_rate) == (2, 0.5)
    assert (after.name, after.motd, after.telemetry, after.mqtt) == (before.name, before.motd, before.telemetry, None)


def test_the_undo_is_beside_what_was_saved_and_leads_back_there(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    _post(client, "general", name="First")
    saved = client.get(_post(client, "general", name="Second").headers["location"]).text
    assert "Saved." in saved and 'name="back" value="general"' in saved
    csrf = _csrf(saved)
    undone = client.post("/admin/config/undo", data={"csrf": csrf, "back": "general"})
    assert undone.headers["location"] == "/admin/config/general?m=undone"
    assert "The previous settings are back." in client.get(undone.headers["location"]).text
    erased = client.post("/admin/config/undo", data={"csrf": csrf, "back": "telemetry"})
    assert "What was erased does not come back." in client.get(erased.headers["location"]).text


def test_the_last_change_is_said_in_the_words_of_the_pages(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    _post(client, "general", name="First")
    _post(client, "messages", message_days="30")
    page = client.get("/admin/config").text
    assert "Last change" in page and "Messages: Days a message is kept" in page and "<strong>30</strong>" in page


def test_what_changed_reads_as_words() -> None:
    lines = ["public: false -> true", "name", "sources.shop added", "sources.old removed", "future: 1 -> 2"]
    lines.append("telemetry.rankings_without: [] -> [0100AAAA00000000]")
    said = settings.readable(lines, _plain)
    assert [(x.label, x.was, x.now, x.note, x.code) for x in said] == [
        ("Access: Open library", "off", "on", "", False),
        ("General: Name shown to devices", "", "", "changed", False),
        ("Source added: shop", "", "", "", False),
        ("Source removed: old", "", "", "", False),
        ("future", "1", "2", "", True),
        ("Games removed from the rankings", "[]", "[0100AAAA00000000]", "", False),
    ]


def test_an_import_says_what_it_erases_or_opens() -> None:
    old, new = Config(uid="x", name="a"), Config(uid="x", name="b")
    assert settings.losses(old, new, 3) == []
    new.public = True
    new.messages.days, new.messages.views = 5, False
    new.telemetry.history, new.telemetry.sections = False, ("system",)
    new.account_pages.activity_days, new.telemetry.days = 0, 30
    assert settings.losses(old, new, 3) == [
        settings.OPENS,
        settings.OLD_MESSAGES,
        settings.VIEWS,
        "Part of what the consoles said is erased at once.",
        settings.HISTORIES,
        settings.OLD_ACTIVITY,
        settings.OLD_TELEMETRY,
    ]
    assert settings.HISTORIES not in settings.losses(old, new, 0)
    new.telemetry.history, new.telemetry.history_days = True, 90
    assert settings.OLDER in settings.losses(old, new, 1)
    old.telemetry.history_days = 0  # without an end
    assert settings.OLDER in settings.losses(old, new, 1) and settings.OLDER not in settings.losses(new, old, 1)


# -- a test of the notifications, the state of the broker ---------------------------------------------------------


def test_a_text_can_be_sent_to_see_that_it_arrives(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    save(tmp_path / "state" / "config.toml", client.app.state.runtime.config)  # type: ignore[attr-defined]
    csrf = _csrf(client.get("/admin/config").text)
    assert "Send a test" not in client.get("/admin/config/notifications").text  # no address yet
    assert client.post("/admin/config/notifications/test", data={"csrf": csrf}).status_code == 303
    _post(client, "notifications", notify="https://ntfy.example.org/shelf")
    assert "Send a test" in client.get("/admin/config/notifications").text
    notifier = client.app.state.runtime.notifier  # type: ignore[attr-defined]
    asked: list[httpx.Request] = []

    def answer(status: int) -> httpx.Client:
        def take(request: httpx.Request) -> httpx.Response:
            asked.append(request)
            return httpx.Response(status)

        return httpx.Client(transport=httpx.MockTransport(take))

    notifier._client = answer(200)
    done = client.post("/admin/config/notifications/test", data={"csrf": csrf})
    assert done.headers["location"].endswith("?m=notified") and b"the notifications work" in asked[0].content
    notifier._client = answer(500)
    failed = client.post("/admin/config/notifications/test", data={"csrf": csrf})
    assert failed.status_code == 502 and "The address did not take the message" in failed.text


def test_a_variable_the_bridge_does_not_have_is_said(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _admin(_client(tmp_path, sources=True))
    monkeypatch.delenv("BROKER_PASSWORD", raising=False)
    _post(client, "integrations", host="192.0.2.1", user="bridge", password_env="BROKER_PASSWORD")
    assert "The bridge has no variable BROKER_PASSWORD" in client.get("/admin/config/integrations").text
    monkeypatch.setenv("BROKER_PASSWORD", "x")
    assert "The bridge has no variable" not in client.get("/admin/config/integrations").text


# -- operators and sessions ---------------------------------------------------------------------------------------


def test_a_refused_operator_keeps_what_was_typed_beside_the_reason(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    csrf = _csrf(client.get("/admin/operators").text)
    form = {"csrf": csrf, "name": "boss", "role": "observer", "password": "0123456789"}
    page = client.post("/admin/operators", data=form).text
    assert re.search(r'id="new-name"[^>]*value="boss"[^>]*aria-invalid="true"', page)
    assert 'value="observer" checked' in page and page.count("An operator has that name already.") == 1
    page = client.post("/admin/operators", data={**form, "name": "ines", "password": "short"}).text
    assert re.search(r'id="new-password"[^>]*aria-invalid="true"', page) and 'value="ines"' in page
    page = client.post("/admin/operators/role", data=form).text
    assert "<details open>" in page and page.count("This is the only owner: make someone else an owner first.") == 1


@pytest.mark.parametrize(
    ("agent", "said"),
    [
        ("Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:150.0) Gecko/20100101 Firefox/150.0", "Firefox, Windows"),
        ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Version/26.0 Safari/605.1.15", "Safari, macOS"),
        ("Mozilla/5.0 (iPhone; CPU iPhone OS 26_0 like Mac OS X) CriOS/150.0 Safari/604.1", "Chrome, iPhone"),
        ("Mozilla/5.0 (Windows NT 10.0) Chrome/150.0 Safari/537.36 Edg/150.0", "Edge, Windows"),
        ("curl/8.9.1", "curl/8.9.1"),
        (None, ""),
    ],
)
def test_a_session_names_its_browser(agent: str | None, said: str) -> None:
    assert browser(agent) == said
