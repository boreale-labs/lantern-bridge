# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""How fast the consoles download from here, as they measured it, and what slows them: the section ``transfers`` of the
telemetry (Lantern spec § 5.10), for those whose user agreed to it.

The bridge sees what leaves (network.py), and not what a console does with it. The console knows whether it waited for
bytes, for its own processor or for its card. `Speed` is one console, for its person and for who may see its sheet:
`Speed.key` is what slows it, a word of `FINDINGS`. `Fleet` is all of them that agreed to be counted, one vote each
however much they download, and sets what a console alone cannot know beside it: how the others of its place do, and
how often the line of the bridge was full.

**Few answers are few answers.** Nothing is concluded from fewer than `ENOUGH` downloads of a console, nor of fewer
than `CROWD` consoles, and no figure is given of fewer: it would be that of somebody. A console that says nothing is
only not counted: whether its user refused is not told.

No history of a console holds it (L-5.10-64). What stays is a count of each week (`weekly`): how many consoles each
thing slowed, of `CROWD` at least, without a console, an account, a place or a day (L-5.10-40), in statistics.sqlite3.
"""

from __future__ import annotations

import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Protocol

from lantern.models import TelemetryTransferGroup, TelemetryTransfers
from lantern.server.telemetry import TelemetryRecords
from lantern.telemetry import week_start
from lantern.transfers import WEEKS

SECTION = "transfers"
#: Downloads of a console, and consoles, under which nothing is concluded.
ENOUGH, CROWD = 3, 3
#: Bytes a second. What a console usually takes by Wi-Fi and by cable, and what a link of 100 Mb/s gives: published
#: figures (docs/network.md), and the bounds Pulka uses on the console, so that both say the same.
USUAL_WIFI, USUAL_WIFI_2, USUAL_WIRED = 6_000_000, 20_000_000, 20_000_000
HUNDRED = (9_500_000, 12_000_000)
WEAK_BARS = 1
#: How far back what a console says still counts, and the line of the bridge is looked at.
DAYS = 7 * WEEKS
#: The part of the minutes with downloads the line was full for, over the same weeks, for it to be the likely cause.
OFTEN = 0.25
KEPT = 20.0  # seconds what was read of all the consoles is shown again
NAMED = 5  # consoles named beside a cause

#: What slows a console, in the words its own app uses.
FINDINGS = {
    "none": "No download long enough to be measured in these weeks.",
    "early": "Too few downloads so far to say what slows them.",
    "nothing": "Nothing slows the downloads more than the rest.",
    "usual": "About the usual speed of this console over Wi-Fi.",
    "usual_wired": "About the usual speed of this console by cable.",
    "signal": "Probably slowed by the Wi-Fi: the signal is weak.",
    "wifi": "Slowed by the network or the server: the console cannot tell which.",
    "wired": "Slowed by the network or the server: the console cannot tell which.",
    "network": "Slowed by the network or the server: the console cannot tell which.",
    "hundred": "Slowed by the cable link, which seems limited to 100 Mb/s.",
    "limited": "Slowed by this server, which limits the speed.",
    "busy": "Slowed by this server, which is sending to others too.",
    "cold": "Slowed by this server, which fetches the games from a slower place first.",
    "processing": "Slowed by the console, which decompresses and verifies the games.",
    "card": "Slowed by the writing to the SD card.",
    "internal": "Slowed by the writing to the internal memory.",
    "storage": "Slowed by the writing to its storage.",
}
#: The one step that may help, when there is one.
ADVICE = {
    "usual": "A network cable can go faster.",
    "signal": "Move the console closer to the router.",
    "wifi": "If the router has a 5 GHz network, try it: it is often faster.",
    "hundred": "Look at the adapter, the cable and the router: one of them may stop at 100 Mb/s.",
    "busy": "It goes faster when fewer are downloading.",
    "cold": "The next download of the same game may go faster.",
    "processing": "If the app can speed up the processor while it installs, turn that on.",
    "card": "An old or worn card is often the cause.",
}
#: Whose side each cause is on, for the operator. `way`: somewhere between the bridge and the console.
SIDES = {
    "signal": "console",
    "own": "console",
    "hundred": "console",
    "processing": "console",
    "card": "console",
    "internal": "console",
    "storage": "console",
    "place": "place",
    "way": "way",
    "line": "bridge",
    "limited": "bridge",
    "busy": "bridge",
    "cold": "bridge",
}
_WAITED = ("wifi", "wired", "network")  # waiting for bytes, and nobody said why


def _cause(cause: str, group: TelemetryTransferGroup, switch2: bool) -> str:
    """What a cause of the document means for downloads of this link and storage."""
    if cause == "storage":
        return group.storage if group.storage in ("card", "internal") else "storage"
    if cause != "network":
        return cause
    if group.link == "wifi":
        if group.bars is not None and group.bars <= WEAK_BARS:
            return "signal"
        return "usual" if group.rate >= (USUAL_WIFI_2 if switch2 else USUAL_WIFI) else "wifi"
    if group.link == "wired":
        if HUNDRED[0] <= group.rate <= HUNDRED[1]:
            return "hundred"
        return "usual_wired" if group.rate >= USUAL_WIRED else "wired"
    return "network"


@dataclass(frozen=True, slots=True)
class Speed:
    """What one console measured over a few weeks."""

    groups: tuple[TelemetryTransferGroup, ...]  # by link and storage, the most downloads first
    first: date | None  # the Mondays of the first and of the last week it covers
    last: date | None
    key: str  # one of FINDINGS
    switch2: bool = False

    @property
    def downloads(self) -> int:
        return sum(group.downloads for group in self.groups)

    @property
    def main(self) -> TelemetryTransferGroup:
        return self.groups[0]

    @property
    def until(self) -> date | None:
        """The last day it covers: today at most, the week may be under way."""
        return min(self.last + timedelta(days=6), datetime.now(UTC).date()) if self.last is not None else None

    @property
    def says(self) -> bool:
        """Whether there is enough to conclude from."""
        return self.key not in ("none", "early")

    @property
    def finding(self) -> str:
        return FINDINGS[self.key]

    @property
    def advice(self) -> str | None:
        # On a Switch 2 a cable is hardly faster than a good Wi-Fi, and only microSD Express cards hold its games
        return None if self.switch2 and self.key in ("usual", "card") else ADVICE.get(self.key)

    def fresh(self, today: date) -> bool:
        """Whether some of its weeks are among the last ones: a silent console says nothing of now."""
        return self.last is not None and self.last > today - timedelta(days=DAYS)


def read(section: TelemetryTransfers, model: str | None) -> Speed:
    """`model`: the console's, as the section ``system`` says it, when it is shared."""
    switch2 = model == "switch-2"
    groups = tuple(sorted(section.groups, key=lambda group: -group.downloads))
    total, causes = sum(group.downloads for group in groups), Counter[str]()
    for group in groups:
        for cause, count in group.slowed_by.items():
            causes[_cause(cause, group, switch2)] += count
    top, count = causes.most_common(1)[0] if causes else ("nothing", total)
    key = "none" if not total else "early" if total < ENOUGH else top if count * 2 > total else "nothing"
    return Speed(groups, week_start(section.first_week), week_start(section.last_week), key, switch2)


