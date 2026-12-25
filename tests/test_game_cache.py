# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The games of the shops kept here: read once, checked, bounded, and never in the way of a console."""

from __future__ import annotations

import asyncio
import hashlib
import random
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from lantern.uid import new_uid

from lantern_bridge import game_cache, health, metrics
from lantern_bridge.admin import home
from lantern_bridge.app import make_app
from lantern_bridge.config import CachePlan, Config, ConfigError, Source, TinfoilSource, load, parse_cache, save
from lantern_bridge.game_cache import GameCache, Mismatch, Pieces, Remote
from lantern_bridge.runtime import Runtime
from lantern_bridge.sources.tinfoil import Shop, UpstreamError

PIECE = 64 << 10
GAME = random.Random(1).randbytes(10 * PIECE + 777)
BASE = "http://shop.test/"
NAME = "Dune Moss [0100ABCD00010000][v0].nsp"


@pytest.fixture(autouse=True)
def small(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pieces of 64 KiB, so that a small file has several, and a disk of 1 TiB."""
    monkeypatch.setattr(game_cache, "PIECE", PIECE)
    monkeypatch.setattr(game_cache, "TAKES", PIECE)
    _disk(monkeypatch, 1 << 40, 1 << 39)


def _disk(monkeypatch: pytest.MonkeyPatch, total: int, free: int) -> None:
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(total=total, used=total - free, free=free))


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Far:
    """A shop's file, and what was read of it."""

    def __init__(self, data: bytes = GAME, name: bytes | None = None, source: str = "shop") -> None:
        self.data = data
        self.read = 0
        self.calls: list[tuple[int, int]] = []
        self.changed = 0
        self.gate: threading.Event | None = None  # nothing arrives before it is set
        self.fails: Exception | None = None
        self.step = 16 << 10
        self.remote = Remote(_sha(data if name is None else name), len(data), source, self._read, self._changed)
        self._lock = threading.Lock()

    def _changed(self) -> None:
        self.changed += 1

    def _read(self, first: int, length: int) -> Iterator[bytes]:
        with self._lock:
            self.calls.append((first, length))
        if self.gate is not None:
            assert self.gate.wait(10)
        if self.fails is not None:
            raise self.fails
        for at in range(first, first + length, self.step):
            data = self.data[at : min(at + self.step, first + length)]
            with self._lock:
                self.read += len(data)
            yield data


def _digests(data: bytes) -> bytes:
    pieces = Pieces()
    for at in range(0, len(data), 1000):
        pieces.update(data[at : at + 1000])
    return pieces.digests()


@pytest.fixture
def make(tmp_path: Path) -> Iterator[Callable[..., GameCache]]:
    made: list[GameCache] = []

    def build(plan: CachePlan | None = None) -> GameCache:
        cache = GameCache(tmp_path)
        made.append(cache)
        cache.configure(plan or CachePlan())
        return cache

    yield build
    for cache in made:
        cache.close()


async def _take(cache: GameCache, far: Far, first: int = 0, length: int | None = None, who: str = "a") -> bytes:
    sending = cache.send(far.remote, first, far.remote.size - first if length is None else length, who)
    try:
        return b"".join([data async for data in sending])
    finally:
        sending.close()


def take(cache: GameCache, far: Far, first: int = 0, length: int | None = None, who: str = "a") -> bytes:
    return asyncio.run(_take(cache, far, first, length, who))


def know(cache: GameCache, far: Far, data: bytes = GAME) -> None:
    cache.learn(_sha(data), len(data), _digests(data))


def idle(cache: GameCache) -> None:
    """As if every console had stopped long ago."""
    for game in cache._games.values():
        game.used -= 2 * game_cache.BUSY


# -- read once -----------------------------------------------------------------------------------------------


def test_the_digests_of_the_pieces_do_not_depend_on_how_the_bytes_come() -> None:
    whole = b"".join(hashlib.sha256(GAME[at : at + PIECE]).digest() for at in range(0, len(GAME), PIECE))
    assert _digests(GAME) == whole
    assert _digests(GAME[: 2 * PIECE]) == whole[:64] and _digests(b"") == b""


def test_a_game_is_read_once_for_thirty_consoles_that_ask_together(make: Callable[..., GameCache]) -> None:
    cache, far = make(), Far()
    know(cache, far)

    async def all_of_them() -> list[bytes]:
        return await asyncio.gather(*(_take(cache, far, who=str(n)) for n in range(30)))

    assert all(data == GAME for data in asyncio.run(all_of_them()))
    assert far.read == len(GAME)
    state = cache.standing()
    assert (state.games, state.parts, state.held) == (1, 0, len(GAME))
    assert (state.sent, state.read) == (30 * len(GAME), len(GAME))
    assert state.spared == pytest.approx(29 / 30)
    assert cache.path(_sha(GAME)).read_bytes() == GAME


def test_a_console_that_comes_later_starts_on_what_is_already_there(make: Callable[..., GameCache]) -> None:
    cache, far = make(), Far()
    know(cache, far)

    async def both() -> tuple[bytes, bytes]:
        slow = cache.send(far.remote, 0, len(GAME), "a")
        pieces = aiter(slow)
        got = await anext(pieces)
        while len(got) < 3 * PIECE:
            got += await anext(pieces)
        other = await _take(cache, far, who="b")
        got += b"".join([data async for data in pieces])
        slow.close()
        return got, other

    assert asyncio.run(both()) == (GAME, GAME)
    assert far.read == len(GAME)


@pytest.mark.parametrize(
    ("first", "length"),
    [(0, 1), (PIECE - 1, 2), (PIECE, PIECE), (3 * PIECE + 5, 4 * PIECE), (len(GAME) - 1, 1), (len(GAME) - 700, 700)],
)
def test_any_range_is_what_the_file_has_there(make: Callable[..., GameCache], first: int, length: int) -> None:
    cache, far = make(), Far()
    know(cache, far)
    assert take(cache, far, first, length) == GAME[first : first + length]
    assert take(cache, far) == GAME
    assert take(cache, far, first, length) == GAME[first : first + length]


def test_a_look_at_the_header_keeps_nothing(make: Callable[..., GameCache]) -> None:
    cache, far = make(), Far()
    assert take(cache, far, 0, 1000) == GAME[:1000]
    assert far.read == 1000 and cache.standing().held == 0 and not cache._asked


def test_what_nobody_waits_for_any_more_is_not_read(make: Callable[..., GameCache]) -> None:
    cache, far = make(), Far(random.Random(2).randbytes(60 * PIECE))
    know(cache, far, far.data)

    async def leave() -> None:
        sending = cache.send(far.remote, 0, len(far.data), "a")
        await anext(aiter(sending))
        sending.close()

    asyncio.run(leave())
    time.sleep(0.1)
    assert far.read <= (2 + game_cache.AHEAD) * PIECE
    assert take(cache, far) == far.data and far.read == len(far.data)  # and the rest later


# -- checked before it is sent ---------------------------------------------------------------------------------


def test_bytes_that_are_not_the_file_are_never_sent(make: Callable[..., GameCache]) -> None:
    other = GAME[: 2 * PIECE] + bytes(PIECE) + GAME[3 * PIECE :]
    cache, far = make(), Far(other, name=GAME)
    know(cache, far)

    async def until_it_stops() -> bytes:
        got = b""
        sending = cache.send(far.remote, 0, len(GAME), "a")
        with pytest.raises(Mismatch):  # noqa: PT012
            async for data in sending:
                got += data
        sending.close()
        return got

    assert asyncio.run(until_it_stops()) == GAME[: 2 * PIECE]
    assert far.changed  # the file is hashed again


def test_a_piece_damaged_on_the_way_is_read_again(make: Callable[..., GameCache]) -> None:
    cache, far = make(), Far()
    know(cache, far)
    right = far.data

    def once(first: int, length: int) -> Iterator[bytes]:
        far.data = bytes(len(right)) if first == PIECE and (first, length) not in far.calls else right
        yield b"".join(far._read(first, length))

    far.remote = Remote(far.remote.sha256, len(right), "shop", once, far._changed)
    assert take(cache, far, PIECE, PIECE) == GAME[PIECE : 2 * PIECE]
    assert far.changed == 0


def _telling(far: Far, told: Callable[[], bytes | None]) -> None:
    far.remote = Remote(far.remote.sha256, len(GAME), "shop", far._read, far._changed, told=told)


def test_what_the_source_says_of_its_pieces_finds_a_damaged_one_at_once(make: Callable[..., GameCache]) -> None:
    cache, far, asked = make(), Far(GAME[:PIECE] + bytes(PIECE) + GAME[2 * PIECE :], name=GAME), []

    def told() -> bytes:
        asked.append(1)
        return _digests(GAME)

    _telling(far, told)
    assert take(cache, far, 0, PIECE) == GAME[:PIECE]
    with pytest.raises(UpstreamError):
        take(cache, far, PIECE, PIECE)
    assert far.changed and asked == [1]  # asked once, for all its pieces


def test_what_the_source_says_of_its_pieces_proves_nothing(make: Callable[..., GameCache]) -> None:
    wrong = bytes(len(GAME))
    cache, far = make(), Far(wrong, name=GAME)
    _telling(far, lambda: _digests(wrong))
    take(cache, far)
    assert cache.standing().games == 0 and not cache.knows(_sha(GAME))  # nor is it published
    cache.prove()
    assert cache.standing().held == 0 and far.changed == 1


@pytest.mark.parametrize("said", [None, b"", bytes(32), bytes(32 * 12)])
def test_digests_that_do_not_fit_the_file_are_left(make: Callable[..., GameCache], said: bytes | None) -> None:
    cache, far = make(), Far()
    _telling(far, lambda: said)
    assert take(cache, far) == GAME
    cache.prove()
    assert cache.standing().games == 1


def test_a_file_hashed_by_an_older_bridge_is_checked_once_it_is_whole(make: Callable[..., GameCache]) -> None:
    cache, far = make(), Far()
    assert take(cache, far) == GAME  # no digest to compare with: as it was before
    assert cache.standing().games == 0 and cache.standing().parts == 1
    cache.prove()
    assert cache.standing().games == 1
    assert cache._rows("SELECT digests FROM pieces")[0][0] == _digests(GAME)


def test_an_older_bridges_file_that_proves_wrong_is_dropped(make: Callable[..., GameCache]) -> None:
    cache, far = make(), Far(bytes(len(GAME)), name=GAME)
    take(cache, far)
    cache.prove()
    assert cache.standing().held == 0 and far.changed == 1
    assert not cache.path(_sha(GAME)).exists()


def test_a_slow_piece_is_given_as_it_arrives_all_but_its_end(
    make: Callable[..., GameCache], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(game_cache, "PATIENCE", 0.05)
    cache, far = make(), Far(GAME[:PIECE])
    know(cache, far, far.data)
    more = threading.Event()

    def slow(first: int, length: int) -> Iterator[bytes]:
        yield far.data[: 40 << 10]
        assert more.wait(10)
        yield far.data[40 << 10 :]

    far.remote = Remote(far.remote.sha256, PIECE, "shop", slow)

    async def taken() -> bytes:
        sending = cache.send(far.remote, 0, PIECE, "a")
        pieces = aiter(sending)
        got = await anext(pieces)
        assert got == far.data[: 40 << 10]  # while the rest is on its way
        more.set()
        got += b"".join([data async for data in pieces])
        sending.close()
        return got

    assert asyncio.run(taken()) == far.data


@pytest.mark.parametrize("then", ["wrong", "right"])
def test_a_slow_piece_that_proves_wrong_never_reaches_its_end(
    make: Callable[..., GameCache], monkeypatch: pytest.MonkeyPatch, then: str
) -> None:
    """Even when the second reading is right: what was given before it is not."""
    monkeypatch.setattr(game_cache, "PATIENCE", 0.05)
    cache, far = make(), Far(GAME[:PIECE])
    know(cache, far, far.data)
    reads: list[int] = []

    def wrong(first: int, length: int) -> Iterator[bytes]:
        reads.append(first)
        if len(reads) == 2 and then == "right":
            yield far.data
            return
        yield bytes(40 << 10)
        time.sleep(0.4)
        yield bytes(PIECE - (40 << 10))

    far.remote = Remote(far.remote.sha256, PIECE, "shop", wrong)

    async def taken() -> int:
        got = 0
        sending = cache.send(far.remote, 0, PIECE, "a")
        with pytest.raises(Mismatch):  # noqa: PT012
            async for data in sending:
                got += len(data)
        sending.close()
        return got

    assert 0 < asyncio.run(taken()) < PIECE


# -- a restart, a cut, a damaged disk ------------------------------------------------------------------------------


def test_what_was_kept_is_there_after_a_restart_even_without_the_shop(make: Callable[..., GameCache]) -> None:
    cache, far = make(), Far()
    know(cache, far)
    assert take(cache, far, 0, 4 * PIECE) == GAME[: 4 * PIECE]
    time.sleep(0.1)  # what is read ahead
    cache.close()
    before = far.read
    again = make()
    far.fails = UpstreamError("the shop is down")
    assert take(again, far, 0, 4 * PIECE) == GAME[: 4 * PIECE]
    far.fails = None
    assert take(again, far) == GAME and far.read == len(GAME) >= before
    assert again.standing().games == 1


def test_a_piece_damaged_while_the_bridge_was_stopped_is_read_again(make: Callable[..., GameCache]) -> None:
    cache, far = make(), Far()
    know(cache, far)
    take(cache, far)
    cache.close()
    with cache.path(_sha(GAME)).open("r+b") as file:
        file.seek(5 * PIECE + 9)
        file.write(b"damaged")
    again = make()
    assert take(again, far) == GAME
    assert far.read == len(GAME) + PIECE
    assert cache.path(_sha(GAME)).read_bytes() == GAME


@pytest.mark.parametrize("how", ["deleted", "cut"])
def test_a_file_that_goes_behind_the_bridges_back_is_read_again(make: Callable[..., GameCache], how: str) -> None:
    cache, far = make(), Far()
    know(cache, far)
    take(cache, far)
    path = cache.path(_sha(GAME))
    if how == "deleted":
        path.unlink()
    else:
        with path.open("r+b") as file:
            file.truncate(3 * PIECE)
    assert take(cache, far) == GAME
    assert take(cache, far) == GAME


def test_files_nothing_speaks_of_are_deleted_at_the_start(make: Callable[..., GameCache], tmp_path: Path) -> None:
    make().close()
    stray = tmp_path / "cache" / "ab" / ("ab" * 32)
    stray.parent.mkdir(parents=True)
    stray.write_bytes(b"x")
    mine = tmp_path / "cache" / "notes.txt"
    mine.write_text("kept")
    make()
    assert not stray.exists() and mine.exists()


def test_a_shop_that_stops_in_the_middle_is_asked_once_more(make: Callable[..., GameCache]) -> None:
    cache, far = make(), Far()
    know(cache, far)
    cut: list[int] = []

    def read(first: int, length: int) -> Iterator[bytes]:
        if first == 2 * PIECE and not cut:
            cut.append(first)
            yield GAME[first : first + 10]
            raise UpstreamError("cut")
        yield from far._read(first, length)

    far.remote = Remote(far.remote.sha256, len(GAME), "shop", read)
    assert take(cache, far) == GAME


def test_a_shop_that_is_down_is_said_not_waited_for(make: Callable[..., GameCache]) -> None:
    cache, far = make(), Far()
    far.fails = UpstreamError("the shop is down")
    with pytest.raises(UpstreamError, match="down"):
        take(cache, far)
    assert cache.standing().held == 0


def test_a_state_of_a_newer_version_is_left_alone(make: Callable[..., GameCache], tmp_path: Path) -> None:
    make().close()
    with sqlite3.connect(tmp_path / game_cache.FILE) as db:
        db.execute(f"PRAGMA user_version = {game_cache.SCHEMA + 1}")
    before = (tmp_path / game_cache.FILE).read_bytes()
    cache, far = make(), Far()
    assert cache.standing().trouble == "newer"
    assert take(cache, far) == GAME  # passed on
    assert cache.standing().held == 0
    cache.close()
    assert (tmp_path / game_cache.FILE).read_bytes() == before


def test_a_state_that_is_not_one_keeps_nothing_and_breaks_nothing(
    make: Callable[..., GameCache], tmp_path: Path
) -> None:
    (tmp_path / game_cache.FILE).write_bytes(b"not a database" * 100)
    cache = make()
    assert cache.standing().trouble == "unwritable" and take(cache, Far()) == GAME


# -- the room ----------------------------------------------------------------------------------------------------------


def _games(count: int) -> list[Far]:
    return [Far(random.Random(100 + n).randbytes(4 * PIECE)) for n in range(count)]


def _room(monkeypatch: pytest.MonkeyPatch, cache: GameCache, size: int) -> None:
    monkeypatch.setattr(cache, "_look", lambda: None)
    cache._room = size


def test_the_games_asked_for_least_make_room(make: Callable[..., GameCache], monkeypatch: pytest.MonkeyPatch) -> None:
    cache = make()
    _room(monkeypatch, cache, 8 * PIECE)
    loved, forgotten, new = _games(3)
    for who in "abc":
        assert take(cache, loved, who=who) == loved.data
    assert take(cache, forgotten) == forgotten.data
    idle(cache)
    assert take(cache, new) == new.data
    assert set(cache._games) == {loved.remote.sha256, new.remote.sha256}
    assert not cache.path(forgotten.remote.sha256).exists()
    assert cache.standing().dropped == 1


def test_a_game_asked_for_less_than_all_those_kept_is_passed_on(
    make: Callable[..., GameCache], monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = make()
    _room(monkeypatch, cache, 4 * PIECE)
    loved, new = _games(2)
    for who in "abc":
        take(cache, loved, who=who)
    idle(cache)
    assert take(cache, new) == new.data
    assert set(cache._games) == {loved.remote.sha256}
    for who in "bc":  # until as many ask for it
        assert take(cache, new, who=who) == new.data
    assert set(cache._games) == {new.remote.sha256}


def test_one_console_counts_once_a_day_and_a_count_fades(make: Callable[..., GameCache]) -> None:
    cache, far = make(), Far()
    for _ in range(5):
        take(cache, far)
    sha256, now = far.remote.sha256, time.time()
    assert cache._score(sha256, now) == pytest.approx(1, abs=0.01)
    assert cache._score(sha256, now + game_cache.HALF_LIFE) == pytest.approx(0.5, abs=0.01)


def test_a_game_being_taken_never_goes(make: Callable[..., GameCache], monkeypatch: pytest.MonkeyPatch) -> None:
    cache = make()
    _room(monkeypatch, cache, 5 * PIECE)
    first, second = _games(2)

    async def both() -> bytes:
        sending = cache.send(first.remote, 0, 4 * PIECE, "a")
        pieces = aiter(sending)
        got = await anext(pieces)
        for who in "bcd":
            assert await _take(cache, second, who=who) == second.data  # more wanted, but passed on
        cache._room = 0
        cache.tend()
        got += b"".join([data async for data in pieces])
        sending.close()
        return got

    assert asyncio.run(both()) == first.data
    assert set(cache._games) == {first.remote.sha256} and first.read == 4 * PIECE
    idle(cache)
    cache.tend()  # the room is smaller now, and nobody takes it
    assert not cache._games and not cache.path(first.remote.sha256).exists()


def test_a_game_larger_than_the_room_is_passed_on(
    make: Callable[..., GameCache], monkeypatch: pytest.MonkeyPatch
) -> None:
    cache, far = make(), Far()
    _room(monkeypatch, cache, len(GAME) - 1)
    assert take(cache, far) == GAME
    assert cache.standing().held == 0 and cache.standing().spared == 0


def test_the_room_never_takes_the_last_tenth_of_the_disk(
    make: Callable[..., GameCache], monkeypatch: pytest.MonkeyPatch
) -> None:
    _disk(monkeypatch, 1000 << 30, 500 << 30)
    assert make().standing().room == 100 << 30  # a fifth of what is free
    assert make(CachePlan(gib=300)).standing().room == 300 << 30
    assert make(CachePlan(gib=900)).standing().room == 400 << 30
    _disk(monkeypatch, 1000 << 30, 90 << 30)
    full = make(CachePlan(gib=300))
    assert full.standing().room == 0 and full.standing().trouble == "full"
    assert take(full, Far()) == GAME and full.standing().held == 0


def test_a_disk_that_fills_while_a_game_comes_does_not_stop_the_console(
    make: Callable[..., GameCache], monkeypatch: pytest.MonkeyPatch
) -> None:
    cache, far = make(), Far()
    know(cache, far)

    async def taken() -> bytes:
        sending = cache.send(far.remote, 0, len(GAME), "a")
        pieces = aiter(sending)
        got = await anext(pieces)
        _disk(monkeypatch, 1 << 40, 1 << 30)
        got += b"".join([data async for data in pieces])
        sending.close()
        return got

    assert asyncio.run(taken()) == GAME
    assert cache.standing().trouble == "full" and cache.standing().games == 0


def test_a_game_that_leaves_the_library_goes_a_day_later(make: Callable[..., GameCache]) -> None:
    cache, far = make(), Far()
    know(cache, far)
    take(cache, far)
    idle(cache)
    sha256, now = far.remote.sha256, time.time()
    cache.listed([], [sha256])
    cache.tend(now + game_cache.GONE / 2)
    assert sha256 in cache._games
    cache.listed([sha256], [sha256])  # it was only a shop that was down
    cache.tend(now + 3 * game_cache.GONE)
    assert sha256 in cache._games
    cache._learned.clear()  # its digests did not come a moment ago
    cache.listed([], [])
    cache.tend(now + 6 * game_cache.GONE)
    assert not cache._games and not cache.path(sha256).exists()
    assert not cache._rows("SELECT * FROM pieces") and not cache._rows("SELECT * FROM games")


# -- the settings ------------------------------------------------------------------------------------------------------


def test_turned_off_it_deletes_what_it_kept_and_passes_games_on(make: Callable[..., GameCache], tmp_path: Path) -> None:
    cache, far = make(), Far()
    take(cache, far)
    cache.configure(CachePlan(enabled=False))
    assert not list((tmp_path / "cache").iterdir()) and cache.standing().held == 0
    assert take(cache, far) == GAME and cache.standing().held == 0
    cache.configure(CachePlan())
    assert take(cache, far) == GAME and cache.standing().held == len(GAME)


def test_turned_off_in_the_middle_a_console_still_gets_its_game(make: Callable[..., GameCache]) -> None:
    cache, far = make(), Far()
    know(cache, far)

    async def taken() -> bytes:
        sending = cache.send(far.remote, 0, len(GAME), "a")
        got = b""
        async for data in sending:
            got += data
            if len(got) == 2 * PIECE:
                await asyncio.to_thread(cache.configure, CachePlan(enabled=False))
        sending.close()
        return got

    assert asyncio.run(taken()) == GAME


def test_another_folder_is_a_new_start_and_the_old_one_is_emptied(
    make: Callable[..., GameCache], tmp_path: Path
) -> None:
    cache, far = make(), Far()
    take(cache, far)
    elsewhere = tmp_path / "big disk"
    elsewhere.mkdir()
    (elsewhere / "ab").mkdir()  # somebody else's
    cache.configure(CachePlan(directory=str(elsewhere)))
    assert not list((tmp_path / "cache").iterdir()) and cache.standing().held == 0
    take(cache, far)
    assert cache.path(_sha(GAME)).is_relative_to(elsewhere / "lantern-bridge-cache")
    cache.close()
    moved = make(CachePlan())  # changed in the file while the bridge was stopped
    assert not list((elsewhere / "lantern-bridge-cache").iterdir()) and moved.standing().held == 0
    assert (elsewhere / "ab").is_dir()


def test_the_same_settings_read_again_change_nothing(make: Callable[..., GameCache]) -> None:
    cache, far = make(), Far()
    take(cache, far)
    cache.configure(CachePlan(gib=5))
    assert cache.standing().held == len(GAME) and cache.standing().room == 5 << 30


def test_the_settings_are_read_and_written(tmp_path: Path) -> None:
    config = Config(uid=new_uid(), cache=CachePlan(True, 200, str(tmp_path / "games"), {"later": 1}))
    save(tmp_path / "config.toml", config)
    assert load(tmp_path / "config.toml").cache == config.cache
    assert parse_cache(None) == CachePlan()


@pytest.mark.parametrize(
    "raw", [3, {"enabled": 1}, {"gib": -1}, {"gib": True}, {"gib": 1.5}, {"directory": "here"}, {"directory": 4}]
)
def test_settings_that_make_no_sense_are_refused(raw: object) -> None:
    with pytest.raises(ConfigError, match="cache"):
        parse_cache(raw)


# -- through the bridge ------------------------------------------------------------------------------------------------


def _shop(state: dict[str, object]) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        data = state["data"]
        assert isinstance(data, bytes)
        if state.get("down"):
            return httpx.Response(503)
        if request.url.path == "/":
            return httpx.Response(200, json={"files": [{"url": f"games/{NAME}", "size": len(data)}]})
        wanted = request.headers.get("range")
        if wanted is None:
            return httpx.Response(200, content=data)
        first, _, last = wanted.removeprefix("bytes=").partition("-")
        part = data[int(first) : int(last) + 1 if last else None]
        state["read"] = int(str(state.get("read", 0))) + len(part)
        return httpx.Response(206, content=part)

    return handler


def _home(runtime: Runtime) -> home.Line:
    counts = {"pending": 0, "hashed": 1, "total": 1, "pending_bytes": 0, "eta": None, "titles": 1}
    (line,) = (one for one in home.lines(runtime, counts, "1", str, str) if one.name == "Kept games")
    return line


def test_the_bridge_reads_a_shop_once_and_notices_a_replaced_file(tmp_path: Path) -> None:
    state: dict[str, object] = {"data": GAME}
    sources: list[Source] = [TinfoilSource("shop", BASE)]
    app = make_app(Config(uid=new_uid(), sources=sources, public=True, remote_rate=0.0), tmp_path, run=False)
    runtime = app.state.runtime
    runtime.shops["shop"] = Shop(BASE, client=httpx.Client(transport=httpx.MockTransport(_shop(state))))
    with TestClient(app) as client:
        runtime.cycle()
        assert runtime.hash_remote()
        runtime.cycle()
        (listed,) = client.get("/api/lantern/v1/apps?platform=switch").json()["items"]
        url = str(listed["file"])
        state["read"] = 0
        for _ in range(3):
            assert client.get(url).content == GAME
        part = client.get(url, headers={"range": "bytes=100-70000"})
        assert part.status_code == 206 and part.content == GAME[100:70001]
        assert state["read"] == len(GAME)

        assert _home(runtime).text == "{size} of {room}"
        assert f"lantern_bridge_kept_read_bytes_total {len(GAME)}" in metrics.render(runtime)
        app.state.cache.trouble = "unwritable"
        (check,) = (c for c in health.run(runtime) if c.name == "cache")
        assert (check.status, check.code) == (health.WARN, "unwritable") and _home(runtime).text == "nothing is kept"
        app.state.cache.trouble = ""

        state["down"] = True  # the shop goes away: the game stays
        assert client.get(url).content == GAME
        cache = app.state.cache
        cache.configure(CachePlan(enabled=False))
        gone = client.get(url)
        assert gone.status_code == 502 and gone.json()["code"] == "bad_gateway"

        cache.configure(CachePlan())
        state["down"], state["data"] = False, GAME[::-1]  # another file under the same name
        assert client.get(url).status_code == 502
        assert runtime.index.counts()["pending"] == 1  # it is hashed again
    app.state.cache.close()
