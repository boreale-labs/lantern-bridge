# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the consoles downloaded, read only for who agreed to it, and since when a version can be had here."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from lantern.server.activity import StoredActivity, new_activity_id
from lantern.server.telemetry import StoredTelemetry

from lantern_bridge.account.diary import Content, Diary
from lantern_bridge.arrivals import LATEST, Arrivals, game_of
from lantern_bridge.conditions import happened
from lantern_bridge.downloads import Downloads, Taken, titles
from test_arrivals import BASE, UPDATE, _runtime

GAME, NEWER, ADDON = "0100ABCD00020000", "0100ABCD00020800", "0100ABCD00021001"
OLD, NEW = Content(NEWER, 65536, "1.1.0"), Content(NEWER, 131072, "1.2.0")
NOW = datetime.now(UTC).replace(microsecond=0)
SOON = NOW + timedelta(minutes=5)


def _ago(days: float) -> datetime:
    return NOW - timedelta(days=days)


def _text(days: float) -> str:
    return _ago(days).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def diary(tmp_path: Path) -> Iterator[Diary]:
    """A list that is whole for the last 30 days."""
    kept = Diary(tmp_path / "diary.sqlite3", 30)
    _whole(kept, 30)
    yield kept
    kept.close()


def _whole(diary: Diary, days: float) -> None:
    assert diary._db is not None
    diary._db.execute("UPDATE whole SET since = ?", (_text(days),))


def _line(
    diary: Diary, days: float, *went: tuple[Content, float | None], device: str = "d_1", what: str = GAME
) -> None:
    """A download that began so many days ago; and, for each version, how long ago it was last read."""
    item = StoredActivity(new_activity_id(), "lea", "download", _text(days), "Switch", device, "switch", what)
    assert diary.add(item, _text(0)) and diary._db is not None
    seq = diary._db.execute("SELECT MAX(seq) FROM activity").fetchone()[0]
    for content, back in went:
        last = _text(back) if back is not None else None
        row = (seq, "update", content.id, content.code, content.version, 1, last)
        diary._db.execute("INSERT INTO sent VALUES (?, ?, ?, ?, ?, ?, ?)", row)


def _entry(device: str = "d_1", *uses: str, app: str = "org.example.shelf") -> StoredTelemetry:
    uses = uses or ("statistics", "downloads")
    return StoredTelemetry("lea", "console", app, "switch", "consent", _text(0), "Switch", device, uses)


def _taken(diary: Diary, *entries: StoredTelemetry, paired: float = 90) -> Taken | None:
    devices = [SimpleNamespace(id=name, created=_text(paired)) for name in ("d_1", "d_2")]
    accounts: Any = SimpleNamespace(devices=lambda: devices)
    return Downloads(diary, accounts).of(entries or [_entry()])


def _did(taken: Taken | None, start: float, end: float | None = None, *, code: int | None = None) -> bool | None:
    assert taken is not None
    return happened(taken.log(GAME, code), _ago(start), _ago(end) if end is not None else SOON)


# -- who it is read for --------------------------------------------------------------------


def test_it_is_read_only_for_the_devices_whose_user_agreed(diary: Diary) -> None:
    _line(diary, 2)
    _line(diary, 2, device="d_2", what="0100ABCD00010000")
    assert _taken(diary, _entry("d_1", "statistics", "view")) is None
    one = _taken(diary, _entry("d_1"))
    assert titles([one, None]) == {GAME}, "not what another device of the account downloaded"
    both = _taken(diary, _entry("d_1"), _entry("d_2", app="org.example.guard"))
    assert titles([both]) == {GAME, "0100ABCD00010000"}


def test_a_console_with_an_app_that_did_not_agree_never_did_not_download(diary: Diary) -> None:
    _line(diary, 2)
    taken = _taken(diary, _entry("d_1"), _entry("d_2", "statistics", app="org.example.guard"))
    assert _did(taken, 3) is True and _did(taken, 1) is None


