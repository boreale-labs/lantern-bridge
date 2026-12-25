# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The waiting line (Lantern spec § 25): when the bridge cannot give everybody a good speed, some consoles have their
turn while the others wait, and each is told where it stands.

While there is room there is no line. It opens when the server's line has been full for a while and one more console
would bring everybody under a least speed (`[queue]`). Then:

- **A place** is a console's, whatever it opens. Its turn lasts until it has what it asked for; past a while, when
  somebody waits and it has much left, it goes behind and goes on later from the same byte. An answer that began is
  never cut.
- **Who is next**: one account after the other, whatever the number of their consoles. A fast pass goes first, for a
  part of the turns only. The accounts the operator chose go after everybody, and so do the linked bridges, which take
  no room of a console: what they are sent leaves after what the consoles take (`pacing`).
- **How many at once**: as many as the least speed allows, a console slower than that by itself counting for what it
  takes. When the line is not full after all, one more is let in.
- **Small files** go beside the line, in a small part of it, and so do the copies the mirrors take.
- **A client older than the line** has its bytes at once, very slowly until its turn: it neither fails nor gains.
- **A console that is silent** keeps its place for a while. A turn it does not take goes to the next one, and it is
  first once it is back. The time of a maintenance, or of a restart, does not count.

The bytes a second the server can send are what the settings say (`line_mbps`, the limits), else the best minute of the
last seven days. Such a guess may be low: the line then opens only when the consoles are slower than they usually are.

By itself (`mode` "auto") it opens only once half of the consoles that download can wait: until their apps know the
line, the others would be slowed down without a word.

Kept in ``line.sqlite3`` (``schema`` 1; a newer one is left alone): the places, who always goes first or last, and the
passes spent this week. The places hold no address and no game.

Threads: `_lock` is held for a moment, by the threads that decide of a file, by the loop when one begins or ends, and by
a thread of its own that looks at everything once a second (`turn`). Nothing slow is done under it.
"""

from __future__ import annotations

import heapq
import logging
import math
import os
import sqlite3
import threading
import time
import zlib
from collections import deque
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Literal, Protocol

from lantern.server.line import LineCaller, LineFile, QueuePlace

from lantern_bridge.config import MBPS, QueuePlan
from lantern_bridge.pacing import ASKING, LATE, SMALL_FILES, Pacer

log = logging.getLogger("lantern_bridge.line")

FILE = "line.sqlite3"
SCHEMA = 1

EVERY = 1.0  # seconds between two looks
FULL = 0.85  # of what the server can send: it is full
NET = 0.94  # of a line, what is left to the files once the network took its part
OPENS = 20.0  # seconds it is full before the line opens
CLOSES = 30.0  # seconds there is room again, and nobody waits, before it closes
SPARE = 10.0  # seconds it is not full, with people waiting, before one more is let in
FOLLOW = 3.0  # seconds what is sent takes to follow
LEAST_AT_ONCE = 3  # consoles that always go together, however small the line is
HOLD = 60  # seconds a turn waits for its console
BACK = 180  # the same after a restart, when everybody comes back at once
DONE = 15.0  # seconds after its last byte that a console with nothing left has finished
SILENT = 60.0  # seconds without asking for anything after which a console with something left lost its turn
NEARLY = 180.0  # seconds: a turn that ends within that is not taken back
TOUCHED = 120.0  # seconds without a byte after which a file is not part of a turn any more
LATE_PART = 0.05  # of what the server can send, for all the clients that cannot wait
TAIL = 64 << 20  # bytes: an answer longer than that goes on slowly once its turn was taken back
MARGIN = 1.1  # a wait is rather told too long
RETRY, RETRY_NEAR, RETRY_MOST = 30, 20, 240  # seconds before a console asks again
QUIET = 300.0  # seconds without asking again, longer than any of these, after which the pages say it is not there
WAIT_MOST, POSITION_MOST = 604_800, 1_000_000  # the bounds of the spec
DAYS = 7  # of measurements the best minute is looked for in
LEARN = 60.0  # seconds between two looks at them
WRITE, WRITE_AGES = 5.0, 30.0  # seconds between two writings, when somebody came or left, and otherwise
#: The part of one core the order may take, when it has to be worked out again and again.
SPENT = 0.01

FAST, USUAL, LAST = 0, 1, 2
Rank = Literal["fast", "last"]
Kind = Literal["account", "console"]

#: What is known of a request for a file while the bridge decides (`lantern_bridge.app`): `copy`, for a mirror;
#: `linked`, by another bridge; else empty.
HOW: ContextVar[str] = ContextVar("how", default="")
#: What `Line.place` said of it, for who sends the bytes (`lantern_bridge.sending`).
GIVEN: ContextVar[Ticket | None] = ContextVar("given", default=None)


class LineOff(RuntimeError):
    """What was asked cannot be written: the file cannot be used."""


class Going(Protocol):
    """An answer on its way (`network.Flow`): `length`, the bytes that did not leave yet."""

    length: int


class Measures(Protocol):
    """What the line reads of the network (`network.Network`)."""

    sent: int
    line: int

    def best(self, days: int) -> float: ...


@dataclass(frozen=True, slots=True)
class Ticket:
    """An answer that sends a file, as the line knows it. `beside`: it needs no place."""

    key: str
    machine: str
    sha256: str
    size: int
    beside: bool


@dataclass(slots=True)
class _Part:
    """What a console has of a file."""

    size: int
    reach: int  # the furthest byte it asked for
    at: float


@dataclass(eq=False, slots=True)
class Seat:
    """A console that has a place, or its turn. Times are those of the line's own clock (`Line._now`)."""

    key: str
    machine: str  # as the pacer calls it
    user: str  # empty without an account
    since: float  # when it took its place
    heard: float
    can_wait: bool = True
    turn: bool = False
    came: float = 0.0  # when its turn came
    begun: bool = False  # it took something in its turn
    hold: float = HOLD
    silent: bool = False  # its turn came and it was not there
    head: float | None = None  # it goes before all the others, the lowest first
    passed: str = ""  # `own`: a pass of its account; `given`: by an operator
    week: str = ""  # of its own pass
    linked: bool = False  # another bridge
    at: float = 0.0  # when it last took or asked for something
    cost: float = 0.0  # bytes a second it counts for
    parts: dict[str, _Part] = field(default_factory=dict)
    going: list[tuple[Ticket, Going]] = field(default_factory=list)
    position: int | None = None
    wait: float | None = None  # seconds

    @property
    def who(self) -> str:
        """Whose places are served in turn: an account's, or a console's that has none."""
        return self.user or self.key

    def wanted(self, now: float) -> list[tuple[str, _Part]]:
        """The files it asked for lately."""
        sent = {ticket.sha256 for ticket, _ in self.going}  # an answer may last
        return [
            (sha256, part)
            for sha256, part in self.parts.items()
            if not self.turn or now - part.at < TOUCHED or sha256 in sent
        ]

    def left(self, now: float) -> int:
        """The bytes it still has to take of them."""
        rest = sum(max(0, part.size - part.reach) for _, part in self.wanted(now))
        return rest + sum(flow.length for _, flow in self.going)


