# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What goes through the server, for the administration pages: transfers, clients, rates, recent requests.

A pure ASGI middleware that watches every HTTP request and keeps counters in memory; the totals by day and
the machines seen are also written to ``activity.sqlite3`` (see history.py). Nothing leaves the process. It
never reads a body, never keeps a token and never changes an answer.
"""

from __future__ import annotations

import hashlib
import itertools
import re
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable, MutableMapping
from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple

from lantern_bridge.history import MAX_ADDRESSES, MAX_DEVICES, Delta, History, machine_of
from lantern_bridge.logs import hide_feeds
from lantern_bridge.pulse import Pulse
from lantern_bridge.sending import ACCOUNT, MACHINE

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
App = Callable[[Scope, Receive, Send], Awaitable[None]]

#: The requests of the administration pages, and of the accounts' own, are not the library's traffic.
#: Held open for as long as its reader stays: no transfer to show as going on.
_STREAM = "/api/bridge/v1/events"
#: Nor is what a mirror gives: whoever shows a grant is somebody else's, and is not noted down (SPEC.md § 19.7).
_OWN = ("/admin", "/account", "/feeds/", "/healthz", "/metrics", "/api/mirror/")
#: What a browser, a scanner or a health check asks for: it moves no library data and says who asks nobody.
_SIMPLE = ("/", "/favicon.ico", "/robots.txt", "/apple-touch-icon.png", "/apple-touch-icon-precomposed.png")
_PART = re.compile(rb"bytes (\d+)-\d+/(\d+)")  # Content-Range
ONLINE = 300.0  # seconds after its last call that a console still counts as here
WINDOW = 60  # seconds of history for the rates
LONG = 24 * 60  # minutes kept for the curve of the last day (memory only: it starts again with the bridge)
FLUSH = 15.0  # seconds between two writes to the history
CROSSINGS = 2000  # files on their way remembered at once
STOPPED = 3600.0  # seconds a file that stopped on the way is remembered, to go on from where it was
WHO_TTL = 60.0  # seconds a token's device is remembered (a revoked device is forgotten within a minute)
TOKENS = 20_000  # tokens whose device is remembered at once


class Paired(NamedTuple):
    """The paired device behind a token."""

    id: str
    label: str  # its name and its account, for the pages
    account: str


@dataclass(slots=True)
class Transfer:
    """A response being sent."""

    id: int
    client: str
    method: str
    path: str
    started: float
    sent: int = 0
    status: int = 0
    range: str | None = None
    key: str = ""  # who asked: "device:<id>" or "addr:<address>"
    label: str = ""  # the paired device's name and account, when the token is one
    account: str = ""  # its account alone
    total: int = 0  # bytes the response announced (Content-Length), 0 when unknown
    offset: int = 0  # where in the file the response starts
    waits: bool = False  # it was told to wait its turn (line.py): no error

    @property
    def rate(self) -> float:
        elapsed = time.monotonic() - self.started
        return self.sent / elapsed if elapsed > 0 else 0.0


@dataclass(slots=True)
class Crossing:
    """A file on its way to a machine. A console may ask for it in pieces, one after the other or several at once: how
    far it is counts them all, each byte once, so that it never goes back from one piece to the next."""

    id: int
    key: str  # who asked, as in `Transfer`
    label: str
    client: str
    path: str
    size: int  # of the whole file
    began: float  # unix time, as `last`
    last: float
    spans: list[tuple[int, int]] = field(default_factory=list)  # what went, sorted, without overlap
    going: dict[int, Transfer] = field(default_factory=dict)

    @property
    def sent(self) -> int:
        moving = ((t.offset, t.offset + t.sent) for t in self.going.values())
        return sum(stop - start for start, stop in _joined([*self.spans, *moving]))

    @property
    def done(self) -> bool:
        return self.sent >= self.size


def _joined(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for start, stop in sorted(spans):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], stop))
        elif stop > start:
            out.append((start, stop))
    return out


@dataclass(frozen=True, slots=True)
class Done:
    """A request that is over."""

    time: float
    client: str
    method: str
    path: str
    status: int
    seconds: float
    sent: int
    agent: str
    simple: bool = False  # a simple request (see `Traffic.simple`): shown apart, never counted


@dataclass(slots=True)
class Client:
    """A machine that called the library: a paired device when its token says so, else its address."""

    key: str
    address: str
    agent: str
    first: float
    last: float
    requests: int = 0
    sent: int = 0
    label: str = ""

    @property
    def name(self) -> str:
        return self.label or self.address


@dataclass(slots=True)
class Totals:
    requests: int = 0
    sent: int = 0
    errors: int = 0  # 5xx
    refused: int = 0  # 401, 403
    simple: int = 0  # health checks, browsers and scanners: not the library's traffic, counted apart


@dataclass(slots=True)
class Traffic:
    keep: int = 300
    totals: Totals = field(default_factory=Totals)
    active: dict[int, Transfer] = field(default_factory=dict)
    recent: deque[Done] = field(default_factory=deque)
    clients: dict[str, Client] = field(default_factory=dict)
    #: Where the days and the machines are kept across restarts (None: memory only).
    history: History | None = None
    #: Finds the paired device behind a bearer token; set by the application.
    identify: Callable[[str], Paired | None] | None = None
    #: Told of each request a paired device made, once it is over (the account's own activity).
    ended: Callable[[Transfer], object] | None = None
    #: Whether the bridge is in maintenance: its 503 are then no errors. Set by the application.
    waits: Callable[[], bool] = lambda: False
    #: Bumped when a transfer starts or ends, so the pages' live blocks look again at once.
    pulse: Pulse | None = None
    #: The files on their way or just gone, by who asked and address, the latest last (memory only).
    _crossings: OrderedDict[tuple[str, str], Crossing] = field(default_factory=OrderedDict)
    _pending: dict[str, list[Any]] = field(default_factory=dict)
    _who: dict[str, tuple[float, Paired | None]] = field(default_factory=dict)
    _flushed: float = field(default_factory=time.monotonic)
    _buckets: dict[int, list[int]] = field(default_factory=dict)  # second -> [requests, bytes]
    _minutes: dict[int, list[int]] = field(default_factory=dict)  # minute -> [requests, bytes], the last day
    _ids: Any = field(default_factory=itertools.count)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        self.recent = deque(maxlen=self.keep)
        if self.history is not None:
            for m in self.history.machines():
                self.clients[m.key] = Client(m.key, m.address, m.agent, m.first, m.last, m.requests, m.sent, m.label)

    def who(self, address: str, authorization: str | None) -> tuple[str, str, str]:
        """(key, label, account) of the machine: the paired device behind a bearer token, else its address."""
        parts = (authorization or "").split(None, 1)
        if self.identify is not None and len(parts) == 2 and parts[0].lower() == "bearer":
            digest = hashlib.sha256(parts[1].encode()).hexdigest()  # the token itself is never kept
            now = time.monotonic()
            with self._lock:
                cached = self._who.get(digest)
            if cached is None or cached[0] < now:
                found = self.identify(parts[1])
                with self._lock:
                    self._who.pop(digest, None)  # it goes back in last: the first is the oldest
                    if len(self._who) >= TOKENS:
                        del self._who[next(iter(self._who))]
                    self._who[digest] = cached = (now + WHO_TTL, found)
            if cached[1] is not None:
                return f"device:{cached[1].id}", cached[1].label, cached[1].account
        return f"addr:{address}", "", ""

    def sending(self) -> int:
        """How many files are being sent now."""
        with self._lock:
            return sum("/files/" in t.path for t in self.active.values())

    # -- recording -------------------------------------------------------------------------------

    def online(self, device_id: str) -> bool:
        """Whether a paired device is here now: it is being sent something, or it called within `ONLINE` seconds."""
        key = f"device:{device_id}"
        with self._lock:
            if any(t.key == key for t in self.active.values()):
                return True
            seen = self.clients.get(key)
        return seen is not None and seen.last > time.time() - ONLINE

    def here(self) -> set[str]:
        """The ids of every paired device that is here now, as `online` says for one."""
        since = time.time() - ONLINE
        with self._lock:
            keys = {t.key for t in self.active.values()} | {k for k, c in self.clients.items() if c.last > since}
        return {key.removeprefix("device:") for key in keys if key.startswith("device:")}

    @staticmethod
    def simple(path: str, authorization: str | None) -> bool:
        """Whether a request is noise: the discovery document (the container's health check asks for it every
        thirty seconds), the root page and a favicon (a browser), a scanner's guesses. A request with a token is
        always the library's, whatever it asks for; so is any other path, from wherever it comes (behind a
        proxy on the same machine, everybody is 127.0.0.1). The stream of the API is the exception."""
        if path == _STREAM:
            return True
        if authorization:
            return False
        return path in _SIMPLE or path.startswith("/.well-known/")

    def note_simple(self, client: str, method: str, path: str, status: int, agent: str) -> None:
        """A simple request is over: counted apart and kept in the recent list, flagged, for the developer page."""
        with self._lock:
            self.totals.simple += 1
            self.recent.append(Done(time.time(), client, method, path, status, 0.0, 0, agent, simple=True))
        if self.pulse is not None:
            self.pulse.bump()

    def begin(
        self, client: str, method: str, path: str, range_: str | None, authorization: str | None = None
    ) -> Transfer:
        key, label, account = self.who(client, authorization)
        transfer = Transfer(
            next(self._ids), client, method, path, time.monotonic(), range=range_, key=key, label=label, account=account
        )
        with self._lock:
            self.active[transfer.id] = transfer
        if self.pulse is not None:
            self.pulse.bump()
        return transfer

    def sent(self, transfer: Transfer, count: int) -> None:
        transfer.sent += count
        with self._lock:
            self._bucket()[1] += count
            self._minute()[1] += count

    def cross(self, transfer: Transfer, start: int, size: int) -> None:
        """The answer to `transfer` is a file of `size` bytes, from the byte `start` on."""
        if size <= 0 or transfer.method != "GET" or "/files/" not in transfer.path:
            return
        now, key = time.time(), (transfer.key, transfer.path)
        transfer.offset = start
        with self._lock:
            one = self._crossings.pop(key, None)
            if one is None or one.size != size or now - one.last > STOPPED or (one.done and not one.going):
                one = Crossing(
                    transfer.id, transfer.key, transfer.label, transfer.client, transfer.path, size, now, now
                )
                # Asked from a byte on, to the end: the machine has what comes before, from an earlier try
                if start and (transfer.range or "").strip().endswith("-"):
                    one.spans.append((0, start))
            one.going[transfer.id] = transfer
            one.last = now
            self._crossings[key] = one
            while len(self._crossings) > CROSSINGS:
                self._crossings.popitem(last=False)

    def _crossed(self, transfer: Transfer, now: float) -> None:
        one = self._crossings.get((transfer.key, transfer.path))
        if one is not None and one.going.pop(transfer.id, None) is not None:
            one.spans = _joined([*one.spans, (transfer.offset, transfer.offset + transfer.sent)])
            one.last = now

    def _bucket(self) -> list[int]:
        now = int(time.time())
        for old in [s for s in self._buckets if s < now - WINDOW]:
            del self._buckets[old]
        return self._buckets.setdefault(now, [0, 0])

    def _minute(self) -> list[int]:
        now = int(time.time() // 60)
        if len(self._minutes) > LONG:
            for old in [m for m in self._minutes if m <= now - LONG]:
                del self._minutes[old]
        return self._minutes.setdefault(now, [0, 0])

    def end(self, transfer: Transfer, agent: str) -> None:
        now = time.time()
        with self._lock:
            self.active.pop(transfer.id, None)
            self._crossed(transfer, now)
            self._bucket()[0] += 1
            self._minute()[0] += 1
            self.totals.requests += 1
            self.totals.sent += transfer.sent
            if transfer.status >= 500 and not transfer.waits and not (transfer.status == 503 and self.waits()):
                self.totals.errors += 1
            if transfer.status in (401, 403):
                self.totals.refused += 1
            self.recent.append(
                Done(
                    now,
                    transfer.client,
                    transfer.method,
                    transfer.path,
                    transfer.status,
                    time.monotonic() - transfer.started,
                    transfer.sent,
                    agent,
                )
            )
            seen = self.clients.get(transfer.key)
            if seen is None:
                self._make_room(transfer.key)
                seen = self.clients[transfer.key] = Client(transfer.key, transfer.client, agent, now, now)
            seen.agent, seen.last, seen.address = agent or seen.agent, now, transfer.client
            seen.label = transfer.label or seen.label
            seen.requests += 1
            seen.sent += transfer.sent
            if self.history is not None:
                pend = self._pending.setdefault(
                    transfer.key, [transfer.label, transfer.client, agent, now, now, 0, 0, 0]
                )
                pend[0], pend[1], pend[2], pend[4] = transfer.label, transfer.client, agent or pend[2], now
                pend[5] += 1
                pend[6] += transfer.sent
                pend[7] += 1 if transfer.status >= 500 and not transfer.waits else 0
        self.flush()
        if self.ended is not None and transfer.key.startswith("device:"):
            self.ended(transfer)
        if self.pulse is not None:
            self.pulse.bump()

    def _make_room(self, key: str) -> None:
        """A scan of addresses must not grow the table without end, nor push the paired devices out of it."""
        device = key.startswith("device:")
        same = [c for c in self.clients.values() if c.key.startswith("device:") == device]
        if len(same) >= (MAX_DEVICES if device else MAX_ADDRESSES):
            del self.clients[min(same, key=lambda c: c.last).key]

    def flush(self, *, force: bool = False) -> None:
        """Writes what happened since the last write (at most every `FLUSH` seconds, or when forced)."""
        if self.history is None:
            return
        with self._lock:
            if not self._pending or (not force and time.monotonic() - self._flushed < FLUSH):
                return
            pending, self._pending = self._pending, {}
            self._flushed = time.monotonic()
        self.history.add(Delta(key, *values) for key, values in pending.items())

    def forget(self, account: str) -> None:
        """An account is deleted: its consoles are no longer among the machines seen."""
        self.flush(force=True)  # what waits to be written would bring them back
        tail = machine_of(account)
        with self._lock:
            for key in [k for k, c in self.clients.items() if k.startswith("device:") and c.label.endswith(tail)]:
                del self.clients[key]
        if self.history is not None:
            self.history.forget(account)

    def close(self) -> None:
        self.flush(force=True)

    # -- reading ---------------------------------------------------------------------------------

    def rates(self) -> dict[str, float]:
        """Requests and bytes a second over the last ten seconds."""
        now = int(time.time())
        with self._lock:
            window = [b for s, b in self._buckets.items() if now - 10 <= s <= now]
        return {"requests": sum(b[0] for b in window) / 10, "bytes": sum(b[1] for b in window) / 10}

    def crossings(self, pause: float = 10.0) -> list[Crossing]:
        """The files on their way, the first to leave first. One whose last piece ended less than `pause` seconds ago is
        still there: the next piece is about to be asked for. One that went whole leaves a moment after it arrived."""
        now = time.time()
        with self._lock:
            kept = [c for c in self._crossings.values() if c.going or now - c.last < (3.0 if c.done else pause)]
            copies = [replace(c, spans=list(c.spans), going=dict(c.going)) for c in kept]
        return sorted(copies, key=lambda c: c.id)

    def last_crossing(self) -> Crossing | None:
        """The last file that went whole since the bridge started."""
        with self._lock:
            return max((c for c in self._crossings.values() if c.done), key=lambda c: c.last, default=None)

    def sent_today(self) -> int:
        """The bytes sent since midnight, UTC, those still on their way included."""
        kept = sum(day.sent for day in self.history.days(1)) if self.history is not None else 0
        with self._lock:
            pending = sum(int(values[6]) for values in self._pending.values())
            return kept + pending + sum(t.sent for t in self.active.values())

    def day(self, step: int = 10) -> list[tuple[int, int, int]]:
        """The last twenty-four hours in slices of `step` minutes, oldest first: (start of the slice, requests,
        bytes sent). A slice nothing went through is a zero: the curve has no holes."""
        now = int(time.time() // 60)
        first = now - LONG + 1
        with self._lock:
            kept = {m: list(v) for m, v in self._minutes.items() if m >= first}
        out = []
        for start in range(first - first % step, now + 1, step):
            parts = [kept.get(m, (0, 0)) for m in range(max(start, first), min(start + step, now + 1))]
            out.append((start * 60, sum(p[0] for p in parts), sum(p[1] for p in parts)))
        return out

    def seconds(self, count: int = WINDOW) -> list[tuple[int, int, int]]:
        """The last `count` seconds, oldest first: (second, requests, bytes), to start a curve that is drawn live."""
        now = int(time.time())
        with self._lock:
            return [
                (s, got[0], got[1]) for s in range(now - count + 1, now + 1) for got in [self._buckets.get(s, (0, 0))]
            ]

    def snapshot(self) -> tuple[list[Transfer], list[Client], list[Done]]:
        with self._lock:
            transfers = sorted(self.active.values(), key=lambda t: t.started)
            clients = sorted(self.clients.values(), key=lambda c: -c.last)
            recent = list(reversed(self.recent))
        return transfers, clients, recent


class TrafficMiddleware:
    """Counts what `app` answers (HTTP only; a WebSocket or a lifespan passes through)."""

    def __init__(self, app: App, traffic: Traffic) -> None:
        self.app, self.traffic = app, traffic

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or path.startswith(_OWN):
            await self.app(scope, receive, send)
            return
        path = hide_feeds(path)  # one typed wrong still holds its secret
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        client = (scope.get("client") or ("-", 0))[0]
        if self.traffic.simple(path, headers.get("authorization")):
            status = 0

            async def watching(message: Message) -> None:
                nonlocal status
                if message["type"] == "http.response.start":
                    status = int(message.get("status", 0))
                await send(message)

            try:
                await self.app(scope, receive, watching)
            finally:
                self.traffic.note_simple(
                    client, scope.get("method", "GET"), path, status, headers.get("user-agent", "")[:120]
                )
            return
        transfer = self.traffic.begin(
            client, scope.get("method", "GET"), path, headers.get("range"), headers.get("authorization")
        )
        scope[MACHINE], scope[ACCOUNT] = transfer.key, transfer.account

        async def counting(message: Message) -> None:
            if message["type"] == "http.response.start":
                transfer.status = int(message.get("status", 0))
                part = b""
                for name, value in message.get("headers") or ():
                    if name.lower() == b"content-length" and value.isdigit():
                        transfer.total = int(value)
                    elif name.lower() == b"content-range":
                        part = value
                    elif name.lower() == b"lantern-pace" and transfer.status == 503:
                        transfer.waits = True
                if transfer.status == 200:
                    self.traffic.cross(transfer, 0, transfer.total)
                elif transfer.status == 206 and (found := _PART.fullmatch(part)) is not None:
                    self.traffic.cross(transfer, int(found[1]), int(found[2]))
            elif message["type"] == "http.response.body":
                self.traffic.sent(transfer, len(message.get("body", b"")))
            await send(message)

        try:
            await self.app(scope, receive, counting)
        finally:
            self.traffic.end(transfer, headers.get("user-agent", "")[:120])
