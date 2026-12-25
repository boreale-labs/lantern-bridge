# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the page of the network shows: the measurements of `lantern_bridge.network`, ready to be drawn.

The last minutes are read from the memory each time. What is read from the file is kept for `KEPT` seconds, so that a
page that follows the bridge every second, on several screens, does not add the same day up each time.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from lantern.server.telemetry import TelemetryRecords

from lantern_bridge import speeds
from lantern_bridge.config import LIMIT_HOURS, Config
from lantern_bridge.network import DAY, HOUR, TIGHT, Names, Network, Now, Span, network_of
from lantern_bridge.pacing import Held
from lantern_bridge.traffic import Traffic

KEPT = 20.0
#: The periods of the page: its name in the address -> how long a bar is, in seconds, and how many there are.
PERIODS = {"day": (900, 96), "week": (HOUR, 168), "quarter": (DAY, 90)}
MOST = 10  # networks, and sources, listed
UNNAMED, EMPTY = 30, 3  # lines of the page that names the networks: those seen without a name, and empty ones
#: Which place of the way each verdict points at, from the shops to the consoles.
PLACES = {
    "limit": "bridge",
    "cold": "shop",
    "shop": "shop",
    "disk": "disk",
    "bridge": "bridge",
    "decide": "bridge",
    "line": "line",
    "shared": "line",
    "console": "consoles",
    "consoles": "consoles",
}


@dataclass(frozen=True, slots=True)
class Bar:
    at: int
    span: Span | None  # None: the bridge was not running
    rate: float = 0.0
    tight: bool = False  # something held the downloads back most of the time something was sent


@dataclass(frozen=True, slots=True)
class Past:
    bars: list[Bar]
    peak: float  # the highest bar, bytes a second
    whole: Span
    held: list[tuple[str, int]]  # what held the downloads back, and for how many seconds, the longest first
    sources: list[tuple[str, Span]]
    networks: list[tuple[str, Span]]  # by name, for those that have one
    names: Names  # those of `networks`
    took: dict[str, tuple[int, float]]  # console -> bytes over 24 hours, seconds of download

    @property
    def errors(self) -> int:
        return self.whole.refused + self.whole.source + self.whole.server

    @property
    def folders(self) -> int:
        return self.whole.sent - self.whole.remote

    @property
    def kept(self) -> int:
        """Of the shops' games, what did not have to be read there this time."""
        return max(0, self.whole.remote - self.whole.read)

    @property
    def fetched(self) -> int:
        return self.whole.remote - self.kept


@dataclass(frozen=True, slots=True)
class Console:
    id: str
    name: str
    account: str
    net: str
    now: float  # bytes a second over the last minutes; 0 when it takes nothing
    usual: float | None
    sent: int  # over 24 hours
    held: str = ""  # what holds it back now, one of pacing.CAUSES


@dataclass(frozen=True, slots=True)
class Row:
    """A range of addresses on the page that names them."""

    range: str
    name: str = ""
    sent: int = 0
    seen: bool = False  # the consoles came from it: its addresses are not to be typed


def naming(network: Network, names: Mapping[str, str], typed: Mapping[str, str] | None, now: float) -> list[Row]:
    """The ranges with a name, the networks without one that the consoles downloaded the most from in 90 days, and a few
    empty lines. `typed`: a form that was refused, whose lines come back as they were. Reads the file."""
    spans = network.by_key("net", DAY, now - 90 * DAY)
    known = Names(names)
    if typed is not None and "range-0" in typed:
        count = sum(key.startswith("range-") for key in typed)
        lines = [(typed.get(f"range-{n}", ""), typed.get(f"name-{n}", "")) for n in range(count)]
        return [Row(at, name, spans[at].sent if at in spans else 0, at in spans) for at, name in lines]
    within: dict[str, int] = {}
    for key, span in spans.items():
        if (wide := known.range_of(key)) is not None:
            within[wide] = within.get(wide, 0) + span.sent
    by_name = sorted(names.items(), key=lambda one: (one[1].casefold(), one[0]))
    others = sorted((key for key in spans if key and known.range_of(key) is None), key=lambda key: -spans[key].sent)
    return [
        *(Row(at, name, within.get(at, 0)) for at, name in by_name),
        *(Row(key, "", spans[key].sent, True) for key in others[:UNNAMED]),
        *(Row("") for _ in range(EMPTY)),
    ]


