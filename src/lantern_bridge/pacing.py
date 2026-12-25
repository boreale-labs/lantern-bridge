# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""How fast each console may take its games: the limits of the operator, and a fair part for everybody.

Nothing is refused, and nothing is slowed for the sake of it: bytes leave later, only when there is a limit to keep or
a console to protect. Whatever a console opens, one connection or eight, it counts for one.

**The limits** (`[limits]`) are for the whole bridge, at some hours or always, for a network that has a name, for an
account and for a console. The lowest one that applies wins. What is under a limit is divided between the consoles that
download: each may have as much as the others, and what one does not use goes to those that want more (`divide`).

**A fair part, without any setting.** When something on the way is full (the line, the disk, the processor, the Wi-Fi of
a place), the console with the most connections takes the most, and the others wait. The bridge cannot know what is full
nor how much it holds, but it can find out (`_Crowd`): when a console gets much less than another, the fast ones are
held back a little, for a few seconds. If the slow one goes faster, they were in its way, and what goes through is
shared from then on. If it does not, it is as fast as it can be: the others are let go, and it is not tried again for a
while. What is shared grows by itself as long as more goes through, so that nobody is held back once there is room.

**After the consoles.** What goes to a linked bridge leaves after what the consoles here download: it gets what they
leave of the line when somebody said how much there is, else as much as slows none of them down, found little by little
(`_Behind`). It always has a small part, so that nothing it reads is cut for a silence.

