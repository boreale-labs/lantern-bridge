# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The top of the home page, and of a person's own (``/account``): its title, which is the answer to "does it work?",
and the drawing under it, which shows what goes on. A cover on the bridge is a download, as far along as it is; a lit
house is a console that is there; the library and the lamps go dark when a source does not answer. All of it is said in
words on the page too.

Where things stand is here, in the units of the drawing (``templates/_place.html``); its colours are in ``app.css``.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from lantern.server.accounts import parse_time

from lantern_bridge.admin.attention import BAD, WAIT, Item
from lantern_bridge.traffic import ONLINE

if TYPE_CHECKING:
    from lantern.server.accounts import Device

    from lantern_bridge.catalog import TitleInfo
    from lantern_bridge.history import History
    from lantern_bridge.traffic import Client, Crossing

SHOWN = 3  # covers on the bridge, and houses on the shore
LONG = 20  # characters of a title past which a phone needs a second line for it


@dataclass(frozen=True, slots=True)
class Look:
    """One of the two drawings: `wide` for a large screen, `narrow` for a phone."""

    name: str
    box: tuple[int, int, int, int]  # x, y, width, height
    left: int  # the bridge, from one shore
    right: int  # to the other
    bays: int  # a lamp at the foot of each hanger, between two bays
    size: int  # how wide a cover is
    room: int  # from the middle of one to the next, at least: their shares are read under them
    library: int  # the middle of the library, and of each house
    houses: tuple[int, int, int]

    @property
    def lamps(self) -> list[float]:
        return [round(self.left + (self.right - self.left) / self.bays * k, 1) for k in range(1, self.bays)]


WIDE = Look("wide", (151, 286, 1269, 290), 392, 948, 12, 52, 66, 270, (1046, 1163, 1275))
NARROW = Look("narrow", (424, 356, 591, 180), 528, 836, 8, 41, 60, 466, (892, 936, 980))
LOOKS = (WIDE, NARROW)


@dataclass(frozen=True, slots=True)
class Load:
    """A game on its way. `id` and `name` are empty when the bridge does not know which file it is."""

    key: str
    id: str
    name: str
    to: str  # the console, empty for who may not know it
    share: float  # 0 to 1


@dataclass(frozen=True, slots=True)
class House:
    name: str  # empty for who may not know it
    lit: bool
    last: datetime | None


@dataclass(frozen=True, slots=True)
class Opening:
    mood: str  # fine, look, down, broken (something else than a source fails) or new (no source yet)
    dark: bool = False  # a source does not answer, or there is none: the library and the lamps are out
    source: str = ""  # the one that is down, when it is the only one
    cause: Item | None = None  # what the title is about, when it is not a source that is down
    since: float | None = None
    here: int = 0  # the games that can still be taken
    games: int = 0
    loads: Sequence[Load] = ()
    more: int = 0  # downloads the bridge has no room for
    consoles: int = 0  # how many consoles download
    left: float | None = None  # seconds, when it can be told
    houses: Sequence[House] = ()

    @property
    def lasts(self) -> float:
        """For how long the source has not answered."""
        return max(0.0, time.time() - (self.since or time.time()))

    @property
    def lit(self) -> float:
        """How far the lamps are lit: behind the first of the covers, all along when nothing crosses."""
        return 0.0 if self.dark else max((load.share for load in self.loads), default=1.0)


#: The same bridge with nothing on it, its windows lit: the drawing of the pages one signs in on, which says nothing of
#: how this bridge is.
STILL = Opening("fine", houses=(House("", True, None),) * SHOWN)


def looks(loads: Sequence[Load] = ()) -> list[tuple[Look, list[float]]]:
    """The two drawings, each with where its covers stand."""
    return [(look, places([load.share for load in loads], look)) for look in LOOKS]


def places(shares: Iterable[float], look: Look) -> list[float]:
    """Where the covers stand: each at its share of the way, two that would overlap side by side."""
    order = sorted(enumerate(shares), key=lambda one: one[1])
    at = [look.left + (look.right - look.left) * min(max(share, 0.0), 1.0) for _, share in order]
    for k in range(1, len(at)):
        at[k] = max(at[k], at[k - 1] + look.room)
    if at:
        at[-1] = min(at[-1], look.right)
    for k in range(len(at) - 2, -1, -1):
        at[k] = min(at[k], at[k + 1] - look.room)
    out = [0.0] * len(at)
    for (index, _), x in zip(order, at, strict=True):
        out[index] = round(x, 1)
    return out


def short(name: str, room: int) -> str:
    return name if len(name) <= room else name[: room - 1].rstrip() + "…"


def houses(
    devices: Sequence[Device], clients: Iterable[Client], busy: Iterable[str], named: bool, now: float | None = None
) -> list[House]:
    """The consoles seen last, in an order that does not change with who came last."""
    now = time.time() if now is None else now
    seen, busy = {c.key: c.last for c in clients}, set(busy)
    found: list[tuple[float, Device]] = []
    for device in devices:
        key, used = f"device:{device.id}", parse_time(device.last_used)
        last = max(seen.get(key, 0.0), used.timestamp() if used is not None else 0.0)
        found.append((now if key in busy else last, device))
    found.sort(key=lambda one: (-one[0], one[1].id))
    kept = sorted(found[:SHOWN], key=lambda one: (one[1].device.casefold(), one[1].id))
    return [
        House(device.device if named else "", now - last < ONLINE, datetime.fromtimestamp(last, UTC) if last else None)
        for last, device in kept
    ]


#: What the journal says when a source stops answering, or gets slow, and when that is over.
_TURNS = {"source_down": "source_up", "source_degraded": "source_recovered"}


def down_since(history: History, source: str, kind: str = "source_down") -> float | None:
    """When a source stopped answering, or got slow: the first time it was noted since it last came back."""
    since = None
    for event in history.about(source, (kind, _TURNS[kind])):  # the newest first
        if event.kind != kind:
            break
        since = event.ts
    return since


def time_left(crossings: Sequence[Crossing], rate: float) -> float | None:
    """How long the files on their way still need at this rate."""
    left = sum(max(c.size - c.sent, 0) for c in crossings)
    return left / rate if rate > 0 and left else None


def reachable(titles: Mapping[str, TitleInfo], down: Iterable[str]) -> tuple[int, int]:
    """How many games have a file outside of these sources, and how many there are."""
    gone = set(down)
    served = [{f.source for f in title.files if f.sha256} for title in titles.values()]
    served = [sources for sources in served if sources]
    return sum(1 for sources in served if sources - gone), len(served)


def mood(
    items: Sequence[Item], sources: Sequence[str], down: Sequence[str], *, games: bool = True
) -> tuple[str, Item | None]:
    """What the title says, and the line of the list it is about. `games`: a bridge without them has no source to
    give."""
    if games and not sources:
        return "new", None
    worst = next((i for i in items if i.level == BAD), None)
    if worst is not None:
        failing = next((i for i in items if i.level == BAD and i.scan in down), None) if down else None
        return ("down", failing) if failing is not None else ("broken", worst)
    look = next((i for i in items if i.level == WAIT), None)
    return ("look", look) if look is not None else ("fine", None)
