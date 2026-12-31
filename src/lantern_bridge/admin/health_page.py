# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The page *Health*: what is wrong now, since when, what to do about it, and what the journal and the logs say of the
same moment, so that nobody has to go through three pages to put them side by side.

What is wrong is the list of the home page (``attention.py``) without what only informs; the services under it are those
the accounts read (``service_status.py``). Nothing here is found out twice.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from lantern_bridge.admin import words
from lantern_bridge.admin.attention import INFO, Item
from lantern_bridge.admin.opening import down_since
from lantern_bridge.admin.permissions import may
from lantern_bridge.problems import ProblemsOff

if TYPE_CHECKING:
    from lantern_bridge.history import Event
    from lantern_bridge.logs import Line, LogRing
    from lantern_bridge.runtime import Runtime
    from lantern_bridge.service_status import Snapshot

#: How long before and after it began a trouble is explained by what else happened.
BEFORE, AFTER = 300.0, 600.0
MOST = 8  # lines of one moment
#: The kinds of the journal that can explain a trouble; the others are the life of the people, or of one game.
_KINDS = tuple(
    kind
    for family, _, kinds in words.FAMILIES
    if family in ("files", "bridge")
    for kind in kinds
    if kind not in words.OF_A_TITLE
)

#: What to do about a check, by its kind: the button leads there, this says what for (English, translated by the page).
_ADVICE = {
    "down": "Check that its machine is on, and that its address has not changed.",
    "slow": "The bridge tries again by itself. If it lasts, look at its machine, or at the network up to it.",
    "disk": "Make room on this disk, or keep fewer games of the shops there.",
    "cache": "Check that the folder exists and that the bridge may write in it.",
    "inbox": "Check the two folders of the arrival folder in its settings.",
    "index": "The bridge reads the files again by itself: leave it on until it is done.",
    "mqtt": "Check that the broker is on, then its address and its login.",
    "alerts": "Check the address, then send a test from its page: the trouble is over as soon as one is taken.",
    "webhooks": "Its page says what the receiver answered, and sends a test.",
    "mail": "Check the key and the sender with the service, then send a test: what waits leaves by itself after.",
    "signin": "Check that the provider is on and that the bridge reaches it. A password still opens these pages.",
    "mirror": "Check that the machine of the mirror is on, and that this bridge can reach its address.",
    "wrong": "Look at the disk of its machine, then have it copy everything again, or refuse it.",
}


@dataclass(frozen=True, slots=True)
class Moment:
    """A line of the journal or of the logs, whichever is set."""

    at: float
    event: Event | None = None
    line: Line | None = None


@dataclass(frozen=True, slots=True)
class Trouble:
    item: Item
    since: float | None  # None when nobody noted when it began
    advice: str  # English; empty when the button says it all
    again: float | None  # when the bridge tries by itself
    source: str  # the source it is about, or empty
    moments: Sequence[Moment]

    @property
    def id(self) -> str:
        """The same from one look to the next: what is open on the page stays so."""
        return f"{self.item.key or self.item.href}-{int(self.since or 0)}"


class Around:
    """What happened around a moment, for one who may read it: the journal, and the logs that warn."""

    def __init__(self, runtime: Runtime, ring: LogRing, role: str | None) -> None:
        self._history = runtime.history if may(role, "GET", "/admin/activity") else None
        self._lines = ring.since(0, "WARNING", limit=2000) if may(role, "GET", "/admin/logs") else []
        self._sources = {source.id for source in runtime.config.sources}

    def __call__(self, at: float, source: str = "") -> list[Moment]:
        """The closest lines, in the order they came. What is about another source explains nothing here."""
        first, last = at - BEFORE, at + AFTER
        events = self._history.lines(kinds=_KINDS, since=first, until=last) if self._history is not None else []
        found = [
            Moment(event.ts, event=event)
            for _, event in events
            if not source or event.subject == source or event.subject not in self._sources
        ]
        others = tuple(f"source {other}" for other in self._sources - {source}) if source else ()
        found += [
            Moment(line.time, line=line)
            for line in self._lines
            if first <= line.time <= last and not line.message.startswith(others)
        ]
        found.sort(key=lambda one: abs(one.at - at))
        return sorted(found[:MOST], key=lambda one: one.at)


def _kind(item: Item, runtime: Runtime) -> tuple[str, str]:
    """What the check looks at, a source being down or slow, and which source."""
    kind, _, name = item.key.partition(":")
    if kind == "mirror":
        return "wrong" if item.link == "Decide" else kind, ""
    if kind != "source":
        return kind, name if kind == "scan" else ""
    seen = runtime.stats.sources.get(name)
    if seen is None or seen.reachable is None or not item.scan:  # not read yet, or its line says what to decide
        return "", name
    return "down" if not seen.reachable else "slow", name


def advice(check: str) -> str:
    """What to do about a check that is not right (English); empty when nothing is written for it."""
    return _ADVICE.get(check, "")


def troubles(runtime: Runtime, items: Sequence[Item], around: Around) -> list[Trouble]:
    """What is wrong, most urgent first. `items`: those the reader may see."""
    try:
        began = {problem.seen.key: problem.began for problem, _ in runtime.problems.going()}
    except (ProblemsOff, sqlite3.Error):
        began = {}
    out = []
    for item in items:
        if item.level == INFO:
            continue
        kind, source = _kind(item, runtime)
        since = began.get(item.key, item.at if kind in ("", "webhooks", "mirror", "wrong") else None)
        if kind in ("down", "slow"):
            since = down_since(runtime.history, source, "source_down" if kind == "down" else "source_degraded") or since
        out.append(
            Trouble(
                item,
                since,
                advice(kind),
                runtime.next_try(source) if source else None,
                source,
                around(since, source) if since is not None else (),
            )
        )
    return out


def past(board: Snapshot, around: Around) -> Mapping[float, Sequence[Moment]]:
    """What happened around each incident the page lists, by the moment it began."""
    return {
        incident.began: around(incident.began, service.source if service is not None else "")
        for incident, service in board.told()
    }