All of it happens in the loop that sends the files, without a lock and without a thread. The pages and the answers that
tell a console it is held back only read it.
"""

from __future__ import annotations

import heapq
import math
import threading
import time
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field

from lantern.server import Pace, PaceQuery

from lantern_bridge.config import MBPS, LimitsPlan

TICK = 0.5  # seconds between two divisions
SOON = 0.1  # the least between two, when a console arrives
SMOOTH = 1.5  # seconds a measured speed takes to follow
SETTLED = 2.0  # seconds before the speed of a console means something
GONE = 10.0  # seconds without a file on its way after which a console is forgotten
LATELY = 2.0  # seconds a console counts as held back after it was, or as downloading after its last piece
#: What leaves at once, for a console held back: the bytes of so many seconds, between these sizes.
STRIDE, SMALLEST, LARGEST = 0.5, 16 << 10, 1 << 20
#: A connection is never silent for longer, whatever the limit: an app gives up on one after 30 seconds.
QUIET = 10.0
#: Answers this small pass before the rest.
SMALL = 64 << 10

UNEVEN = 1.6  # how many times faster another console goes, for one to be looked after
CONTENT = 0.8  # of its usual speed: a console that has that much needs nobody's help
PATIENT = 2.0  # seconds it lasts before the others are held back
TRIED = 5.0  # seconds they are, to see
SPARED = 0.75  # of its speed, what a fast console keeps at least while it is only a try
GAINED = 1.15  # times faster the slow ones must go for it to be worth it
STILL = 10.0  # seconds without going faster after which a console is as fast as it can be
AGAIN, AGAIN_MOST = 60.0, 3600.0  # seconds before it is tried again, doubled each time
FELL = 0.7  # of the speed it had then: it is tried again at once
#: What is shared grows by such a part at each measure, up to so many times what goes through.
STEP, STEP_MOST, OVER, OVER_EASY = 0.01, 0.10, 1.06, 1.25

#: Of the line, what the linked bridges have at least while consoles download, all together; and in bytes a second.
BEHIND_PART, BEHIND_LEAST = 0.05, 128e3
BEHIND_FULL = 0.90  # of the line, what the consoles and the linked bridges take together: the rest lets a console grow
HURT = 0.85  # of its best speed: a console that has less is slowed down by them
#: What they may take grows by so much at each measure, and the best speed of a console is forgotten by so much.
MORE, FORGOTTEN = 1.10, 0.995

#: Whose limit holds a console back. `share`: nobody's, the others download too; `queue`: it has no turn (line.py);
#: `behind`: it is a linked bridge, and consoles download.
CAUSES = ("console", "account", "place", "total", "share", "queue", "behind")
#: Those that are no limit of the operator.
_OURS = ("share", "queue", "behind")
#: The small parts of what the server can send, for who has no turn while others wait: the clients that cannot wait, and
#: the small files (line.py).
LATE, SMALL_FILES = "late", "small"


def divide(wants: Sequence[float], groups: Sequence[Sequence[int]], rooms: Sequence[float]) -> list[float]:
    """The most each of the `rooms` leaves to one console: infinite for a room that is not full.

    `wants`: what each console would take, `groups`: the rooms each is in, all of which it must fit in. Everybody goes
    up together; a console stops at what it wants, and all those of a room stop when it is full.
    """
    left, inside = list(rooms), [0] * len(rooms)
    members: list[list[int]] = [[] for _ in rooms]
    for one, those in enumerate(groups):
        for room in those:
            inside[room] += 1
            members[room].append(one)

    def level(room: int) -> float:
        return max(0.0, left[room]) / inside[room]

    full = [math.inf] * len(rooms)
    queue = [(level(room), room) for room in range(len(rooms)) if inside[room]]
    heapq.heapify(queue)
    done, order, at = [False] * len(wants), sorted(range(len(wants)), key=wants.__getitem__), 0

    def stop(one: int, got: float) -> None:
        done[one] = True
        for room in groups[one]:
            left[room] -= got
            inside[room] -= 1
            if inside[room] and full[room] == math.inf:
                heapq.heappush(queue, (level(room), room))

    while queue:
        lowest, room = queue[0]
        if full[room] < math.inf or not inside[room] or lowest != level(room):  # said again since, further on
            heapq.heappop(queue)
            continue
        while at < len(order) and done[order[at]]:
            at += 1
        if at < len(order) and wants[order[at]] <= lowest:
            stop(order[at], wants[order[at]])
            continue
        heapq.heappop(queue)
        full[room] = lowest
        for one in members[room]:
            if not done[one]:
                stop(one, lowest)
    return full


@dataclass(eq=False, slots=True)
class Share:
    """A console that downloads, and what it may take."""

    key: str
    account: str
    place: str  # the name of its network, or the network
    since: float
    seen: float
    open: int = 0  # answers on their way
    sent: int = 0  # bytes, since the last measure
    rate: float = 0.0  # bytes a second
    allowed: float = math.inf  # bytes a second
    by: str = ""  # one of CAUSES, for `allowed`
    next: float = 0.0  # when its next bytes may leave
    held: float = -math.inf  # when it was held back last
    held_by: str = ""
    behind: bool = False  # a linked bridge: it goes after the consoles

    def allow(self, rate: float, by: str, now: float) -> None:
        if self.next > now:  # what waits already does so at the new speed
            self.next = now + (self.next - now) * min(1.0, self.allowed / rate) if rate < math.inf else now
        self.allowed, self.by = rate, by


@dataclass(slots=True)
class _Still:
    """A console that did not go faster when the others were held back."""

    until: float
    wait: float
    rate: float


class _Crowd:
    """The consoles that may be in each other's way: those of a place, or all of them."""

    def __init__(self) -> None:
        self.room: float | None = None  # what goes through, shared; None: nobody is held back
        self.trying = 0.0  # until when it is only a try; 0: it is not any more
        self.before: dict[str, float] = {}  # the speeds when it began
        self.poor: dict[str, tuple[float, float]] = {}  # looked after -> its best speed, and when it reached it
        self.still: dict[str, _Still] = {}
        self.size = 0
        self._uneven: float | None = None  # since when
        self._step = STEP
        self._used = 0.0  # when somebody was held back for it last

    def _as_it_can(self, one: Share, now: float) -> bool:
        still = self.still.get(one.key)
        return still is not None and now < still.until and one.rate >= FELL * still.rate

    def _leave(self, one: Share, now: float) -> None:
        old = self.still.get(one.key)
        wait = AGAIN if old is None else min(AGAIN_MOST, old.wait * 2)
        self.still[one.key] = _Still(now + wait, wait, one.rate)

    def look(self, those: Sequence[Share], usual: Callable[[str], float | None], now: float) -> float | None:
        """What they share now. `those`: the ones no limit holds back; it is called at each measure."""
        here = {one.key: one for one in those}
        self.size = len(those)
        for key in self.still.keys() - here.keys():
            if self.still[key].until + AGAIN_MOST < now:
                del self.still[key]
        self.poor = {key: best for key, best in self.poor.items() if key in here}
        if len(those) < 2:
            self._end()
            return None
        top, whole = max(one.rate for one in those), sum(one.rate for one in those)

        def lacks(one: Share) -> bool:
            if one.rate * UNEVEN >= top or now - one.since < SETTLED or self._as_it_can(one, now):
                return False
            known = usual(one.key)
            return known is None or one.rate < CONTENT * known

        poor = [one for one in those if lacks(one)]
        if self.room is None:
            if not poor:
                self._uneven = None
                return None
            if self._uneven is None:
                self._uneven = now
            if now - self._uneven < PATIENT:
                return None
            self.room, self.trying, self._step, self._used = whole, now + TRIED, STEP, now
            self.before = {one.key: one.rate for one in those}
            self.poor = {one.key: (one.rate, now) for one in poor}
            return self.room
        if self.trying:
            if now < self.trying:
                return self.room
            for one in [here[key] for key in self.poor]:
                if one.rate < GAINED * self.before[one.key]:
                    self._leave(one, now)
                    del self.poor[one.key]
            if not self.poor:
                self._end()
                return None
            self.trying = 0.0
        for one in poor:
            best, at = self.poor.get(one.key, (0.0, now))
            if one.rate > best * 1.05:
                self.poor[one.key] = (one.rate, now)
            elif now - at > STILL:
                self._leave(one, now)
                self.poor.pop(one.key, None)
        if any(one.held_by == "share" and now - one.held < LATELY for one in those):
            self._used = now
        elif now - self._used > TRIED:
            self._end()
            return None
        # A little more each time: it is kept when it goes through, and taken back when it does not. More at once when
        # they all take all they may: nothing but this holds them back.
        easy = all(now - one.held < TICK * 2 or self._as_it_can(one, now) for one in those)
        # Among many, what one lacks is a small part of the whole: the more there are, the smaller the steps
        over = OVER_EASY if easy else min(OVER, 1 + 0.2 * len(self.poor) / len(those)) if self.poor else OVER
        if self.room > over * whole:
            self.room, self._step = whole, STEP
        else:
            self.room *= min(1 + self._step, over)
            self._step = min(STEP_MOST, self._step * (1.5 if easy else 1.2))
        return self.room

    def _end(self) -> None:
        self.room, self.trying, self._uneven = None, 0.0, None
        self.before, self.poor = {}, {}

    def want(self, one: Share, now: float, fair: float) -> float:
        """What one that is not held back would take: its part when it lacks it, a little more than it has otherwise,
        and no more than it has when it is as fast as it can be."""
        if self._as_it_can(one, now):
            return one.rate
        return max(1.25 * one.rate, fair if one.key in self.poor else one.rate + 0.1 * fair)


