# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The settings through the API: who may, what is never told nor changed, what has to be said again, and the backups."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest

from lantern_bridge import actions, backup
from lantern_bridge.api import BASE
from lantern_bridge.api.rights import BRIDGE_RIGHTS, MEMBER_RIGHTS
from lantern_bridge.api.settings import KEYS, Settings, SettingsChange
from lantern_bridge.config import ApiPlan, BackupPlan, Config, MailPlan, Mqtt, TinfoilSource, load, save
from test_account_pages import _bridge
from test_api_reading import _bearer, _client, _member
from test_api_writing import _do, _journal

READS = {"/settings": "settings.read", "/backup": "status.read", "/webhooks": "settings.read"}
#: Every address that acts here: the right it asks for, and a body it takes.
WRITES: dict[tuple[str, str], tuple[str, dict[str, Any] | None]] = {
    ("PATCH", "/settings"): ("settings.write", {"messages": {"rich": False}}),
    ("POST", "/backup"): ("backup.run", None),
}


def _open(tmp_path: Path, **settings: Any) -> Any:
    app = _bridge(tmp_path, api=ApiPlan(True, True, tuple(MEMBER_RIGHTS)), **settings)
    save(app.state.admin_pages.config_path, app.state.runtime.config)
    return app


def _file(app: Any) -> Config:
    return load(app.state.admin_pages.config_path)


def _taken(tmp_path: Path) -> Path:
    """Where a folder cannot be made, whoever runs the tests."""
    (tmp_path / "state").mkdir()
    return tmp_path / "state" / "taken"


def _change(app: Any, status: int = 200, **body: Any) -> Any:
    return _do(app, "PATCH", "/settings", body, "settings.write", status=status)


def _made(app: Any) -> Any:
    """The backups, once the one being made is done."""
    end = time.monotonic() + 30
    while (said := _do(app, "GET", "/backup"))["running"]:
        assert time.monotonic() < end, "the backup never ends"
        time.sleep(0.02)
    return said


# -- who may -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("call", [*(("GET", path) for path in READS), *WRITES])
def test_each_asks_for_its_right_and_is_closed_to_members(tmp_path: Path, call: tuple[str, str]) -> None:
    app, (method, path) = _open(tmp_path), call
    right, body = WRITES[call] if call in WRITES else (READS[path], None)
    client, before = _client(app), app.state.admin_pages.config_path.read_bytes()

    def ask(headers: dict[str, str]) -> Any:
        return client.request(method, BASE + path, headers=headers, json=body)

    assert ask({}).status_code == 401
    refused = ask(_bearer(app, *(r for r in BRIDGE_RIGHTS if r != right)))
    assert refused.status_code == 403 and right in refused.json()["detail"]
    assert ask(_member(app)).status_code == 403
    assert app.state.admin_pages.config_path.read_bytes() == before and not (tmp_path / "state" / "backups").exists()
    assert ask(_bearer(app, right)).status_code in (200, 202)
    _made(app)


# -- what is told ----------------------------------------------------------------------------------------


def test_every_setting_told_is_one_that_can_be_changed_but_three(tmp_path: Path) -> None:
    told = {f"{t}.{f}" for t, x in Settings.model_fields.items() if t != "schema_" for f in x.annotation.model_fields}  # type: ignore[union-attr]
    assert told - set(KEYS) == {"mail.enabled", "integrations.mqtt", "integrations.ntfy"} and set(KEYS) <= told
    said = _do(_open(tmp_path, motd="Hello"), "GET", "/settings")
    assert said["general"]["motd"] == "Hello" and "provider" not in said["about"]
    assert said["cache"] == {"enabled": True, "gib": 0, "ahead": True, "ahead_from": 1, "ahead_to": 7}
    assert said["backup"]["every"] == "daily"
    assert {f"{t}.{f}" for t, x in said.items() if t != "schema" for f in x} == told - {
        "about.provider",
        "about.text",
        "telemetry.held_from",
    }


