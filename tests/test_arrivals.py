# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""When this server first offered each version (`activity.sqlite3`, table `arrivals`): dated once, for good."""

from __future__ import annotations

import contextlib
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from lantern.server.file_index import SqliteIndex
from lantern.uid import new_uid

from lantern_bridge.app import make_app
from lantern_bridge.config import Config, FolderSource
from lantern_bridge.hashing import scan_packages

BASE = "Aurora Quest [0100AAAA00000000][v0].nsp"
UPDATE = "Aurora Quest [0100AAAA00000800][v65536].nsp"


@pytest.fixture
def games(tmp_path: Path) -> Path:
    folder = tmp_path / "games"
    folder.mkdir()
    (folder / BASE).write_bytes(b"base")
    return folder


def _runtime(tmp_path: Path) -> Any:
    config = Config(
        uid=new_uid(),
        name="Test shelf",
        atlas=False,
        update_check=False,
        sources=[FolderSource("games", tmp_path / "games")],
    )
    return make_app(config, tmp_path / "state", run=False).state.runtime


def _arrivals(tmp_path: Path) -> dict[tuple[str, int], float | None]:
    with contextlib.closing(sqlite3.connect(tmp_path / "state" / "activity.sqlite3")) as db:
        return {(app, code): at for app, code, at in db.execute("SELECT app_id, version_code, time FROM arrivals")}


def test_a_version_is_dated_when_it_is_first_offered(tmp_path: Path, games: Path) -> None:
    runtime, before = _runtime(tmp_path), time.time()
    runtime.cycle(batch=5)
    first = _arrivals(tmp_path)
    at = first[("0100AAAA00000000", 0)]
    assert list(first) == [("0100AAAA00000000", 0)] and at is not None and before <= at <= time.time()
    (games / UPDATE).write_bytes(b"update")
    runtime.cycle(batch=5)
    second = _arrivals(tmp_path)
    assert set(second) == {("0100AAAA00000000", 0), ("0100AAAA00000800", 65536)}
    assert second[("0100AAAA00000000", 0)] == at


def test_a_file_that_moves_changes_or_comes_back_keeps_its_date(tmp_path: Path, games: Path) -> None:
    runtime = _runtime(tmp_path)
    runtime.cycle(batch=5)
    first = _arrivals(tmp_path)
    (games / BASE).rename(games / BASE.replace(".nsp", ".nsz"))
    runtime.cycle(batch=5)
    (games / BASE.replace(".nsp", ".nsz")).unlink()
    runtime.cycle(batch=5)
    (games / BASE).write_bytes(b"another copy")
    again = _runtime(tmp_path)  # after a restart too
    again.cycle(batch=5)
    assert _arrivals(tmp_path) == first


def test_what_was_there_before_the_dates_has_none(tmp_path: Path, games: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    with SqliteIndex(state / "index.sqlite3") as index:  # an index of the version before, not even hashed yet
        index.sync("games", scan_packages(games))
    (games / UPDATE).write_bytes(b"update")  # came while the bridge was being replaced
    _runtime(tmp_path).cycle(batch=5)
    found = _arrivals(tmp_path)
    assert found[("0100AAAA00000000", 0)] is None and found[("0100AAAA00000800", 65536)] is not None


def test_the_dates_outlive_the_journal(tmp_path: Path, games: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _runtime(tmp_path).cycle(batch=5)
    first, now = _arrivals(tmp_path), time.time()
    monkeypatch.setattr(time, "time", lambda: now + 400 * 86400)
    _runtime(tmp_path).cycle(batch=5)
    assert _arrivals(tmp_path) == first


def test_dates_that_cannot_be_written_do_not_stop_the_library(
    tmp_path: Path, games: Path, caplog: pytest.LogCaptureFixture
) -> None:
    runtime = _runtime(tmp_path)
    runtime.cycle(batch=5)
    runtime.history._db.execute("DROP TABLE arrivals")
    (games / UPDATE).write_bytes(b"update")
    runtime.cycle(batch=5)
    assert runtime.projection.served()[0] == 2 and "could not be dated" in caplog.text
