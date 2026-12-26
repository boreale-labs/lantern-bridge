# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The first page of the statistics: who downloads what, when, from where, and what is missing.

Two kinds of facts meet here, and are never joined:

- what left this server, which it knows by itself: how much each day and each hour, from which source, to which network
  (network.py) and to which console (history.py). No game is in it;
- what the consoles share, for those whose user agreed to it: the games they took and those they have (fleet.py). The
  page counts them, and names nobody.

So the page says that a console took 40 GiB, and that a game was taken by twelve consoles, never which console took
which game. What is not known is None, or says since when it is: never a zero.
"""

from __future__ import annotations

import math
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

from lantern_bridge import fleet, history, network
from lantern_bridge.admin import home
from lantern_bridge.game_requests import OPEN, gather

if TYPE_CHECKING:
    from lantern_bridge.runtime import Runtime
    from lantern_bridge.telemetry import Shelf

SHOWN = 5  # lines of a list
NAMED = 3  # games named under a count
SPAN = 4  # hours of the busiest part of the day
PART = 2  # hours of a cell
SHADES = 4
_DAY = timedelta(days=1)
#: The tops of a scale, in the unit they are read in: each has a round half.
_STEPS: tuple[float, ...] = (1, 1.2, 1.6, 2, 2.4, 3, 4, 5, 6, 8, 10, 12, 16, 20, 24, 30, 40, 50, 60, 80)
_STEPS += (100, 120, 160, 200, 240, 300, 400, 500, 600, 800, 1000)


@dataclass(frozen=True, slots=True)
class Bar:
    """A day, or a week by its last day. `sent` None: the bridge was not there, or did not measure yet."""

    first: date
    last: date
    sent: int | None


@dataclass(frozen=True, slots=True)
class Taker:
    """A console and what it took. Without an `id`, it is not paired any more."""

    id: str
    name: str
    account: str
    sent: int


@dataclass(frozen=True, slots=True)
class Who:
    first: date  # what each console took is kept for a shorter time than the whole
    takers: list[Taker]
    count: int
    most: int  # what the first one took
    total: int
    half: int  # how many of them took half of it
    unpaired: int  # bytes for machines without a pairing
    bridges: int  # and for the bridges linked with this one, or that were: they are no consoles


@dataclass(frozen=True, slots=True)
class When:
    """The bytes by day of the week, from Monday, and by `PART` hours, on the server's clock."""

    first: date
    cells: list[list[int]]
    shades: list[list[int]]  # from 0, nothing, to `SHADES`
    hours: tuple[int, int] | None  # the busiest hours, when some stand out
    share: float  # of the whole, in these hours
    weekday: int | None  # the busiest day, likewise


@dataclass(frozen=True, slots=True)
class Where:
    """Rows of (name, bytes), the most first. A network without a name is its range; an empty one is not known."""

    places: list[tuple[str, int]]
    others: int
    unnamed: bool
    sources: list[tuple[str, int]]
    total: int


@dataclass(frozen=True, slots=True)
class Lack:
    """A number of games, and the first of them. `kind`: `asked`, `newer`, `absent` or `late`."""

    kind: str
    count: int
    games: list[tuple[str, str]] = field(default_factory=list)  # (title id, name)
    of: int = 0  # for `late`, how many consoles say it


@dataclass(slots=True)
class Answers:
    view: fleet.View
    since: date | None  # the first day measured, None before any
    sent: int = 0
    before: int | None = None  # over the period before, None when it is not known whole
    bars: list[Bar] = field(default_factory=list)
    top: int = 0
    weekly: bool = False
    who: Who | None = None
    when: When | None = None
    where: Where | None = None
    what: list[home.Pick] = field(default_factory=list)
    sharing: int = 0  # how many consoles share what they download
    missing: list[Lack] = field(default_factory=list)

    @property
    def gaps(self) -> bool:
        return any(bar.sent is None for bar in self.bars)

    @property
    def change(self) -> float | None:
        """Against the period before, as a share of it."""
        return (self.sent - self.before) / self.before if self.before else None


