# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The scheduled backup: the settings, the calendar, the check after each one, the retention, the health."""

from __future__ import annotations

import contextlib
import sqlite3
import time
import zipfile
from datetime import datetime
from pathlib import Path

import pytest

from lantern_bridge import backup, health
from lantern_bridge.config import BackupPlan, Config, ConfigError, load, parse_text, save
from test_admin import _admin, _client, _csrf
from test_backup import UID, _archive, _state

NOON = datetime(2026, 12, 16, 12, 0).timestamp()  # a Wednesday


def _toml(extra: str) -> str:
    return f'schema = 1\nuid = "{UID}"\nname = "Shelf"\n{extra}'


def test_the_schedule_is_off_by_default_and_writes_nothing_to_the_file() -> None:
    config = parse_text(_toml(""), UID)
    assert config.backup == BackupPlan() and not config.backup.enabled
    assert "[backup]" not in config.to_toml()


def test_the_settings_are_read_written_and_keep_what_they_do_not_know(tmp_path: Path) -> None:
    text = _toml('[backup]\nenabled = true\nevery = "weekly"\nhour = 5\nkeep = 3\ndirectory = "b"\nfuture = 1\n')
    config = parse_text(text, UID)
    assert config.backup == BackupPlan(True, "weekly", 5, 3, "b", {"future": 1})
    path = tmp_path / "config.toml"
    save(path, config)
    assert load(path).backup == config.backup and "future = 1" in path.read_text()


@pytest.mark.parametrize(
    "body",
    ['enabled = "yes"', 'every = "hourly"', "hour = 24", "hour = true", "keep = 0", "keep = 1000", "directory = 3"],
)
def test_a_wrong_setting_is_refused(body: str) -> None:
    with pytest.raises(ConfigError, match="backup"):
        parse_text(_toml(f"[backup]\n{body}\n"), UID)


def test_the_slot_is_the_latest_moment_a_backup_should_have_run() -> None:
    daily = BackupPlan(True, "daily", 3)
    assert backup.last_slot(daily, NOON) == datetime(2026, 12, 16, 3).timestamp()
    early = datetime(2026, 12, 16, 2).timestamp()
    assert backup.last_slot(daily, early) == datetime(2026, 12, 15, 3).timestamp()
    weekly = BackupPlan(True, "weekly", 3)
    assert backup.last_slot(weekly, NOON) == datetime(2026, 12, 14, 3).timestamp()  # the Monday


def _schedule(tmp_path: Path, plan: BackupPlan | None = None) -> tuple[backup.Scheduled, list[tuple[str, str, str]]]:
    state, config = _state(tmp_path)
    seen: list[tuple[str, str, str]] = []

    def event(kind: str, subject: str = "", detail: str = "", *, actor: str = "") -> None:
        seen.append((kind, subject, detail))

    return backup.Scheduled(plan or BackupPlan(True, "daily", 3, 2), state, config, event), seen


def test_a_backup_is_made_checked_and_the_oldest_are_dropped(tmp_path: Path) -> None:
    schedule, seen = _schedule(tmp_path)
    assert schedule.due(NOON)
    for day in (14, 15, 16):
        assert schedule.run_once(datetime(2026, 12, day, 3, 0, 5).timestamp())
    kept = [p.name for p in backup.archives(schedule.directory)]
    assert kept == ["lantern-bridge-backup-20261215-030005.zip", "lantern-bridge-backup-20261216-030005.zip"]
    assert [kind for kind, *_ in seen] == ["backup_done"] * 3 and seen[-1][2] == "2 kept"
    assert not list(schedule.directory.glob(".*"))  # no partial file stays
    assert backup.verify(schedule.directory / kept[-1]) == ["manifest.json", "config.toml", *backup.DATABASES]


def test_a_backup_is_due_once_per_slot(tmp_path: Path) -> None:
    schedule, _ = _schedule(tmp_path)
    assert schedule.run_once(time.time())
    assert not schedule.due(time.time())
    assert schedule.due(time.time() + 2 * 86400)  # a slot has passed since