class _Behind:
    """What the linked bridges may take, all together, while consoles download."""

    def __init__(self) -> None:
        self._room = 0.0  # while nobody said what the line can send
        self._best: dict[str, float] = {}  # the consoles, and the best speed of each beside so much

    def look(
        self,
        consoles: Sequence[Share],
        bridges: Sequence[Share],
        usual: Callable[[str], float | None],
        line: float,
        now: float,
    ) -> float:
        """Bytes a second, infinite when no console downloads; called at each measure. `line`: what it can send, 0 when
        nobody said it."""
        if not consoles or not bridges:
            self._best.clear()
            self._room = 0.0
            return math.inf
        taken = sum(one.rate for one in consoles)
        if line:
            # One that just began is counted for what it will take
            soon = sum(max(0.0, (usual(one.key) or line) - one.rate) for one in consoles if now - one.since < SETTLED)
            return max(BEHIND_PART * line, BEHIND_LEAST, BEHIND_FULL * line - taken - soon)
        least = max(BEHIND_PART * taken, BEHIND_LEAST)
        if any(now - one.since < SETTLED for one in consoles):  # what each takes with nobody in its way is seen first
            self._best.clear()
            self._room = least
            return least
        best = {one.key: max(one.rate, self._best.get(one.key, 0.0) * FORGOTTEN) for one in consoles}
        self._best = best
        if any(one.rate < HURT * best[one.key] for one in consoles):
            self._room = least
        elif any(one.held_by == "behind" and now - one.held < TICK * 2 for one in bridges):  # they would take more
            self._room *= MORE
        self._room = max(self._room, least)
        return self._room


@dataclass(frozen=True, slots=True)
class Held:
    """A console held back now, for the pages."""

    key: str
    rate: float  # what it may take, bytes a second
    by: str  # one of CAUSES