@dataclass(frozen=True, slots=True)
class Row:
    """A console in the line, or having its turn, for the pages and the API. Durations are in seconds."""

    key: str
    device: str  # its id; empty for one that is not paired
    user: str
    state: Literal["turn", "waiting"]
    position: int | None
    wait: int | None
    since: float  # for how long it waits, or has its turn
    rank: Literal["fast", "usual", "last"]
    here: bool  # False: its turn came and it was not there
    kept: float | None  # for how long its place is still kept when it says nothing; None: it asked lately
    linked: bool  # another bridge
    old: bool  # its app does not know the line
    left: int  # bytes
    files: tuple[str, ...]  # the SHA-256 of what it asked for, the last one first; empty after a restart
    size: int  # bytes, of these files
    rate: float | None  # bytes a second it is sent now


@dataclass(frozen=True, slots=True)
class View:
    """The line as it is."""

    mode: str
    open: bool
    since: float | None  # for how many seconds it is open
    turns: int
    waiting: int
    capacity: int  # bytes a second, 0: not known
    least: int  # bytes a second a console has at least
    wait: int | None  # for one that would come now; None: not known, or nobody waits


def monday(wall: float) -> str:
    """The week a pass is counted in, by the clock of the machine."""
    year, week, _ = date.fromtimestamp(wall).isocalendar()
    return f"{year}-{week:02d}"


def arrange(
    seats: Iterable[Seat], rank: Callable[[Seat], int], served: Mapping[str, float], credit: int, part: int
) -> Iterator[tuple[Seat, int]]:
    """These places in the order of their turns, each with the credit of the passes once it had its own.

    `served`: when an account had its last turn. `part`: how many turns in a hundred may go to the passes while others
    wait; `credit` counts what they may still take of them.
    """
    credit = min(credit, max(part, 100 - part))
    first: list[Seat] = []
    lines: tuple[dict[str, deque[Seat]], ...] = ({}, {}, {})
    for seat in sorted(seats, key=lambda one: one.since):
        if seat.head is not None:
            first.append(seat)
        else:
            lines[rank(seat)].setdefault(seat.who, deque()).append(seat)
    first.sort(key=lambda one: one.head or 0.0)
    for seat in first:
        yield seat, credit
    rounds = [
        deque(sorted(line.values(), key=lambda those: max(those[0].since, served.get(those[0].who, -math.inf))))
        for line in lines
    ]
    while any(rounds):
        if rounds[FAST] and (credit >= 100 - part or not (rounds[USUAL] or rounds[LAST])):
            now = FAST
            if rounds[USUAL] or rounds[LAST]:  # else it goes before nobody
                credit -= 100 - part
        else:
            now = USUAL if rounds[USUAL] else LAST
            credit = min(max(part, 100 - part), credit + part)
        those = rounds[now].popleft()
        yield those.popleft(), credit
        if those:  # the next console of the same account, once each of the others had one
            rounds[now].append(those)


class Store:
    """``line.sqlite3``. Without it the line works all the same, in memory."""

    def __init__(self, path: Path) -> None:
        self._lock = threading.Lock()
        self._db: sqlite3.Connection | None = None
        try:
            os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
            db = sqlite3.connect(path, check_same_thread=False)
            try:
                if db.execute("PRAGMA user_version").fetchone()[0] > SCHEMA:
                    log.warning("%s is of a newer version: the waiting line is not kept", path.name)
                    db.close()
                    return
                db.executescript(
                    f"""
                    CREATE TABLE IF NOT EXISTS seats (key TEXT PRIMARY KEY, machine TEXT NOT NULL, user TEXT NOT NULL,
                        turn INTEGER NOT NULL, waited REAL NOT NULL, silence REAL NOT NULL, can_wait INTEGER NOT NULL,
                        silent INTEGER NOT NULL, head REAL, passed TEXT NOT NULL, week TEXT NOT NULL,
                        linked INTEGER NOT NULL, remaining INTEGER NOT NULL) WITHOUT ROWID;
                    CREATE TABLE IF NOT EXISTS ranks (kind TEXT NOT NULL, name TEXT NOT NULL, rank TEXT NOT NULL,
                        PRIMARY KEY (kind, name)) WITHOUT ROWID;
                    CREATE TABLE IF NOT EXISTS spent (user TEXT NOT NULL, week TEXT NOT NULL, count INTEGER NOT NULL,
                        PRIMARY KEY (user, week)) WITHOUT ROWID;
                    PRAGMA user_version = {SCHEMA};
                    """
                )
            except BaseException:
                db.close()
                raise
            self._db = db
        except (OSError, sqlite3.Error) as error:
            log.warning("the waiting line is not kept: %s cannot be used (%s)", path.name, type(error).__name__)

    @property
    def usable(self) -> bool:
        return self._db is not None

    def rows(self, sql: str) -> list[tuple[object, ...]]:
        with self._lock:
            if self._db is None:
                return []
            try:
                return self._db.execute(sql).fetchall()
            except sqlite3.Error as error:
                log.warning("%s cannot be read: %s", FILE, error)
                return []

    def write(self, *statements: tuple[str, Iterable[tuple[object, ...]]]) -> bool:
        with self._lock:
            if self._db is None:
                return False
            try:
                with self._db:
                    for sql, rows in statements:
                        self._db.executemany(sql, rows)
                return True
            except sqlite3.Error as error:
                log.warning("%s cannot be written: %s", FILE, error)
                return False

    def forget_device(self, device_id: str) -> None:
        self.write(
            ("DELETE FROM ranks WHERE kind = 'console' AND name = ?", [(f"d:{device_id}",)]),
            ("DELETE FROM seats WHERE key = ?", [(f"d:{device_id}",)]),
        )

    def forget_account(self, name: str) -> None:
        self.write(
            ("DELETE FROM ranks WHERE kind = 'account' AND name = ?", [(name,)]),
            ("DELETE FROM seats WHERE user = ?", [(name,)]),
            ("DELETE FROM spent WHERE user = ?", [(name,)]),
        )

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None