def test_no_secret_no_address_no_folder_and_nothing_of_the_access(tmp_path: Path) -> None:
    app = _open(
        tmp_path,
        notify="https://ntfy.example.org/hidden-topic",
        mqtt=Mqtt("hidden-broker", user="hidden-user", password_env="HIDDEN_VARIABLE"),
        mail=MailPlan(sender="hidden@example.org", site="https://hidden.example.org", host="hidden-mail"),
        backup=BackupPlan(directory="hidden-folder"),
        sources=[TinfoilSource("shop", "https://hidden-shop.example.org/", "hidden-user", "HIDDEN_VARIABLE")],
        github_token_env="HIDDEN_VARIABLE",
    )
    answer = _client(app).get(f"{BASE}/settings", headers=_bearer(app, "settings.read"))
    assert answer.status_code == 200, answer.text
    said = answer.json()
    assert "hidden" not in answer.text.lower() and str(tmp_path) not in answer.text
    assert said["integrations"] == {"metrics": False, "mqtt": True, "ntfy": True}
    assert not {"access", "api", "webhooks", "two_factor", "sign_in", "sources"} & set(said)


@pytest.mark.parametrize(
    "body",
    [
        {"access": {"public": True}},
        {"api": {"lan_only": False}},
        {"two_factor": {"required": "nobody"}},
        {"general": {"public": True}},
        {"about": {"account_url": "https://elsewhere.example.org"}},
        {"mail": {"enabled": False}},
        {"mail": {"site": "https://elsewhere.example.org"}},
        {"integrations": {"mqtt": False}},
        {"cache": {"directory": "/elsewhere"}},
        {"backup": {"directory": "/elsewhere"}},
    ],
)
def test_what_stays_on_the_pages_is_refused(tmp_path: Path, body: dict[str, Any]) -> None:
    app = _open(tmp_path)
    before = app.state.admin_pages.config_path.read_bytes()
    assert _change(app, 400, **body)["code"] == "bad_request"
    assert app.state.admin_pages.config_path.read_bytes() == before


# -- changing them -----------------------------------------------------------------------------------------


def test_settings_change_together_with_one_line_in_the_journal(tmp_path: Path) -> None:
    app = _open(tmp_path, motd="Hello")
    asked: dict[str, Any] = {
        "general": {"name": " Shelf ", "motd": None},
        "speed": {"remote_rate": 2.5, "line_mbps": 300},
        "telemetry": {"sections": ["play", "transfers", "system", "apps", "homebrew"]},
        "rankings": {"lists": ["rising"], "without": ["0100abcd00020000"]},
        "mail": {"chosen_a_day": 10},
    }
    said = _change(app, **asked)
    assert said == {
        "schema": 1,
        "changed": [
            "general.name",
            "general.motd",
            "speed.remote_rate",
            "speed.line_mbps",
            "mail.chosen_a_day",
            "rankings.lists",
            "rankings.without",
        ],
        "erases": [],
        "dry_run": False,
        "applied": True,
    }
    file = _file(app)
    assert (file.name, file.motd, file.remote_rate, file.line_mbps) == ("Shelf", None, 2.5, 300)
    assert file.telemetry.rankings_kinds == ("rising",) and file.telemetry.rankings_without == ("0100ABCD00020000",)
    [(subject, detail, by_token)] = _journal(app, "settings")
    assert subject.startswith("API: Script") and "remote_rate: 10.0 -> 2.5" in detail and by_token
    assert load(app.state.admin_pages.previous_path).motd == "Hello"  # the pages can take it back
    assert _change(app, **asked)["changed"] == [] and len(_journal(app, "settings")) == 1


def test_the_limits_are_read_and_changed(tmp_path: Path) -> None:
    app = _open(tmp_path)
    assert _do(app, "GET", "/settings")["limits"] == {
        "total_mbps": 0, "hours": [], "places": {}, "account_mbps": 0, "console_mbps": 0, "shops_mbps": 0,
    }  # fmt: skip
    evening = [{"start": "18:00", "end": "23:00", "mbps": 160}]
    wanted = {"total_mbps": 400, "hours": evening, "places": {"Club": 50}}
    assert _change(app, limits=wanted)["changed"] == ["limits.total_mbps", "limits.hours", "limits.places"]
    assert _change(app, limits=wanted)["changed"] == []
    held = _file(app).limits
    assert (held.total_mbps, held.hours, held.places) == (400, evening, {"Club": 50})
    assert app.state.pacer.limits.total == 400 * 125_000
    for bad in ({"hours": [{"start": "6pm", "end": "23:00", "mbps": 1}]}, {"places": {"Club": 0}}, {"total_mbps": -1}):
        assert _do(app, "PATCH", "/settings", {"limits": bad}, "settings.write", status=400)
    assert _file(app).limits == held