def _midnight(day: date) -> float:
    return datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp()


def scale(peak: int) -> int:
    """The top of the scale of a chart of bytes, close to its peak."""
    unit = 1
    while peak > _STEPS[-1] * unit:
        unit *= 1024
    return math.ceil(next(step for step in _STEPS if step * unit >= peak) * unit)


def _bars(view: fleet.View, days: Mapping[int, int], step: int) -> list[Bar]:
    out: list[Bar] = []
    last = view.last
    while last >= view.first:
        first = max(view.first, last - timedelta(days=step - 1))
        known = [
            days[at]
            for n in range((last - first).days + 1)
            if (at := int(_midnight(first + timedelta(days=n)))) in days
        ]
        out.append(Bar(first, last, sum(known) if known else None))
        last = first - _DAY
    return out[::-1]


def _who(view: fleet.View, runtime: Runtime, named: Callable[[str], tuple[str, str] | None], today: date) -> Who | None:
    first = max(view.first, today - timedelta(days=history.KEEP_DAYS - 1))
    if first > view.last:
        return None
    rows = runtime.history.takers(first.isoformat(), view.last.isoformat())
    paired = [(key.removeprefix("device:"), sent) for key, sent in rows if key.startswith("device:")]
    given, linked = runtime.shares.accounts(), runtime.history.linked()
    consoles = [
        (id_, sent)
        for id_, sent in paired
        if f"device:{id_}" not in linked and ((known := named(id_)) is None or known[1] not in given)
    ]
    total, half, run = sum(sent for _, sent in consoles), 0, 0
    while run * 2 < total:
        run, half = run + consoles[half][1], half + 1
    takers = []
    for id_, sent in consoles[:SHOWN]:
        known = named(id_)
        takers.append(Taker(id_ if known else "", *(known or ("", "")), sent))
    unpaired = sum(sent for key, sent in rows if not key.startswith("device:"))
    bridges = sum(sent for _, sent in paired) - total
    return Who(first, takers, len(consoles), consoles[0][1] if consoles else 0, total, half, unpaired, bridges)