class Turn:
    """One answer that sends a file, and its place among the others. `end` may be called twice."""

    __slots__ = ("_free", "_pacer", "_share", "limited")

    def __init__(self, pacer: Pacer, share: Share, length: int) -> None:
        self._pacer, self._share = pacer, share
        self._free = length <= SMALL
        self.limited = False  # whether what held the last bytes back is a limit of the operator
        share.open += 1

    def size(self, count: int) -> int:
        """How many of these bytes to send at once."""
        allowed = self._share.allowed
        if self._free or allowed == math.inf:
            return count
        return min(count, max(SMALLEST, min(LARGEST, int(allowed * STRIDE))))

    def take(self, count: int) -> float:
        """These bytes leave: in how many seconds."""
        return self._pacer._take(self, count)

    def end(self) -> None:
        share, self._share = self._share, _NOBODY
        if share is not _NOBODY:
            share.open -= 1
            share.seen = self._pacer.clock()


_NOBODY = Share("", "", "", 0.0, 0.0)


@dataclass(slots=True)
class Limits:
    """The limits of the settings, in bytes a second; 0: none."""

    total: float = 0.0
    account: float = 0.0
    console: float = 0.0
    hours: list[tuple[int, int, float]] = field(default_factory=list)  # from, to (minutes of the day), how much
    places: dict[str, float] = field(default_factory=dict)

    @classmethod
    def of(cls, plan: LimitsPlan) -> Limits:
        return cls(
            plan.total_mbps * MBPS,
            plan.account_mbps * MBPS,
            plan.console_mbps * MBPS,
            [(minutes(h["start"]), minutes(h["end"]), h["mbps"] * MBPS) for h in plan.hours],
            {name: mbps * MBPS for name, mbps in plan.places.items()},
        )

    def __bool__(self) -> bool:
        return bool(self.total or self.account or self.console or self.hours or self.places)

    def whole(self, minute: int) -> tuple[float, int | None]:
        """The limit of the whole bridge at this minute of the day, infinite without one; and in how many minutes it
        ends, when it does."""
        lowest, end = self.total or math.inf, None
        for first, last, rate in self.hours:
            inside = first <= minute < last if first < last else minute >= first or minute < last
            if inside and rate < lowest:
                lowest, end = rate, (last - minute) % 1440 or 1440
        return lowest, end if not self.total else None


def minutes(text: str) -> int:
    """`18:30` -> 1110."""
    hours, _, rest = text.partition(":")
    return int(hours) * 60 + int(rest)


class Valve:
    """What is read at the shops, all of them together: from their threads, which wait here for their turn."""

    def __init__(self, clock: Callable[[], float] = time.perf_counter) -> None:
        self.rate = 0.0  # bytes a second; 0: no limit
        self.closed = threading.Event()
        self._clock, self._lock, self._next, self._held = clock, threading.Lock(), 0.0, -math.inf

    def take(self, count: int) -> float:
        """These bytes came: in how many seconds more may be read."""
        with self._lock:
            now = self._clock()
            if not self.rate:
                return 0.0
            self._next = min(max(self._next, now - STRIDE) + count / self.rate, now + QUIET)
            if self._next > now:
                self._held = now
            return max(0.0, self._next - now)

    @property
    def held(self) -> bool:
        """Whether the limit is reached now."""
        return bool(self.rate) and self._clock() - self._held < LATELY

    def slowed(self, pieces: Iterator[bytes]) -> Iterator[bytes]:
        try:
            for data in pieces:
                yield data
                if (pause := self.take(len(data))) > 0:
                    self.closed.wait(pause)
        finally:  # whoever stops reading lets go of the shop
            if isinstance(pieces, Generator):
                pieces.close()


#: Which console the server is deciding for, while it does (`Pacer.told`).
ASKING: ContextVar[str] = ContextVar("asking", default="")


