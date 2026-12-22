# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What is kept for the accounts' own pages: who may sign in (`people.json`) and what the devices did
(`diary.sqlite3`)."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from lantern.server.accounts import User, utc
from lantern.server.activity import ACTIVITY_LIMIT, ActivityStore, StoredActivity, new_activity_id
from lantern.server.contracts import ACTIVITY_CONTRACT

from lantern_bridge.account import store as people_store
from lantern_bridge.account.diary import Content, Diary
from lantern_bridge.account.store import PeopleSchemaError, PeopleStore

LEA = User("lea", ("library",), created="2026-12-01T10:00:00Z")
WORD = "a long enough word"


def _store(tmp_path: Path) -> PeopleStore:
    return PeopleStore(tmp_path / "people.json")


# -- the file ----------------------------------------------------------------


def test_no_file_is_nobody_and_reading_writes_none(tmp_path: Path) -> None:
    people = _store(tmp_path)
    assert people.locked is None and not people.anyone
    assert not people.check(LEA, WORD) and people.session("x") is None and not people.access(LEA).any
    assert not people.path.exists()


@pytest.mark.parametrize("text", ['{"schema": 2, "people": []}', '{"people": []}', "[]", "no", '{"schema": true}'])
def test_a_newer_or_unreadable_file_is_left_as_it_is(tmp_path: Path, text: str) -> None:
    people = _store(tmp_path)
    people.path.write_text(text)
    assert people.locked and not people.anyone and not people.access(LEA).any
    with pytest.raises(PeopleSchemaError):
        people.make_link(LEA)
    assert people.remove("lea") is False  # an account can still be deleted
    assert people.path.read_text() == text


def test_what_this_version_does_not_know_is_kept(tmp_path: Path) -> None:
    people = _store(tmp_path)
    people.path.write_text(
        json.dumps({"schema": 1, "later": 1, "people": [{"name": "zoe", "created": "x", "stamp": "s", "badge": 7}]})
    )
    people.make_link(LEA)
    data = json.loads(people.path.read_text())
    assert data["later"] == 1 and data["people"][0]["badge"] == 7
    if os.name != "nt":  # Windows has no such modes
        assert people.path.stat().st_mode & 0o777 == 0o600


# -- the link, the password, the sessions --------------------------------------


def test_a_link_serves_once_and_neither_it_nor_the_password_is_written(tmp_path: Path) -> None:
    people = _store(tmp_path)
    code = people.make_link(LEA)
    assert people.link_opens(code.lower()) == (LEA.name, LEA.created)
    assert people.use_link(code, password="short") is not None  # the link still serves
    assert people.use_link(code, password=WORD) is None
    assert people.use_link(code, password="another long word") is not None and people.link_opens(code) is None
    assert people.check(LEA, WORD) and not people.check(LEA, "another long word")
    text = people.path.read_text()
    assert code not in text and WORD not in text and "argon2id" in text


def test_a_link_expires_and_a_new_one_replaces_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    people = _store(tmp_path)
    first, second = people.make_link(LEA), people.make_link(LEA)
    assert people.link_opens(first) is None and people.link_opens(second) is not None
    later = time.time() + 8 * 86400
    monkeypatch.setattr(time, "time", lambda: later)
    assert people.link_opens(second) is None and people.access(LEA).link is None
    assert people.use_link(second, password=WORD) is not None


def test_an_account_made_again_under_the_same_name_inherits_nothing(tmp_path: Path) -> None:
    people = _store(tmp_path)
    people.use_link(people.make_link(LEA), password=WORD)
    token = people.open(LEA, "password")
    other = User("lea", ("library",), created="2026-12-02T10:00:00Z")
    assert not people.check(other, WORD) and not people.access(other).any
    people.make_link(other)
    assert not people.check(LEA, WORD) and people.session(token) is None


def test_a_single_sign_on_is_found_by_its_subject_and_tied_to_one_account(tmp_path: Path) -> None:
    people = _store(tmp_path)
    zoe = User("zoe", ("library",), created="2026-12-01T10:00:00Z")
    assert people.use_link(people.make_link(LEA), sso=("https://id.example.org", "u1", "Lea")) is None
    assert people.tied("https://id.example.org", "u1") == (LEA.name, LEA.created)
    assert (
        people.tied("https://id.example.org", "Lea") is None and people.tied("https://other.example.org", "u1") is None
    )
    assert people.use_link(people.make_link(zoe), sso=("https://id.example.org", "u1", "Lea")) is not None