class Line:
    """The SDK's `FileLine`, and what the pages, the API and the sending of the files ask of it. It outlives a settings
    reload. `clock` and `wall` are for the tests."""

    def __init__(
        self,
        state_dir: Path,
        network: Measures,
        pacer: Pacer,
        *,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ) -> None:
        self.plan = QueuePlan()
        self.usual: Callable[[str], float | None] = pacer.usual
        self.frozen: Callable[[], bool] = lambda: False  # a maintenance is under way
        self.came: Callable[[str, int], object] = lambda key, hold: None  # a turn came: its console is told
        self.turns_given = self.passes_used = 0  # since the start, for /metrics
        self.spent = 0.0  # seconds spent on the order, for the measurements
        self._network, self._pacer, self._clock, self._wall = network, pacer, clock, wall
        self._lock = threading.RLock()
        self._paused = 0.0
        self._ticked = clock()
        self._seats: dict[str, Seat] = {}
        self._beside: dict[str, int] = {}  # machine -> its answers that need no place
        self._served: dict[str, float] = {}  # account -> when one of its consoles had its last turn
        self._credit = 100
        self._opened: float | None = None  # since when the line is open
        self._full: float | None = None  # since when it could open
        self._calm: float | None = None  # since when it could close
        self._spare: float | None = None  # since when the server could send more
        self._sent, self.rate = network.sent, 0.0
        self.capacity, self._known = 0.0, False  # bytes a second; whether somebody said it
        self._best, self._learned = 0.0, -math.inf
        self._order: list[Seat] = []
        self._tails: dict[int, tuple[int, float | None]] = {}
        self._stale, self._worked, self._took = True, -math.inf, 0.0
        self._told: list[tuple[str, int]] = []  # the turns that came, to be told once the lock is let go
        self._changed, self._written = False, clock()
        self._kept = False  # the file holds places
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._store = Store(state_dir / FILE)
        self._ranks: dict[tuple[str, str], str] = {}
        self._spent: dict[tuple[str, str], int] = {}
        self._load()

    # -- the settings and the clock ----------------------------------------------------------------------------------

    def configure(self, plan: QueuePlan) -> None:
        with self._lock:
            self.plan = plan
            if not self.on:
                for seat in [seat for seat in self._seats.values() if not seat.turn]:
                    self._drop(seat)
                self._opened = None
            self._stale = True
            self._measure(self._now())
            self._lanes()

    @property
    def on(self) -> bool:
        return self.plan.mode != "off"

    def _now(self) -> float:
        """Seconds, those of a maintenance left out."""
        return self._clock() - self._paused

    @property
    def matters(self) -> bool:
        """Whether there is something to see or to change about it: it was of use since the start, or the settings, or
        an operator, had it do something of their own."""
        with self._lock:
            return self.on and bool(
                self.plan.mode == "fixed"
                or self.plan.passes_a_week
                or self._ranks
                or self.turns_given
                or self._opened is not None
            )

    def at_once(self, plan: QueuePlan) -> int | None:
        """How many consoles these settings let download together, when each takes what it is promised; None when what
        the server can send is not known, or when nobody ever waits."""
        if plan.mode == "fixed":
            return plan.consoles
        if plan.mode == "off" or not self.capacity:
            return None
        return max(LEAST_AT_ONCE, int(self.capacity * 1.001 / (plan.least_mbps * MBPS)))

    @property
    def open(self) -> bool:
        """Whether a console that asks for a game now would wait."""
        with self._lock:
            return self._is_open()

    def _is_open(self) -> bool:
        if self.plan.mode == "fixed":
            return any(not seat.turn for seat in self._seats.values()) or not self._fits(0.0)
        return self._opened is not None

    # -- how much there is -------------------------------------------------------------------------------------------

    def _measure(self, now: float) -> None:
        """What the server can send: as the settings say, else the most it was seen to."""
        said = self._network.line * NET if self._network.line else math.inf
        said = min(said, self._pacer.most())
        self._known = said < math.inf
        self._pacer.line = said if self._known else 0.0
        self.capacity = said if self._known else self._best

    @property
    def least(self) -> float:
        """The bytes a second each console has at least."""
        least = float(self.plan.least_mbps * MBPS)
        return min(least, self.capacity / LEAST_AT_ONCE) if self.capacity else least

    def _cost(self, seat: Seat) -> float:
        """What a console takes of the line: the least speed, or its own when it is slower than that. A linked bridge
        only has what the consoles leave."""
        if seat.linked:
            return 0.0
        usual = self.usual(seat.machine)
        limit = self._pacer.limits.console or math.inf
        return min(self.least, limit, usual if usual else math.inf)

    def _having(self) -> list[Seat]:
        """The consoles that have their turn; the linked bridges take no room of theirs."""
        return [seat for seat in self._seats.values() if seat.turn and not seat.linked]

    def _fits(self, cost: float) -> bool:
        having = self._having()
        if self.plan.mode == "fixed":
            return len(having) < self.plan.consoles
        if not having or not self.capacity:
            return True
        return sum(seat.cost for seat in having) + cost <= self.capacity * 1.001

    def _strained(self) -> bool:
        """Whether most of the consoles that download are slower than they usually are."""
        parts = []
        for seat in self._seats.values():
            rate, usual = self._pacer.rate_of(seat.machine), self.usual(seat.machine)
            if seat.going and not seat.linked and rate and usual:
                parts.append(rate / usual)
        return len(parts) >= LEAST_AT_ONCE and sum(part < 0.8 for part in parts) * 2 >= len(parts)

    # -- what the SDK asks -------------------------------------------------------------------------------------------

    def place(self, caller: LineCaller, file: LineFile) -> QueuePlace | None:
        """Whether a console has a file now, or waits. `GIVEN` then says what who sends the bytes must know."""
        machine, how = ASKING.get() or f"addr:{caller.address}", HOW.get()
        with self._lock:
            now, seat = self._now(), self._seats.get(caller.key)
            if seat is not None:
                self._hear(seat, now)
            small = how == "copy" or file.size <= self.plan.small_mib << 20
            ticket = Ticket(caller.key, machine, file.sha256, file.size, small and (seat is None or not seat.turn))
            if ticket.beside:
                GIVEN.set(ticket)
                return None
            if seat is None:
                seat = Seat(caller.key, machine, caller.user or "", now, now, linked=how == "linked", at=now)
                seat.cost = self._cost(seat)
                self._seats[seat.key] = seat
                self._changed = self._stale = True
                if not self._is_open_for(seat):
                    self._give(seat, now)
            seat.machine, seat.can_wait, seat.at = machine, file.can_wait, now
            seat.parts.pop("", None)
            part = seat.parts.setdefault(file.sha256, _Part(file.size, 0, now))
            part.at = now
            if seat.turn and self._lasts(seat, now):
                self._behind(seat, now)
            if not seat.turn:
                self._deal(now)
            place = None if seat.turn else self._place(seat, now)
            if place is None or not file.can_wait:
                GIVEN.set(ticket)
            self._told = [(key, hold) for key, hold in self._told if key != caller.key]  # it knows
        self._tell()
        return place

    def look(self, caller: LineCaller) -> QueuePlace:
        with self._lock:
            now, seat = self._now(), self._seats.get(caller.key)
            passes = self._passes(caller.user or "")
            if seat is not None and not (seat.turn and not self._is_open()):
                self._hear(seat, now)
                return QueuePlace(state="turn", passes=passes) if seat.turn else self._place(seat, now)
            would = Seat(caller.key, "", caller.user or "", now, now)
            would.cost = self.least
            if not self._is_open_for(would):
                return QueuePlace(state="free", passes=passes)
            self._work(now)
            position, wait = self._tail(self._rank(would), now)
            place, minutes = self._numbers(position, wait)
            return QueuePlace(state="full", passes=passes, position=place, wait=minutes)

    def leave(self, caller: LineCaller) -> None:
        with self._lock:
            if (seat := self._seats.get(caller.key)) is not None:
                self._drop(seat)
                self._deal(self._now())
                self._lanes()
        self._tell()

    def use_pass(self, caller: LineCaller) -> QueuePlace | None:
        with self._lock:
            if (seat := self._seats.get(caller.key)) is not None and not seat.turn:
                self._hear(seat, self._now())
        return self.spend_pass(caller.key)

    def spend_pass(self, key: str) -> QueuePlace | None:
        """Has a place use a pass of its account; None when it cannot. A console that is not there keeps its pass: it is
        the first one already."""
        with self._lock:
            now, seat = self._now(), self._seats.get(key)
            if seat is None or seat.turn or seat.silent:
                return None
            if self._rank(seat) != FAST:
                if seat.linked or not self._passes(seat.user):
                    return None
                seat.passed, seat.week = "own", monday(self._wall())
                self._spend(seat.user, seat.week, 1)
                self.passes_used += 1
                self._changed = self._stale = True
                self._worked = -math.inf  # it is told its new place at once
                self._deal(now)
            place = QueuePlace(state="turn", passes=self._passes(seat.user)) if seat.turn else self._place(seat, now)
        self._tell()
        return place

    def mine(self, user: str) -> list[tuple[str, bool, QueuePlace]]:
        """What the consoles of an account are told, for its own page: (the id of the device, whether it is there, its
        place). Nothing while there is no line. Unlike `look`, it does not count as hearing from the console."""
        with self._lock:
            if not user or not self._is_open():
                return []
            now, passes = self._now(), self._passes(user)
            return [
                (
                    seat.key.removeprefix("d:"),
                    not seat.silent,
                    QueuePlace(state="turn", passes=passes) if seat.turn else self._place(seat, now),
                )
                for seat in sorted(self._seats.values(), key=lambda one: (not one.turn, one.since))
                if seat.user == user and not seat.linked
            ]

    def outlook(self, user: str) -> QueuePlace | None:
        """What a console of this account would be told if it asked for a game now, for the account's own page: None
        when it would not wait. Like `mine`, it does not count as hearing from anybody."""
        with self._lock:
            now, would = self._now(), Seat("", "", user, 0.0, 0.0)
            would.cost = self.least
            if not self._is_open_for(would):
                return None
            self._work(now)
            place, minutes = self._numbers(*self._tail(self._rank(would), now))
            return QueuePlace(state="full", position=place, wait=minutes)

    def after(self, user: str, files: Collection[str]) -> dict[str, tuple[bool, QueuePlace]]:
        """The consoles of an account that wait, or have their turn, for one of these files (by SHA-256): the id of the
        device, whether it is there and its place, as `mine` tells them."""
        with self._lock:
            now = self._now()
            asked = {
                seat.key.removeprefix("d:")
                for seat in self._seats.values()
                if user and seat.user == user and any(sha256 in files for sha256, _ in seat.wanted(now))
            }
        return {device: (there, place) for device, there, place in self.mine(user) if device in asked}

    def _place(self, seat: Seat, now: float) -> QueuePlace:
        """What a console that waits is told."""
        self._work(now)
        if seat.position is None:  # it came since the order was last worked out
            rank = self._rank(seat)
            seat.position, seat.wait = self._tail(rank, now)
            self._tails[rank] = seat.position + 1, seat.wait  # the next one is after it, when they all come at once
        keep = self.plan.keep_minutes * 60
        position, wait = self._numbers(seat.position, seat.wait)
        return QueuePlace(
            state="waiting",
            retry=min(self._retry(seat), keep // 2),
            keep=keep,
            priority=True if self._rank(seat) == FAST else None,
            passes=self._passes(seat.user),
            position=position,
            wait=wait,
        )

    def _numbers(self, position: int | None, wait: float | None) -> tuple[int | None, int | None]:
        if not self.plan.tell_place:
            return None, None
        return min(position, POSITION_MOST) if position else None, rounded(wait)

    @staticmethod
    def _retry(seat: Seat) -> int:
        """The further it is, the less it asks; not all of them at once."""
        if seat.wait is None:
            seconds = float(min(RETRY_MOST, RETRY + (seat.position or 0)))
        else:
            seconds = min(RETRY_MOST, max(RETRY_NEAR, seat.wait / 8))
        return int(seconds * (0.9 + zlib.crc32(seat.key.encode()) % 100 / 500))

    # -- who has a place, and who has a turn (`_lock` is held) ---------------------------------------------------------

    def _rank(self, seat: Seat) -> int:
        if seat.linked:
            return LAST
        if seat.passed:
            return FAST
        said = self._ranks.get(("console", seat.key)) or self._ranks.get(("account", seat.user))
        return FAST if said == "fast" else LAST if said == "last" else USUAL

    def _hear(self, seat: Seat, now: float) -> None:
        if seat.silent:
            seat.silent, self._stale = False, True
        seat.heard = now

    def _is_open_for(self, seat: Seat) -> bool:
        """Whether this console would wait: others do already, or there is no room for it."""
        if not self.on or (self.plan.mode == "auto" and self._opened is None):
            return False
        return any(not one.turn and one is not seat and not one.silent for one in self._seats.values()) or not (
            self._fits(seat.cost)
        )

    def _give(self, seat: Seat, now: float) -> None:
        """Its turn comes."""
        seat.turn, seat.came, seat.begun, seat.at, seat.hold = True, now, False, now, HOLD
        seat.head = seat.position = seat.wait = None
        self._served[seat.who] = now
        self._changed = self._stale = True

    def _behind(self, seat: Seat, now: float) -> None:
        """Its turn is over, and it has more to take: it waits again, after the others."""
        seat.turn, seat.since, seat.heard, seat.head = False, now, now, None
        seat.passed = ""
        self._served[seat.who] = now
        self._changed = self._stale = True

    def _miss(self, seat: Seat) -> None:
        """Its turn came, or went on, without it: the next one goes, and it is first once it is back."""
        seat.turn, seat.silent, seat.head = False, True, seat.came
        if seat.passed:  # it was of use: it is not given back
            seat.passed = "given"
        self._changed = self._stale = True

    def _drop(self, seat: Seat) -> None:
        if not seat.turn and seat.passed == "own":  # it was of no use
            self._spend(seat.user, seat.week, -1)
        del self._seats[seat.key]
        if not any(one.who == seat.who for one in self._seats.values()):
            self._served.pop(seat.who, None)
        self._changed = self._stale = True

    def _lasts(self, seat: Seat, now: float) -> bool:
        """Whether its turn has to end: it had its time, has much left, and somebody who does not go after it waits."""
        over = now - seat.came - self.plan.turn_minutes * 60
        if over < 0:
            return False
        mine = self._rank(seat)
        if not any(not one.turn and not one.silent and self._rank(one) <= mine for one in self._seats.values()):
            return False
        # What it asks for next is not known: one game after the other, each nearly done, would last for ever.
        return seat.left(now) > (NEARLY * (self._pacer.rate_of(seat.machine) or self.least) if over < NEARLY else 0)

    def _deal(self, now: float, more: int = 0) -> None:
        """Gives their turn to those there is room for, and to `more` besides."""
        waiting = [seat for seat in self._seats.values() if not seat.turn and not seat.silent]
        if not waiting or self.frozen():
            return
        if self.plan.mode == "auto" and self._opened is None:  # the settings just changed: there is no line any more
            more = len(waiting)
        if not more and not self._fits(min(seat.cost for seat in waiting)):
            return
        for seat, credit in arrange(waiting, self._rank, self._served, self._credit, self.plan.pass_percent):
            seat.cost = self._cost(seat)
            if not self._fits(seat.cost):
                if not more:
                    break
                more -= 1
            self._credit = credit
            self._give(seat, now)
            self.turns_given += 1
            self._told.append((seat.key, HOLD))

    def _tell(self) -> None:
        with self._lock:
            told, self._told = self._told, []
        for key, hold in told:
            try:
                self.came(key, hold)
            except Exception as error:  # noqa: BLE001  (it asks again by itself)
                log.warning("a console was not told of its turn: %s", type(error).__name__)

    # -- the order, and how long it takes (`_lock` is held) ------------------------------------------------------------

    def _work(self, now: float) -> None:
        """Works the order out again when something changed, not more often than it is worth."""
        began, clock = time.perf_counter(), self._clock()
        if clock - self._worked < (self._took / SPENT if self._stale else max(EVERY * 5, self._took / SPENT)):
            return
        self._tails.clear()
        waiting = [seat for seat in self._seats.values() if not seat.turn]
        here = [seat for seat in waiting if not seat.silent]
        for seat in waiting:
            seat.position, seat.wait = (1, None) if seat.silent else (None, None)
        self._order = [s for s, _ in arrange(here, self._rank, self._served, self._credit, self.plan.pass_percent)]
        for n, (seat, wait) in enumerate(zip(self._order, self._waits(self._order, now), strict=True)):
            seat.position, seat.wait = n + 1, wait
        self._stale, self._worked = False, clock
        self._took = time.perf_counter() - began
        self.spent += self._took

    def _waits(self, order: Iterable[Seat], now: float) -> Iterator[float | None]:
        """In how many seconds each one's turn comes, when they all go as they are expected to."""
        having = self._having()
        if self.plan.mode == "fixed":
            at_once = self.plan.consoles
        elif self.capacity and having and (cost := sum(seat.cost for seat in having)):
            at_once = max(1, int(self.capacity * len(having) / cost))  # those there is room for, of this kind
        else:
            at_once = max(1, len(having))
        rates = [r for seat in having if now - seat.came >= DONE and (r := self._pacer.rate_of(seat.machine))]
        if self.capacity:
            each = max(self.least, self.capacity / at_once)
        elif rates:
            each = sum(rates) / len(rates)
        else:
            for _ in order:
                yield None
            return
        whole = self.plan.turn_minutes * 60.0

        def lasts(seat: Seat, had: float, rate: float) -> float:
            needs = seat.left(now) / max(rate, 1.0)
            return needs if needs <= max(0.0, whole - had) + NEARLY else max(0.0, whole - had)

        ends = [
            lasts(seat, now - seat.came, (self._pacer.rate_of(seat.machine) or each) if seat.begun else each)
            for seat in having
        ]
        # When more of them download than there is room for, nobody follows the first ones to finish.
        ends = sorted(ends)[max(0, len(ends) - at_once) :] + [0.0] * (at_once - len(ends))
        heapq.heapify(ends)
        for seat in order:
            wait = ends[0]
            yield wait
            heapq.heapreplace(ends, wait + lasts(seat, 0.0, min(each, self.usual(seat.machine) or each)))

    def _tail(self, rank: int, now: float) -> tuple[int, float | None]:
        """The place and the wait of one that comes now with this rank."""
        if rank not in self._tails:
            new = Seat("", "", "", now, now, passed="given" if rank == FAST else "", linked=rank == LAST)
            order = [
                seat
                for seat, _ in arrange(
                    [*self._order, new], self._rank, self._served, self._credit, self.plan.pass_percent
                )
            ]
            at = order.index(new)
            self._tails[rank] = at + 1, list(self._waits(order[: at + 1], now))[-1]
        return self._tails[rank]

    # -- while files are sent (the loop) -----------------------------------------------------------------------------

    def begin(self, ticket: Ticket, flow: Going, start: int, length: int) -> None:
        """An answer leaves: these bytes of a file."""
        with self._lock:
            now, seat = self._now(), self._seats.get(ticket.key)
            if ticket.beside or seat is None:
                self._beside[ticket.machine] = self._beside.get(ticket.machine, 0) + 1
            else:
                seat.at, seat.begun = now, seat.begun or seat.turn
                part = seat.parts.setdefault(ticket.sha256, _Part(ticket.size, 0, now))
                part.reach, part.at = max(part.reach, start + length), now
                seat.going.append((ticket, flow))
            self._lane(ticket.machine, seat)

    def end(self, ticket: Ticket, flow: Going, start: int, length: int) -> None:
        """It is over, whole or not."""
        with self._lock:
            now, seat = self._now(), self._seats.get(ticket.key)
            mine = next((one for one in seat.going if one[1] is flow), None) if seat is not None else None
            if seat is None or mine is None:
                left = self._beside.get(ticket.machine, 0) - 1
                if left > 0:
                    self._beside[ticket.machine] = left
                else:
                    self._beside.pop(ticket.machine, None)
            else:
                seat.going.remove(mine)
                seat.at = seat.heard = now
                part = seat.parts.get(ticket.sha256)
                if part is not None:
                    part.at = now
                    if flow.length > 0 and not any(one.sha256 == ticket.sha256 for one, _ in seat.going):
                        part.reach = min(part.reach, start + length - flow.length)  # it stopped there
                    if part.reach >= part.size and len(seat.parts) > 1:
                        del seat.parts[ticket.sha256]
            self._lane(ticket.machine, seat)

    def _lane(self, machine: str, seat: Seat | None) -> None:
        """How the bytes of a console leave: as they can in its turn, else in the small part of who has none."""
        lane = None
        if seat is None or not seat.turn:
            if seat is not None and any(not seat.can_wait or flow.length > TAIL for _, flow in seat.going):
                lane = LATE
            elif self._beside.get(machine) and self._is_open():
                lane = SMALL_FILES
        self._pacer.lane(machine, lane)

    def _lanes(self) -> None:
        whole = self.capacity or self.least * max(1, sum(seat.turn for seat in self._seats.values()))
        self._pacer.lanes = {LATE: whole * LATE_PART, SMALL_FILES: whole * self.plan.small_percent / 100}
        seats = {seat.machine: seat for seat in self._seats.values()}
        for machine in {*seats, *self._beside, *self._pacer.lane_of}:
            self._lane(machine, seats.get(machine))

    # -- by itself ---------------------------------------------------------------------------------------------------

    def start(self) -> None:
        """Runs `turn`; once, whatever the number of settings reloads."""
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="lantern-bridge-line", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(EVERY):
            try:
                self.turn()
            except Exception:
                log.exception("the waiting line could not be looked after; trying again")

    def turn(self) -> None:
        """A look at everything, once a second."""
        clock = self._clock()
        if clock - self._learned >= LEARN:
            self._learned, best = clock, self._network.best(DAYS)
            with self._lock:
                self._best = best
        with self._lock:
            passed, self._ticked = clock - self._ticked, clock
            if passed <= 0:
                return
            sent, self._sent = self._network.sent - self._sent, self._network.sent
            self.rate += (sent / passed - self.rate) * (1 - math.exp(-passed / FOLLOW))
            if self.frozen():  # nobody loses a place, nor a turn
                self._paused += passed
                return
            now = self._now()
            self._measure(now)
            if self._seats or self._opened is not None:
                self._keep(now)
                if self.plan.mode == "auto":
                    self._judge(now)
                self._deal(now)
                self._lanes()
                if self._is_open():
                    self._work(now)
            elif self._pacer.lane_of:
                self._lanes()
            rows = self._rows_due(clock)
        self._tell()
        if rows is not None:
            self._write(rows)

    def _keep(self, now: float) -> None:
        """Ends the turns that are over, and forgets who left."""
        opened = self._is_open()
        for seat in list(self._seats.values()):
            if seat.going:
                seat.heard = seat.at = now
            if not seat.turn:
                if now - seat.heard > self.plan.keep_minutes * 60:
                    self._drop(seat)
                continue
            seat.cost, quiet = self._cost(seat), now - seat.at
            if seat.begun and quiet > DONE and not seat.left(now):
                self._drop(seat)
            elif (quiet > SILENT) if seat.begun else (now - seat.came > seat.hold):
                if opened:
                    self._miss(seat)
                else:
                    self._drop(seat)
            elif opened and self._lasts(seat, now):
                self._behind(seat, now)

    def _judge(self, now: float) -> None:
        """Opens the line, lets one more in, or closes it."""
        having = self._having()
        waiting = sum(not seat.turn for seat in self._seats.values())
        full = bool(self.capacity) and self.rate - self._pacer.behind_rate() >= FULL * self.capacity
        if self._opened is None:
            able = sum(seat.can_wait for seat in having) * 2 >= len(having) > 0
            crowded = full and able and not self._fits(self.least) and (self._known or self._strained())
            self._full = (self._full if self._full is not None else now) if crowded else None
            if self._full is not None and now - self._full >= OPENS:
                self._opened, self._full, self._calm, self._spare = now, None, None, None
                for seat in having:  # their time counts from here
                    seat.came = now
                log.info("the waiting line opens: %d consoles download", len(having))
            return
        calm = not waiting and self._fits(self.least)
        self._calm = (self._calm if self._calm is not None else now) if calm else None
        if self._calm is not None and now - self._calm >= CLOSES:
            self._opened = self._calm = self._spare = None
            log.info("the waiting line closes")
            return
        settled = all(seat.begun and now - seat.came >= SPARE for seat in having)
        spare = bool(waiting) and not full and settled
        self._spare = (self._spare if self._spare is not None else now) if spare else None
        if self._spare is not None and now - self._spare >= SPARE:
            self._spare = now
            self._deal(now, 1)

    # -- what the operators do ---------------------------------------------------------------------------------------

    def view(self) -> View:
        with self._lock:
            now, opened = self._now(), self._is_open()
            turns = sum(seat.turn for seat in self._seats.values())
            waiting = len(self._seats) - turns
            wait = None
            if waiting:
                self._work(now)
                wait = rounded(self._tail(USUAL, now)[1])
            since = now - self._opened if self._opened is not None and self.plan.mode == "auto" else None
            return View(
                self.plan.mode, opened, since, turns, waiting, int(self.capacity), int(self.least), wait
            )  # fmt: skip

    def rows(self) -> list[Row]:
        """Those who have their turn, then those who wait, in their order."""
        with self._lock:
            now = self._now()
            self._stale, self._worked = True, -math.inf
            self._work(now)
            seats = sorted(
                self._seats.values(), key=lambda s: (not s.turn, s.came if s.turn else s.position or math.inf)
            )
            keep = self.plan.keep_minutes * 60
            ranks: dict[int, Literal["fast", "usual", "last"]] = {FAST: "fast", USUAL: "usual", LAST: "last"}
            return [
                Row(
                    key=seat.key,
                    device=seat.machine.removeprefix("device:") if seat.machine.startswith("device:") else "",
                    user=seat.user,
                    state="turn" if seat.turn else "waiting",
                    position=None if seat.turn else seat.position,
                    wait=None if seat.turn else rounded(seat.wait),
                    since=now - (seat.came if seat.turn else seat.since),
                    rank=ranks[self._rank(seat)],
                    here=not seat.silent,
                    kept=max(0.0, seat.heard + keep - now)
                    if not seat.turn and (seat.silent or now - seat.heard > QUIET)
                    else None,
                    linked=seat.linked,
                    old=not seat.can_wait,
                    left=seat.left(now),
                    files=tuple(sha256 for sha256, _ in sorted(seat.wanted(now), key=lambda one: -one[1].at) if sha256),
                    size=sum(part.size for _, part in seat.wanted(now)),
                    rate=self._pacer.rate_of(seat.machine) if seat.turn else None,
                )
                for seat in seats
            ]

    def seat(self, key: str) -> tuple[str, str] | None:
        """The device (empty: not paired) and the account that have a place; None when there is no such place."""
        with self._lock:
            seat = self._seats.get(key)
            if seat is None:
                return None
            return seat.machine.removeprefix("device:") if seat.machine.startswith("device:") else "", seat.user

    def give_pass(self, key: str) -> bool:
        """Has a place go before the others, once. False when there is no such place, or its turn came."""
        with self._lock:
            seat = self._seats.get(key)
            if seat is None or seat.turn or seat.linked:
                return False
            if self._rank(seat) != FAST:
                seat.passed = "given"
                self._changed = self._stale = True
                self.passes_used += 1
            return True

    def move(self, key: str, to: Literal["first", "last"]) -> bool:
        """Puts a place before all the others, or after those of now."""
        with self._lock:
            seat = self._seats.get(key)
            if seat is None or seat.turn:
                return False
            if to == "first":
                seat.head = min((one.head for one in self._seats.values() if one.head is not None), default=0.0) - 1
            else:
                seat.head, seat.since = None, self._now()
                self._served[seat.who] = seat.since
            self._changed = self._stale = True
            return True

    def remove(self, key: str) -> bool:
        """Takes a place away: whoever asks again has a new one, after the others. A turn whose files are on their way
        becomes such a place at once."""
        with self._lock:
            seat = self._seats.get(key)
            if seat is None:
                return False
            if seat.turn and seat.going and self._is_open():
                self._behind(seat, self._now())
            else:
                self._drop(seat)
            self._lanes()
            return True

    def ranks(self) -> dict[tuple[str, str], str]:
        """(`account` or `console`, its name or the id of its device) -> `fast` or `last`."""
        with self._lock:
            return {
                (kind, name.removeprefix("d:") if kind == "console" else name): rank
                for (kind, name), rank in sorted(self._ranks.items())
            }

    def set_rank(self, kind: Kind, name: str, rank: Rank | None) -> None:
        """Who always goes before the others, or after them; None: like everybody."""
        name = f"d:{name}" if kind == "console" else name
        if rank is None:
            done = self._store.write(("DELETE FROM ranks WHERE kind = ? AND name = ?", [(kind, name)]))
        else:
            done = self._store.write(("INSERT OR REPLACE INTO ranks VALUES (?, ?, ?)", [(kind, name, rank)]))
        if not done:
            raise LineOff(f"{FILE} cannot be written")
        with self._lock:
            self._ranks.pop((kind, name), None)
            if rank is not None:
                self._ranks[kind, name] = rank
            self._stale = True

    # -- the passes (`_lock` is held) --------------------------------------------------------------------------------

    def _passes(self, user: str) -> int | None:
        """How many an account has left this week; None when it is given none."""
        if not user or not self.plan.passes_a_week or self._ranks.get(("account", user)) == "last":
            return None
        return max(0, self.plan.passes_a_week - self._spent.get((user, monday(self._wall())), 0))

    def _spend(self, user: str, week: str, count: int) -> None:
        now = max(0, self._spent.get((user, week), 0) + count)
        self._spent[user, week] = now
        this = monday(self._wall())
        for old in [one for one in self._spent if one[1] != this]:
            del self._spent[old]
        self._store.write(
            ("DELETE FROM spent WHERE week != ?", [(this,)]),
            ("INSERT OR REPLACE INTO spent VALUES (?, ?, ?)", [(user, week, now)] if week == this else []),
        )

    # -- the file ----------------------------------------------------------------------------------------------------

    def _load(self) -> None:
        now = self._now()
        self._ranks = {
            (str(kind), str(name)): str(rank) for kind, name, rank in self._store.rows("SELECT * FROM ranks")
        }
        self._spent = {
            (str(user), str(week)): int(str(count)) for user, week, count in self._store.rows("SELECT * FROM spent")
        }
        for row in self._store.rows("SELECT * FROM seats"):
            key, machine, user, turn, waited, silence, can_wait, silent, head, passed, week, linked, left = row
            seat = Seat(
                str(key), str(machine), str(user), now - float(str(waited)), now - float(str(silence)), bool(can_wait)
            )
            seat.silent, seat.head = bool(silent), None if head is None else float(str(head))
            seat.passed, seat.week, seat.linked, seat.at = str(passed), str(week), bool(linked), now
            seat.parts[""] = _Part(int(str(left)), 0, now)
            if turn:
                seat.turn, seat.came, seat.hold, seat.heard = True, now, BACK, now
            seat.cost = self._cost(seat)
            self._seats[seat.key] = seat
        self._kept = bool(self._seats)
        if any(not seat.turn for seat in self._seats.values()):
            self._opened = now

    def _rows_due(self, clock: float) -> list[tuple[object, ...]] | None:
        """The places, when it is time to write them (`_lock` is held); while there is no line there is none."""
        if clock - self._written < (WRITE if self._changed else WRITE_AGES):
            return None
        self._written, self._changed = clock, False
        if not self._is_open():
            kept, self._kept = self._kept, False
            return [] if kept else None
        self._kept = True
        now = self._now()
        return [
            (
                seat.key,
                seat.machine if seat.machine.startswith("device:") else "",
                seat.user,
                seat.turn,
                round(now - seat.since, 1),
                round(now - seat.heard, 1),
                seat.can_wait,
                seat.silent,
                seat.head,
                seat.passed,
                seat.week,
                seat.linked,
                seat.left(now),
            )
            for seat in self._seats.values()
        ]

    def _write(self, rows: list[tuple[object, ...]]) -> None:
        self._store.write(
            ("DELETE FROM seats", [()]), ("INSERT INTO seats VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        )

    def forget_device(self, device_id: str) -> None:
        """A console is not paired any more: nothing is left of it."""
        self._forget(lambda seat: seat.key == f"d:{device_id}", "console", f"d:{device_id}")
        self._store.forget_device(device_id)

    def forget_account(self, name: str) -> None:
        self._forget(lambda seat: seat.user == name, "account", name)
        with self._lock:
            for one in [one for one in self._spent if one[0] == name]:
                del self._spent[one]
        self._store.forget_account(name)

    def _forget(self, mine: Callable[[Seat], bool], kind: str, name: str) -> None:
        with self._lock:
            for seat in [seat for seat in self._seats.values() if mine(seat)]:
                self._drop(seat)
            self._ranks.pop((kind, name), None)

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
        with self._lock:
            self._changed, self._written = True, -math.inf
            rows = self._rows_due(self._clock())
        if rows is not None:
            self._write(rows)
        self._store.close()


def rounded(wait: float | None) -> int | None:
    """A wait as it is told: in whole minutes, rather too long."""
    return None if wait is None else min(WAIT_MOST, math.ceil(wait * MARGIN / 60) * 60)