def most(spans: dict[str, Span]) -> list[tuple[str, Span]]:
    rows = [(key, span) for key, span in spans.items() if span.sent or span.source]
    return sorted(rows, key=lambda row: -row[1].sent)[:MOST]


def read(network: Network, period: str, now: float) -> Past:
    """Reads the file: not for the loop."""
    step, count = PERIODS[period]
    bars, whole = [], Span()
    for at, span in network.bars(step, count, now):
        if span is None:
            bars.append(Bar(at, None))
            continue
        whole.add(span)
        active = sum(minutes for state, minutes in span.states.items() if state != "quiet")
        bars.append(Bar(at, span, span.rate, bool(active) and span.tight * 2 >= active))
    since, by = bars[0].at, DAY if period == "quarter" else HOUR
    return Past(
        bars=bars,
        peak=max(bar.rate for bar in bars),
        whole=whole,
        held=sorted(((s, m * 60) for s, m in whole.states.items() if s in TIGHT), key=lambda row: -row[1]),
        sources=most(network.by_key("source", by, since)),
        networks=most(network.by_key("net", by, since, network.names.of)),
        names=network.names,
        took=network.consoles(now - DAY),
    )


class Reader:
    """The past of each period, read again once it is `KEPT` seconds old."""

    def __init__(self) -> None:
        self._lock = threading.Lock()  # held while it is read: the second page waits, and reads nothing
        self._past: dict[str, tuple[float, Network, Past]] = {}

    def past(self, network: Network, period: str) -> Past:
        with self._lock:
            found = self._past.get(period)
            same = found is not None and found[1] is network and found[2].names is network.names
            if found is None or not same or time.monotonic() - found[0] >= KEPT:
                found = self._past[period] = (time.monotonic(), network, read(network, period, time.time()))
            return found[2]


def told(reader: speeds.Reader, records: TelemetryRecords, network: Network, traffic: Traffic) -> speeds.Fleet:
    """What the consoles say of their downloads, all together. Reads files: not for the loop."""
    names = network.names

    def place(device_id: str) -> str:
        seen = traffic.clients.get(f"device:{device_id}")
        return names.of(network_of(seen.address)) if seen is not None else ""

    def line_full() -> bool:
        whole = Span()
        for _, span in network.bars(DAY, speeds.DAYS, time.time()):
            if span is not None:
                whole.add(span)
        return speeds.often_full(whole.states)

    return reader.fleet(records, (names,), place, line_full)


def limits(config: Config, typed: Mapping[str, str] | None) -> dict[str, Any]:
    """The lines of the page of the limits: the stretches of the day, then one or two empty ones, and the places that
    have a name. `typed`: a form that was refused, whose lines come back as they were."""
    hours = [(one["start"], one["end"], str(one["mbps"])) for one in config.limits.hours]
    places = {name: str(config.limits.places.get(name, "")) for name in sorted(set(config.networks.values()))}
    if typed is not None:
        count = min(LIMIT_HOURS, sum(key.startswith("hours-") for key in typed))
        hours = [
            (typed.get(f"start-{n}", ""), typed.get(f"end-{n}", ""), typed.get(f"hours-{n}", "")) for n in range(count)
        ]
        said = {typed.get(f"place-{n}", ""): typed.get(f"places-{n}", "") for n in range(len(places))}
        places = {name: said.get(name, mbps) for name, mbps in places.items()}
    else:
        hours += [("", "", "")] * min(2 if not hours else 1, LIMIT_HOURS - len(hours))
    return {"hours": hours, "places": list(places.items())}


def consoles(
    network: Network,
    now: Now,
    past: Past,
    named: Callable[[str], tuple[str, str] | None],
    held: Mapping[str, Held],
) -> list[Console]:
    """Each paired console that took something in the last 24 hours. `named`: the name of a device and its account."""
    taking = {one.key: one for one in now.consoles}
    rows = []
    for key in past.took.keys() | taking.keys():
        device = key.removeprefix("device:")
        who = named(device)
        if who is None:  # not paired any more
            continue
        here, usual = taking.get(key), network.usual(key)
        sent, _ = past.took.get(key, (0, 0.0))
        rows.append(
            Console(
                id=device,
                name=who[0],
                account=who[1],
                net=here.net if here else "",
                now=here.rate if here and now.sending else 0.0,
                usual=usual.rate if usual else None,
                sent=max(sent, here.sent if here else 0),
                held=held[key].by if key in held else "",
            )
        )
    return rows
