# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Where the time of the downloads goes, and what holds the consoles back.

Each answer that sends a file is a `Flow`. It says where its time went, in six `STAGES`:

- ``wait``: for a thread, and for the loop that serves everybody. High when the bridge has too much to do;
- ``decide``: who asks, may they, which file (the signature and the database);
- ``disk``: reading a folder, or a game kept here;
- ``shop``: waiting for the bytes of a remote source;
- ``send``: handing the bytes over, which waits for the server's line, the way there and the console itself; and, when
  something on that way is full, for the other consoles (pacing.py);
- ``held``: waiting for a limit of the settings.

A console asks for a game piece by piece, and the system keeps a few megabytes on their way: the bridge is done with a
piece long before the console is. So each time is compared with how long the console was downloading (`Span.busy`), the
moments between two pieces included, and what is left of it is the way out's.

`Network` adds them up by minute, for the whole bridge (``all``), each source, each network (/24 or /64, which the
operator may name: `Names`) and each paired console, and says in one word what holds things back (`judge`). A console
is compared with its own usual speed: the best it keeps when nothing here is in its way. Nobody can tell from here
whether that is its Wi-Fi, its bus or its card.

Kept in ``network.sqlite3`` (``schema`` 1; a newer one is left alone): minutes for 48 hours, hours for 90 days, days for
400 days, the consoles for 48 hours only, and one number for each, its usual speed. A minute without a line is one the
bridge was not running; a quiet one is a line of zeros. Never a game, a file or a whole address.

Threads: the loop settles a flow once a second at most, under `_lock`, held for a moment. Everything slow (the verdict,
the file) is done by a thread of its own.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import math
import os
import sqlite3
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import astuple, dataclass, field, fields
from functools import lru_cache
from operator import attrgetter
from pathlib import Path

from starlette.concurrency import run_in_threadpool

log = logging.getLogger("lantern_bridge.network")

FILE = "network.sqlite3"
SCHEMA = 1
MINUTE, HOUR, DAY = 60, 3600, 86400
#: How long the lines of each step are kept, in seconds; those of a console go with the minutes.
KEPT = {MINUTE: 48 * HOUR, HOUR: 90 * DAY, DAY: 400 * DAY}
#: A console's usual speed is forgotten when it took nothing for that long.
USUAL_KEPT = 90 * DAY
STAGES = ("wait", "decide", "disk", "shop", "send", "held")
#: How a download ends badly: the console left, was refused, a shop did not give the file, the bridge failed.
ERRORS = ("cut", "refused", "source", "server")
#: What holds the downloads back, as `judge` says it. `fine`: nothing here; `quiet`: nothing is sent.
TIGHT = ("limit", "bridge", "cold", "shop", "disk", "decide", "line", "shared")
STATES = (*TIGHT, "console", "consoles", "fine", "quiet")
#: What holds one console back, for its own person: a limit of the settings, the others that download at the same time,
#: the network it shares, or the server (its disk, its shops, its processor).
OWN = ("limit", "others", "place", "server")

SETTLE = 1.0  # seconds between two times a flow is added up
FLUSH = 15.0  # seconds between two writes
PAUSE = 10.0  # seconds without a file on its way after which a console is not downloading any more
PROBE = 0.5  # seconds between two questions asked to see how long one waits
RECENT = 60  # minutes kept in memory, for the pages
HELD, HELD_IN = 4, 5  # a verdict is said once it held 4 of the last 5 minutes
#: Networks, or machines without a pairing, told apart in one minute; the others are counted together.
MOST = 1000

LEAST = 8 << 20  # bytes in a minute under which there is nothing to judge
BUSY_CPU, BUSY_WAIT = 0.85, 0.150  # of one core, and seconds another request waits (95 %)
CALM_CPU = 0.70
FULL = 0.85  # of the line
# Parts of the time of the downloads. Measured with tools/fleet_bench.py: a disk slower than the consoles takes all
# of it, and an SSD 1 %; the checks take 1 to 3 % by Wi-Fi, and up to a quarter
# for a few consoles faster than any Switch.
HALF, DECIDING = 0.50, 0.35
FIT, SLOW = 0.80, 0.50  # of a console's usual speed
CROWD = 3  # consoles under which a line is not said to be shared
#: What a minute needs to say something of a console: seconds of download, and bytes.
SPOKE, SPOKE_BYTES = 15.0, 8 << 20

#: Times are counted in steps of √2 from 1 ms, to about three minutes.
STEPS = 36


def step_of(seconds: float) -> int:
    return 0 if seconds <= 0.001 else min(STEPS - 1, math.ceil(2 * math.log2(seconds * 1000)))


def step_end(step: int) -> float:
    """The longest time of a step, in seconds."""
    return float(2 ** (step / 2) / 1000)