def test_sessions_end_with_the_password_with_time_and_with_the_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    people = _store(tmp_path)
    people.use_link(people.make_link(LEA), password=WORD)
    here, there = people.open(LEA, "password"), people.open(LEA, "password")
    assert people.others(here) == 1
    assert people.set_password(LEA, "another long word", here) is None
    assert people.session(here) is not None and people.session(there) is None and people.others(here) == 0
    # another process (the command line) takes the access away: the session goes too
    assert PeopleStore(people.path).remove("lea") and people.session(here) is None
    people.use_link(people.make_link(LEA), password=WORD)
    idle = people.open(LEA, "password")
    later = time.monotonic() + people_store.IDLE_SECONDS + 1
    monkeypatch.setattr(time, "monotonic", lambda: later)
    assert people.session(idle) is None


def test_an_account_does_not_open_sessions_without_end(tmp_path: Path) -> None:
    people = _store(tmp_path)
    people.make_link(LEA)
    tokens = [people.open(LEA, "password") for _ in range(people_store.MAX_SESSIONS + 3)]
    assert sum(people.session(t) is not None for t in tokens) == people_store.MAX_SESSIONS


# -- the diary -----------------------------------------------------------------


SCHEMA_2 = """
CREATE TABLE activity (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL, account TEXT NOT NULL,
    born TEXT NOT NULL, kind TEXT NOT NULL, time TEXT NOT NULL, device TEXT NOT NULL, device_id TEXT NOT NULL,
    platform TEXT, title_id TEXT, homebrew TEXT, name TEXT);
CREATE INDEX activity_account ON activity (account, seq);
CREATE INDEX activity_time ON activity (time);
CREATE TABLE sent (seq INTEGER NOT NULL REFERENCES activity (seq) ON DELETE CASCADE, part TEXT NOT NULL,
    sent INTEGER NOT NULL, PRIMARY KEY (seq, part)) WITHOUT ROWID;
"""


def _deed(user: str = "lea", kind: str = "signed_in", *, ago: float = 0, **more: Any) -> StoredActivity:
    at = utc(datetime.now(UTC) - timedelta(seconds=ago))
    return StoredActivity(new_activity_id(), user, kind, at, more.pop("device", "Switch"), "d_1", **more)


@pytest.mark.parametrize("contract", ACTIVITY_CONTRACT, ids=lambda f: f.__name__)
def test_the_diary_is_a_store_the_sdk_can_use(tmp_path: Path, contract: Callable[[ActivityStore], None]) -> None:
    diary = Diary(tmp_path / "diary.sqlite3", 30, limit=ACTIVITY_LIMIT)
    contract(diary)
    diary.close()


def test_the_bytes_and_the_parts_of_a_title_count_on_its_download(tmp_path: Path) -> None:
    diary = Diary(tmp_path / "diary.sqlite3", 30)
    diary.sent("lea", "d_1", "01", "base", 5)  # no download is kept: nothing to count them on
    diary.flush()
    assert diary.add(_deed(kind="download", platform="switch", title_id="01", name="Moss"), "")
    for n in range(4):
        diary.sent("lea", "d_1", "01", "base", 10)
        if n == 2:
            diary.flush()
    diary.sent("lea", "d_1", "01", "update", 3)
    diary.sent("lea", "d_2", "01", "base", 100)
    [line] = diary.lines("lea", "")
    assert (line.name, line.parts, line.sent) == ("Moss", ("base", "update"), 43)
    diary.close()
    again = Diary(tmp_path / "diary.sqlite3", 30)
    assert again.lines("lea", "") == [line]
    again.close()


def _kept(path: Path) -> list[tuple[Any, ...]]:
    with contextlib.closing(sqlite3.connect(path)) as db:
        return db.execute(
            "SELECT part, content, code, version, sent, last FROM sent ORDER BY seq, content, code"
        ).fetchall()