# -- all of them, for the operator ---------------------------------------------------


@dataclass(frozen=True, slots=True)
class Told:
    """A console that shares its speeds. `place`: the name of the network it was last seen on, empty when it is not
    known; `name` and `page` only when its user agreed to be seen."""

    speed: Speed
    place: str = ""
    name: str | None = None
    page: str | None = None


@dataclass(frozen=True, slots=True)
class Cause:
    key: str  # one of SIDES
    count: int
    place: str = ""  # for `place`
    named: tuple[tuple[str, str], ...] = ()  # name and page of the first of them, those who agreed to be seen

    @property
    def others(self) -> int:
        return self.count - len(self.named)


@dataclass(frozen=True, slots=True)
class Middle:
    """The usual speed of some consoles: that of the one in the middle."""

    what: str  # "wifi", "wired", or "place"
    name: str
    consoles: int
    rate: int


@dataclass(frozen=True, slots=True)
class Fleet:
    sharing: int = 0
    judged: int = 0  # those that say enough
    sides: Mapping[str, int] = field(default_factory=dict)  # `console`, `place`, `way`, `bridge`, `fine`
    causes: Sequence[Cause] = ()  # the most consoles first
    speeds: Sequence[Middle] = ()

    @property
    def enough(self) -> bool:
        return self.judged >= CROWD

    @property
    def verdict(self) -> str:
        """`few`, `fine`, one of the sides, or `mixed`."""
        if not self.enough:
            return "few"
        slowed = {side: count for side, count in self.sides.items() if side != "fine" and count}
        total = sum(slowed.values())
        if total * 2 <= self.judged:
            return "fine"
        side = max(slowed, key=lambda one: slowed[one])
        return side if slowed[side] * 2 > total else "mixed"

    @property
    def place(self) -> str:
        """The one place the verdict is about; empty when there are several."""
        places = {cause.place for cause in self.causes if cause.key == "place"}
        return next(iter(places)) if len(places) == 1 else ""