@dataclass(slots=True)
class Times:
    """How long things took, as counts by step: small, and added up without loss."""

    counts: dict[int, int] = field(default_factory=dict)
    total: float = 0.0

    def note(self, seconds: float) -> None:
        step = step_of(seconds)
        self.counts[step] = self.counts.get(step, 0) + 1
        self.total += seconds

    def add(self, other: Times) -> None:
        for step, count in other.counts.items():
            self.counts[step] = self.counts.get(step, 0) + count
        self.total += other.total

    def __len__(self) -> int:
        return sum(self.counts.values())

    def within(self, part: float) -> float | None:
        """The time this part of them (0.5, 0.95) did not go over; None when there are none."""
        left = part * len(self)
        if not self.counts:
            return None
        for step in sorted(self.counts):
            left -= self.counts[step]
            if left <= 0:
                break
        return step_end(step)

    def text(self) -> str:
        return json.dumps([self.counts, round(self.total, 4)], separators=(",", ":")) if self.counts else ""

    @classmethod
    def read(cls, text: str) -> Times:
        if not text:
            return cls()
        counts, total = json.loads(text)
        return cls({int(k): v for k, v in counts.items()}, total)


@dataclass(slots=True)
class Span:
    """What happened in a stretch of time, for one key. The names of the columns too."""

    seconds: float = 0.0  # how much of it the bridge was there
    requests: int = 0
    sent: int = 0
    busy: float = 0.0  # seconds a console was downloading; for the whole bridge, those of each added up
    peak: float = 0.0  # the most bytes a second, over a minute
    consoles: int = 0  # the most at once, over a minute
    wait: float = 0.0
    decide: float = 0.0
    disk: float = 0.0
    shop: float = 0.0
    send: float = 0.0
    cut: int = 0
    refused: int = 0
    source: int = 0
    server: int = 0
    cpu: float = 0.0  # seconds of processor
    remote: int = 0  # of `sent`, the bytes of the shops' games
    read: int = 0  # bytes read at the shops for them
    reading: float = 0.0  # seconds these reads took, one by one
    again: int = 0  # of `read`, what had been here and made room
    first: Times = field(default_factory=Times)  # until the first byte
    asked: Times = field(default_factory=Times)  # how long another request waits
    states: dict[str, int] = field(default_factory=dict)  # minutes by verdict
    held: float = 0.0  # seconds spent waiting for a limit of the settings

    def add(self, other: Span) -> None:
        for name, value in zip(_SUMS, _READ(other), strict=True):  # most are nothing: a piece says little
            if value:
                setattr(self, name, getattr(self, name) + value)
        self.peak, self.consoles = max(self.peak, other.peak), max(self.consoles, other.consoles)
        if other.first.counts:
            self.first.add(other.first)
        if other.asked.counts:
            self.asked.add(other.asked)
        for state, count in other.states.items():
            self.states[state] = self.states.get(state, 0) + count

    @property
    def spent(self) -> float:
        """The seconds of all the stages: many downloads at once make many seconds in one."""
        return self.wait + self.decide + self.disk + self.shop + self.send + self.held

    def share(self, stage: str) -> float:
        """The part of the time of the downloads; that of `send` has what the bridge does not see of the way out.

        With a processor that has time, what waits for its turn waits for those who hold the threads: measured with a
        disk of 120 MB/s, 20 downloads spend half of their time in that queue. That is time of the disk, not of the
        bridge.
        """
        whole = max(self.spent, self.busy)
        spent = whole - self.spent + self.send if stage == "send" else float(getattr(self, stage))
        threads = self.decide + self.disk + self.shop
        if threads and stage not in ("send", "held") and self.load < CALM_CPU:
            spent = 0.0 if stage == "wait" else spent * (1 + self.wait / threads)
        return spent / whole if whole else 0.0

    @property
    def rate(self) -> float:
        """Bytes a second, over the whole time."""
        return self.sent / self.seconds if self.seconds else 0.0

    @property
    def pace(self) -> float:
        """Bytes a second of a console, while it downloads."""
        return self.sent / self.busy if self.busy else 0.0

    @property
    def load(self) -> float:
        """The part of one processor core in use."""
        return self.cpu / self.seconds if self.seconds else 0.0

    @property
    def tight(self) -> int:
        """Minutes something held the downloads back."""
        return sum(count for state, count in self.states.items() if state in TIGHT)

    def row(self) -> tuple[object, ...]:
        return tuple(self._cell(getattr(self, name)) for name in COLUMNS)

    @staticmethod
    def _cell(value: object) -> object:
        if isinstance(value, Times):
            return value.text()
        if isinstance(value, dict):
            return json.dumps(value, separators=(",", ":")) if value else ""
        return round(value, 4) if isinstance(value, float) else value

    @classmethod
    def of(cls, row: Sequence[object]) -> Span:
        span = cls()
        for name, value in zip(COLUMNS, row, strict=True):
            if name in ("first", "asked"):
                setattr(span, name, Times.read(str(value)))
            elif name == "states":
                span.states = json.loads(str(value)) if value else {}
            else:
                setattr(span, name, value)
        return span


COLUMNS = tuple(f.name for f in fields(Span))
_SUMS = tuple(n for n in COLUMNS if n not in ("peak", "consoles", "first", "asked", "states"))
_READ = attrgetter(*_SUMS)
_TABLES = f"""
CREATE TABLE IF NOT EXISTS spans (step INTEGER NOT NULL, at INTEGER NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL,
    {", ".join(f'"{name}" NOT NULL' for name in COLUMNS)}, PRIMARY KEY (step, at, kind, key)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS usual (key TEXT PRIMARY KEY, rate REAL NOT NULL, minutes INTEGER NOT NULL,
    at REAL NOT NULL) WITHOUT ROWID;
"""
_NAMES = ", ".join(f'"{name}"' for name in COLUMNS)
_PUT = f"INSERT OR REPLACE INTO spans VALUES ({', '.join('?' * (4 + len(COLUMNS)))})"  # noqa: S608  (question marks)