def test_prune_only_touches_the_archives_it_made(tmp_path: Path) -> None:
    folder = tmp_path / "b"
    folder.mkdir()
    for name in ("lantern-bridge-backup-20260101-000000.zip", "lantern-bridge-backup-20260102-000000.zip", "mine.zip"):
        (folder / name).write_bytes(b"x")
    assert backup.prune(folder, 1) == ["lantern-bridge-backup-20260101-000000.zip"]
    assert sorted(p.name for p in folder.iterdir()) == ["lantern-bridge-backup-20260102-000000.zip", "mine.zip"]


def test_a_failure_keeps_the_old_archives_says_so_and_waits_before_trying_again(tmp_path: Path) -> None:
    schedule, seen = _schedule(tmp_path)
    assert schedule.run_once(NOON - 86400 * 3)
    (schedule.state_dir / "index.sqlite3").unlink()
    (schedule.state_dir / "index.sqlite3").mkdir()  # a database that cannot be copied
    assert schedule.run_once(NOON) is None
    assert schedule.error and seen[-1][0] == "backup_failed" and len(backup.archives(schedule.directory)) == 1
    assert not list(schedule.directory.glob(".*"))
    assert not schedule.due(NOON + 60) and schedule.due(NOON + backup.RETRY + 1)


def test_the_check_reads_the_archive_like_a_restoration_and_refuses_a_broken_one(tmp_path: Path) -> None:
    state, config = _state(tmp_path)
    good = tmp_path / "g.zip"
    backup.make(state, config, good)
    assert "index.sqlite3" in backup.verify(good)
    with contextlib.closing(sqlite3.connect(tmp_path / "ok.db")) as db:
        db.execute("create table t (n)")
    broken = _archive(
        tmp_path,
        {
            "manifest.json": b'{"schema": 1}',
            "config.toml": f'schema = 1\nuid = "{UID}"\n'.encode(),
            "index.sqlite3": b"this is not a database" * 100,
        },
    )
    with pytest.raises(backup.BackupError, match=r"index\.sqlite3"):
        backup.verify(broken)
    with pytest.raises(backup.BackupError, match="schema 9"):
        backup.verify(_archive(tmp_path, {"manifest.json": b'{"schema": 9}', "config.toml": b""}))
    with zipfile.ZipFile(good, "r") as z:
        assert z.testzip() is None


def test_the_health_asks_for_a_look_when_the_backup_fails_or_is_late(tmp_path: Path) -> None:
    client = _client(tmp_path)
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    assert runtime.backups is None and "backup" not in {c.name for c in health.run(runtime)}
    (tmp_path / "s").mkdir()
    schedule, _ = _schedule(tmp_path / "s")
    runtime.backups = schedule
    assert {c.name: c for c in health.run(runtime)}["backup"].detail == "none made yet"
    schedule.run_once(NOON)
    assert {c.name: c for c in health.run(runtime, now=NOON + 60)}["backup"].status == health.OK
    late = {c.name: c for c in health.run(runtime, now=NOON + 3 * 86400)}["backup"]
    assert late.status == health.WARN and "3 days" in late.detail
    schedule.error = "no room"
    assert "no room" in {c.name: c for c in health.run(runtime)}["backup"].detail


def test_the_page_saves_the_schedule_and_the_runtime_runs_it(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    page = client.get("/admin/config/backup")
    assert "Scheduled backup" in page.text
    sent = client.post(
        "/admin/config/backup/schedule",
        data={"csrf": _csrf(page.text), "enabled": "on", "every": "weekly", "hour": "4", "keep": "5", "directory": ""},
    )
    assert sent.status_code == 303
    saved = load(tmp_path / "state" / "config.toml")
    assert saved.backup == BackupPlan(True, "weekly", 4, 5, None)
    bad = client.post(
        "/admin/config/backup/schedule",
        data={
            "csrf": _csrf(client.get("/admin/config/backup").text),
            "enabled": "on",
            "every": "weekly",
            "hour": "30",
            "keep": "5",
        },
    )
    assert bad.status_code == 400 and load(tmp_path / "state" / "config.toml").backup.hour == 4


def test_a_restoration_still_works_from_a_scheduled_archive(tmp_path: Path) -> None:
    schedule, _ = _schedule(tmp_path)
    name = schedule.run_once(NOON)
    assert name
    save(schedule.config_path, Config(uid=UID, name="Changed"))
    assert "config.toml" in backup.restore(schedule.directory / name, schedule.state_dir, schedule.config_path)
    assert load(schedule.config_path).name == "Shelf"
