# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The integrity check of the index: a damaged file is found, set aside and rebuilt, never served."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from lantern.server.file_index import Entry, SqliteIndex

from lantern_bridge import health, index_check
from test_admin import _client

GOOD = "a" * 64


def _index(path: Path) -> None:
    with SqliteIndex(path) as index:
        index.sync("games", [Entry("a.nsp", 5, 1), Entry("b.nsp", 7, 2)])
        [first, _second] = index.rows("games")
        index.set_hash(first, GOOD)


def test_a_sound_index_has_no_problem(tmp_path: Path) -> None:
    _index(tmp_path / "index.sqlite3")
    assert index_check.problems(tmp_path / "index.sqlite3") == []


def test_a_file_that_is_no_database_is_a_problem(tmp_path: Path) -> None:
    file = tmp_path / "index.sqlite3"
    file.write_bytes(b"this is not a database at all" * 100)
    assert index_check.problems(file)


def test_a_truncated_database_is_a_problem(tmp_path: Path) -> None:
    file = tmp_path / "index.sqlite3"
    _index(file)
    with sqlite3.connect(file) as db:
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    data = file.read_bytes()
    file.write_bytes(data[: len(data) // 2])
    assert index_check.problems(file)


def test_a_row_the_database_accepts_but_the_bridge_cannot_serve_is_a_problem(tmp_path: Path) -> None:
    file = tmp_path / "index.sqlite3"
    _index(file)
    with sqlite3.connect(file) as db:
        db.execute("UPDATE files SET sha256 = 'not-a-hash' WHERE path = 'a.nsp'")
        db.execute("UPDATE files SET size = -1 WHERE path = 'b.nsp'")
    found = index_check.problems(file)
    assert len(found) == 2 and any("hash" in p for p in found) and any("size" in p for p in found)


def test_a_corrupt_index_is_set_aside_and_rebuilt_at_start(tmp_path: Path) -> None:
    file = tmp_path / "index.sqlite3"
    file.write_bytes(b"garbage" * 1000)
    index, aside = index_check.open_sound(file, now=1_800_000_000)
    with index:
        assert index.counts() == {"hashed": 0, "pending": 0}  # empty: the next pass reads the sources again
    assert aside is not None and aside.read_bytes() == b"garbage" * 1000 and aside.parent == tmp_path
    assert aside.name.startswith("index.sqlite3.corrupt-")


def test_a_sound_index_is_kept_as_it_is(tmp_path: Path) -> None:
    file = tmp_path / "index.sqlite3"
    _index(file)
    index, aside = index_check.open_sound(file)
    with index:
        assert index.counts() == {"hashed": 1, "pending": 1}
    assert aside is None and list(tmp_path.glob("*.corrupt-*")) == []


def test_the_bridge_starts_on_a_corrupt_index_and_says_so(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (state / "index.sqlite3").write_bytes(b"garbage" * 1000)
    client = _client(tmp_path)  # the same state folder
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    assert list(state.glob("index.sqlite3.corrupt-*"))
    assert [e.kind for e in runtime.history.events(kind="index_rebuilt")] == ["index_rebuilt"]
    assert {c.name: c.status for c in health.run(runtime)}["index"] == health.WARN


def test_a_damage_found_while_running_fails_the_health(tmp_path: Path) -> None:
    client = _client(tmp_path)
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    assert runtime.check_index(now=10_000.0) == []
    with sqlite3.connect(runtime.state_dir / "index.sqlite3") as db:
        db.execute("INSERT INTO files VALUES ('games', 'x.nsp', 1, 1, 'zz', 0)")
    assert runtime.check_index(now=10_001.0) == []  # once a day, not at each call
    found = runtime.check_index(now=10_000.0 + 86_400)
    assert found and [e.kind for e in runtime.history.events(kind="index_corrupt")] == ["index_corrupt"]
    check = {c.name: c for c in health.run(runtime)}["index"]
    assert check.status == health.FAIL and "restart" in check.detail
