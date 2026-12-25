# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The games read before anybody asks, those that cannot be kept, and what never waits for a shop."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from math import inf

import pytest

from lantern_bridge import game_cache
from lantern_bridge.config import CachePlan
from lantern_bridge.game_cache import GameCache, Order
from lantern_bridge.sources.tinfoil import UpstreamError
from test_game_cache import GAME, PIECE, Far, _games, _room, _take, idle, know, take
from test_game_cache import make as make  # noqa: PLC0414 (fixtures)
from test_game_cache import small as small  # noqa: PLC0414

ANY = CachePlan(ahead_from=0, ahead_to=0)  # at any hour


def until(true: Callable[[], object]) -> None:
    end = time.monotonic() + 10
    while not true():
        assert time.monotonic() < end, "it never came"
        time.sleep(0.005)


def order(cache: GameCache, *games: tuple[Far, float]) -> None:
    cache.order([Order(far.remote, worth, "0100ABCD00010000") for far, worth in games])


def here(cache: GameCache, far: Far) -> bool:
    return any(k.sha256 == far.remote.sha256 and k.held == k.size for k in cache.kept())


# -- read before anybody asks ----------------------------------------------------------------------------------------


def test_what_is_ordered_is_here_before_the_first_console(make: Callable[..., GameCache]) -> None:
    cache, far = make(ANY), Far()
    know(cache, far)
    order(cache, (far, 5))
    assert (cache.standing().waiting, cache.standing().filling) == (1, False)
    cache.fill()
    until(lambda: here(cache, far))
    assert take(cache, far) == GAME and far.read == len(GAME)  # nothing more for the console
    said = cache.standing()
    assert (said.early, said.waiting, said.no_room, said.games) == (len(GAME), 0, 0, 1)


def test_the_most_wanted_comes_first_one_game_at_a_time_from_each_shop(make: Callable[..., GameCache]) -> None:
    cache = make(ANY)
    first, second, third = _games(3)
    elsewhere = Far(GAME, source="other")
    order(cache, (first, inf), (second, 9), (elsewhere, 8), (third, 7))
    for far in (first, second, third):
        assert far.read == 0
        cache.fill()
        until(lambda far=far: here(cache, far))  # type: ignore[misc]
    until(lambda: here(cache, elsewhere))
    assert max(length for _, length in first.calls) <= PIECE


def test_it_is_read_in_the_hours_of_the_settings_or_when_asked(
    make: Callable[..., GameCache], monkeypatch: pytest.MonkeyPatch
) -> None:
    hour = [12]
    monkeypatch.setattr(time, "localtime", lambda *_: time.struct_time((2026, 1, 1, hour[0], 0, 0, 3, 1, 0)))
    cache, far, late = make(CachePlan(ahead_from=22, ahead_to=7)), Far(), _games(1)[0]
    order(cache, (far, 5))
    cache.fill()
    assert not cache.standing().open and not cache._lanes and far.read == 0
    cache.now()
    cache.fill()
    until(lambda: here(cache, far))
    cache.fill()  # all of it is here: the hours count again
    order(cache, (far, 5), (late, 4))
    cache.fill()
    assert not cache.standing().open and late.read == 0
    for hour[0], opened in ((21, False), (22, True), (23, True), (0, True), (6, True), (7, False)):
        assert cache.standing().open == opened, hour
    cache.configure(CachePlan(ahead_from=1, ahead_to=7))
    for hour[0], opened in ((0, False), (1, True), (6, True), (7, False)):
        assert cache.standing().open == opened, hour


def test_a_console_comes_before_what_nobody_waits_for(make: Callable[..., GameCache]) -> None:
    cache, wanted = make(ANY), Far()
    big = Far(GAME * 4)
    cache.pace = PIECE  # a piece a second: the whole would take 40 seconds
    order(cache, (big, 5))
    cache.fill()
    until(lambda: big.calls)
    began = time.monotonic()
    assert take(cache, wanted) == GAME  # another game of the same shop, at full speed
    assert take(cache, big, 0, PIECE) == big.data[:PIECE]  # and the very piece that was coming slowly
    assert time.monotonic() - began < 2
    assert cache.standing().early < len(big.data)


def test_a_shop_that_fails_is_left_alone_for_a_while(make: Callable[..., GameCache]) -> None:
    cache, far = make(ANY), Far()
    far.fails = UpstreamError("down")
    order(cache, (far, 5))
    cache.fill()
    until(lambda: cache._rests)
    until(lambda: not cache._fills)
    calls, far.fails = len(far.calls), None
    cache.fill()
    assert len(far.calls) == calls and cache.standing().waiting == 1
    assert take(cache, far) == GAME  # a console is answered all the same
    cache._rests["shop"] = 0
    cache.fill()
    until(lambda: here(cache, far))


def test_a_restart_goes_on_where_it_stopped(make: Callable[..., GameCache]) -> None:
    cache, far = make(ANY), Far()
    know(cache, far)
    assert take(cache, far, 0, 3 * PIECE) == GAME[: 3 * PIECE]
    until(lambda: not cache._active)
    cache.save()
    cache.close()
    had, again = far.read, make(ANY)
    again.fill()
    assert far.read == had  # nothing is read before the library was looked at
    order(again, (far, 5))
    again.fill()
    until(lambda: here(again, far))
    assert far.read == len(GAME) and take(again, far) == GAME