def test_what_the_pages_do_not_show_is_left_as_it_is(tmp_path: Path) -> None:
    app = _open(tmp_path)
    path = app.state.admin_pages.config_path
    path.write_text(
        "future = 3\n" + path.read_text(encoding="utf-8") + '\n[sign_in]\nlocal = true\nlater = "x"\n', "utf-8"
    )
    _change(app, atlas={"images_mib": 64})
    text = path.read_text(encoding="utf-8")
    assert "future = 3" in text and 'later = "x"' in text and "atlas_images_mib = 64" in text


@pytest.mark.parametrize(
    ("body", "word"),
    [
        ({"general": {"name": "  "}}, "name"),
        ({"general": {"name": "x" * 65}}, "name"),
        ({"general": {"name": "a\r\nBcc: b"}}, "one line"),
        ({"general": {"name": None}}, "general.name"),
        ({"speed": {"remote_rate": 1001}}, "remote_rate"),
        ({"messages": {"days": 0}}, "days"),
        ({"telemetry": {"sections": []}}, "sections"),
        ({"telemetry": {"history_days": 30}}, "history_days"),
        ({"rankings": {"without": ["moss"]}}, "rankings_without"),
        ({"app_backups": {"size_mib": 64, "device_mib": 32}}, "fits"),
        ({"backup": {"every": "hourly"}}, "every"),
        ({"messages": {"rich": False}, "backup": {"hour": 24}}, "hour"),
    ],
)
def test_what_cannot_be_kept_is_refused_whole(tmp_path: Path, body: dict[str, Any], word: str) -> None:
    app = _open(tmp_path)
    before = app.state.admin_pages.config_path.read_bytes()
    assert word in _change(app, 400, **body)["detail"]
    assert app.state.admin_pages.config_path.read_bytes() == before and not _journal(app, "settings")


def test_what_erases_has_to_be_named(tmp_path: Path) -> None:
    app = _open(tmp_path)
    asked: dict[str, Any] = {
        "messages": {"days": 5, "views": False},
        "telemetry": {"days": 30, "sections": ["system"]},
        "cache": {"enabled": False},
        "backup": {"keep": 1},
    }
    erases = ["messages", "views", "telemetry_sections", "telemetry", "cache", "archives"]
    tried = _change(app, **asked, dry_run=True)
    assert (
        tried["erases"] == erases and tried["dry_run"] and not tried["applied"] and "cache.enabled" in tried["changed"]
    )
    refused = _change(app, 409, **asked, confirm=erases[:-1])
    assert refused["code"] == "to_confirm" and refused["detail"].endswith(": archives.")
    assert _file(app).messages.days == 90 and not _journal(app, "settings")
    assert _change(app, **asked, confirm=erases)["applied"] and _file(app).messages.days == 5


def test_a_history_that_is_kept_is_one_to_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _open(tmp_path)
    assert _change(app, telemetry={"history": False}, dry_run=True)["erases"] == []
    monkeypatch.setattr(app.state.admin_pages, "kept_histories", lambda: [10])
    assert _change(app, telemetry={"history": False}, dry_run=True)["erases"] == ["histories"]
    assert _change(app, telemetry={"history_days": 90}, dry_run=True)["erases"] == ["older_histories"]


def test_a_folder_that_cannot_be_written_is_said_without_its_name(tmp_path: Path) -> None:
    _taken(tmp_path).write_text("a file, not a folder", "utf-8")
    app = _open(tmp_path, backup=BackupPlan(directory="taken"))
    refused = _change(app, 409, backup={"enabled": True})
    assert refused["code"] == "conflict" and "taken" not in refused["detail"]
    assert not _file(app).backup.enabled