def test_a_download_keeps_its_versions_and_when_each_was_last_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "diary.sqlite3"
    diary = Diary(path, 30)
    diary.add(_deed(kind="download", platform="switch", title_id="01"), "")
    start = time.time()
    old, new = Content("01800", 65536, "1.1.0"), Content("01800", 131072, "1.2.0")
    for after, what in ((0, old), (60, old), (120, new), (180, new)):
        monkeypatch.setattr(time, "time", lambda at=start + after: at)
        diary.sent("lea", "d_1", "01", "update", 5, held=(what,))
        if after != 120:
            diary.flush()
    monkeypatch.undo()

    def at(after: float) -> str:
        return utc(datetime.fromtimestamp(start + after, UTC))

    assert _kept(path) == [
        ("update", "01800", 65536, "1.1.0", 10, at(60)),
        ("update", "01800", 131072, "1.2.0", 10, at(180)),
    ]
    [line] = diary.lines("lea", "")
    assert (line.parts, line.sent) == (("update",), 20)  # the page says no more than before
    diary.close()


def test_a_file_that_holds_several_versions_counts_its_bytes_once(tmp_path: Path) -> None:
    path = tmp_path / "diary.sqlite3"
    diary = Diary(path, 30)
    diary.add(_deed(kind="download", platform="switch", title_id="01"), "")
    diary.sent("lea", "d_1", "01", "base", 9, held=(Content("01", 0, "1.0"), Content("01800", 65536)))
    [line] = diary.lines("lea", "")
    assert (line.parts, line.sent) == (("base",), 9)
    assert [row[:5] for row in _kept(path)] == [("base", "01", 0, "1.0", 9), ("base", "01800", 65536, None, 0)]
    diary.forget("lea")
    assert _kept(path) == []
    diary.close()


def test_the_lines_of_schema_2_keep_everything_without_a_version(tmp_path: Path) -> None:
    path = tmp_path / "diary.sqlite3"
    at = utc(datetime.now(UTC) - timedelta(hours=1))
    with contextlib.closing(sqlite3.connect(path)) as db:
        db.executescript(SCHEMA_2)
        db.execute(
            "INSERT INTO activity VALUES "
            "(7, 'a_1', 'lea', 'b', 'download', ?, 'Switch', 'd_1', 'switch', '01', NULL, 'Moss')",
            (at,),
        )
        db.executemany("INSERT INTO sent VALUES (7, ?, ?)", [("base", 50), ("update", 7)])
        db.execute("PRAGMA user_version = 2")
        db.commit()
    for _ in range(2):  # taken up, then only opened
        diary = Diary(path, 30)
        [line] = diary.lines("lea", "b")
        assert (line.time, line.name, line.parts, line.sent) == (at, "Moss", ("base", "update"), 57)
        diary.close()
    assert _kept(path) == [("base", "", -1, None, 50, None), ("update", "", -1, None, 7, None)]
    diary = Diary(path, 30)
    diary.born = lambda _: "b"
    diary.sent("lea", "d_1", "01", "base", 3, held=(Content("01", 0),))  # the same download goes on, with this version
    [line] = diary.lines("lea", "b")
    assert (line.parts, line.sent) == (("base", "update"), 60)
    diary.forget("lea")
    diary.close()
    assert _kept(path) == []
    with contextlib.closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (3,)
        assert [n for (n,) in db.execute("SELECT name FROM sqlite_master WHERE name LIKE 'sent%'")] == ["sent"]


def test_what_is_too_old_goes_and_zero_days_erases_everything(tmp_path: Path) -> None:
    path = tmp_path / "diary.sqlite3"
    diary = Diary(path, 30)
    diary.add(_deed(kind="download", platform="switch", title_id="01", ago=31 * 86400), "")
    diary.sent("lea", "d_1", "01", "base", 1)
    diary.flush()
    diary.add(_deed(ago=86400), "")
    assert len(diary.lines("lea", "")) == 1
    diary.close()
    Diary(path, 30).close()
    with contextlib.closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM activity").fetchone() == (1,)
        assert db.execute("SELECT COUNT(*) FROM sent").fetchone() == (0,)
    off = Diary(path, 0)
    assert not off.on and not off.add(_deed(), "") and off.lines("lea", "") == [] and off.activity("lea", "") == []
    off.close()
    with contextlib.closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM activity").fetchone() == (0,)