def _when(view: fleet.View, net: network.Network, since: date, today: date) -> When | None:
    first = max(view.first, today - timedelta(days=network.KEPT[network.HOUR] // network.DAY - 1))
    if first > view.last:
        return None
    grid = [[0] * 24 for _ in range(7)]
    for at, sent in net.sent_at(network.HOUR, _midnight(first), _midnight(view.last + _DAY)).items():
        there = time.localtime(at)
        grid[there.tm_wday][there.tm_hour] += sent
    whole = sum(map(sum, grid))
    if not whole:
        return None
    by_hour = [sum(day[h] for day in grid) for h in range(24)]
    spans = [sum(by_hour[(h + n) % 24] for n in range(SPAN)) for h in range(24)]
    start = max(range(24), key=lambda h: spans[h])
    by_day = [sum(day) for day in grid]
    busiest = max(range(7), key=lambda d: by_day[d])
    cells = [[sum(day[h : h + PART]) for h in range(0, 24, PART)] for day in grid]
    peak = max(map(max, cells))
    return When(
        first=first,
        cells=cells,
        shades=[[-(-SHADES * cell // peak) for cell in day] for day in cells],
        # As much at any hour would be a sixth of it in four hours, and a seventh in a day
        hours=(start, (start + SPAN) % 24) if spans[start] * 3 >= whole else None,
        share=spans[start] / whole,
        # A day of the week stands out over some weeks, not over one
        weekday=busiest if (view.last - max(first, since)).days >= 13 and by_day[busiest] * 5 >= whole else None,
    )


def _where(view: fleet.View, net: network.Network) -> Where | None:
    since, until = _midnight(view.first), _midnight(view.last + _DAY)
    places = Counter[str]()
    unnamed = False
    for key, sent in net.sent_by("net", since, until).items():
        name = net.names.of(key)
        places[name] += sent
        unnamed = unnamed or bool(key and sent and name == key)
    rows = [(name, sent) for name, sent in places.most_common() if sent]
    if not rows:
        return None
    # One more than the lines there is room for takes the place of "1 other"
    shown = rows if len(rows) <= SHOWN + 1 else rows[:SHOWN]
    sources = [(name, sent) for name, sent in net.sent_by("source", since, until).most_common(SHOWN) if sent]
    return Where(shown, len(rows) - len(shown), unnamed, sources, sum(places.values()))


def _missing(runtime: Runtime, units: Sequence[fleet.Unit], shelf: Shelf) -> list[Lack]:
    """As it is now, whatever the period: what people wait for is not a thing of the past."""
    titles = runtime.browser.catalog().titles
    held = Counter(id_ for unit in units for id_ in unit.titles or ())
    out = []

    def first(ids: Sequence[str], name: Callable[[str], str | None]) -> list[tuple[str, str]]:
        ordered = sorted(((-held[id_], name(id_) or "", id_) for id_ in ids), key=lambda one: (one[0], one[1], one[2]))
        return [(id_, called) for _, called, id_ in ordered if called and called != id_][:NAMED]

    store = runtime.asks
    bridges = runtime.shares.accounts()  # what another bridge would like, nobody here misses
    here = [r for r in store.requests() if r.status == OPEN and r.user not in bridges] if store is not None else []
    asked = gather(here)
    if asked:
        asked.sort(key=lambda ask: (-len(ask.people), ask.first))
        names = [(ask.title_id, shelf.title(ask.title_id) or ask.name or "") for ask in asked]
        out.append(Lack("asked", len(asked), [one for one in names if one[1]][:NAMED]))
    if newer := [id_ for id_, title in titles.items() if title.update_exists]:
        out.append(Lack("newer", len(newer), first(newer, lambda id_: titles[id_].name)))
    # Until the library is read, every game would be missing
    if titles and (absent := [id_ for id_ in held if id_ not in titles]):
        out.append(Lack("absent", len(absent), first(absent, shelf.title)))
    counts = fleet.census(units)
    late, current = counts.get(("games", "late", ""), 0), counts.get(("games", "current", ""), 0)
    if late:
        out.append(Lack("late", late, of=late + current))
    return out


def answer(
    view: fleet.View,
    runtime: Runtime,
    units: Sequence[fleet.Unit],
    shelf: Shelf,
    *,
    named: Callable[[str], tuple[str, str] | None],
    today: date,
) -> Answers:
    """`named`: the name of a paired device and its account. `units`: the consoles whose user agreed to be counted.
    Reads files: not for the loop."""
    net = runtime.network
    began = net.began() if net is not None else None
    since = datetime.fromtimestamp(began, UTC).date() if began is not None else None
    length = (view.last - view.first).days + 1
    out = Answers(view, since, weekly=length > fleet.DAILY)
    if net is not None and since is not None:
        days = net.sent_at(network.DAY, _midnight(view.first), _midnight(view.last + _DAY))
        out.sent, out.bars = sum(days.values()), _bars(view, days, 7 if out.weekly else 1)
        out.top = scale(max((bar.sent or 0 for bar in out.bars), default=0))
        start, end = view.before
        if since < start:  # its own first day may be a part of one
            earlier = net.sent_at(network.DAY, _midnight(start), _midnight(end + _DAY))
            out.before = sum(earlier.values())
        out.when, out.where = _when(view, net, since, today), _where(view, net)
    out.who = _who(view, runtime, named, today)
    start_at, end_at = view.window
    out.what, out.sharing = home.most_taken(units, shelf, end_at, start_at, SHOWN)
    out.missing = _missing(runtime, units, shelf)
    return out