def _middle(what: str, name: str, rates: Sequence[int]) -> Middle:
    return Middle(what, name, len(rates), sorted(rates)[(len(rates) - 1) // 2])


def add_up(told: Sequence[Told], *, line_full: bool) -> Fleet:
    """`line_full`: whether the line of the bridge was often full over these weeks."""
    judged = [one for one in told if one.speed.says]
    by_place: dict[str, list[Told]] = {}
    for one in judged:
        if one.place:
            by_place.setdefault(one.place, []).append(one)
    crowds = {place: some for place, some in by_place.items() if len(some) >= CROWD}
    slow = {place for place, some in crowds.items() if sum(o.speed.key in _WAITED for o in some) * 2 > len(some)}

    def cause(one: Told) -> tuple[str, str]:
        key = one.speed.key
        if key not in _WAITED:
            return key, ""
        if one.place in slow and (not line_full or set(crowds) - slow):  # the other places do well: it is this one
            return "place", one.place
        if line_full:
            return "line", ""
        if key == "wifi" and one.place in crowds:  # its neighbours do not wait for the network
            return "own", ""
        return "way", ""

    found: dict[tuple[str, str], list[Told]] = {}
    for one in judged:
        found.setdefault(cause(one), []).append(one)
    sides: Counter[str] = Counter()
    causes = []
    for (key, place), some in found.items():
        side = SIDES.get(key, "fine")
        sides[side] += len(some)
        if side != "fine":
            seen = sorted((one.name, one.page) for one in some if one.name and one.page)
            causes.append(Cause(key, len(some), place, tuple(seen[:NAMED])))
    speeds = [
        _middle(link, "", rates)
        for link in ("wifi", "wired")
        if len(rates := [one.speed.main.rate for one in judged if one.speed.main.link == link]) >= CROWD
    ]
    speeds += [_middle("place", place, [one.speed.main.rate for one in crowds[place]]) for place in sorted(crowds)]
    return Fleet(len(told), len(judged), dict(sides), sorted(causes, key=lambda c: (-c.count, c.key, c.place)), speeds)


class Reader:
    """What all the consoles say, read again after `KEPT` seconds, or at once when somebody erased theirs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held: tuple[float, tuple[object, ...], Fleet] | None = None

    def fleet(
        self,
        records: TelemetryRecords,
        of: tuple[object, ...],
        place: Callable[[str], str],
        line_full: Callable[[], bool],
    ) -> Fleet:
        """Not for the loop. `place`: the name of the network a device was last seen on; `of`: what else, once
        changed, makes it be read again. `line_full`: whether the line was often full, asked only when it is read."""
        from lantern_bridge.telemetry import BridgeTelemetry, gathered  # here: that module reads this one

        store = records.store
        records.settle()  # what is too old, or was sent by a device that is gone, goes before anything is shown
        mark = (records, store.erased if isinstance(store, BridgeTelemetry) else 0, records.settings, *of)
        with self._lock:
            if self._held is not None and self._held[1] == mark and time.monotonic() - self._held[0] < KEPT:
                return self._held[2]
            told, today = [], datetime.now(UTC).date()
            for some in gathered(records, "statistics"):
                entry, section = next(((e, d.transfers) for e, d in some if d.transfers is not None), (None, None))
                if entry is None or section is None:
                    continue
                model = next((d.system.model for _, d in some if d.system is not None), None)
                speed, seen = read(section, model), "view" in entry.uses
                if speed.fresh(today):
                    page = f"/admin/devices/{entry.device_id}?console={entry.console}"
                    shown = (f"{entry.device} ({entry.user})", page) if seen else (None, None)
                    told.append(Told(speed, place(entry.device_id), *shown))
            fleet = add_up(told, line_full=line_full())
            self._held = time.monotonic(), mark, fleet
            return fleet


# -- week by week --------------------------------------------------------------------

WEEKS_SHOWN = 26
_HOUR = 3600.0


class Kept(Protocol):
    """Where the weeks are counted: fleet.Counts."""

    def write_slowed(self, week: date, causes: Mapping[str, int]) -> None: ...

    def slowed(self, first: date) -> dict[date, dict[str, int]]: ...


@dataclass(frozen=True, slots=True)
class Week:
    """What slowed the consoles over the four weeks that end with this one; `causes` is empty when too few said it."""

    monday: date
    causes: Mapping[str, int]  # by one of SIDES, or `fine`

    @property
    def consoles(self) -> int:
        return sum(self.causes.values())

    @property
    def sides(self) -> dict[str, int]:
        found: Counter[str] = Counter()
        for cause, count in self.causes.items():
            found[SIDES.get(cause, "fine")] += count
        return dict(found)

    @property
    def main(self) -> tuple[str, int] | None:
        """What slowed the most of them."""
        slowed = {cause: count for cause, count in self.causes.items() if cause in SIDES}
        return max(slowed.items(), key=lambda one: one[1]) if slowed else None


def this_week() -> date:
    today = datetime.now(UTC).date()
    return today - timedelta(days=today.weekday())


def counted(fleet: Fleet) -> dict[str, int]:
    """What is kept of them all: nothing under `CROWD` consoles, and never the name of a place."""
    if not fleet.enough:
        return {}
    causes: Counter[str] = Counter({"fine": fleet.sides.get("fine", 0)})
    for cause in fleet.causes:
        causes[cause.key] += cause.count
    return {cause: count for cause, count in causes.items() if count}


def weekly(records: TelemetryRecords, counts: Kept, fleet: Callable[[], Fleet]) -> Callable[[], None]:
    """What counts the week under way again, once an hour, while the bridge asks for the speeds."""
    last: float | None = None

    def count() -> None:
        nonlocal last
        settings = records.settings
        if SECTION not in settings.sections or "statistics" not in settings.uses:
            return
        if last is None or time.monotonic() - last >= _HOUR:
            last = time.monotonic()
            counts.write_slowed(this_week(), counted(fleet()))

    return count


def weeks(counts: Kept) -> list[Week]:
    """The last ones, the oldest first and none left out, from the first one counted; empty until there are two."""
    monday = this_week()
    found = counts.slowed(monday - timedelta(weeks=WEEKS_SHOWN - 1))
    if len(found) < 2:
        return []
    span = (monday - min(found)).days // 7
    days = [monday - timedelta(weeks=back) for back in range(span, -1, -1)]
    return [Week(day, found.get(day, {})) for day in days]


def often_full(states: Mapping[str, int]) -> bool:
    """Whether the line was full for a good part of the minutes something was sent (`Span.states`)."""
    active = sum(minutes for state, minutes in states.items() if state != "quiet")
    return active > 0 and states.get("line", 0) >= OFTEN * active
