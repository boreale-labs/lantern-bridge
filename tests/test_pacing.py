# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""How fast each console may go: the limits, the fair part, and what is said of it. The time here is made up: consoles
share a pipe by their connections, as they do for real."""

from __future__ import annotations

import math
import sqlite3
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from lantern.server import PaceQuery
from lantern.server.library import Account

from lantern_bridge import network as network_module
from lantern_bridge.config import MBPS, Config, ConfigError, LimitsPlan, load, save
from lantern_bridge.network import Network, Span, judge
from lantern_bridge.pacing import ASKING, LATELY, QUIET, Limits, Pacer, Turn, divide, renamed
from test_admin import _csrf
from test_network import MB, _bridge, _folder, _held_back, _pages, _span

STEP = 0.05


@dataclass
class Console:
    key: str
    most: float  # MB/s, what it can take
    connections: int = 4
    account: str = "noah"
    place: str = "192.168.1.0/24"
    starts: float = 0.0
    turn: Turn | None = None
    waits: float = 0.0  # until when
    took: float = 0.0  # bytes, since the last look


class Pipe:
    """What the consoles share, `room` MB/s at each moment."""

    def __init__(self, room: float | Callable[[float], float], *consoles: Console, **plan: Any) -> None:
        self.now, self.consoles = 0.0, consoles
        self.room = room if callable(room) else lambda now: room
        self.pacer = Pacer(lambda: self.now, lambda: 1_800_000_000 + self.now)
        self.pacer.configure(LimitsPlan(**plan))

    def _given(self) -> list[tuple[Console, float]]:
        """The bytes of a step, as a full line gives them: each connection gets as much, for as long as its console does
        not wait, and what a console cannot take goes to the rest."""
        there = {
            one.key: min(1.0, (self.now + STEP - one.waits) / STEP)
            for one in self.consoles
            if one.turn is not None and one.waits < self.now + STEP
        }
        those = [one for one in self.consoles if one.key in there]
        left, given = self.room(self.now) * MB, []
        while those:
            each = left / sum(one.connections * there[one.key] for one in those)
            content = [one for one in those if one.most * MB <= each * one.connections]
            for one in content or those:
                given.append((one, min(one.most * MB, each * one.connections) * there[one.key] * STEP))
            left -= sum(one.most * MB * there[one.key] for one in content)
            those = [one for one in those if content and one not in content]
        return given

    def run(self, seconds: float) -> list[float]:
        """MB/s each got over that time."""
        for one in self.consoles:
            one.took = 0.0
        until = self.now + seconds
        while self.now < until:
            for one in self.consoles:
                if one.turn is None and one.starts <= self.now:
                    one.turn = self.pacer.turn(one.key, one.account, one.place, 1 << 34)
            for one, sent in self._given():
                assert one.turn is not None
                one.took += sent
                one.waits = self.now + one.turn.take(int(sent))
            self.now += STEP
        return [one.took / seconds / MB for one in self.consoles]


# -- dividing -----------------------------------------------------------------------------------------------


def test_what_one_does_not_use_goes_to_the_others() -> None:
    assert divide([10, 100, 100], [[0], [0], [0]], [100]) == [45]
    assert divide([10, 20], [[0], [0]], [100]) == [math.inf]  # there is room: nobody is held back
    assert divide([math.inf] * 3, [[0, 1], [0, 1], [1]], [20, 100]) == [10, 80]  # a small room inside a large one
    assert divide([], [], [5]) == [math.inf]
    assert divide([5], [[0]], [0]) == [0]


def test_a_thousand_consoles_are_divided_quickly() -> None:
    wants = [float(1 + n % 40) for n in range(1000)]
    began = time.perf_counter()
    (level,) = divide(wants, [[0]] * 1000, [10_000.0])
    assert sum(min(want, level) for want in wants) == pytest.approx(10_000)
    assert time.perf_counter() - began < 0.5  # a few milliseconds; the machine of the tests may be busy


# -- a fair part ---------------------------------------------------------------------------------------------


def test_many_connections_do_not_starve_one() -> None:
    pipe = Pipe(100, Console("greedy", 200, 8), Console("quiet", 200, 1))
    before = pipe.run(2)
    assert before[0] > 7 * before[1]
    pipe.run(20)
    greedy, quiet = pipe.run(20)
    assert quiet > 40 and greedy + quiet > 95  # nothing of the line is lost for it


def test_nobody_is_held_back_while_there_is_room() -> None:
    pipe = Pipe(1000, Console("fast", 80, 8), Console("slow", 10, 1))
    pipe.run(30)
    fast, slow = pipe.run(30)
    assert fast > 79 and slow > 9.9 and not pipe.pacer.held()


def test_room_that_comes_back_is_taken() -> None:
    pipe = Pipe(lambda now: 60 if now < 40 else 300, Console("one", 100, 8), Console("other", 100, 1))
    pipe.run(60)
    assert min(pipe.run(10)) > 90


def test_alone_nothing_holds_a_console_back() -> None:
    pipe = Pipe(100, Console("only", 200, 8))
    assert pipe.run(30) == [pytest.approx(100, rel=0.01)]
    assert not pipe.pacer.held()


# -- the limits ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("plan", "expected"),
    [
        ({"total_mbps": 160}, [6.7, 6.7, 6.7]),
        ({"account_mbps": 80}, [5, 5, 10]),  # two consoles of an account, and one of another
        ({"console_mbps": 80}, [10, 10, 10]),
        ({"places": {"Club": 80}}, [40, 5, 5]),
        ({"total_mbps": 160, "console_mbps": 40}, [5, 5, 5]),  # the lowest one wins
        ({"hours": [{"start": "00:00", "end": "23:59", "mbps": 160}]}, [6.7, 6.7, 6.7]),
    ],
)
def test_a_limit_is_kept_and_shared(
    monkeypatch: pytest.MonkeyPatch, plan: dict[str, Any], expected: list[float]
) -> None:
    monkeypatch.setattr("lantern_bridge.pacing.time.localtime", lambda _=None: time.gmtime(12 * 3600))
    pipe = Pipe(
        1000, Console("a", 40, 8), Console("b", 40, 1, place="Club"), Console("c", 40, 4, "mia", "Club"), **plan
    )
    pipe.run(8)
    assert pipe.run(20) == [pytest.approx(rate, rel=0.07) for rate in expected]


def test_what_a_slow_one_leaves_under_a_limit_is_not_lost() -> None:
    pipe = Pipe(1000, Console("a", 40), Console("b", 40), Console("slow", 3), total_mbps=160)
    pipe.run(10)
    a, b, slow = pipe.run(20)
    assert slow > 2.8 and a == pytest.approx(b, rel=0.05) and a + b + slow > 19


def test_a_limit_ends_at_its_hour_and_may_pass_midnight() -> None:
    limits = Limits.of(LimitsPlan(hours=[{"start": "22:00", "end": "06:30", "mbps": 80}]))
    assert limits and limits.whole(21 * 60 + 59) == (math.inf, None)
    assert limits.whole(22 * 60) == (80 * MBPS, 510) and limits.whole(0) == (80 * MBPS, 390)
    assert limits.whole(390) == (math.inf, None)
    limits.total = 40.0 * MBPS
    assert limits.whole(0) == (40 * MBPS, None)  # the lowest; and it never ends
    assert not Limits.of(LimitsPlan())


def test_a_connection_is_never_silent_for_long() -> None:
    pacer = Pacer(lambda: 100.0)
    pacer.configure(LimitsPlan(console_mbps=1))
    turn = pacer.turn("a", "", "", 1 << 30)
    turn.take(1)
    assert max(turn.take(10 << 20) for _ in range(5)) <= QUIET
    assert turn.size(2 << 20) == 125_000 // 2  # by small pieces, half a second each
    small = pacer.turn("a", "", "", 1000)
    assert small.take(1000) == 0 and small.size(1000) == 1000  # a small answer passes before
    turn.end()
    turn.end()  # twice changes nothing


def test_a_limit_follows_its_network_when_it_changes_name() -> None:
    before = {"10.0.0.0/8": "Club", "10.1.0.0/16": "Club", "192.168.1.0/24": "Home"}
    after = {"10.0.0.0/8": "The club", "10.1.0.0/16": "The club", "192.168.1.0/24": "Home"}
    assert renamed({"Club": 80, "Home": 40}, before, after) == {"The club": 80, "Home": 40}
    assert renamed({"Club": 80, "Home": 40}, before, {"10.0.0.0/8": "Club"}) == {"Club": 80}


def test_what_is_read_at_the_shops_has_its_own_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    now, slept = [100.0], []

    def wait(seconds: float) -> bool:
        slept.append(seconds)
        now[0] += seconds
        return False

    pacer = Pacer(lambda: now[0])
    valve = pacer.shops
    monkeypatch.setattr(valve.closed, "wait", wait)
    closed = []

    def shop() -> Iterator[bytes]:
        try:
            for _ in range(100):
                yield bytes(100_000)
        finally:
            closed.append(True)

    assert len(list(valve.slowed(shop()))) == 100 and not slept  # no limit
    pacer.configure(LimitsPlan(shops_mbps=8))
    reading = [valve.slowed(shop()), valve.slowed(shop())]
    for one in reading * 50:
        next(one)
    assert (
        100 + 9.0 <= now[0] <= 100 + 10.0 and valve.held
    )  # 10 MB at 1 MB/s, both together, but for what leaves at once
    for one in reading:
        one.close()  # type: ignore[attr-defined]
    assert len(closed) == 3  # the shops are let go
    now[0] += 5
    assert not valve.held


# -- what is said of it --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("plan", "reason", "on", "by"),
    [
        ({"console_mbps": 8}, "limited", "device", "console"),
        ({"account_mbps": 8}, "limited", "account", "account"),
        ({"places": {"Club": 8}}, "limited", None, "place"),
        ({"total_mbps": 8}, "limited", None, "total"),
    ],
)
def test_the_console_is_told_why(plan: dict[str, Any], reason: str, on: str | None, by: str) -> None:
    pipe = Pipe(100, Console("device:a", 40, place="Club"), **plan)
    query = PaceQuery("00" * 32, 1 << 30, "192.168.1.20", Account())
    token = ASKING.set("device:a")
    try:
        assert pipe.pacer.told(query) is None
        pipe.run(5)
        said = pipe.pacer.told(query)
        assert said is not None and (said.word, said.on, said.ends_in) == (reason, on, None)
        assert pipe.pacer.held()["device:a"].by == by
        pipe.now += 5
        assert pipe.pacer.told(query) is None and not pipe.pacer.held()  # only what is true now
    finally:
        ASKING.reset(token)


def test_sharing_is_said_as_busy_and_an_hour_says_when_it_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    query = PaceQuery("00" * 32, 1 << 30, "192.168.1.20", Account())
    pipe = Pipe(100, Console("addr:192.168.1.20", 200, 8), Console("quiet", 200, 1))
    pipe.run(20)
    said = pipe.pacer.told(query)
    assert said is not None and said.word == "busy"
    monkeypatch.setattr("lantern_bridge.pacing.time.localtime", lambda _=None: time.gmtime(22 * 3600))
    pipe = Pipe(100, Console("addr:192.168.1.20", 200), hours=[{"start": "18:00", "end": "23:00", "mbps": 80}])
    pipe.run(5)
    said = pipe.pacer.told(query)
    assert said is not None and said.ends_in is not None and 3500 <= said.ends_in <= 3600


def test_a_download_is_slowed_told_and_measured(tmp_path: Path) -> None:
    client, headers, file = _bridge(tmp_path, _folder(tmp_path, 3 << 20), limits=LimitsPlan(console_mbps=40))
    state: Any = client.app.state  # type: ignore[attr-defined]
    began = time.perf_counter()
    whole = client.get(file, headers=headers)
    took = time.perf_counter() - began
    assert len(whole.content) == 3 << 20 and "Lantern-Pace" not in whole.headers  # it was not held back yet
    assert took >= 0.2  # 3 MiB at 5 MB/s, but for what leaves at once
    again = client.get(file, headers={**headers, "Range": "bytes=0-9"})
    assert again.headers["Lantern-Pace"] == "limited;on=device"
    assert state.network.total.held > 0.1 and 'consoles_held_back{by="console"}' not in again.text


# -- the measurements ---------------------------------------------------------------------------------------


def test_a_limit_is_a_verdict_before_all_the_others() -> None:
    assert judge(_span(held=300.0, disk=100.0), {}, {}, 125 * MB) == "limit"
    assert judge(_span(rate=110, held=60.0), {}, {}, 125 * MB) == "line"


def test_a_file_of_before_gets_its_column(tmp_path: Path) -> None:
    Network(tmp_path).close()
    with sqlite3.connect(tmp_path / network_module.FILE) as db:
        db.execute('ALTER TABLE spans DROP COLUMN "held"')
    db.close()
    kept = Network(tmp_path)
    assert kept.usable
    at = int(time.time() // 60) * 60 - 60
    kept._write((network_module._PUT, [(60, at, "all", "", *Span(sent=5, held=2.5).row())]))
    assert kept.past(60, 0)[at, ""].held == 2.5
    kept.close()


# -- the settings --------------------------------------------------------------------------------------------


def test_the_limits_are_settings(tmp_path: Path) -> None:
    path, uid = tmp_path / "config.toml", "0190d5a8-7c1e-7d6a-9a55-3f0b8a1c2d3e"
    config = Config(uid=uid)
    save(path, config)
    assert "limits" not in path.read_text(encoding="utf-8") and load(path).limits == LimitsPlan()
    config.limits = LimitsPlan(400, 0, 80, 300, [{"start": "22:00", "end": "06:00", "mbps": 100}], {"Club": 50})
    config.limits.extra = {"later": 1}  # of a newer bridge
    save(path, config)
    assert load(path).limits == config.limits
    for bad in (
        "total_mbps = -1",
        "console_mbps = true",
        'hours = "18:00"',
        'hours = [{ start = "18:00", end = "18:00", mbps = 5 }]',
        'hours = [{ start = "24:00", end = "18:00", mbps = 5 }]',
        'hours = [{ start = "17:00", end = "18:00" }]',
        "places = { Club = 0 }",
        "places = 5",
    ):
        path.write_text(f'schema = 1\nuid = "{uid}"\n[limits]\n{bad}\n', encoding="utf-8")
        with pytest.raises(ConfigError, match="limits"):
            load(path)


def test_the_page_of_the_limits(tmp_path: Path) -> None:
    client, _ = _pages(tmp_path)

    def limits() -> LimitsPlan:
        held: LimitsPlan = client.app.state.runtime.config.limits  # type: ignore[attr-defined]
        return held

    form = client.get("/admin/config/networks").text
    named = {"csrf": _csrf(form), "range-0": "10.1.2.0/24", "name-0": "Club"}
    assert client.post("/admin/config/networks", data=named).status_code == 303
    form = client.get("/admin/config/limits").text
    assert form.count('type="time"') == 4 and 'value="Club"' in form
    sent = {
        "csrf": _csrf(form), "limit_total": "400", "limit_account": "0", "limit_console": "100", "limit_shops": "0",
        "start-0": "18:00", "end-0": "23:00", "hours-0": "160", "start-1": "", "end-1": "", "hours-1": "",
        "place-0": "Club", "places-0": "200",
    }  # fmt: skip
    assert client.post("/admin/config/limits", data=sent).status_code == 303
    assert limits() == LimitsPlan(400, 0, 100, 0, [{"start": "18:00", "end": "23:00", "mbps": 160}], {"Club": 200})
    assert client.app.state.pacer.limits.console == 100 * MBPS  # type: ignore[attr-defined]
    assert "4 limits" in client.get("/admin/config").text
    for wrong, said in (
        ({"hours-1": "50"}, "two different times"),
        ({"hours-0": "much"}, "Write a whole number"),
        ({"places-0": "-4"}, "Write a whole number"),
        ({"limit_total": "9999999"}, "Write a whole number"),
    ):
        refused = client.post("/admin/config/limits", data={**sent, **wrong})
        assert refused.status_code == 400 and said in refused.text
        assert all(f'value="{value}"' in refused.text for value in wrong.values())  # what was typed is there
    # A network that changes name keeps its limit; one that has none any more loses it
    assert client.post("/admin/config/networks", data={**named, "name-0": "The club"}).status_code == 303
    assert limits().places == {"The club": 200}
    assert client.post("/admin/config/networks", data={**named, "name-0": ""}).status_code == 303
    assert limits().places == {}


def test_the_page_of_the_network_says_who_is_held_back(tmp_path: Path) -> None:
    client, state = _pages(tmp_path)
    _held_back(state, "limit")
    (device,) = state.accounts.devices()
    state.pacer.configure(LimitsPlan(console_mbps=8))
    turn = state.pacer.turn(f"device:{device.id}", "noah", "", 1 << 30)
    for _ in range(3):
        turn.take(1 << 20)
    state.network._open = {f"device:{device.id}": [1, time.monotonic()]}
    page = client.get("/admin/activity/network").text
    assert "Your limits hold the downloads back" in page and 'href="/admin/config/limits"' in page
    assert "your limits (" in page and page.count("Held back here") == 1 and "limit of a console" in page
    assert "Your limit for the shops is reached" not in page
    state.pacer.configure(LimitsPlan(shops_mbps=8))
    state.pacer.shops.take(10 << 20)
    assert "Your limit for the shops is reached" in client.get("/admin/activity/network").text


# -- after the consoles --------------------------------------------------------------------------------------


class _Sea(Pipe):
    """A pipe that a linked bridge takes from too: the consoles whose key begins with `bridge`."""

    def run(self, seconds: float) -> list[float]:
        for one in self.consoles:
            if one.turn is None and one.starts <= self.now and one.key.startswith("bridge"):
                one.turn = self.pacer.turn(one.key, one.account, one.place, 1 << 34, behind=True)
        return super().run(seconds)


@pytest.mark.parametrize("said", [True, False])
def test_a_linked_bridge_goes_after_a_console(said: bool) -> None:
    pipe = _Sea(100, Console("bridge", 1000, connections=16, place="there"), Console("a", 1000, starts=20))
    pipe.pacer.line = 100 * MB if said else 0.0
    assert pipe.run(20)[0] > 95  # alone, it has it all
    pipe.run(15)
    bridge, console = pipe.run(60)
    assert console > (88 if said else 75) and 4 < bridge < 25, (bridge, console)
    held = pipe.pacer.held()
    assert set(held) == {"bridge"} and held["bridge"].by == "behind"


@pytest.mark.parametrize("said", [True, False])
def test_a_linked_bridge_has_what_the_consoles_leave(said: bool) -> None:
    pipe = _Sea(100, Console("bridge", 1000, connections=16, place="there"), Console("a", 20), Console("b", 10))
    pipe.pacer.line = 100 * MB if said else 0.0
    pipe.run(60)
    bridge, a, b = pipe.run(60)
    assert a == pytest.approx(20, rel=0.12) and b == pytest.approx(10, rel=0.12)
    assert bridge > (60 if said else 30), bridge


def test_the_consoles_gone_a_linked_bridge_has_it_all() -> None:
    pipe = _Sea(100, Console("bridge", 1000, place="there"), Console("a", 1000))
    pipe.pacer.line = 100 * MB
    pipe.run(20)
    console = pipe.consoles[1]
    assert console.turn is not None
    console.turn.end()
    console.starts, console.turn = math.inf, None
    pipe.run(LATELY + 2)
    assert pipe.run(10)[0] > 95


def test_linked_bridges_share_what_is_left() -> None:
    pipe = _Sea(100, Console("bridge1", 1000, connections=16), Console("bridge2", 1000), Console("a", 40))
    pipe.pacer.line = 100 * MB
    pipe.run(30)
    one, two, console = pipe.run(30)
    assert console > 32 and one == pytest.approx(two, rel=0.1) and one > 22


def test_a_linked_bridge_is_told_it_is_busy() -> None:
    pipe = _Sea(100, Console("bridge", 1000), Console("a", 1000))
    pipe.pacer.line = 100 * MB
    pipe.run(10)
    ASKING.set("bridge")
    try:
        said = pipe.pacer.told(PaceQuery("00" * 32, 1 << 30, "192.0.2.1", Account()))
    finally:
        ASKING.set("")
    assert said is not None and said.word == "busy"