# -- the room ----------------------------------------------------------------------------------------------------------


def test_a_pinned_game_never_makes_room(make: Callable[..., GameCache], monkeypatch: pytest.MonkeyPatch) -> None:
    cache = make(ANY)
    _room(monkeypatch, cache, 8 * PIECE)
    pinned, loved, new = _games(3)
    order(cache, (pinned, inf))
    cache.fill()
    until(lambda: here(cache, pinned))
    take(cache, loved)
    idle(cache)
    for who in "abcde":
        assert take(cache, new, who=who) == new.data
    assert set(cache._games) == {pinned.remote.sha256, new.remote.sha256}
    order(cache)  # let go of
    idle(cache)
    for who in "ab":
        take(cache, loved, who=who)
    assert set(cache._games) == {new.remote.sha256, loved.remote.sha256}


def test_nothing_goes_before_the_library_says_what_is_pinned(
    make: Callable[..., GameCache], monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = make(ANY)
    _room(monkeypatch, cache, 4 * PIECE)
    pinned, new = _games(2)
    take(cache, pinned)
    idle(cache)
    cache.waits = True  # as after a restart
    for who in "abc":
        assert take(cache, new, who=who) == new.data
    assert set(cache._games) == {pinned.remote.sha256}
    order(cache, (pinned, inf))
    assert take(cache, new) == new.data and set(cache._games) == {pinned.remote.sha256}


def test_what_is_read_ahead_takes_the_place_of_what_is_wanted_less_only(
    make: Callable[..., GameCache], monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = make(ANY)
    _room(monkeypatch, cache, 4 * PIECE)
    loved, less, more = _games(3)
    for who in "abcd":
        take(cache, loved, who=who)
    idle(cache)
    order(cache, (less, 3))
    cache.fill()
    said = cache.standing()
    assert (said.no_room, said.waiting) == (1, 0) and less.read == 0 and here(cache, loved)
    (row,) = (k for k in cache.kept() if k.sha256 == less.remote.sha256)
    assert row.no_room and row.held == 0
    order(cache, (more, 20))
    cache.fill()
    until(lambda: here(cache, more))
    assert set(cache._games) == {more.remote.sha256}


def test_two_pinned_games_that_do_not_fit_together_do_not_chase_each_other(
    make: Callable[..., GameCache], monkeypatch: pytest.MonkeyPatch
) -> None:
    cache = make(ANY)
    _room(monkeypatch, cache, 4 * PIECE)
    one, two = _games(2)
    order(cache, (one, inf), (two, inf))
    for _ in range(3):
        cache.fill()
        until(lambda: here(cache, one))
        idle(cache)
    assert two.read == 0 and one.read == len(one.data) and cache.standing().no_room == 1


# -- what cannot be kept ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("why", ["off", "large"])
def test_a_game_that_cannot_be_kept_is_read_once_for_all_who_take_it_together(
    make: Callable[..., GameCache], monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    cache, far = make(CachePlan(enabled=why != "off")), Far()
    if why == "large":
        _room(monkeypatch, cache, len(GAME) - 1)

    async def all_of_them() -> list[bytes]:
        return await asyncio.gather(*(_take(cache, far, who=str(n)) for n in range(30)))

    assert all(data == GAME for data in asyncio.run(all_of_them()))
    assert far.read <= 2 * len(GAME)  # the first one began alone
    assert cache.standing().held == 0
    for piece in cache._passing.values():
        piece.used -= 2 * game_cache.PASSING_FOR
    cache._let_pass()
    assert not cache._passing and not cache._crowd


def test_a_shop_that_fails_is_said_to_all_who_share_it(make: Callable[..., GameCache]) -> None:
    cache, far = make(CachePlan(enabled=False)), Far()
    far.fails = UpstreamError("down")

    async def all_of_them() -> list[object]:
        return await asyncio.gather(*(_take(cache, far, who=str(n)) for n in range(5)), return_exceptions=True)

    assert all(isinstance(answer, UpstreamError) for answer in asyncio.run(all_of_them()))
    far.fails = None
    assert take(cache, far) == GAME  # the failure is not kept


def test_what_is_here_never_waits_for_a_shop(make: Callable[..., GameCache], monkeypatch: pytest.MonkeyPatch) -> None:
    """More consoles than the server has threads wait for a shop that says nothing."""
    cache, hot = make(), Far()
    take(cache, hot)
    cold = [Far(GAME[n:]) for n in range(1, 61)]
    gate = threading.Event()
    for far in cold:
        far.gate = gate
    monkeypatch.setattr(cache, "_begin", lambda _remote: None)  # no room for them

    async def both() -> float:
        waiting = [asyncio.create_task(_take(cache, far)) for far in cold]
        await asyncio.to_thread(until, lambda: all(far.calls for far in cold))
        began = time.monotonic()
        assert await _take(cache, hot, who="b") == GAME
        took = time.monotonic() - began
        gate.set()
        assert await asyncio.gather(*waiting) == [far.data for far in cold]
        return took

    assert asyncio.run(both()) < 1
