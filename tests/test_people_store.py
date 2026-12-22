# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What is kept for the accounts' own pages: who may sign in (`people.json`) and what the devices did
(`diary.sqlite3`)."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

import pytest
from lantern.server.accounts import User

from lantern_bridge.account import store as people_store
from lantern_bridge.account.diary import MAX_LINES, Diary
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


def test_the_ranges_of_a_download_are_one_line(tmp_path: Path) -> None:
    diary = Diary(tmp_path / "diary.sqlite3", 30)
    now = time.time()
    for n in range(5):
        diary.note("lea", "b", "download", device="Switch", what="01", name="Moss", part="base", sent=10, now=now + n)
        if n == 2:
            diary.flush()  # a write in the middle: the same line goes on
    diary.note("lea", "b", "download", device="Lite", what="01", name="Moss", part="base", sent=1, now=now)
    lines = diary.lines("lea", "b")
    assert [(x.device, x.sent) for x in lines] == [("Switch", 50), ("Lite", 1)]
    assert diary.lines("zoe", "b") == [] and diary.lines("lea", "other") == []
    diary.close()


def test_the_same_title_much_later_is_another_download(tmp_path: Path) -> None:
    diary = Diary(tmp_path / "diary.sqlite3", 30)
    now = time.time()
    for ago in (86400, 0):
        diary.note("lea", "b", "download", what="01", sent=10, now=now - ago)
        diary.flush()
    assert len(diary.lines("lea", "b")) == 2
    diary.close()


def test_what_is_too_old_goes_and_zero_days_erases_everything(tmp_path: Path) -> None:
    path = tmp_path / "diary.sqlite3"
    diary = Diary(path, 30)
    diary.note("lea", "b", "signed_in", now=time.time() - 31 * 86400)
    diary.note("lea", "b", "signed_in", now=time.time() - 86400)
    assert len(diary.lines("lea", "b")) == 1
    diary.close()
    off = Diary(path, 0)
    off.note("lea", "b", "signed_in")
    assert not off.on and off.lines("lea", "b") == []
    off.close()
    assert sqlite3.connect(path).execute("SELECT COUNT(*) FROM lines").fetchone() == (0,)


def test_an_account_erases_its_own_lines_only_and_their_number_is_bounded(tmp_path: Path) -> None:
    diary = Diary(tmp_path / "diary.sqlite3", 30)
    diary.note("zoe", "b", "signed_in")
    now = time.time() - MAX_LINES
    with diary._db:  # type: ignore[union-attr]
        diary._db.executemany(  # type: ignore[union-attr]
            "INSERT INTO lines (account, born, kind, device, what, name, part, sent, first, last) "
            "VALUES ('lea','b','save','','','','',0,?,?)",
            [(now + n, now + n) for n in range(MAX_LINES + 5)],
        )
    diary.note("lea", "b", "signed_in", now=time.time() + 10)
    assert len(diary.lines("lea", "b")) == MAX_LINES
    diary.note("lea", "b", "download", what="01", sent=3)  # still in memory: it goes too
    diary.forget("lea")
    assert diary.lines("lea", "b") == [] and len(diary.lines("zoe", "b")) == 1
    diary.keep([("lea", "b")])
    assert diary.lines("zoe", "b") == []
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
    diary.note("lea", "b", "signed_in")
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
