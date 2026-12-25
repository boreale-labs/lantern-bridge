# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The page of the backup: the recovery key, what the last copy holds, and the trial with the operator's own key."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lantern_bridge import age, backup, complete, twins
from lantern_bridge.admin import attention
from lantern_bridge.admin.permissions import confirmed, may
from lantern_bridge.config import load
from lantern_bridge.copies import Record
from test_account_pages import _bridge, _operator, _pair
from test_admin import _csrf
from test_age import KEY

PAGE = "/admin/config/backup"


@pytest.fixture(autouse=True)
def _alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(twins, "look", lambda *_, **__: None)


def _send(boss: TestClient, path: str, **fields: str) -> Any:
    return boss.post(PAGE + path, data={"csrf": _csrf(boss.get(PAGE).text), **fields})


def _made(app: Any, count: int) -> list[Path]:
    """The copies, once the one being made is there."""
    held, until = app.state.runtime.archiver, time.monotonic() + 20
    while (held.running or len(backup.archives(held.directory)) < count) and time.monotonic() < until:
        time.sleep(0.02)
    assert held.error is None
    return backup.archives(held.directory)


def _with_key(tmp_path: Path) -> tuple[Any, TestClient]:
    app = _bridge(tmp_path)
    _pair(app, "lea", "Living room", ("library",))
    boss = _operator(app)
    assert _send(boss, "/key", key=KEY).headers["location"] == f"{PAGE}?m=copy_key"
    assert len(_made(app, 1)) == 1
    return app, boss


def test_the_key_is_shown_once_and_serves_once_it_is_pasted_back(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    assert "Make my recovery key" in boss.get(PAGE).text
    shown = _send(boss, "/key/new")
    given = age.private_in(shown.text.split('<code class="secret">')[1].split("</code>")[0])
    settings = tmp_path / "state" / "config.toml"
    assert given not in boss.get(PAGE).text
    assert not settings.exists() or load(settings).backup.key is None  # nothing is set yet
    wrong = _send(boss, "/key", key=given[:-1], given=given)
    assert wrong.status_code == 400 and "a letter of it is wrong" in wrong.text and given in wrong.text
    assert _send(boss, "/key", key=given.lower()).status_code == 303
    plan = load(settings).backup
    assert plan.key == age.public_of(given) and plan.enabled
    copies = _made(app, 1)
    assert complete.check(copies[0], tmp_path / "scratch", given).copy.holds["accounts"] == 2
    for path in (tmp_path / "state").rglob("*"):  # the bridge keeps the public half only
        assert not path.is_file() or given.encode() not in path.read_bytes(), path


def test_the_page_says_what_the_copy_holds_and_when_it_was_tried(tmp_path: Path) -> None:
    app, boss = _with_key(tmp_path)
    page = boss.get(PAGE).text
    for words in ("2 accounts", "1 paired console", "by the bridge, right after writing it", "Not yet: try it once"):
        assert words in page, words
    other = _send(boss, "/check", key=age.new_key())
    assert other.status_code == 400 and "sealed for another one" in other.text
    assert _send(boss, "/check", key="x").status_code == 400
    assert _send(boss, "/check", key=KEY).headers["location"] == f"{PAGE}?m=copy_opens"
    assert "Not yet: try it once" not in boss.get(PAGE).text
    copies = _made(app, 1)
    copies[0].write_bytes(copies[0].read_bytes()[:-20])
    assert "damaged" in _send(boss, "/check", key=KEY).text


def test_a_copy_is_downloaded_and_opens_with_the_key(tmp_path: Path) -> None:
    _, boss = _with_key(tmp_path)
    got = _send(boss, "/copy")
    assert got.status_code == 200 and got.headers["content-disposition"].endswith('.age"')
    (tmp_path / "got.age").write_bytes(got.content)
    assert complete.check(tmp_path / "got.age", tmp_path / "scratch", KEY).copy.holds["consoles"] == 1
    (tmp_path / "plain").mkdir()
    assert _send(_operator(_bridge(tmp_path / "plain")), "/copy").status_code == 303  # no key: nothing to seal it for


def test_the_schedule_form_keeps_the_key_and_the_apps_backups(tmp_path: Path) -> None:
    _, boss = _with_key(tmp_path)
    settings = tmp_path / "state" / "config.toml"
    fields = {"enabled": "on", "every": "weekly", "hour": "4", "keep": "2", "directory": ""}
    assert _send(boss, "/schedule", **fields, apps_too="on").status_code == 303
    assert (load(settings).backup.key, load(settings).backup.app_backups) == (age.public_of(KEY), True)
    assert _send(boss, "/schedule", **fields).status_code == 303
    assert (load(settings).backup.key, load(settings).backup.app_backups) == (age.public_of(KEY), False)


def test_after_a_restoration_somebody_is_asked_to_look_once(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, record = _operator(app), Record(tmp_path / "state")
    record.set(restored={"at": 2.0, "made": 1.0, "access": None, "seen": False, "count": 1})
    items = [i for i in attention.collect(app.state.runtime, [], False) if "comes from a copy" in i.text]
    assert len(items) == 1 and "I have looked" in boss.get(PAGE).text
    assert _send(boss, "/seen").status_code == 303
    assert "I have looked" not in boss.get(PAGE).text
    assert not [i for i in attention.collect(app.state.runtime, [], False) if "comes from a copy" in i.text]


def test_only_the_owner_and_only_after_a_fresh_check() -> None:
    for path in ("", "/key", "/key/new", "/copy", "/check", "/now", "/seen"):
        assert may("owner", "POST", PAGE + path) and not may("admin", "POST", PAGE + path)
    for path in ("", "/key", "/key/new", "/copy", "/check"):
        assert confirmed(PAGE + path)