def test_many_consoles_are_read_at_once_as_one_by_one(diary: Diary) -> None:
    _line(diary, 5, (OLD, 4.9))
    _line(diary, 2, device="d_2", what="0100ABCD00010000")
    devices = [SimpleNamespace(id=name, created=_text(90)) for name in ("d_1", "d_2")]
    accounts: Any = SimpleNamespace(devices=lambda: devices)
    reader = Downloads(diary, accounts)
    consoles = [[_entry("d_1")], [_entry("d_2")], [_entry("d_1", "statistics")], [_entry("d_1"), _entry("d_2")]]
    together = reader.of_each(consoles)
    assert together == [reader.of(entries) for entries in consoles]
    assert together[2] is None and [titles([one]) for one in together[:2]] == [{GAME}, {"0100ABCD00010000"}]
    diary.born = lambda _: None  # the account is gone: nothing is said of it
    assert reader.of_each(consoles[:1]) == [Taken((), None)]


# -- when ------------------------------------------------------------------------------------


def test_a_download_is_known_by_its_versions_and_the_last_time_of_each(diary: Diary) -> None:
    _line(diary, 5, (OLD, 4.9), (NEW, 4.5))
    taken = _taken(diary)
    assert _did(taken, 6) is True and _did(taken, 4.4) is False
    assert _did(taken, 6, code=OLD.code) is _did(taken, 6, code=NEW.code) is True
    assert _did(taken, 4.8, code=OLD.code) is False and _did(taken, 4.8, code=NEW.code) is True
    assert _did(taken, 6, code=196608) is False
    # between the beginning of the line and the last time of a version, it may have been read
    assert _did(taken, 4.8, 4.6, code=NEW.code) is None and _did(taken, 4.8, 4.6) is None


def test_a_version_that_is_not_known_answers_nothing(diary: Diary) -> None:
    _line(diary, 5)
    _line(diary, 3, (Content(), 2.9))
    _line(diary, 1, (OLD, None))
    taken = _taken(diary)
    assert _did(taken, 6) is True
    for start, end in ((6, 4), (4, 2), (2, 0)):
        assert _did(taken, start, end, code=OLD.code) is None


def test_an_add_on_is_the_games_but_not_a_version_of_it(diary: Diary) -> None:
    _line(diary, 2, (Content(ADDON, 65536), 2))
    taken = _taken(diary)
    assert _did(taken, 3) is True and _did(taken, 3, code=65536) is False


def test_did_not_download_is_not_said_of_before_the_list_nor_of_before_the_device(diary: Diary) -> None:
    assert _did(_taken(diary), 29) is False and _did(_taken(diary), 31) is None
    assert _did(_taken(diary, paired=3), 2) is False and _did(_taken(diary, paired=3), 4) is None


def test_erasing_the_list_makes_what_was_before_unknown(diary: Diary) -> None:
    _line(diary, 2)
    diary.forget("lea")
    taken = _taken(diary)
    assert taken is not None and taken.lines == () and _did(taken, 3) is None
    assert diary.whole_since("lea") != diary.whole_since("zoe"), "the others' lists are still there"


def test_a_list_that_is_cut_or_purged_says_from_when_it_is_whole(tmp_path: Path) -> None:
    kept = Diary(tmp_path / "diary.sqlite3", 30, limit=2)
    _whole(kept, 60)
    kept.purge(_text(30))
    assert kept.whole_since() == _text(30)
    for days in (9, 6, 3):
        _line(kept, days)
    assert kept.whole_since("lea") == _text(8), "the line that went lasted a day at most"
    assert kept.whole_since("zoe") == _text(30)
    kept.born = lambda _: None
    kept.forget("lea")  # with its account: nothing stays of it
    assert kept.whole_since("lea") == _text(30)
    kept.close()
    again = Diary(tmp_path / "diary.sqlite3", 30, limit=2)
    assert again.whole_since() >= _text(30), "a restart does not begin the list again"  # type: ignore[operator]
    assert again.whole_since() < _text(29)  # type: ignore[operator]
    again.close()
    Diary(tmp_path / "diary.sqlite3", 0).close()
    after = Diary(tmp_path / "diary.sqlite3", 30)
    assert after.whole_since() >= _text(0.01), "nothing was kept meanwhile"  # type: ignore[operator]
    after.close()