def test_an_account_erases_its_own_lines_only_and_their_number_is_bounded(tmp_path: Path) -> None:
    diary = Diary(tmp_path / "diary.sqlite3", 30, limit=5)
    diary.add(_deed("zoe"), "")
    for _ in range(8):
        diary.add(_deed(), "")
    assert len(diary.lines("lea", "")) == 5 and len(diary.lines("zoe", "")) == 1
    diary.add(_deed(kind="download", platform="switch", title_id="01"), "")
    diary.sent("lea", "d_1", "01", "base", 3)  # still in memory: it goes too
    diary.forget("lea")
    assert diary.lines("lea", "") == [] and len(diary.lines("zoe", "")) == 1
    diary.keep([("lea", "")])
    assert diary.lines("zoe", "") == []
    diary.close()


def test_an_account_made_again_does_not_find_the_lines_of_the_one_before(tmp_path: Path) -> None:
    diary = Diary(tmp_path / "diary.sqlite3", 30)
    diary.born = {"lea": "monday"}.get
    assert diary.add(_deed(), "") and not diary.add(_deed("gone"), "")
    assert len(diary.activity("lea", "")) == 1 and diary.activity("gone", "") == []
    diary.born = {"lea": "tuesday"}.get
    assert diary.activity("lea", "") == [] and diary.lines("lea", "tuesday") == []
    diary.close()


def test_the_lines_of_schema_1_are_taken_up_once(tmp_path: Path) -> None:
    path = tmp_path / "diary.sqlite3"
    now = time.time()
    with contextlib.closing(sqlite3.connect(path)) as db:
        db.execute(
            "CREATE TABLE lines (id INTEGER PRIMARY KEY, account TEXT NOT NULL, born TEXT NOT NULL, kind TEXT NOT NULL,"
            " device TEXT NOT NULL, what TEXT NOT NULL, name TEXT NOT NULL, part TEXT NOT NULL, sent INTEGER NOT NULL,"
            " first REAL NOT NULL, last REAL NOT NULL)"
        )
        db.executemany(
            "INSERT INTO lines (account, born, kind, device, what, name, part, sent, first, last) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            [
                ("lea", "b", kind, device, what, name, part, sent, now - ago, now - ago)
                for kind, device, what, name, part, sent, ago in (
                    ("signed_in", "Switch", "", "", "", 0, 90000 * 3),
                    ("download", "Switch", "01", "Moss", "base", 50, 90000 * 2),
                    ("download", "Switch", "01", "Moss", "update", 7, 90000 * 2 - 60),
                    ("download", "Switch", "01", "Moss", "base", 50, 60),  # a day later: another download
                    ("download", "Lite", "org.example.lamp", "Lamp", "homebrew", 4, 50),
                    ("save", "", "01", "", "", 0, 40),
                )
            ],
        )
        db.execute("PRAGMA user_version = 1")
        db.commit()
    for _ in range(2):  # taken up, then only opened
        diary = Diary(path, 30)
        assert [(x.kind, x.title_id or x.homebrew, x.name, x.parts, x.sent) for x in diary.lines("lea", "b")] == [
            ("save", "01", None, (), 0),
            ("download", "org.example.lamp", "Lamp", ("homebrew",), 4),
            ("download", "01", "Moss", ("base",), 50),
            ("download", "01", "Moss", ("base", "update"), 57),
            ("signed_in", None, None, (), 0),
        ]
        diary.close()
    with contextlib.closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (3,)
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name LIKE 'lines%'").fetchone() is None


def test_a_line_that_cannot_be_written_does_not_stop_the_device(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    diary = Diary(tmp_path / "diary.sqlite3", 30)
    diary._db.execute("DROP TABLE activity")  # type: ignore[union-attr]
    assert diary.add(_deed(), "") is False and diary.activity("lea", "") == []
    assert "could not be written" in caplog.text
    diary.close()


def test_a_diary_of_a_newer_version_is_left_alone(tmp_path: Path) -> None:
    path = tmp_path / "diary.sqlite3"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE lines (whole TEXT)")
    db.execute("PRAGMA user_version = 9")
    db.commit()
    db.close()
    before = path.read_bytes()
    diary = Diary(path, 30)
    assert not diary.add(_deed(), "")
    diary.forget("lea")
    diary.keep([])
    assert not diary.on and diary.lines("lea", "b") == []
    diary.close()
    assert path.read_bytes() == before


def test_the_diary_is_for_its_owner_only(tmp_path: Path) -> None:
    diary = Diary(tmp_path / "diary.sqlite3", 30)
    if os.name != "nt":  # Windows has no such modes
        assert (tmp_path / "diary.sqlite3").stat().st_mode & 0o777 == 0o600
    diary.close()