type Key = tuple[str, str]  # (kind, key): ("all", ""), ("source", id), ("net", network), ("console", "device:<id>")
ALL: Key = ("all", "")


@dataclass(frozen=True, slots=True)
class Usual:
    """A console's usual speed, in bytes a second, and how many minutes said so."""

    rate: float
    minutes: int
    at: float


@dataclass(slots=True)
class Minute:
    at: int
    began: float  # monotonic
    cpu: float  # processor seconds of the process when it began
    spans: dict[Key, Span] = field(default_factory=dict)
    who: dict[Key, set[str]] = field(default_factory=dict)  # the machines seen, never kept
    slowed: set[str] = field(default_factory=set)  # those held back: this minute says nothing of what they can take
    state: str = "quiet"
    where: str = ""  # as in `Now`


@dataclass(frozen=True, slots=True)
class Took:
    """What a console took in a minute, for its own person (account/diary.py)."""

    sent: int
    busy: float
    held: str  # as `yours` says it


@dataclass(frozen=True, slots=True)
class Taking:
    """A console over the last minutes, for the pages."""

    key: str
    net: str  # the name of its network, or the network itself
    sent: int
    rate: float
    usual: float | None


@dataclass(frozen=True, slots=True)
class Now:
    """The last minutes, added up, and what holds the downloads back."""

    state: str  # one of STATES, or "measuring" while there are not enough minutes to say
    since: float | None  # unix time
    whole: Span
    line: int  # bytes a second, 0 when nobody said
    sending: bool
    consoles: list[Taking]
    source: str = ""  # the shop waited for the most, when `state` is "shop" or "cold"
    where: str = ""  # the one network whose consoles are slow, when `state` is "shared" and the others go well

    @property
    def full_at(self) -> int | None:
        """How many consoles like those seen here fill the line, at the usual speed of the one in the middle."""
        known = sorted(c.usual for c in self.consoles if c.usual)
        return max(1, math.ceil(self.line / known[len(known) // 2])) if known and self.line else None


@lru_cache(maxsize=4096)  # asked for each piece of a file
def network_of(address: str) -> str:
    """The network of an address, as it is kept: its /24, or its /64; empty when it is not an address."""
    try:
        ip = ipaddress.ip_address(address.partition("%")[0])
    except ValueError:
        return ""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return str(ipaddress.ip_network((ip, 24 if ip.version == 4 else 64), strict=False))


class Names:
    """What the operator calls the networks: `ranges` says the name of each range, and the narrowest one that holds a
    network wins. Only the pages say the names: the file keeps the networks, so a new name is that of the past too."""

    def __init__(self, ranges: Mapping[str, str] | None = None) -> None:
        self.ranges = dict(ranges or {})
        self._known = sorted(map(ipaddress.ip_network, self.ranges), key=lambda wide: -wide.prefixlen)
        self._found: dict[str, str | None] = {}

    @property
    def by_name(self) -> dict[str, list[str]]:
        """name -> its ranges."""
        found: dict[str, list[str]] = {}
        for wide, name in self.ranges.items():
            found.setdefault(name, []).append(wide)
        return found

    def of(self, network: str) -> str:
        """The name of a network as `network_of` writes it; the network itself when it has none."""
        wide = self.range_of(network)
        return network if wide is None else self.ranges[wide]

    def range_of(self, network: str) -> str | None:
        """The range that gives this network its name."""
        if not self._known or not network:
            return None
        if network not in self._found:
            if len(self._found) >= MOST:
                self._found.clear()
            here = ipaddress.ip_network(network).network_address
            self._found[network] = next((str(wide) for wide in self._known if here in wide), None)
        return self._found.get(network)


def fits(consoles: Mapping[str, Span], usual: Mapping[str, Usual]) -> dict[str, float]:
    """The part of its usual speed each console had, for those of which the minute says something."""
    return {
        key: span.pace / usual[key].rate
        for key, span in consoles.items()
        if key in usual and spoke(span) and usual[key].rate
    }


def crowded(parts: Mapping[str, float], nets: Mapping[str, str]) -> set[str]:
    """The networks where half of the consoles or more are slow together. `nets`: console -> its network."""
    by: dict[str, list[float]] = {}
    for key, part in parts.items():
        if net := nets.get(key):
            by.setdefault(net, []).append(part)
    return {net for net, of in by.items() if len(of) >= CROWD and sum(p >= FIT for p in of) <= len(of) / 2}


def judge(
    whole: Span,
    consoles: Mapping[str, Span],
    usual: Mapping[str, Usual],
    line: int,
    nets: Mapping[str, str] | None = None,
) -> str:
    """What held the downloads back in a minute, in one of `STATES`: along the way of the bytes, from the bridge itself
    to the consoles. `line` is in bytes a second, 0 when nobody said what it can do; `nets`: console -> its network."""
    if whole.sent < LEAST:
        return "quiet"
    if whole.share("held") > HALF:
        return "limit"
    if whole.load >= BUSY_CPU and (
        (whole.asked.within(0.95) or 0.0) >= BUSY_WAIT or whole.share("wait") + whole.share("decide") > HALF
    ):
        return "bridge"
    if whole.share("shop") > HALF:
        # For one or two consoles the speed of the shop counts; for more, or for games that were here, how much is read
        much = whole.read > HALF * whole.sent and (whole.consoles >= CROWD or whole.again > HALF * whole.read)
        return "cold" if much else "shop"
    if whole.share("disk") > HALF and whole.load < CALM_CPU:
        return "disk"
    if whole.share("decide") > DECIDING and whole.load < CALM_CPU:
        return "decide"
    if line and whole.rate >= FULL * line and whole.consoles >= CROWD:
        return "line"
    parts = fits(consoles, usual)
    if not parts:
        return "fine"
    fit = sum(part >= FIT for part in parts.values())
    if fit == len(parts):
        return "consoles"
    if len(parts) >= CROWD:
        if fit == len(parts) - 1 and min(parts.values()) < SLOW:
            return "console"
        if fit <= len(parts) / 2 or crowded(parts, nets or {}):
            return "shared"
    return "fine"


def yours(span: Span, state: str, *, crowded: bool) -> str:
    """What held one console back in a minute, for its own person: `OWN`, ``free`` when nothing here did, or empty when
    the minute says too little. `state`: the verdict of the whole bridge; `crowded`: whether its network was full."""
    if not spoke(span):
        return ""
    if span.share("held") > HALF:
        return "limit"
    if crowded:
        return "place"
    if state == "line":
        return "others"
    if state == "bridge" or max(span.share("shop"), span.share("disk")) > HALF or span.share("decide") > DECIDING:
        return "server"
    return "free"


def spoke(span: Span) -> bool:
    return span.busy >= SPOKE and span.sent >= SPOKE_BYTES


def learn(known: Usual | None, rate: float, now: float) -> Usual:
    """Quick to follow a better speed, slow to believe a worse one."""
    if known is None:
        return Usual(rate, 1, now)
    part = 0.5 if rate > known.rate else 0.02
    return Usual(known.rate + (rate - known.rate) * part, known.minutes + 1, now)


class Flow:
    """One answer that sends a file. Only the loop touches it; `end` may be called twice."""

    __slots__ = (
        "_counts",
        "_ended",
        "_keys",
        "_network",
        "_settled",
        "_slowed",
        "_span",
        "began",
        "length",
        "machine",
        "remote",
    )

    def __init__(self, network: Network, machine: str, address: str) -> None:
        self._network, self.machine = network, machine
        self._keys: list[Key] = [ALL, ("net", network_of(address))]
        if machine.startswith("device:"):
            self._keys.append(("console", machine))
        self._span, self.remote, self.length = Span(), False, 0
        self.began = self._settled = time.perf_counter()
        self._slowed = False
        self._ended = self._counts = False  # what sends no file, and was not refused one, leaves no trace
        network._opened(self)

    def decided(self, source: str, length: int, *, remote: bool, waited: float, took: float) -> None:
        """The file is known, and may be sent: `length` bytes of it, of this source."""
        self._keys.append(("source", source))
        self.length, self.remote = length, remote
        self._counts, self._span.requests = True, 1
        self._span.wait += waited
        self._span.decide += took

    def got(self, took: float, *, disk: float = 0.0, shop: float = 0.0) -> None:
        """The next bytes are here, `took` seconds after they were asked for, of which these for the disk or a shop."""
        span = self._span
        span.disk += disk
        span.shop += shop
        span.wait += max(0.0, took - disk - shop)

    def first(self) -> None:
        self._span.first.note(time.perf_counter() - self.began)

    def gave(self, count: int, took: float) -> None:
        """These bytes left."""
        span = self._span
        span.sent += count
        span.send += took
        self.length -= count
        self._network.sent += count
        if self.remote:
            span.remote += count
        if time.perf_counter() - self._settled >= SETTLE:
            self._settle()

    def held(self, took: float, *, limited: bool) -> None:
        """The next bytes waited for their turn: for a limit of the settings, or else for the other consoles."""
        if limited:
            self._span.held += took
        else:
            self._span.send += took
        self._slowed = True

    def failed(self, how: str) -> None:
        """One of `ERRORS`."""
        setattr(self._span, how, getattr(self._span, how) + 1)
        self._counts = True
        self.length = 0  # said already: it is not cut besides

    def end(self) -> None:
        if self._ended:
            return
        self._ended = True
        if self.length > 0:
            self._span.cut += 1
        self._settle()
        self._network._closed(self)

    def _settle(self) -> None:
        span, self._span = self._span, Span()
        self._settled = time.perf_counter()
        if self._counts:
            self._network._add(self._keys, span, self.machine, slowed=self._slowed)
        self._slowed = False


class Network:
    """The measurements. It outlives a settings reload."""

    def __init__(self, state_dir: Path) -> None:
        self.line = 0  # bytes a second the server's own connection can send; 0: nobody said
        self.names = Names()
        self.sent = 0  # bytes that left since the start; only the loop adds to it
        self.total = Span()  # since the start, for /metrics
        self.sources: dict[str, Span] = {}  # likewise, by source
        self._lock = threading.Lock()
        self._open: dict[str, list[float]] = {}  # machine -> [its files on their way, counted until when]
        self._minute = self._new_minute()
        self._over: deque[Minute] = deque()  # ended, to be judged and written
        self._recent: deque[Minute] = deque(maxlen=RECENT)
        self._usual: dict[str, Usual] = {}
        self._learned: set[str] = set()
        #: Told what each paired console (by its device's id) took in a minute that ended, and when it began.
        self.heard: Callable[[int, Mapping[str, Took]], object] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._asking: float | None = None  # since when a question waits for its answer
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._db_lock = threading.Lock()
        self._db = self._start(state_dir / FILE)

    # -- the file --------------------------------------------------------------------------------

    def _start(self, path: Path) -> sqlite3.Connection | None:
        """Without it the last hour is still measured, in memory: one of a newer bridge is left as it is."""
        try:
            os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
            db = sqlite3.connect(path, check_same_thread=False)
            if db.execute("PRAGMA user_version").fetchone()[0] > SCHEMA:
                log.warning("%s is of a newer version: the measurements are not kept", path.name)
                db.close()
                return None
            db.executescript(_TABLES)
            if "held" not in {row[1] for row in db.execute("PRAGMA table_info(spans)")}:
                # Added to a file made before the limits. This line goes with the first release after 0.1.0.
                db.execute('ALTER TABLE spans ADD COLUMN "held" NOT NULL DEFAULT 0')
            db.execute(f"PRAGMA user_version = {SCHEMA}")
            db.commit()
            self._usual = {
                str(key): Usual(rate, minutes, at)
                for key, rate, minutes, at in db.execute("SELECT key, rate, minutes, at FROM usual")
            }
            # Started again within a minute: what this one had already
            for kind, key, *cells in db.execute(
                f"SELECT kind, key, {_NAMES} FROM spans WHERE step = ? AND at = ?",  # noqa: S608  (our own names)
                (MINUTE, self._minute.at),
            ):
                self._minute.spans[str(kind), str(key)] = Span.of(cells)
            return db
        except (OSError, sqlite3.Error, ValueError) as error:
            log.warning("the measurements are not kept: %s cannot be used (%s)", path.name, type(error).__name__)
            return None

    @property
    def usable(self) -> bool:
        return self._db is not None

    def _rows(self, sql: str, *args: object) -> list[tuple[object, ...]]:
        with self._db_lock:
            if self._db is None:
                return []
            try:
                return self._db.execute(sql, args).fetchall()
            except sqlite3.Error as error:
                log.warning("%s cannot be read: %s", FILE, error)
                return []

    def _write(self, *statements: tuple[str, Iterable[tuple[object, ...]]]) -> None:
        with self._db_lock:
            if self._db is None:
                return
            try:
                with self._db:
                    for sql, rows in statements:
                        self._db.executemany(sql, rows)
            except sqlite3.Error as error:
                log.warning("%s cannot be written: %s", FILE, error)

    # -- measuring --------------------------------------------------------------------------------

    @staticmethod
    def _new_minute() -> Minute:
        return Minute(int(time.time() // MINUTE) * MINUTE, time.monotonic(), time.process_time())

    def flow(self, machine: str, address: str) -> Flow:
        """An answer that may send a file begins; to be called by the loop that serves it."""
        self._loop = asyncio.get_running_loop()
        return Flow(self, machine or f"addr:{address}", address)

    def _opened(self, flow: Flow) -> None:
        with self._lock:
            now = time.monotonic()
            there = self._open.setdefault(flow.machine, [0, now])
            if not there[0] and now - there[1] >= PAUSE:
                there[1] = now
            there[0] += 1

    def _closed(self, flow: Flow) -> None:
        with self._lock:
            there = self._open[flow.machine]
            there[0] -= 1
            if not there[0]:  # it stays there for a moment: the next piece is about to be asked for
                self._was_busy(flow.machine, there, time.monotonic())

    def _was_busy(self, machine: str, there: list[float], now: float) -> None:
        """Counts the time of a machine up to now, once whatever the number of its files."""
        took, there[1] = max(0.0, now - max(there[1], self._minute.began)), now
        for key in (ALL, ("console", machine)):
            if (span := self._minute.spans.get(key)) is not None:
                span.busy += took

    def _taking(self) -> int:
        """How many machines are downloading (`_lock` is held); the others are forgotten."""
        now = time.monotonic()
        for machine in [m for m, there in self._open.items() if not there[0] and now - there[1] >= PAUSE]:
            del self._open[machine]
        return len(self._open)

    def _span(self, key: Key) -> Span:
        spans = self._minute.spans
        found = spans.get(key)
        if found is None:
            if key[0] == "net" and len(spans) >= MOST and sum(kind == "net" for kind, _ in spans) >= MOST:
                key = ("net", "")
            found = spans.setdefault(key, Span())
        return found

    def _add(self, keys: Iterable[Key], span: Span, machine: str, *, slowed: bool = False) -> None:
        with self._lock:
            self._turn()
            if slowed:
                self._minute.slowed.add(machine)
            for key in keys:
                self._span(key).add(span)
                self._minute.who.setdefault(key, set()).add(machine)
                if key[0] == "source":
                    self.sources.setdefault(key[1], Span()).add(span)
            self.total.add(span)

    def read(self, source: str, count: int, took: float, *, again: bool) -> None:
        """A shop gave `count` bytes in `took` seconds; `again`: they had been here already."""
        span = Span(read=count, reading=took, again=count if again else 0)
        with self._lock:
            self._turn()
            for key in (ALL, ("source", source)):
                self._span(key).add(span)
            self.sources.setdefault(source, Span()).add(span)
            self.total.add(span)

    def _turn(self) -> None:
        """Another minute begins (`_lock` is held); a clock put back does not begin one."""
        if time.time() // MINUTE * MINUTE <= self._minute.at:
            return
        old, now = self._minute, time.monotonic()
        for machine, there in self._open.items():
            if there[0]:
                self._was_busy(machine, there, now)
        new = self._new_minute()
        self._round(old, new.began, new.cpu)
        self._over.append(old)
        self._minute = new

    @staticmethod
    def _round(minute: Minute, now: float, cpu: float) -> None:
        whole = minute.spans.setdefault(ALL, Span())
        whole.cpu += cpu - minute.cpu
        seconds = now - minute.began
        minute.began, minute.cpu = now, cpu
        for key, span in minute.spans.items():
            span.seconds += seconds
            span.consoles = max(span.consoles, len(minute.who.get(key, ())))
            span.peak = max(span.peak, span.sent / max(span.seconds, 1.0))

    # -- by itself ----------------------------------------------------------------------------------

    def start(self) -> None:
        """Runs what is done beside the downloads; once, whatever the number of settings reloads."""
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="lantern-bridge-network", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        flushed = 0.0
        while not self._stop.wait(PROBE):
            try:
                self._ask()
                if time.monotonic() - flushed >= FLUSH or self._over:
                    flushed = time.monotonic()
                    self.flush()
            except Exception:
                log.exception("the measurements could not be looked after; trying again")

    def _ask(self) -> None:
        """How long does another request wait? One that does nothing is sent the same way, while files are on theirs."""
        loop = self._loop
        with self._lock:
            if loop is None or not self._taking() or self._asking is not None or loop.is_closed():
                return
            self._asking = began = time.perf_counter()

        async def nothing() -> None:
            try:
                await run_in_threadpool(int)
            finally:
                took = time.perf_counter() - began
                with self._lock:
                    self._asking = None
                    self._span(ALL).asked.note(took)
                    self.total.asked.note(took)

        question = nothing()
        try:
            asyncio.run_coroutine_threadsafe(question, loop)
        except RuntimeError:  # the loop just closed
            question.close()
            self._asking = None

    def flush(self) -> None:
        """Judges the minutes that ended, and writes them with the one going on."""
        with self._lock:
            self._turn()
            over = list(self._over)
            self._over.clear()
        for minute in over:
            self._judge(minute)
        rows: list[tuple[object, ...]] = [
            (MINUTE, m.at, kind, key, *span.row()) for m in over for (kind, key), span in m.spans.items()
        ]
        with self._lock:
            self._recent.extend(over)
            rows += [
                (MINUTE, self._minute.at, kind, key, *span.row()) for (kind, key), span in self._minute.spans.items()
            ]
            learned = [(key, *astuple(self._usual[key])) for key in self._learned if key in self._usual]
            self._learned.clear()
        self._write((_PUT, rows), ("INSERT OR REPLACE INTO usual VALUES (?, ?, ?, ?)", learned))
        if over:
            self.tidy(float(self._minute.at))  # not the time it is: the minute going on is not whole

    def _judge(self, minute: Minute) -> None:
        whole = minute.spans[ALL]
        consoles = {key: span for (kind, key), span in minute.spans.items() if kind == "console"}
        nets = self._nets(minute)
        minute.state = judge(whole, consoles, self._usual, self.line, nets)
        whole.states = {minute.state: 1}
        slow: set[str] = set()
        if minute.state == "shared":
            parts = fits(consoles, self._usual)
            slow = crowded(parts, nets)
            if len(slow) == 1 and any(nets.get(key) not in slow for key in parts):
                (minute.where,) = slow
        self._tell(minute, consoles, nets, slow)
        if minute.state in TIGHT and not minute.where:  # what they get now says nothing of what they can take
            return
        now = minute.at + MINUTE
        for key, span in consoles.items():
            if key in minute.slowed or nets.get(key, "") in slow:
                continue
            if spoke(span) and span.share("send") >= HALF:
                with self._lock:
                    self._usual[key] = learn(self._usual.get(key), span.pace, now)
                    self._learned.add(key)

    def _tell(self, minute: Minute, consoles: Mapping[str, Span], nets: Mapping[str, str], slow: set[str]) -> None:
        if self.heard is None or not consoles:
            return
        took = {
            key.removeprefix("device:"): Took(
                span.sent, span.busy, yours(span, minute.state, crowded=nets.get(key) in slow)
            )
            for key, span in consoles.items()
            if span.sent
        }
        try:
            self.heard(minute.at, took)
        except Exception as error:  # noqa: BLE001  (the measurements go on without it)
            log.warning("what the consoles took could not be noted: %s", type(error).__name__)

    def _nets(self, minute: Minute) -> dict[str, str]:
        """machine -> its network in that minute, by its name if it has one."""
        return {
            machine: self.names.of(key) for (kind, key), who in minute.who.items() if kind == "net" for machine in who
        }

    def tidy(self, now: float) -> None:
        """Adds the hours and the days that are over up, and drops what is too old."""
        for step, below in ((HOUR, MINUTE), (DAY, HOUR)):
            until = int(now // step) * step
            done = self._rows("SELECT MAX(at) FROM spans WHERE step = ?", step)[:1]
            since = int(str(done[0][0])) + step if done and done[0][0] is not None else 0
            if since >= until:
                continue
            sums: dict[tuple[int, str, str], Span] = {}
            for at, kind, key, *cells in self._rows(
                f"SELECT at, kind, key, {_NAMES} FROM spans WHERE step = ? AND at >= ? AND at < ? "  # noqa: S608
                "AND kind != 'console'",
                below,
                since,
                until,
            ):
                place = (int(str(at)) // step * step, str(kind), str(key))
                sums.setdefault(place, Span()).add(Span.of(cells))
            self._write((_PUT, [(step, *place, *span.row()) for place, span in sums.items()]))
        self._write(
            ("DELETE FROM spans WHERE step = ? AND at < ?", [(step, now - kept) for step, kept in KEPT.items()]),
            ("DELETE FROM usual WHERE at < ?", [(now - USUAL_KEPT,)]),
        )
        with self._lock:
            for key in [k for k, usual in self._usual.items() if usual.at < now - USUAL_KEPT]:
                del self._usual[key]

    def forget(self, device_id: str) -> None:
        """A console is not paired any more: nothing is left of it."""
        key = f"device:{device_id}"
        with self._lock:
            self._usual.pop(key, None)
            self._learned.discard(key)
            for minute in (self._minute, *self._recent, *self._over):
                minute.spans.pop(("console", key), None)
        self._write(
            ("DELETE FROM spans WHERE kind = 'console' AND key = ?", [(key,)]),
            ("DELETE FROM usual WHERE key = ?", [(key,)]),
        )

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
        with self._lock:
            self._round(self._minute, time.monotonic(), time.process_time())
        self.flush()
        with self._db_lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    # -- reading --------------------------------------------------------------------------------------

    def now(self) -> Now:
        """The last five minutes and the one going on."""
        with self._lock:
            self._turn()
            over = [*self._recent, *self._over][-HELD_IN:]
            whole, consoles, nets = Span(), dict[str, Span](), dict[str, str]()
            shops: dict[str, float] = {}
            for minute in (*over, self._minute):
                for (kind, key), span in minute.spans.items():
                    if kind == "all":
                        whole.add(span)
                    elif kind == "console":
                        consoles.setdefault(key, Span()).add(span)
                    elif kind == "source":
                        shops[key] = shops.get(key, 0.0) + span.shop
                nets |= self._nets(minute)
            began, cpu = self._minute.began, self._minute.cpu
            whole.seconds += time.monotonic() - began
            whole.cpu += time.process_time() - cpu
            moving = time.monotonic()
            for machine, there in self._open.items():
                took = max(0.0, moving - max(there[1], began)) if there[0] else 0.0
                whole.busy += took
                if machine in consoles:
                    consoles[machine].busy += took
            usual = dict(self._usual)
            sending = self._taking() > 0
            history = [(m.at, m.state) for m in self._recent]
        state, since = held(history, sending=sending)
        rows = [
            Taking(key, nets.get(key, ""), s.sent, s.pace, usual[key].rate if key in usual else None)
            for key, s in consoles.items()
        ]
        worst = max(shops, key=lambda k: shops[k], default="") if state in ("shop", "cold") else ""
        places = Counter(minute.where for minute in over if minute.state == state == "shared")
        where = places.most_common(1)[0][0] if places else ""
        return Now(state, since, whole, self.line, sending, sorted(rows, key=lambda c: -c.rate), worst, where)

    def best(self, days: int) -> float:
        """The most bytes a second that left over a minute, in so many days. Reads the file."""
        found = self._rows(
            "SELECT MAX(peak) FROM spans WHERE step = ? AND at >= ? AND kind = 'all'", HOUR, time.time() - days * DAY
        )
        with self._lock:
            recent = [minute.spans[ALL] for minute in self._recent if ALL in minute.spans]
        kept = float(str(found[0][0])) if found and found[0][0] is not None else 0.0
        return max(kept, *(span.rate for span in recent if span.seconds > MINUTE * 0.8), 0.0)

    def downloading(self) -> int:
        """How many machines a file is being sent to."""
        with self._lock:
            return self._taking()

    def usual(self, key: str) -> Usual | None:
        with self._lock:
            return self._usual.get(key)

    def past(self, step: int, since: float, kind: str = "all") -> dict[tuple[int, str], Span]:
        """The lines of a kind since then: (when it began, key) -> what happened."""
        found = {}
        for at, key, *cells in self._rows(
            f"SELECT at, key, {_NAMES} FROM spans WHERE step = ? AND at >= ? AND kind = ? ORDER BY at",  # noqa: S608
            step,
            int(since),
            kind,
        ):
            found[int(str(at)), str(key)] = Span.of(cells)
        return found

    def bars(self, step: int, count: int, now: float | None = None) -> list[tuple[int, Span | None]]:
        """The last `count` stretches of `step` seconds, oldest first; None for one the bridge was not there for."""
        now = time.time() if now is None else now
        first = int(now // step) * step - (count - 1) * step
        sums: dict[int, Span] = {}
        # From the longest lines that fit, then the shorter ones for what is not added up yet
        since = first
        for below in (s for s in (DAY, HOUR, MINUTE) if step % s == 0):
            last = since
            for (at, _), span in self.past(below, since).items():
                sums.setdefault(at // step * step, Span()).add(span)
                last = max(last, at + below)
            since = last
        return [(at, sums.get(at)) for at in range(first, first + count * step, step)]

    def consoles(self, since: float) -> dict[str, tuple[int, float]]:
        """What each paired console took since then: bytes, and the seconds it had a file on its way."""
        return {
            str(key): (int(str(sent)), float(str(busy)))
            for key, sent, busy in self._rows(
                "SELECT key, SUM(sent), SUM(busy) FROM spans WHERE step = ? AND at >= ? AND kind = 'console' "
                "GROUP BY key",
                MINUTE,
                int(since),
            )
        }

    def _stretches(self, step: int, since: float) -> Iterable[tuple[int, int]]:
        """(how long the lines are, from when on to read them): the longest first, up to `step`, then the shorter ones
        for what is not added up yet."""
        since = int(since)
        for below in (s for s in (DAY, HOUR, MINUTE) if s <= step):
            yield below, since
            last = self._rows("SELECT MAX(at) FROM spans WHERE step = ? AND at >= ?", below, since)
            if last and last[0][0] is not None:
                since = int(str(last[0][0])) + below

    def sent_by(self, kind: str, since: float, until: float) -> Counter[str]:
        """How many bytes each key of a kind took between two midnights. The file adds them up: a year of a thousand
        networks is not read line by line."""
        sums = Counter[str]()
        for step, start in self._stretches(DAY, since):
            for key, sent in self._rows(
                "SELECT key, SUM(sent) FROM spans WHERE step = ? AND at >= ? AND at < ? AND kind = ? GROUP BY key",
                step,
                start,
                int(until),
                kind,
            ):
                sums[str(key)] += int(str(sent))
        return sums

    def sent_at(self, step: int, since: float, until: float) -> dict[int, int]:
        """How many bytes left in each day, or each hour (`step`), between these two times. One that is absent is one
        the bridge was not there for."""
        sums: dict[int, int] = {}
        for below, start in self._stretches(step, since):
            for at, sent in self._rows(
                "SELECT at / ? * ?, SUM(sent) FROM spans WHERE step = ? AND at >= ? AND at < ? AND kind = 'all' "
                "GROUP BY 1",
                step,
                step,
                below,
                start,
                int(until),
            ):
                sums[int(str(at))] = sums.get(int(str(at)), 0) + int(str(sent))
        return sums

    def began(self) -> float | None:
        """When the oldest line there is began."""
        first = [self._rows("SELECT MIN(at) FROM spans WHERE step = ?", step) for step in KEPT]
        return min((float(str(rows[0][0])) for rows in first if rows and rows[0][0] is not None), default=None)

    def by_key(self, kind: str, step: int, since: float, named: Callable[[str], str] = str) -> dict[str, Span]:
        """What each key of a kind did since then, the time not added up yet included. Keys that `named` calls the same
        are one: what was there at once is then that of both."""
        sums: dict[str, Span] = {}
        for below in (s for s in (DAY, HOUR, MINUTE) if s <= step):
            last, together = int(since), Counter[tuple[int, str]]()
            for (at, key), span in self.past(below, since, kind).items():
                name = named(key)
                together[at, name] += span.consoles
                sums.setdefault(name, Span()).add(span)
                last = max(last, at + below)
            for (_, name), count in together.items():
                sums[name].consoles = max(sums[name].consoles, count)
            since = last
        return sums


def held(history: Sequence[tuple[int, str]], *, sending: bool) -> tuple[str, float | None]:
    """The verdict to say, and since when: one that held, `HELD` of the last `HELD_IN` minutes."""
    last = [state for _, state in history[-HELD_IN:]]
    for state in STATES:
        if state != "quiet" and last.count(state) >= HELD:
            since, missed = float(history[-1][0]), 0
            for at, one in reversed(history):
                if one == state:
                    since, missed = float(at), 0
                elif (missed := missed + 1) > 1:
                    break
            return state, since
    if not sending and (not last or last[-1] == "quiet"):
        return "quiet", None
    active = sum(state != "quiet" for state in last)
    return ("fine" if active >= HELD else "measuring"), None