# -- since a version ---------------------------------------------------------------------------


def test_the_id_of_a_game_and_of_its_update_give_the_game() -> None:
    assert game_of(GAME) == game_of(NEWER) == GAME
    assert game_of(ADDON) is game_of("org.example.shelf") is game_of(GAME.lower()) is None


def test_a_version_is_found_by_its_address_with_the_time_it_came(tmp_path: Path) -> None:
    (tmp_path / "games").mkdir()
    (tmp_path / "games" / BASE).write_bytes(b"base")
    runtime = _runtime(tmp_path)
    runtime.cycle(batch=5)
    (tmp_path / "games" / UPDATE).write_bytes(b"update")
    runtime.cycle(batch=5)
    known = Arrivals(runtime.history, runtime.projection)
    game, update = known.find("0100AAAA00000000:0"), known.find("0100AAAA00000800:65536")
    assert game is not None and update is not None
    assert (update.name, update.source, update.key) == ("Aurora Quest", "here", "0100AAAA00000800:65536")
    assert game.at <= update.at <= datetime.now(UTC)
    assert known.of_title("0100AAAA00000000", 65536) == update and known.of_title("0100AAAA00000000", 0) == game
    assert {a.key for a in known.latest(now=datetime.now(UTC), days=400)} == {game.key, update.key}
    for odd in ("", "0100AAAA00000800", "0100AAAA00000800:9", "0100AAAA00000800:x", "org.example.none:3", ":1"):
        assert known.find(odd) is None
    # it is the server that dates it: the file can go, or be older than its arrival
    (tmp_path / "games" / UPDATE).unlink()
    runtime.cycle(batch=5)
    gone = Arrivals(runtime.history, runtime.projection).find(update.key)
    assert gone is not None and gone.at == update.at


def test_a_version_from_before_the_dates_has_its_files(tmp_path: Path) -> None:
    (tmp_path / "games").mkdir()
    (tmp_path / "games" / BASE).write_bytes(b"base")
    when = _ago(12).timestamp()
    os.utime(tmp_path / "games" / BASE, (when, when))
    runtime = _runtime(tmp_path)
    runtime.cycle(batch=5)
    runtime.history._db.execute("UPDATE arrivals SET time = NULL")
    known = Arrivals(runtime.history, runtime.projection)
    found = known.find("0100AAAA00000000:0")
    assert found is not None and (found.source, found.at) == ("file", _ago(12))
    assert known.latest(now=NOW, days=400) == [found] and known.latest(now=NOW, days=11) == []


def test_the_versions_offered_are_the_last_ones_and_those_of_the_games_asked(tmp_path: Path) -> None:
    (tmp_path / "games").mkdir()
    runtime = _runtime(tmp_path)
    runtime.cycle(batch=5)
    for n in range(LATEST + 10):
        name = f"Game {n} [0100BBBB{n:03X}00000][v0].nsp"
        (tmp_path / "games" / name).write_bytes(name.encode())
    runtime.cycle(batch=200)
    rows = [(1000.0 + n, f"0100BBBB{n:03X}00000") for n in range(LATEST + 10)]
    base = NOW.timestamp() - 5000
    runtime.history._db.executemany("UPDATE arrivals SET time = ? WHERE app_id = ?", [(base + t, i) for t, i in rows])
    for n in range(LATEST + 10):
        path = tmp_path / "games" / f"Game {n} [0100BBBB{n:03X}00000][v0].nsp"
        os.utime(path, (base + n, base + n))
    known = Arrivals(runtime.history, runtime.projection)
    last = known.latest(now=NOW, days=400)
    assert last[0].id == f"0100BBBB{LATEST + 9:03X}00000" and "0100BBBB00000000" not in {a.id for a in last}
    assert "0100BBBB00000000" in {a.id for a in known.latest(["0100BBBB00000000"], now=NOW, days=400)}
