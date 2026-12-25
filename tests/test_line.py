# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The waiting line: who has a turn, who waits, and who goes first. The time here is made up, and the consoles take
their games as fast as what the server sends lets them."""

from __future__ import annotations

import sqlite3
import time
from contextvars import Context
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from lantern.models import QueuePlace
from lantern.server.library import Account
from lantern.server.line import LineCaller, LineFile
from lantern.uid import new_uid

from lantern_bridge.config import MBPS, Config, ConfigError, LimitsPlan, QueuePlan, load, save
from lantern_bridge.line import (
    BACK,
    CLOSES,
    DONE,
    FAST,
    FILE,
    GIVEN,
    HOLD,
    HOW,
    LAST,
    OPENS,
    SILENT,
    USUAL,
    Line,
    LineOff,
    Seat,
    Ticket,
    arrange,
    monday,
)
from lantern_bridge.pacing import ASKING, LATE, SMALL_FILES, Pacer

MB = 1_000_000
GB = 1000 * MB
PIECE = 256 * MB  # a console asks for a game piece by piece
WALL = 1_800_000_000.0  # a Friday
HOUR = 3600


@dataclass
class Wire:
    """What the line reads of the network."""

    sent: int = 0
    line: int = 0
    most: float = 0.0

    def best(self, days: int) -> float:
        return self.most


@dataclass
class Going:
    length: int


@dataclass
class Console:
    name: str
    user: str = ""
    files: list[int] = field(default_factory=lambda: [8 * GB])  # what it wants, in bytes
    speed: float = 12 * MB  # what it can take, a second
    knows: bool = True  # the line
    wants: bool = True
    how: str = ""
    asks: float = 0.0  # when it asks again
    at: int = 0  # of its first file, what it has
    piece: int = 0
    going: Going | None = None
    ticket: Ticket | None = None
    told: QueuePlace | None = None
    heard: float = 0.0
    took: int = 0
    began: float | None = None
    done: float | None = None
    rate: float = 0.0

    @property
    def key(self) -> str:
        return f"d:{self.name}"

    @property
    def machine(self) -> str:
        return f"device:{self.name}"


class World:
    def __init__(self, folder: Path, *consoles: Console, mbps: int = 1000, **plan: Any) -> None:
        self.folder, self.now, self.consoles = folder, 1000.0, list(consoles)
        self.wire = Wire(line=mbps * MBPS)
        self.room = mbps * MBPS * 0.94
        self.wall = WALL
        self.frozen = False
        self.told: list[str] = []
        self.plan = QueuePlan(**plan)
        self.start()

    def start(self, limits: LimitsPlan | None = None) -> None:
        self.pacer = Pacer(lambda: self.now, lambda: self.wall)
        self.pacer.configure(limits or LimitsPlan())
        self.pacer.rate_of = lambda key: next(  # type: ignore[method-assign]
            (c.rate for c in self.consoles if c.machine == key and c.rate), None
        )
        self.line = Line(self.folder, self.wire, self.pacer, clock=lambda: self.now, wall=lambda: self.wall)
        self.line.usual = lambda key: next((c.speed for c in self.consoles if c.machine == key), None)
        self.line.frozen = lambda: self.frozen
        self.line.came = lambda key, hold: self.told.append(key)
        self.line.configure(self.plan)

    def caller(self, console: Console) -> LineCaller:
        return LineCaller(console.key, console.user or None, "192.0.2.1", Account())

    def ask(self, console: Console, size: int | None = None) -> QueuePlace | None:
        size = size if size is not None else console.files[0]

        def asked() -> QueuePlace | None:
            ASKING.set(console.machine)
            HOW.set(console.how)
            place = self.line.place(self.caller(console), LineFile(f"{size:064x}", size, size, console.knows))
            console.ticket = GIVEN.get()
            return place

        console.told, console.heard = Context().run(asked), self.now  # what it sets is not for the next test
        return console.told

    def _asks(self, console: Console) -> None:
        place = self.ask(console)
        if place is not None and console.knows:
            console.asks = self.now + (place.retry or 5)
            return
        assert console.ticket is not None
        console.piece = min(PIECE, console.files[0] - console.at)
        console.going = Going(console.piece)
        self.line.begin(console.ticket, console.going, console.at, console.piece)
        if console.began is None:
            console.began = self.now

    def step(self) -> None:
        for console in self.consoles:
            if console.wants and console.files and console.going is None and self.now >= console.asks:
                self._asks(console)
        going = sorted((c for c in self.consoles if c.going is not None), key=self._most)
        room = self.room
        for n, console in enumerate(going):
            console.rate = min(self._most(console), room / (len(going) - n))
            room -= console.rate
        for console in going:
            assert console.going is not None and console.ticket is not None
            moved = min(int(console.rate), console.going.length)
            console.going.length -= moved
            console.took += moved
            self.wire.sent += moved
            if not console.going.length:
                self.line.end(console.ticket, console.going, console.at, console.piece)
                console.going, console.rate, console.at = None, 0.0, console.at + console.piece
                if console.at < console.files[0]:
                    continue
                console.files.pop(0)
                console.at = 0
                if not console.files:
                    console.done = self.now
        self.now += 1
        self.wall += 1
        self.line.turn()

    def _most(self, console: Console) -> float:
        lane = self.pacer.lane_of.get(console.machine)
        if lane is None:
            return console.speed
        return min(console.speed, self.pacer.lanes[lane] / list(self.pacer.lane_of.values()).count(lane))

    def run(self, seconds: float) -> World:
        for _ in range(int(seconds)):
            self.step()
        return self

    def is_open(self) -> bool:
        return self.line.open

    def turns(self) -> list[str]:
        return [row.key[2:] for row in self.line.rows() if row.state == "turn"]

    def waiting(self) -> list[str]:
        return [row.key[2:] for row in self.line.rows() if row.state == "waiting"]


def _many(count: int, files: tuple[int, ...] = (8 * GB,), **what: Any) -> list[Console]:
    return [Console(f"c{n:04d}", files=list(files), **what) for n in range(count)]


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return tmp_path


# -- when there is one -----------------------------------------------------------------------------------------------


def test_nobody_waits_while_there_is_room(folder: Path) -> None:
    world = World(folder, *_many(9)).run(120)
    assert not world.is_open() and len(world.turns()) == 9 and world.waiting() == []
    assert all(c.told is None for c in world.consoles)
    world = World(folder, *_many(9, speed=2 * MB), mbps=100).run(OPENS / 2)  # full, for too short a time
    assert not world.is_open()


def test_the_line_opens_once_the_connection_is_full(folder: Path) -> None:
    world = World(folder, *_many(40)).run(OPENS + 15)
    assert world.is_open() and len(world.turns()) == 40  # those that began go on
    late = Console("late")
    world.consoles.append(late)
    world.run(3)
    assert late.told is not None and late.told.state == "waiting" and late.told.position == 1
    assert world.waiting() == ["late"]
    view = world.line.view()
    assert view.open and view.waiting == 1 and view.turns == 40 and view.least == 32 * MBPS


@pytest.mark.parametrize(("mbps", "at_once"), [(1000, 29), (100, 3)])
def test_each_has_the_least_speed_and_the_others_wait(folder: Path, mbps: int, at_once: int) -> None:
    world = World(folder, *_many(60, files=(GB,)), mbps=mbps).run(OPENS + 15)
    world.consoles += [Console(f"n{n}", files=[60 * GB]) for n in range(60)]
    world.run(2700)  # the first ones have had their time
    assert len(world.turns()) == at_once
    having = [c for c in world.consoles if c.going and c.machine not in world.pacer.lane_of]
    assert min(c.rate for c in having) >= min(32 * MBPS, 100 * MBPS * 0.94 / 3) * 0.94  # a little goes to the others


def test_it_closes_when_there_is_room_again(folder: Path) -> None:
    world = World(folder, *_many(40, files=(GB,))).run(OPENS + 15)
    assert world.is_open()
    world.run(400)
    assert all(c.done for c in world.consoles) and not world.is_open()
    world.run(CLOSES + DONE)
    assert world.line.rows() == [] and world.pacer.lane_of == {}


def test_every_one_is_served_and_told_the_truth(folder: Path) -> None:
    world = World(folder, *_many(120, files=(2 * GB,))).run(OPENS + 15)
    crowd = [Console(f"n{n}", files=[2 * GB]) for n in range(60)]
    world.consoles += crowd
    world.run(2)
    assert sorted((c.told.position or 0) for c in crowd if c.told is not None) == list(range(1, 61))
    world.run(180)
    said = {c.name: c.heard + (c.told.wait or 0) for c in crowd if c.told is not None}
    assert len(said) == 60
    world.run(3600)
    assert all(c.done for c in world.consoles)
    for console in crowd:
        assert console.began is not None
        assert console.began <= said[console.name] + 180, console.name


def test_without_the_speed_of_the_line_it_is_learnt(folder: Path) -> None:
    world = World(folder, *_many(40))
    world.wire.line = 0
    world.run(120)
    assert not world.is_open()  # nothing says that this is much
    world.wire.most = world.room
    world.run(120)
    assert world.is_open() and world.line.capacity == world.room
    (folder / "other").mkdir()
    fast = World(folder / "other", *_many(5, speed=100 * MB))
    fast.wire.line, fast.wire.most = 0, fast.room / 2
    fast.run(120)
    assert not fast.is_open()  # more than ever leaves, and each has much


def test_a_limit_is_what_the_server_can_send(folder: Path) -> None:
    world = World(folder, *_many(20), mbps=0)
    world.room = 200 * MBPS
    world.pacer.configure(LimitsPlan(total_mbps=200))
    world.run(OPENS + 15)
    assert world.is_open() and world.line.capacity == 200 * MBPS


def test_it_opens_only_when_the_consoles_can_wait(folder: Path) -> None:
    world = World(folder, *_many(40, knows=False)).run(120)
    assert not world.is_open()  # they would only be slower
    world = World(folder, *_many(20, knows=False), *[Console(f"n{n}") for n in range(20)]).run(120)
    assert world.is_open()


def test_a_number_of_consoles_at_once(folder: Path) -> None:
    world = World(folder, *_many(5), mode="fixed", consoles=3).run(3)
    assert len(world.turns()) == 3 and len(world.waiting()) == 2 and world.is_open()
    world.consoles[0].files = []
    world.consoles[0].going = None  # it left
    world.line.leave(world.caller(world.consoles[0]))
    assert world.told == ["d:c0003"] and world.turns()[-1] == "c0003"


def test_never(folder: Path) -> None:
    world = World(folder, *_many(5), mode="fixed", consoles=3).run(3)
    world.line.configure(QueuePlan(mode="off"))
    assert not world.is_open() and world.waiting() == [] and world.line.look(world.caller(Console("x"))).state == "free"


# -- who goes first --------------------------------------------------------------------------------------------------


def _seats(*said: str) -> list[Seat]:
    """`mia1`: the account mia, its first console."""
    return [Seat(f"d:{one}", "", one[:-1], float(n), 0.0) for n, one in enumerate(said)]


def _order(seats: list[Seat], ranks: dict[str, int] | None = None, credit: int = 100, part: int = 50) -> list[str]:
    known = ranks or {}
    return [s.key[2:] for s, _ in arrange(seats, lambda s: known.get(s.key[2:], USUAL), {}, credit, part)]


def test_the_accounts_go_in_turn(folder: Path) -> None:
    assert _order(_seats("mia1", "mia2", "mia3", "noah1", "lea1")) == ["mia1", "noah1", "lea1", "mia2", "mia3"]
    seats = _seats("mia1", "noah1")
    served = {"mia": 5.0}  # it had a turn since
    assert [s.key for s, _ in arrange(seats, lambda _: USUAL, served, 0, 50)] == ["d:noah1", "d:mia1"]


def test_the_passes_have_their_part_of_the_turns() -> None:
    names = [f"u{n:02d}x" for n in range(20)]
    seats, ranks = _seats(*names), dict.fromkeys(names[10:], FAST)
    assert [name in ranks for name in _order(seats, ranks)][:8] == [True, False] * 4
    assert [name in ranks for name in _order(seats, ranks, part=25)][:8] == [True, False, False, False] * 2
    assert [name in ranks for name in _order(seats, ranks, part=67)][:6] == [True, True, False] * 2
    assert _order(seats[10:], ranks) == names[10:]  # nobody else waits
    assert _order(_seats("a1", "b1", "c1"), {"a1": LAST}) == ["b1", "c1", "a1"]


def _busy(folder: Path, *names: str, **plan: Any) -> World:
    """One downloads, the others wait."""
    world = World(folder, Console("first", "zoe"), mode="fixed", consoles=1, **plan).run(1)
    for name in names:
        world.consoles.append(Console(name, name[:-1]))
        world.run(1)
    return world


def test_a_pass_of_an_account(folder: Path) -> None:
    world = _busy(folder, "mia1", "noah1", "lea1", "lea2", passes_a_week=1)
    lea, other = world.consoles[3], world.consoles[4]
    place = world.line.use_pass(world.caller(lea))
    assert place is not None and (place.state, place.position, place.priority, place.passes) == ("waiting", 1, True, 0)
    assert world.line.use_pass(world.caller(lea)) == place  # asked twice, spent once
    assert world.line.use_pass(world.caller(other)) is None  # none left
    assert world.line.look(world.caller(world.consoles[1])).passes == 1
    assert world.line.passes_used == 1
    world.line.leave(world.caller(lea))  # of no use: it is given back
    assert world.line.look(world.caller(other)).passes == 1
    world.line.use_pass(world.caller(other))
    world.wall += 7 * 24 * HOUR
    assert world.line.look(world.caller(other)).passes == 1
    assert world.line.use_pass(world.caller(Console("stranger"))) is None


def test_no_pass_unless_some_are_given(folder: Path) -> None:
    world = _busy(folder, "mia1", "noah1")
    noah = world.consoles[2]
    assert noah.told is not None and noah.told.passes is None
    assert world.line.use_pass(world.caller(noah)) is None
    assert world.line.give_pass(noah.key) and world.waiting() == ["noah1", "mia1"]
    assert not world.line.give_pass("d:first") and not world.line.give_pass("d:nobody")


def test_what_an_operator_does(folder: Path) -> None:
    world = _busy(folder, "mia1", "noah1", "lea1")
    line = world.line
    assert line.move("d:lea1", "first") and world.waiting() == ["lea1", "mia1", "noah1"]
    assert line.move("d:noah1", "first") and world.waiting() == ["noah1", "lea1", "mia1"]
    assert line.move("d:noah1", "last") and world.waiting() == ["lea1", "mia1", "noah1"]
    assert line.remove("d:lea1") and world.waiting() == ["mia1", "noah1"]
    assert not line.remove("d:lea1") and not line.move("d:first", "last")
    assert line.remove("d:first")  # what is on its way goes on, and the next one goes
    world.run(1)
    assert world.turns() == ["mia1"] and "first" in world.waiting()


def test_who_always_goes_first_or_last(folder: Path) -> None:
    world = _busy(folder, "mia1", "noah1", "noah2", "lea1")
    line = world.line
    line.set_rank("account", "noah", "fast")
    line.set_rank("console", "noah2", "last")
    line.set_rank("account", "mia", "last")
    assert world.waiting() == ["noah1", "lea1", "mia1", "noah2"]
    assert line.ranks() == {("account", "mia"): "last", ("account", "noah"): "fast", ("console", "noah2"): "last"}
    line.set_rank("account", "mia", None)
    assert world.waiting()[1] == "mia1"
    line.close()
    world.start()
    assert set(world.line.ranks()) == {("account", "noah"), ("console", "noah2")}


def test_another_bridge_goes_last_and_a_copy_does_not_wait(folder: Path) -> None:
    world = _busy(folder)
    bridge, copy = Console("bridge", how="linked"), Console("copy", how="copy")
    world.consoles += [bridge, copy]
    world.run(1)
    world.consoles.append(Console("mia1", "mia"))
    world.run(1)
    assert world.waiting() == ["mia1", "bridge"] and copy.told is None and copy.going is not None
    assert not world.line.give_pass("d:bridge")
    assert world.pacer.lane_of == {"device:copy": SMALL_FILES}


def test_a_linked_bridge_takes_no_room_of_a_console(folder: Path) -> None:
    """It downloads, and the first console that comes has its turn at once all the same."""
    world = World(folder, Console("bridge", how="linked", files=[GB] * 30), mode="fixed", consoles=1).run(2)
    assert world.turns() == ["bridge"]
    world.consoles.append(Console("mia1", "mia"))
    world.run(1)
    assert world.turns() == ["bridge", "mia1"]
    world.consoles.append(Console("noah1", "noah"))
    world.run(1)
    assert world.waiting() == ["noah1"]


def test_linked_bridges_alone_do_not_open_the_line(folder: Path) -> None:
    several = [Console(f"bridge{n}", how="linked", files=[GB] * 60, speed=60 * MB) for n in range(4)]
    world = World(folder, *several)
    world.line._pacer.behind_rate = lambda: world.line.rate  # type: ignore[method-assign]
    world.run(OPENS + 60)
    assert not world.line.open and world.line.rate > 80 * MB
    assert world.pacer.line == world.line.capacity > 0  # what the pacer goes by


# -- a turn ----------------------------------------------------------------------------------------------------------


def test_the_next_one_goes_when_one_is_done(folder: Path) -> None:
    world = _busy(folder, "mia1", "noah1")
    world.consoles[0].files = [world.consoles[0].files[0]]
    world.run(8 * GB / (12 * MB) + DONE + 25)
    assert world.turns() == ["mia1"] and world.told == ["d:mia1"] and world.waiting() == ["noah1"]


def test_between_two_files_a_turn_goes_on(folder: Path) -> None:
    world = _busy(folder, "mia1")
    world.consoles[0].files = [world.consoles[0].files[0], GB, GB]
    world.run(8 * GB / (12 * MB) + 60)
    assert world.turns() == ["first"]


def test_a_long_turn_ends_when_others_wait(folder: Path) -> None:
    world = World(folder, Console("first", files=[GB] * 60), mode="fixed", consoles=1, turn_minutes=20).run(30 * 60)
    assert world.turns() == ["first"]  # nobody waits
    world.consoles.append(Console("mia1", "mia", files=[GB]))
    world.run(90)
    assert world.turns() == ["mia1"] and "first" in world.waiting()
    world.run(200)
    assert world.turns() == ["first"]


def test_a_turn_nearly_over_is_left(folder: Path) -> None:
    world = World(folder, Console("first", files=[15 * GB]), mode="fixed", consoles=1).run(2)
    world.consoles.append(Console("mia1", "mia"))
    world.run(20 * 60 + 5)
    assert world.turns() == ["first"]


def test_a_console_that_misses_its_turn_is_first_once_back(folder: Path) -> None:
    world = _busy(folder, "mia1", "noah1", "lea1")
    mia, noah = world.consoles[1:3]
    mia.wants = False  # it sleeps
    world.line.leave(world.caller(world.consoles[0]))
    world.consoles[0].wants, world.consoles[0].going = False, None
    assert world.turns() == ["mia1"]
    world.run(HOLD + 3)
    assert world.turns() == ["noah1"]
    row = next(r for r in world.line.rows() if r.key == "d:mia1")
    assert row.state == "waiting" and not row.here
    mia.wants = True
    world.run(2)
    assert mia.told is not None and mia.told.position == 1 and world.waiting() == ["mia1", "lea1"]
    noah.wants = False
    noah.going = None  # cut: nothing is said of it
    world.line._seats["d:noah1"].going.clear()
    world.run(SILENT + 5)
    assert world.turns() == ["mia1"]


def test_a_place_is_kept_for_a_while(folder: Path) -> None:
    world = _busy(folder, "mia1", keep_minutes=5)
    world.consoles[1].wants = False
    world.run(4 * 60)
    assert world.waiting() == ["mia1"]
    world.run(70)
    assert world.waiting() == []


def test_who_waits_asks_in_time_to_keep_its_place(folder: Path) -> None:
    world = _busy(folder, *[f"u{n:03d}x" for n in range(300)], keep_minutes=5)
    for console in world.consoles[1:]:
        assert console.told is not None and console.told.keep == 300 and 5 <= (console.told.retry or 0) <= 150


def test_a_small_file_never_waits(folder: Path) -> None:
    world = _busy(folder, "mia1")
    update = Console("mia1", "mia")
    assert world.ask(update, 50 * MB) is None
    assert update.ticket is not None and update.ticket.beside
    flow = Going(50 * MB)
    world.line.begin(update.ticket, flow, 0, 50 * MB)
    assert world.pacer.lane_of == {"device:mia1": SMALL_FILES}
    assert world.pacer.lanes[SMALL_FILES] == pytest.approx(world.line.capacity * 0.1)
    world.line.end(update.ticket, flow, 0, 50 * MB)
    assert world.pacer.lane_of == {} and world.waiting() == ["mia1"]


def test_an_app_that_cannot_wait_goes_slowly_until_its_turn(folder: Path) -> None:
    world = _busy(folder)
    old = Console("old", "mia", knows=False)
    world.consoles.append(old)
    world.run(30)
    assert old.going is not None and world.pacer.lane_of == {"device:old": LATE}
    assert old.rate == pytest.approx(world.line.capacity * 0.05)
    assert next(r for r in world.line.rows() if r.key == "d:old").old
    world.line.leave(world.caller(world.consoles[0]))
    world.consoles[0].wants = False
    world.run(3)
    assert world.turns() == ["old"] and old.rate == old.speed


def test_a_maintenance_takes_nothing_from_anyone(folder: Path) -> None:
    world = _busy(folder, "mia1", "noah1", keep_minutes=5)
    for console in world.consoles:
        console.wants, console.going = False, None
    world.line._seats["d:first"].going.clear()
    world.frozen = True
    world.run(2 * HOUR)
    assert world.turns() == ["first"] and world.waiting() == ["mia1", "noah1"]
    world.frozen = False
    world.run(SILENT + 3)
    assert world.turns() == ["mia1"]


def test_the_place_is_told_only_if_wished(folder: Path) -> None:
    world = _busy(folder, "mia1", tell_place=False)
    told = world.consoles[1].told
    assert told is not None and (told.position, told.wait) == (None, None) and told.retry
    look = world.line.look(world.caller(Console("lea1", "lea")))
    assert (look.state, look.position, look.wait) == ("full", None, None)


def test_looking_takes_no_place(folder: Path) -> None:
    world = _busy(folder, "mia1")
    look = world.line.look(world.caller(Console("lea1", "lea")))
    assert look.state == "full" and look.position == 2 and look.wait
    assert world.waiting() == ["mia1"]
    assert world.line.look(world.caller(world.consoles[0])).state == "turn"


def test_a_page_says_what_asking_now_would_give_and_takes_no_place(folder: Path) -> None:
    world = _busy(folder, "mia1")
    place = world.line.outlook("lea")
    look = world.line.look(world.caller(Console("lea1", "lea")))
    assert place is not None and (place.position, place.wait) == (look.position, look.wait)
    assert world.waiting() == ["mia1"]
    free = World(folder / "free", Console("first", "zoe"), mode="fixed", consoles=5).run(1)
    assert free.line.outlook("lea") is None


def test_which_consoles_wait_for_a_file(folder: Path) -> None:
    world = _busy(folder, "mia1", "noah1")
    files = {sha256 for seat in world.line._seats.values() for sha256 in seat.parts}
    assert list(world.line.after("mia", files)) == ["mia1"] and world.line.after("mia", {"0" * 64}) == {}
    assert world.line.after("", files) == {}


# -- the file --------------------------------------------------------------------------------------------------------


def test_a_restart_keeps_the_places(folder: Path) -> None:
    world = _busy(folder, "mia1", "noah1", "lea1", passes_a_week=2)
    world.line.use_pass(world.caller(world.consoles[3]))
    world.line.close()
    for console in world.consoles:
        console.going, console.asks = None, world.now + BACK - 20  # they come back late
    world.start()
    assert world.turns() == ["first"] and world.waiting() == ["lea1", "mia1", "noah1"]
    world.run(BACK)
    assert world.turns() == ["first"]
    assert world.line.look(world.caller(world.consoles[3])).passes == 1


def test_nothing_is_written_without_a_line(folder: Path) -> None:
    World(folder, *_many(9)).run(120).line.close()
    with sqlite3.connect(folder / FILE) as db:
        assert db.execute("SELECT count(*) FROM seats").fetchone() == (0,)
        assert db.execute("PRAGMA user_version").fetchone() == (1,)


def test_a_file_of_a_newer_version_is_left_alone(folder: Path) -> None:
    with sqlite3.connect(folder / FILE) as db:
        db.executescript("CREATE TABLE later (x); PRAGMA user_version = 2;")
    before = (folder / FILE).read_bytes()
    world = _busy(folder, "mia1")
    assert world.waiting() == ["mia1"]
    with pytest.raises(LineOff):
        world.line.set_rank("account", "mia", "fast")
    world.line.close()
    assert (folder / FILE).read_bytes() == before


def test_a_file_that_is_no_database(folder: Path) -> None:
    (folder / FILE).write_bytes(b"not a database, not at all" * 50)
    assert _busy(folder, "mia1").waiting() == ["mia1"]


def test_nothing_is_left_of_who_goes(folder: Path) -> None:
    world = _busy(folder, "mia1", "noah1", passes_a_week=2)
    world.line.set_rank("account", "mia", "fast")
    world.line.set_rank("console", "noah1", "last")
    world.line.use_pass(world.caller(world.consoles[2]))
    world.run(30)
    world.line.forget_account("mia")
    world.line.forget_device("noah1")
    world.line.forget_account("noah")
    assert world.waiting() == [] and world.line.ranks() == {}
    world.line.close()
    raw = (folder / FILE).read_bytes()
    with sqlite3.connect(folder / FILE) as db:
        for table in ("seats", "ranks", "spent"):
            assert not any("mia" in str(row) or "noah" in str(row) for row in db.execute(f"SELECT * FROM {table}"))
    assert raw


def test_the_weeks_begin_on_monday() -> None:
    noon = time.mktime((2027, 1, 3, 12, 0, 0, 0, 0, -1))  # a Sunday
    assert monday(noon) != monday(noon + 24 * HOUR) == monday(noon + 7 * 24 * HOUR)


# -- many ------------------------------------------------------------------------------------------------------------


def test_two_thousand_wait_and_an_answer_stays_quick(folder: Path) -> None:
    world = World(folder, *_many(40)).run(OPENS + 15)
    crowd = [Console(f"n{n:04d}", f"u{n % 1500}", wants=False) for n in range(2000)]
    world.consoles += crowd
    began = time.perf_counter()
    for console in crowd:
        world.ask(console)
    assert (time.perf_counter() - began) / len(crowd) < 0.02  # 5 ms is the aim, the machines of the tests are slow
    assert len(world.waiting()) == 2000


# -- the settings ----------------------------------------------------------------------------------------------------


def test_the_settings_are_kept(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    config = Config(uid=new_uid(), name="Shelf")
    save(path, config)
    assert "queue" not in path.read_text()  # by itself, there is nothing to say
    config.queue = QueuePlan(mode="fixed", consoles=12, passes_a_week=3, tell_place=False, extra={"later": 1})
    save(path, config)
    assert load(path).queue == config.queue


@pytest.mark.parametrize(
    "said",
    [
        'mode = "sometimes"',
        "consoles = 0",
        "consoles = true",
        "least_mbps = 1.5",
        "pass_percent = 90",
        'tell_place = "yes"',
    ],
)
def test_a_setting_that_means_nothing_is_refused(tmp_path: Path, said: str) -> None:
    path = tmp_path / "config.toml"
    save(path, Config(uid=new_uid(), name="Shelf"))
    path.write_text(path.read_text() + f"\n[queue]\n{said}\n")
    with pytest.raises(ConfigError, match="queue"):
        load(path)


# -- what the pages ask ----------------------------------------------------------------------------------------------


def test_it_matters_once_it_was_of_use_or_was_asked_for(folder: Path) -> None:
    world = World(folder, *_many(3)).run(60)
    said = [world.line.matters]
    for rank in ("last", None):
        world.line.set_rank("account", "u1", rank)
        said.append(world.line.matters)
    assert said == [False, True, False]
    for plan, matters in ((QueuePlan(passes_a_week=1), True), (QueuePlan(mode="fixed"), True), (QueuePlan(), False)):
        world.line.configure(plan)
        assert world.line.matters is matters, plan
    busy = World(folder / "busy", *_many(40)).run(OPENS + 15)
    assert busy.line.matters


def test_how_many_at_once_these_settings_let_go(folder: Path) -> None:
    line = World(folder, *_many(1)).run(1).line
    assert [line.at_once(QueuePlan(**plan)) for plan in ({}, {"mode": "fixed", "consoles": 7}, {"mode": "off"})] == [
        int(line.capacity * 1.001 / (32 * MBPS)),
        7,
        None,
    ]
    assert line.at_once(QueuePlan(least_mbps=1000)) == 3  # three always go together


def test_an_account_sees_its_own_places_and_looking_is_not_being_there(folder: Path) -> None:
    world = _busy(folder, "mia1", "noah1", "lea1", "lea2", passes_a_week=1)
    mine = world.line.mine("lea")
    assert [(name, here, place.state) for name, here, place in mine] == [
        ("lea1", True, "waiting"),
        ("lea2", True, "waiting"),
    ]
    assert world.line.mine("stranger") == [] and world.line.mine("") == []
    for console in world.consoles:
        console.wants = False
    world.run(200)
    heard = [row.kept for row in world.line.rows() if row.user == "lea"]
    world.line.mine("lea")
    assert [row.kept for row in world.line.rows() if row.user == "lea"] == heard