class Pacer:
    """It outlives a settings reload. `clock` and `wall` are for the tests."""

    def __init__(self, clock: Callable[[], float] = time.perf_counter, wall: Callable[[], float] = time.time) -> None:
        self.clock, self._wall = clock, wall
        self.limits = Limits()
        self.shops = Valve(clock)
        self.fair = True  # for measurements only: what happens without the fair part
        self.usual: Callable[[str], float | None] = lambda key: None
        self._shares: dict[str, Share] = {}
        self._crowds: dict[str, _Crowd] = {}
        self._due = self._divided = self._measured = clock()
        self._ends: float | None = None  # when the limit of these hours ends, unix time
        self.spent = 0.0  # seconds spent dividing, for the measurements
        self.lanes: dict[str, float] = {}  # lane -> bytes a second (line.py)
        self.lane_of: dict[str, str] = {}  # console -> its lane, for those that have no turn
        self.line = 0.0  # bytes a second the server can send, when somebody said it (line.py)
        self._behind, self._left = _Behind(), math.inf  # what is left to the linked bridges

    def configure(self, plan: LimitsPlan) -> None:
        self.limits, self._due = Limits.of(plan), 0.0
        self.shops.rate = plan.shops_mbps * MBPS

    def lane(self, key: str, lane: str | None) -> None:
        """How the files of a console leave from now on: in a lane, or None, as any other."""
        if self.lane_of.get(key) == lane:
            return
        if lane is None:
            self.lane_of.pop(key, None)
        else:
            self.lane_of[key] = lane
        self._due = min(self._due, self._divided + SOON)

    def most(self) -> float:
        """The limit of the whole bridge now, bytes a second; infinite without one."""
        there = time.localtime(self._wall())
        return self.limits.whole(there.tm_hour * 60 + there.tm_min)[0] if self.limits else math.inf

    def rate_of(self, key: str) -> float | None:
        """What a console takes now, bytes a second; None before that means something."""
        share = self._shares.get(key)
        return share.rate if share is not None and self.clock() - share.since >= SETTLED else None

    def behind_rate(self) -> float:
        """What the linked bridges take now, all together, bytes a second."""
        return sum(share.rate for share in list(self._shares.values()) if share.behind)

    # -- while files are sent -------------------------------------------------------------------------

    def turn(self, key: str, account: str, place: str, length: int, *, behind: bool = False) -> Turn:
        """`behind`: a linked bridge takes it, after the consoles."""
        now, share = self.clock(), self._shares.get(key)
        if share is None:
            share = self._shares[key] = Share(key, account, place, now, now)
            self._due = min(self._due, self._divided + SOON)
        share.account, share.place, share.seen, share.behind = account, place, now, behind
        return Turn(self, share, length)

    def _take(self, turn: Turn, count: int) -> float:
        now, share = self.clock(), turn._share
        if now >= self._due:
            self._divide(now)
        share.sent += count
        if share.allowed == math.inf or turn._free:
            return 0.0
        starts = max(share.next, now)
        share.next = min(starts + count / share.allowed, now + QUIET)
        if starts <= now:
            return 0.0
        share.held, share.held_by, turn.limited = starts, share.by, share.by not in _OURS
        return starts - now

    def _measure(self, now: float) -> None:
        passed, self._measured = now - self._measured, now
        part = 1 - math.exp(-passed / SMOOTH)
        for share in list(self._shares.values()):
            if share.open:
                share.seen = now
            elif now - share.seen > GONE:
                del self._shares[share.key]
                continue
            rate, share.sent = share.sent / passed, 0
            share.rate = rate if now - share.since <= passed * 1.5 else share.rate + (rate - share.rate) * part

    def _divide(self, now: float) -> None:
        began = time.perf_counter()
        self._due, self._divided = now + TICK, now
        measured = now - self._measured >= TICK * 0.9
        if measured:
            self._measure(now)
        shares = list(self._shares.values())
        if measured:
            there = [share for share in shares if now - share.seen < LATELY]
            bridges = [share for share in there if share.behind]
            consoles = [share for share in there if not share.behind]
            self._left = self._behind.look(consoles, bridges, self.usual, self.line, now)
            if self.fair:  # a bridge that goes after the consoles is not in their way, nor to be waited for
                self._gather(consoles or bridges, now)
        self._allot(shares, now)
        self.spent += time.perf_counter() - began

    def _gather(self, shares: Sequence[Share], now: float) -> None:
        """Sees who is in the way of whom: in each place first, then among all."""
        places: dict[str, list[Share]] = {}
        # The system takes a whole piece at once, and sends it later: between two of them a console that downloads has
        # nothing open here. One that waits for a limit is slow because of it.
        for share in shares:
            if now - share.seen < LATELY and not (share.held_by != "share" and now - share.held < LATELY):
                places.setdefault(share.place, []).append(share)
        for place in self._crowds.keys() - places.keys() - {""}:
            if not self._crowds[place].still:
                del self._crowds[place]
        for place, those in places.items():
            if place and (len(those) > 1 or place in self._crowds):
                self._crowds.setdefault(place, _Crowd()).look(those, self.usual, now)
        whole = self._crowds.setdefault("", _Crowd())
        if len(places) == 1 and "" not in places:  # the same ones, and already looked at
            whole._end()
            return

        def first(key: str) -> float | None:
            """A console whose place may still explain it is not looked at yet: it has all it can."""
            here = self._crowds.get(self._shares[key].place) if self._shares[key].place else None
            if here is not None and len(places[self._shares[key].place]) > 1:
                share = self._shares[key]
                if here.room is not None or (here._uneven is not None and not here._as_it_can(share, now)):
                    return share.rate
            return self.usual(key)

        whole.look([one for those in places.values() for one in those], first, now)

    def _allot(self, shares: Sequence[Share], now: float) -> None:
        limits, wall = self.limits, self._wall()
        there = time.localtime(wall)
        total, ends = limits.whole(there.tm_hour * 60 + there.tm_min) if limits else (math.inf, None)
        self._ends = None if ends is None else wall + ends * 60 - there.tm_sec
        rooms: list[float] = []
        causes: list[str] = []
        named: dict[tuple[str, str], int] = {}

        def room(cause: str, name: str, size: float) -> int:
            if (cause, name) not in named:
                named[cause, name] = len(rooms)
                rooms.append(size)
                causes.append(cause)
            return named[cause, name]

        lanes, lane_of = self.lanes, self.lane_of
        crowds = {place: crowd for place, crowd in self._crowds.items() if crowd.room is not None}
        groups: list[list[int]] = []
        wants: list[float] = []
        for share in shares:
            mine, want = [], math.inf
            if now - share.held > TICK * 2 and now - share.since >= SETTLED:
                want = share.rate * 1.05 + SMALLEST
            if limits.account and share.account:
                mine.append(room("account", share.account, limits.account))
            if (place := limits.places.get(share.place)) is not None:
                mine.append(room("place", share.place, place))
            if total < math.inf:
                mine.append(room("total", "", total))
            if (lane := lane_of.get(share.key)) is not None and lane in lanes:
                mine.append(room("queue", lane, lanes[lane]))
            if share.behind and self._left < math.inf:
                mine.append(room("behind", "", self._left))
            for where in () if share.behind and self._left < math.inf else {share.place, ""}:
                if (crowd := crowds.get(where)) is not None and crowd.room is not None:
                    mine.append(room("share", where, crowd.room))
                    if want < math.inf:
                        want = max(share.rate, crowd.want(share, now, crowd.room / max(1, crowd.size)))
            wants.append(min(want, limits.console or math.inf))
            groups.append(mine)
        full = divide(wants, groups, rooms) if rooms else []
        for share, mine in zip(shares, groups, strict=True):
            rate, by = limits.console or math.inf, "console" if limits.console else ""
            for one in mine:
                level = full[one]
                if causes[one] == "share":
                    for where in (share.place, ""):
                        crowd = crowds.get(where)
                        if crowd is not None and crowd.trying and named.get(("share", where)) == one:
                            level = max(level, SPARED * crowd.before.get(share.key, 0.0))
                if level < rate:
                    rate, by = level, causes[one]
            share.allow(max(rate, 1.0), by, now)

    # -- what is said of it ------------------------------------------------------------------------------

    def held(self) -> dict[str, Held]:
        """The consoles held back now."""
        now = self.clock()
        return {
            one.key: Held(one.key, one.allowed, one.held_by)
            for one in list(self._shares.values())
            if now - one.held < LATELY and one.allowed < math.inf
        }

    def told(self, query: PaceQuery) -> Pace | None:
        """What the answer says to the console, whose app puts it in words (SPEC.md § 6.7): only what is true now."""
        share = self._shares.get(ASKING.get() or f"addr:{query.address}")
        if share is None or self.clock() - share.held >= LATELY:
            return None
        if share.held_by in _OURS:
            return Pace("busy")
        if share.held_by in ("console", "account"):
            return Pace("limited", "device" if share.held_by == "console" else "account")
        left = None if self._ends is None or share.held_by != "total" else int(self._ends - self._wall())
        return Pace("limited", None, left if left is not None and left > 0 else None)


def renamed(places: Mapping[str, int], before: Mapping[str, str], after: Mapping[str, str]) -> dict[str, int]:
    """The limits of the places once their networks have other names: a limit follows its ranges, and goes with them."""
    names = set(after.values())
    kept = {name: mbps for name, mbps in places.items() if name in names}
    for wide, name in after.items():
        was = before.get(wide)
        if was is not None and was in places and was not in names and name not in kept:
            kept[name] = places[was]
    return kept