def test_settings_that_cannot_be_written_or_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _open(tmp_path)

    def full(*_: Any) -> None:
        raise OSError(28, "No space left on device", str(tmp_path))

    monkeypatch.setattr("lantern_bridge.admin.save", full)
    refused = _change(app, 500, feeds={"enabled": True})
    assert refused["code"] == "not_done" and str(tmp_path) not in refused["detail"]
    app.state.admin_pages.config_path.write_text("schema = 99\n", "utf-8")
    assert _do(app, "GET", "/settings", status=409)["code"] == "not_done"


def test_a_change_the_bridge_could_not_start_with_is_said(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _open(tmp_path)

    class Broken:
        error = "RuntimeError: no"

        async def reload(self) -> None:
            pass

    monkeypatch.setattr(app.state.admin_pages, "reloader", Broken())
    said = _change(app, feeds={"enabled": True})
    assert said["changed"] == ["feeds.enabled"] and said["applied"] is False and _file(app).feeds.enabled


def test_the_two_documents_name_the_same_topics() -> None:
    assert set(SettingsChange.model_fields) - {"confirm", "dry_run"} == set(Settings.model_fields) - {"schema_"}


# -- the backups -------------------------------------------------------------------------------------------


def test_a_backup_is_made_without_a_schedule_and_its_folder_is_not_told(tmp_path: Path) -> None:
    app = _open(tmp_path)
    assert _do(app, "GET", "/backup") == {
        "schema": 1,
        "scheduled": False,
        "running": False,
        "complete": False,
        "kept": 0,
    }
    answer = _client(app).post(f"{BASE}/backup", headers=_bearer(app, "backup.run"))
    assert answer.status_code == 202 and answer.headers["Location"] == f"{BASE}/backup"
    said = _made(app)
    assert said["kept"] == 1 and said["last"] and "problem" not in said
    held = app.state.runtime.archiver
    [archive] = backup.archives(held.directory)
    assert "config.toml" in backup.verify(archive)
    assert [by for *_, by in _journal(app, "backup_done")] == [True]
    waits = _client(app).post(f"{BASE}/backup", headers=_bearer(app, "backup.run"))
    assert waits.status_code == 429 and 0 < int(waits.headers["Retry-After"]) <= actions.BACKUP_AGAIN
    assert len(backup.archives(held.directory)) == 1


def test_a_backup_asked_for_while_one_is_made_is_the_same(tmp_path: Path) -> None:
    app = _open(tmp_path)
    with backup._MAKING:
        assert _do(app, "POST", "/backup", status=202)["running"] is True
    assert _made(app)["kept"] == 0


def test_a_backup_that_ends_while_it_is_told_is_not_told_as_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _open(tmp_path)
    held = app.state.runtime.archiver
    read = held.last

    def last() -> float | None:
        before: float | None = read()
        if backup._MAKING.locked():
            held._make()
            backup._MAKING.release()
        return before

    monkeypatch.setattr(held, "last", last)
    assert backup._MAKING.acquire(blocking=False)
    assert _do(app, "GET", "/backup")["running"] is True
    assert _made(app)["last"]


def test_an_asked_backup_drops_the_oldest_beyond_what_is_kept(tmp_path: Path) -> None:
    app = _open(tmp_path, backup=BackupPlan(keep=2))
    folder = app.state.runtime.archiver.directory
    folder.mkdir()
    for day in (1, 2, 3):
        (folder / f"{backup.PREFIX}2026010{day}-030000.zip").touch()
    _do(app, "POST", "/backup", status=202)
    assert _made(app)["kept"] == 2
    assert backup.archives(folder)[0].name == f"{backup.PREFIX}20260103-030000.zip"


def test_a_backup_that_fails_is_said_in_a_word(tmp_path: Path) -> None:
    _taken(tmp_path).write_text("a file, not a folder", "utf-8")
    app = _open(tmp_path, backup=BackupPlan(directory="taken"))
    _do(app, "POST", "/backup", status=202)
    said = _made(app)
    assert said["problem"] == "failed" and said["kept"] == 0 and os.sep not in str(said)
    assert [by for *_, by in _journal(app, "backup_failed")] == [True]
