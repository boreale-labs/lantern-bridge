# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The games of the shops, kept on the bridge's own disk: read once there, sent to everybody from here.

"Shop" is said here of every source that is far: a real one, or a folder the settings say is slow. A shop is far and
slow, and thirty consoles that ask for its new game must not read it thirty times. What a console asks for is taken
from the shop in pieces of `PIECE` bytes, written to a file named by the SHA-256 of the game, and sent from that file;
whoever asks for a piece that is on its way waits for that same piece. The files of the other folders are already here
and never pass through this.

**What is sent was checked.** While a shop's file is hashed, the SHA-256 of each piece is worked out too (`Pieces`) and
kept in `cache.sqlite3`: a piece that arrives is compared with it before anybody gets it, and read back once when the
bridge starts again. A file hashed by an older bridge has no such list: its pieces are what the shop sent, as they
always were, until the whole is here; it is then hashed whole, and dropped if it is not the file it should be. One
exception, so that a console does not take silence for a failure: a piece that takes longer than `PATIENCE` is passed
on as it arrives, and the answer is cut if it proves wrong.

The same digests, those of the files of the folders included, are what the library publishes as the chunk indexes of
its files (SPEC.md § 22.4): `chunks_of` and `chunk_index`. They are kept whether games are or not.

**What goes when the room is full.** Each console that takes a game counts for one, once a day, and a count loses half
its weight every `HALF_LIFE`. The games with the lowest count go first; one being sent never does; and a game asked for
less than all those kept is passed on without being kept. The room has a limit (`limit`), and a tenth of the disk is
always left free, whatever it is.

**What is read before anybody asks.** `order` says which games are wanted here in any case, and what each is worth
(keeping.py): those somebody pinned, which never make room, and the updates many consoles will ask for. They are read
in the hours the settings allow, two pieces at a time from a shop and at the speed of the settings, and only while no
console waits for anything else of that shop.

**What cannot be kept is still read once** when several consoles take it together: they share its pieces in memory
(`_Passing`), for a game larger than the room, a full disk, or a cache that is off.

**A game that is here never waits for one that is not.** Whatever waits for a shop, or for room to be made, does so
outside the threads that serve the rest (`_cold`).

Threads: `_lock` is held for a moment at a time, by the event loop too; `_files` is held while files are made and
deleted, never by the event loop. `_files` is always taken first. Everything on the disk may be lost or damaged at any
time: it is read again from the shop.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import shutil
import sqlite3
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Callable, Collection, Generator, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from math import inf
from pathlib import Path
from typing import BinaryIO, NamedTuple

from anyio import CapacityLimiter, to_thread
from lantern._base import JSONObject, JSONValue
from lantern.canonical import canonical
from lantern.chunks import CHUNKS_LIMIT, FIXED
from starlette.concurrency import run_in_threadpool

from lantern_bridge.config import CachePlan
from lantern_bridge.sources.tinfoil import UpstreamError

log = logging.getLogger("lantern_bridge.cache")

FILE = "cache.sqlite3"
FOLDER = "cache"
SCHEMA = 1
#: The fixed cut of a file (`lantern-fixed-1`): the size of a piece, in bytes.
PIECE = 4 << 20
#: How much is read from the disk, and handed to a connection, at once. A folder is read by 1 MiB, which sends a little
#: faster; with 150 downloads this takes 200 MiB of memory less.
CHUNK = 256 << 10
DAY = 86400.0
HALF_LIFE = 14 * DAY
#: The part of the disk that is always left free.
SPARE = 0.10
#: The part of what is free that the bridge takes when nobody says how much.
SHARE = 0.20
#: Pieces read at the same time from one shop: those a console waits for, and those read ahead of it.
READS, READS_AHEAD = 16, 8
#: The most read at once from all the shops, those started for a console that waited too long included.
MOST_READS = 64
#: Pieces read before anybody asks, at the same time: from one shop, and from all of them.
FILLS, MOST_FILLS = 2, 8
#: Seconds a shop that failed one of those is left alone.
REST = 900.0
#: Pieces held in memory for the consoles that take together a game that cannot be kept, and the seconds one that
#: nobody reads stays there.
PASSING, PASSING_FOR = 32, 30.0
#: Threads that may wait at once for a shop, or for room: they are not those that send what is here.
COLD = 256
#: Pieces read ahead of a console that takes a game, and the least it asks for at once to be one: less is a look at the
#: header, which makes nothing be kept.
AHEAD, TAKES = 4, 256 << 10
#: Seconds a console waits in silence for a piece (an app gives a connection up after thirty).
PATIENCE = 10.0
#: The end of a slow piece, given only once the whole was checked: a wrong one is never complete.
HELD_BACK = 1 << 10
#: Seconds after the last byte sent during which a game counts as being taken: a console asks piece after piece.
BUSY = 120.0
#: Seconds a game that left the library stays, in case it comes back.
GONE = DAY
#: Seconds between two writes of the state, and between two looks at the room.
WRITE_EVERY, TEND_EVERY = 2.0, 60.0
#: Seconds a game that made room is remembered, and how many are: read again before, it should have stayed.
MISSED_FOR, MISSED = 30 * DAY, 1000
#: How many (game, console) are remembered, so that one console counts once a day.
REMEMBERED = 50_000
#: Chunk indexes held in memory, for the consoles that take the same game together (280 KB for one of 15 GB).
INDEXES = 16
#: Seconds the digests of a file are kept without the library knowing its hash: they are learned just before it is.
FRESH = 3600.0

#: What keeps the cache from working until somebody does something; a full disk only stops new games.
WRONG = ("newer", "unwritable")

_TABLES = """
CREATE TABLE IF NOT EXISTS games (sha256 TEXT PRIMARY KEY, size INTEGER NOT NULL, have BLOB NOT NULL,
    digests BLOB NOT NULL, whole INTEGER NOT NULL, used REAL NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS pieces (sha256 TEXT PRIMARY KEY, size INTEGER NOT NULL, digests BLOB NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS indexes (sha256 TEXT PRIMARY KEY, size INTEGER NOT NULL, digest TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS asked (sha256 TEXT PRIMARY KEY, count REAL NOT NULL, at REAL NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS dropped (sha256 TEXT PRIMARY KEY, at REAL NOT NULL, have BLOB NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS place (folder TEXT NOT NULL);
"""


def fading(age: float) -> float:
    """What a count of `age` seconds ago is still worth: half of it every `HALF_LIFE`."""
    return float(0.5 ** (max(0.0, age) / HALF_LIFE))


class Pieces:
    """The SHA-256 of each piece of a file, from its bytes in order."""

    def __init__(self) -> None:
        self._done = bytearray()
        self._now, self._left = hashlib.sha256(), PIECE

    def update(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            part = view[: self._left]
            self._now.update(part)
            self._left -= len(part)
            view = view[len(part) :]
            if not self._left:
                self._done += self._now.digest()
                self._now, self._left = hashlib.sha256(), PIECE

    def digests(self) -> bytes:
        return bytes(self._done) + (self._now.digest() if self._left < PIECE else b"")


def index_document(sha256: str, size: int, digests: bytes) -> bytes:
    """The chunk index of a file (SPEC.md § 22.1, cut as § 22.4 says), from the digests of its pieces."""
    chunks: list[JSONValue] = [
        [min(PIECE, size - n * PIECE), digests[n * 32 : n * 32 + 32].hex()] for n in range(len(digests) // 32)
    ]
    chunker: JSONObject = {"alg": FIXED, "size": PIECE}
    return canonical({"schema": 1, "sha256": sha256, "size": size, "chunker": chunker, "chunks": chunks})


class IndexRef(NamedTuple):
    """What the library says of a chunk index: the size and the SHA-256 of its bytes. `of`: the size of its file."""

    of: int
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class Remote:
    """A file of a shop: what the library gives the server to read it with (`FileRef.read`)."""

    sha256: str
    size: int
    source: str
    read: Callable[[int, int], Iterator[bytes]]  # (first, length), from the shop
    changed: Callable[[], object] = lambda: None  # told when the shop's file is not the one that was hashed
    most: int = READS  # the pieces read at once from this source
    told: Callable[[], bytes | None] = lambda: None  # the digests of its pieces, as the source says them: no proof

    def __call__(self, first: int, length: int) -> Iterator[bytes]:
        return self.read(first, length)


@dataclass(frozen=True, slots=True)
class Order:
    """A game that is wanted here before anybody asks for it."""

    remote: Remote
    worth: float  # the consoles expected to ask for it; infinite: it never makes room
    title_id: str = ""
    always: bool = False  # at any hour: a copy that others wait for (mirroring.py)


@dataclass(frozen=True, slots=True)
class Kept:
    """A game that is here, on its way, or ordered; for the pages."""

    sha256: str
    size: int
    held: int
    whole: bool
    asked: float  # the consoles that asked for it lately, a count that fades
    worth: float  # what it was ordered for, 0 when it was not
    used: float | None  # unix time a console last took of it, or it was begun
    filling: bool  # being read before anybody asks
    no_room: bool = False  # ordered, and there is no room for it


@dataclass(eq=False, slots=True)
class _Passing:
    """A piece of a game that cannot be kept, in memory for those that take it together."""

    data: bytearray = field(default_factory=bytearray)
    done: Future[None] = field(default_factory=Future)  # never fails: `error` says what went wrong
    error: Exception | None = None
    used: float = 0.0  # monotonic


@dataclass(eq=False, slots=True)
class _Fetch:
    """A piece on its way from a shop."""

    game: _Game
    n: int
    remote: Remote
    wanted: bool  # a console waits for it; else it is read ahead
    fill: bool = False  # it was read before any console asked for the game
    started: bool = False
    arrived: int = 0  # bytes of it written so far
    done: Future[None] = field(default_factory=Future)  # never fails: `error` says what went wrong
    error: Exception | None = None


@dataclass(eq=False, slots=True)
class _Game:
    """A game kept here, whole or in part."""

    sha256: str
    size: int
    have: bytearray  # one byte a piece: 1 when it is here
    digests: bytearray  # 32 bytes a piece
    proven: bool  # the digests are those of the file the library lists, not only of what a shop sent
    whole: bool = False  # all here, and it is that file
    used: float = 0.0  # unix time
    gone: float | None = None  # since when the library does not list it
    readers: int = 0
    reserved: bool = False  # there was room for the whole of it when it was last begun
    remote: Remote | None = None  # where it was last read
    told: bytes | None = None  # what its source says of its pieces, asked once; empty when it says nothing of use
    asking: threading.Lock = field(default_factory=threading.Lock)  # held while its source is asked that
    checked: set[int] = field(default_factory=set)  # the pieces compared with their digest since the bridge started
    fetches: dict[int, _Fetch] = field(default_factory=dict)
    dirty: bool = True

    def length(self, n: int) -> int:
        return min(PIECE, self.size - n * PIECE)

    @property
    def held(self) -> int:
        """What it takes on the disk."""
        there = self.have.count(1)
        return there * PIECE - (PIECE - self.length(len(self.have) - 1) if there and self.have[-1] else 0)

    def digest(self, n: int) -> bytes:
        return bytes(self.digests[n * 32 : n * 32 + 32])


@dataclass(eq=False, slots=True)
class _Lane:
    """What is to be read from one shop: first what a console waits for, then what is read ahead of it, and only when
    there is nothing else the game ordered for later."""

    wanted: deque[_Fetch] = field(default_factory=deque)
    ahead: deque[_Fetch] = field(default_factory=deque)
    active: int = 0
    most: int = READS
    fill: tuple[_Game, Remote] | None = None
    filling: int = 0  # of `active`, those of an ordered game


@dataclass(frozen=True, slots=True)
class Standing:
    """How it goes, for the pages. The three counts are bytes since the bridge started."""

    on: bool
    games: int  # whole
    parts: int  # begun
    held: int  # bytes on the disk
    room: int  # the most it may take now
    sent: int  # to the consoles, of the games of the shops
    read: int  # from the shops for that
    dropped: int  # games that made room for others
    again: int  # of `read`, what had been here and made room less than `MISSED_FOR` ago
    early: int  # of `read`, what was read before anybody asked
    waiting: int  # games ordered and not whole yet, those without room apart
    no_room: int  # games ordered that there is no room for
    filling: bool  # one of them is being read now
    open: bool  # the hours allow it now
    folder: Path
    trouble: str = ""  # "unwritable", "full" or "newer"

    @property
    def spared(self) -> float | None:
        """The part of what was sent that was not read at a shop for it; None before anything was sent."""
        return max(0.0, 1 - self.read / self.sent) if self.sent else None


class Mismatch(UpstreamError):
    """What the shop sent is not the file that was hashed."""


class Sending:
    """One answer that reads a file of a shop. `close` ends it, whatever ended the answer; it may be called twice."""

    def __init__(self, cache: GameCache, remote: Remote, first: int, length: int, who: str) -> None:
        self.cache, self.remote, self.first, self.length, self.who = cache, remote, first, length, who
        self.game: _Game | None = None
        self.grows = False  # what is missing of it may be kept
        self._file: BinaryIO | None = None
        self._relay: Iterator[bytes] | None = None
        #: What was given of a slow piece before it could be checked, and where that begins.
        self._given: tuple[int, hashlib._Hash] | None = None
        #: Seconds so far spent on the disk, and waiting for the shop (network.py); the rest is the bridge's own.
        self.disk = self.shop = 0.0

    def close(self) -> None:
        self._let_go()
        self._hang_up()

    def _let_go(self) -> None:
        game, self.game = self.game, None
        if game is not None:
            self.cache._leave(game)
        if self._file is not None:
            self._file.close()
            self._file = None

    def _hang_up(self) -> None:
        relay, self._relay = self._relay, None
        if isinstance(relay, Generator):
            relay.close()

    async def __aiter__(self) -> AsyncIterator[bytes]:
        """The bytes, as they can be sent. Raises UpstreamError when they cannot all be had."""
        if await run_in_threadpool(self.cache._enter, self):
            await self.cache._cold(self.cache._settle, self)
        at, end = self.first, self.first + self.length
        ahead = self.length >= TAKES
        while at < end:
            game = self.game
            if game is None:
                async for data in self._passed_on(at, end):
                    yield data
                return
            n = at // PIECE
            stop, failures = min(end, (n + 1) * PIECE), 0
            while at < stop:
                state = self.cache._piece(self, game, n, ahead)
                if state == "here":
                    if self._given is not None:
                        await run_in_threadpool(self._as_given, at)
                    data = await run_in_threadpool(self._read, at, min(CHUNK, stop - at))
                    if not data:  # the file was cut or deleted behind our back, or the cache was just turned off
                        if not self.cache._holds(game):
                            self._let_go()
                            break
                        await run_in_threadpool(self.cache._lost, game, n)
                        failures += 1
                        if failures > 2:
                            raise UpstreamError("the disk does not give back what was written")
                        continue
                    at += len(data)
                    self.cache._count(sent=len(data))
                    yield data
                elif state == "unchecked":
                    began = time.perf_counter()
                    await run_in_threadpool(self.cache._check, game, n)
                    self.disk += time.perf_counter() - began
                elif not isinstance(state, _Fetch):  # `missing`: there is no room for it
                    async for data in self._passed_on(at, stop):
                        at += len(data)
                        yield data
                else:
                    async for data in self._as_it_arrives(state, at, stop):
                        at += len(data)
                        yield data
                    if state.error is None:
                        continue
                    if isinstance(state.error, OSError):  # the disk, not the shop: the console gets its game anyway
                        self.grows = False
                        continue
                    failures += 1
                    if failures > 1 or isinstance(state.error, Mismatch):
                        raise state.error
            if self._given is not None and self.game is not None and self.game.have[n]:
                await run_in_threadpool(self._as_given, at)
            self._given = None

    async def _wait(self, done: asyncio.Future[None], most: float | None = None) -> None:
        began = time.perf_counter()
        await asyncio.wait({done}, timeout=most)
        self.shop += time.perf_counter() - began

    async def _as_it_arrives(self, fetch: _Fetch, at: int, stop: int) -> AsyncIterator[bytes]:
        """Waits for a piece; one that is slow to come is given as it arrives, up to where it is."""
        done = asyncio.wrap_future(fetch.done)
        await self._wait(done, PATIENCE)
        if done.done():
            return
        self.cache._hurry(fetch)
        while not done.done():
            there = min(stop, fetch.n * PIECE + min(fetch.arrived, fetch.game.length(fetch.n) - HELD_BACK))
            if there <= at:
                await self._wait(done, 0.2)
                continue
            data = await run_in_threadpool(self._read, at, min(CHUNK, there - at))
            if not data:
                break
            if self._given is None:
                self._given = (at, hashlib.sha256())
            self._given[1].update(data)
            at += len(data)
            self.cache._count(sent=len(data))
            yield data
        await self._wait(done)
        if isinstance(fetch.error, Mismatch):
            raise fetch.error

    def _as_given(self, at: int) -> None:
        """What was given of a piece before it was checked must be what is on the disk now that it is."""
        if self._given is None:
            return
        (start, given), self._given = self._given, None
        kept = hashlib.sha256()
        while start < at and (data := self._read(start, min(CHUNK, at - start))):
            kept.update(data)
            start += len(data)
        if kept.digest() != given.digest():
            raise Mismatch("a piece was given before it proved wrong")

    async def _passed_on(self, at: int, stop: int) -> AsyncIterator[bytes]:
        """From the shop to the console, kept nowhere; with others that take the same game now, read once for all."""
        cache, together = self.cache, self.length >= TAKES
        cache._passes(self.remote.sha256, 1 if together else 0)
        try:
            while at < stop:
                piece = cache._pass(self.remote, at // PIECE) if together else None
                pieces = self._shared(piece, at, stop) if piece is not None else self._alone(at, stop, together)
                before = at
                async for data in pieces:
                    at += len(data)
                    cache._count(sent=len(data))
                    yield data
                if at == before:
                    raise UpstreamError("the shop closed the file early")
        finally:
            self._hang_up()
            cache._passes(self.remote.sha256, -1 if together else 0)

    async def _alone(self, at: int, stop: int, together: bool) -> AsyncIterator[bytes]:
        """Straight from the shop, up to the piece where somebody else takes the game too."""
        self._relay = iter(self.remote.read(at, stop - at))
        while True:
            data, took = await self.cache._cold(self._next, self._relay)
            self.shop += took
            if data is None:
                break
            n = at // PIECE
            self.cache._was_read(self.remote, n, len(data), took)
            at += len(data)
            edge = (n + 1) * PIECE
            if together and at >= edge and self.cache._crowded(self.remote.sha256):
                yield data
                break
            yield data
        self._hang_up()

    async def _shared(self, piece: _Passing, at: int, stop: int) -> AsyncIterator[bytes]:
        """One piece from memory, as it arrives there."""
        start = at - at % PIECE
        done, stop = asyncio.wrap_future(piece.done), min(stop, start + PIECE)
        while at < stop:
            data = bytes(piece.data[at - start : min(at + CHUNK, stop) - start])
            if data:
                at += len(data)
                yield data
            elif done.done():
                raise piece.error or UpstreamError("the shop closed the file early")
            else:
                await self._wait(done, 0.5)

    @staticmethod
    def _next(relay: Iterator[bytes]) -> tuple[bytes | None, float]:
        began = time.perf_counter()
        return next(relay, None), time.perf_counter() - began

    def _read(self, at: int, length: int) -> bytes:
        began = time.perf_counter()
        try:
            if self._file is None:
                if self.game is None:
                    return b""
                self._file = self.cache.path(self.game.sha256).open("rb", buffering=0)
            self._file.seek(at)
            return self._file.read(length)
        except OSError as error:
            log.warning("a kept game cannot be read back: %s", error.strerror or error)
            return b""
        finally:
            self.disk += time.perf_counter() - began


class GameCache:
    """The games kept, and the one place that reads the shops for the consoles. It outlives a settings reload."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.plan = CachePlan(enabled=False)
        self.folder = state_dir / FOLDER
        self.trouble = ""
        self._games: dict[str, _Game] = {}
        self._asked: dict[str, tuple[float, float]] = {}  # game -> how much it is asked for, as of when
        self._asked_dirty: set[str] = set()
        self._who: dict[tuple[str, str], float] = {}  # (game, console) -> when it counted last
        self._lanes: dict[str, _Lane] = {}
        self._active = 0
        self._room = 0
        self._sent = self._read = self._dropped = self._again = self._early = 0
        self._orders: dict[str, Order] = {}  # the most wanted first
        self._refused: set[str] = set()  # those there is no room for
        self._ready = False  # the orders are those of the settings and the library of now
        #: Nothing makes room before the first orders are there: they say what must stay (the application sets it).
        self.waits = False
        self._now = False  # what is ordered is read at any hour, until all of it is here
        self._fills = 0
        self._rests: dict[str, float] = {}  # shop -> until when nothing ordered is read there (monotonic)
        self.pace = 0  # bytes a second at most for what is ordered; 0: no limit
        self._crowd: dict[str, int] = {}  # game -> the answers that pass it on now
        self._passing: dict[tuple[str, int], _Passing] = {}
        self._limit: tuple[asyncio.AbstractEventLoop, CapacityLimiter] | None = None
        self._missed: dict[str, tuple[float, bytes]] = {}  # games that made room: when, and the pieces they had
        #: Told of each read at a shop: its source, the bytes, the seconds, whether they had been here (network.py).
        self.meter: Callable[..., None] | None = None
        self._lock = threading.Lock()
        self._files = threading.RLock()
        self._pool = ThreadPoolExecutor(MOST_READS + PASSING, thread_name_prefix="lantern-bridge-cache-read")
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._db_lock = threading.Lock()
        self._db = self._open()
        self._indexed: dict[str, IndexRef] = {}  # the files whose digests are known, as their hash
        self._documents: dict[str, bytes] = {}  # the indexes read last
        self._learned: dict[str, float] = {}  # hash -> when its digests came (monotonic)
        self._documents_lock = threading.Lock()
        self._load_indexes()

    # -- the file that says what is here ------------------------------------------------------------

    def _open(self) -> sqlite3.Connection | None:
        """Without this file nothing is kept: one of a newer bridge, or that cannot be used, is left as it is."""
        path = self.state_dir / FILE
        try:
            os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
            db = sqlite3.connect(path, check_same_thread=False)
            if db.execute("PRAGMA user_version").fetchone()[0] > SCHEMA:
                log.warning("%s is of a newer version: the games of the shops are not kept", path.name)
                db.close()
                self.trouble = "newer"
                return None
            db.executescript(_TABLES)
            db.execute(f"PRAGMA user_version = {SCHEMA}")
            db.commit()
            return db
        except (OSError, sqlite3.Error) as error:
            log.warning("the games of the shops are not kept: %s cannot be used (%s)", path.name, type(error).__name__)
            self.trouble = "unwritable"
            return None

    def _rows(self, sql: str, *args: object) -> list[tuple[object, ...]]:
        with self._db_lock:
            if self._db is None:
                return []
            try:
                return self._db.execute(sql, args).fetchall()
            except sqlite3.Error as error:
                log.warning("%s cannot be read: %s", FILE, error)
                return []

    def _write(self, *statements: tuple[str, list[tuple[object, ...]]]) -> bool:
        with self._db_lock:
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

    def path(self, sha256: str) -> Path:
        """Where the bytes of a game are; the same place on every machine that keeps it."""
        return self.folder / sha256[:2] / sha256

    # -- the settings ---------------------------------------------------------------------------------

    def configure(self, plan: CachePlan) -> None:
        """Follow the settings. Turned off, or moved to another folder, what was kept is deleted: a shop has it."""
        folder = Path(plan.directory) / "lantern-bridge-cache" if plan.directory else self.state_dir / FOLDER
        with self._lock:  # the shops may be others now: what was ordered still stays, and is not read before new orders
            self._ready = False
            self._rests.clear()
        with self._files:
            if self._db is None:
                self.plan, self.folder = plan, folder
                return
            for old in [Path(str(row[0])) for row in self._rows("SELECT folder FROM place")]:
                if old != folder or not plan.enabled:
                    self._empty(old)
            first = not self.plan.enabled or self.folder != folder
            self.plan, self.folder = plan, folder
            if not plan.enabled:
                self._write(("DELETE FROM place WHERE ?", [(1,)]))
                self.trouble = ""
                return
            self._write(("DELETE FROM place WHERE ?", [(1,)]), ("INSERT INTO place VALUES (?)", [(str(folder),)]))
            if first:
                self._load()
            self._look()

    def _empty(self, folder: Path) -> None:
        with self._lock:
            self._games.clear()
            self._missed.clear()
        self._write(("DELETE FROM games WHERE ?", [(1,)]), ("DELETE FROM dropped WHERE ?", [(1,)]))
        if folder.is_dir():
            for sub in folder.iterdir():
                if len(sub.name) == 2 and sub.is_dir():  # only what this module makes
                    shutil.rmtree(sub, ignore_errors=True)

    def _load(self) -> None:
        """What the last run left: each piece is compared with its digest before it is sent again."""
        learned = self._rows("SELECT p.sha256, p.digests FROM games g JOIN pieces p ON p.sha256 = g.sha256")
        proven = {str(sha256): digests for sha256, digests in learned if isinstance(digests, bytes)}
        games: dict[str, _Game] = {}
        for sha256, size, have, digests, whole, used in self._rows(
            "SELECT sha256, size, have, digests, whole, used FROM games"
        ):
            if not (isinstance(size, int) and isinstance(have, bytes) and isinstance(digests, bytes)):
                continue
            name, count = str(sha256), -(-size // PIECE)
            known = proven.get(name)
            if len(have) != count or len(digests) != 32 * count or not self.path(name).is_file():
                continue
            games[name] = _Game(
                name,
                size,
                bytearray(have),
                bytearray(known if known is not None and len(known) == 32 * count else digests),
                known is not None and len(known) == 32 * count,
                bool(whole) and known is not None,
                float(str(used)),
                dirty=False,
            )
        asked = {
            str(s): (count, at)
            for s, count, at in self._rows("SELECT sha256, count, at FROM asked")
            if isinstance(count, float) and isinstance(at, float)
        }
        missed = {
            str(s): (at, have)
            for s, at, have in self._rows("SELECT sha256, at, have FROM dropped ORDER BY at")
            if isinstance(at, float) and isinstance(have, bytes)
        }
        with self._lock:
            self._games, self._asked, self._missed = games, asked, missed
        self._write(
            (
                "DELETE FROM games WHERE sha256 = ?",
                [(r[0],) for r in self._rows("SELECT sha256 FROM games") if r[0] not in games],
            )
        )
        if self.folder.is_dir():  # a file nothing speaks of is of no use
            for sub in self.folder.iterdir():
                for file in sub.iterdir() if len(sub.name) == 2 and sub.is_dir() else ():
                    if file.name not in games:
                        file.unlink(missing_ok=True)

    # -- the room ---------------------------------------------------------------------------------------

    def _look(self) -> None:
        """How much may be kept now: the disk fills by other things too."""
        with self._lock:
            held = sum(game.held for game in self._games.values())
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            disk = shutil.disk_usage(self.folder)
            if not os.access(self.folder, os.W_OK):
                raise PermissionError(13, "not writable")
        except OSError as error:
            if self.trouble != "unwritable":
                log.warning("the games of the shops are not kept: %s cannot be written (%s)", self.folder, error)
            self.trouble, self._room = "unwritable", 0
            return
        spare = disk.free + held - int(disk.total * SPARE)
        limit = self.plan.gib << 30 if self.plan.gib else int((disk.free + held) * SHARE)
        self._room = max(0, min(limit, spare))
        self.trouble = "full" if spare < PIECE else ""

    def _lately(self, sha256: str, now: float) -> float:
        """The consoles that asked for it, those of a while ago counting for less."""
        count, at = self._asked.get(sha256, (0.0, now))
        return count * fading(now - at)

    def lately(self, sha256: str) -> float:
        with self._lock:
            return self._lately(sha256, time.time())

    def _score(self, sha256: str, now: float) -> float:
        order = self._orders.get(sha256)
        return max(self._lately(sha256, now), order.worth if order is not None else 0.0)

    @staticmethod
    def _busy(game: _Game, now: float) -> bool:
        return game.readers > 0 or bool(game.fetches) or now - game.used < BUSY

    def _make_room(self, sha256: str, size: int, now: float, *, early: bool = False) -> bool:
        """Whether `size` bytes of this game fit, once games asked for less have gone. A game being taken counts for
        its whole size: the rest of it is coming. `early`: nobody asked yet, so one worth as much stays; two that do
        not fit together would else take each other's place for ever."""
        with self._lock:
            others = [game for game in self._games.values() if game.sha256 != sha256]
            total = size + sum(game.size if game.reserved and self._busy(game, now) else game.held for game in others)
            mine, leaving = self._score(sha256, now), []
            idle = [(game.gone is None, self._score(game.sha256, now), game.used, game) for game in others]
            for listed, score, _, game in sorted(idle, key=lambda i: i[:3]):
                if total <= self._room:
                    break
                if self._busy(game, now) or self.waits:
                    continue
                if listed and (score > mine or score == inf or (early and score == mine)):
                    continue
                leaving.append(game)
                total -= game.held
            if total > self._room:
                return False
            for game in leaving:
                del self._games[game.sha256]
            self._dropped += len(leaving)
        self._miss(leaving, now)
        self._delete(leaving)
        return True

    def _miss(self, games: Collection[_Game], now: float) -> None:
        """These made room for others: read again soon, they will have been missed."""
        with self._lock:
            for game in games:
                self._missed.pop(game.sha256, None)  # it goes back in last: the first is the oldest
                self._missed[game.sha256] = (now, bytes(game.have))
            old = [s for s, (at, _) in self._missed.items() if now - at > MISSED_FOR]
            old += [s for s in list(self._missed)[: max(0, len(self._missed) - MISSED)] if s not in old]
            for sha256 in old:
                del self._missed[sha256]
            rows = [(g.sha256, *self._missed[g.sha256]) for g in games if g.sha256 in self._missed]
        self._write(
            ("INSERT OR REPLACE INTO dropped VALUES (?, ?, ?)", list(rows)),
            ("DELETE FROM dropped WHERE sha256 = ?", [(s,) for s in old]),
        )

    def _delete(self, games: Collection[_Game]) -> None:
        for game in games:
            log.debug("dropped %s (%d MiB)", game.sha256[:12], game.held >> 20)
            try:
                self.path(game.sha256).unlink(missing_ok=True)
            except OSError as error:
                log.warning("a kept game cannot be deleted: %s", error.strerror or error)
        if games:
            self._write(("DELETE FROM games WHERE sha256 = ?", [(game.sha256,) for game in games]))

    # -- what is sent -------------------------------------------------------------------------------------

    def send(self, remote: Remote, first: int, length: int, who: str = "") -> Sending:
        """The bytes of a shop's file for one answer: iterate it, then `close` it. `who`: the console, by any name;
        without one, nobody counts as having asked for it."""
        return Sending(self, remote, first, length, who)

    def asked(self, sha256: str, who: str) -> None:
        """This console takes this game, wherever it is: what is hot is known of the folders' games too."""
        if self._db is not None:
            self._ask(sha256, who, time.time())

    def score(self, sha256: str) -> float:
        """How much a game is wanted: the consoles that asked for it lately, or those expected to."""
        with self._lock:
            return self._score(sha256, time.time())

    def whole(self, sha256: str) -> bool:
        """Whether all of a game is here, and it is the file it should be."""
        with self._lock:
            game = self._games.get(sha256)
            return game is not None and game.whole

    def forget(self, games: Collection[str]) -> None:
        """These go now, whoever asked for them: nobody may have them from here any more."""
        with self._files:
            with self._lock:
                gone = [game for s in games if (game := self._games.pop(s, None)) is not None]
                for sha256 in games:
                    self._orders.pop(sha256, None)
                    self._refused.discard(sha256)
            self._delete(gone)

    def rested(self, source: str) -> None:
        """This source answers again: what is ordered of it is read without waiting any more."""
        with self._lock:
            self._rests.pop(source, None)

    def _ask(self, sha256: str, who: str, now: float) -> None:
        """This console takes this game: it counts once a day."""
        key = (sha256, who)
        with self._lock:
            if now - self._who.get(key, 0.0) < DAY:
                return
            self._who.pop(key, None)  # it goes back in last: the first is the oldest
            while len(self._who) >= REMEMBERED:
                del self._who[next(iter(self._who))]
            self._who[key] = now
            self._asked[sha256] = (self._score(sha256, now) + 1, now)
            self._asked_dirty.add(sha256)

    async def _cold[*A, R](self, work: Callable[[*A], R], *args: *A) -> R:
        """In a thread that may wait for long, of a number apart from those that send what is here."""
        loop = asyncio.get_running_loop()
        if self._limit is None or self._limit[0] is not loop:
            self._limit = loop, CapacityLimiter(COLD)
        return await to_thread.run_sync(work, *args, limiter=self._limit[1])

    def _enter(self, sending: Sending) -> bool:
        """Finds the game an answer reads; True when a place is to be made for it, or for the rest of it."""
        remote, now = sending.remote, time.time()
        if not self.plan.enabled or self._db is None or not remote.size:
            return False
        takes = sending.length >= TAKES
        if takes and sending.who:
            self._ask(remote.sha256, sending.who, now)
        with self._lock:
            game = self._games.get(remote.sha256)
            if game is not None:
                sending.grows = game.whole or (game.reserved and self._busy(game, now))
                game.readers += 1
                game.used, game.dirty, game.remote = now, True, remote
                sending.game = game
        return takes and not sending.grows

    def _settle(self, sending: Sending) -> None:
        """Makes the place of a game; without room, `sending.game` stays None. It may wait for files to be deleted."""
        remote, now, game = sending.remote, time.time(), sending.game
        with self._files:
            fits = not self.trouble and self._make_room(remote.sha256, remote.size, now)
            if game is not None:  # begun, and left for a while: the rest of it is kept too if it fits
                game.reserved = sending.grows = fits
                return
            if not fits:
                return
            with self._lock:
                game = self._games.get(remote.sha256)  # another answer was faster
            if game is None and (game := self._begin(remote)) is None:
                return
            with self._lock:
                self._games[remote.sha256] = game
                game.readers += 1
                game.used, game.reserved, game.remote = now, True, remote
                sending.game, sending.grows = game, True

    def _begin(self, remote: Remote) -> _Game | None:
        """An empty file for a game, with the digests its pieces must have when they are known."""
        count = -(-remote.size // PIECE)
        known = self._rows("SELECT digests FROM pieces WHERE sha256 = ? AND size = ?", remote.sha256, remote.size)
        proven = known[0][0] if known and isinstance(known[0][0], bytes) and len(known[0][0]) == 32 * count else None
        path = self.path(remote.sha256)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.open("wb").close()
        except OSError as error:
            log.warning("a game cannot be kept: %s", error.strerror or error)
            return None
        digests = bytearray(proven if proven is not None else 32 * count)
        return _Game(remote.sha256, remote.size, bytearray(count), digests, proven is not None)

    # -- what cannot be kept ---------------------------------------------------------------------------------

    def _passes(self, sha256: str, more: int) -> None:
        if more:
            with self._lock:
                self._crowd[sha256] = self._crowd.get(sha256, 0) + more
                if not self._crowd[sha256]:
                    del self._crowd[sha256]

    def _crowded(self, sha256: str) -> bool:
        with self._lock:
            return self._crowd.get(sha256, 0) > 1

    def _pass(self, remote: Remote, n: int) -> _Passing | None:
        """A piece for all those that take this game now; None for one alone, or when too many are in memory."""
        key, now = (remote.sha256, n), time.monotonic()
        with self._lock:
            piece = self._passing.get(key)
            if piece is not None and piece.error is None:
                piece.used = now
                return piece
            if self._crowd.get(remote.sha256, 0) < 2 or self._stop.is_set():
                return None
            if len(self._passing) >= PASSING:
                idle = [(p.used, k) for k, p in self._passing.items() if p.done.done()]
                if not idle:
                    return None
                del self._passing[min(idle)[1]]
            piece = self._passing[key] = _Passing(used=now)
        self._pool.submit(self._hold, remote, n, piece)
        return piece

    def _hold(self, remote: Remote, n: int, piece: _Passing) -> None:
        length, began = min(PIECE, remote.size - n * PIECE), time.perf_counter()
        for _ in (1, 2):
            piece.error = None
            try:
                have = len(piece.data)  # what was given stays given: only the rest is asked for again
                for data in remote.read(n * PIECE + have, length - have):
                    if self._stop.is_set():
                        raise UpstreamError("the bridge is stopping")
                    piece.data += data[: length - len(piece.data)]
                if len(piece.data) < length:
                    raise UpstreamError("the shop closed the file early")
                break
            except UpstreamError as caught:
                piece.error = caught
            except Exception as caught:  # whoever waits for it has to be told, whatever happened
                log.debug("source %s: a piece cannot be read", remote.source, exc_info=True)
                piece.error = UpstreamError(f"the shop cannot be read ({type(caught).__name__})")
        self._was_read(remote, n, len(piece.data), time.perf_counter() - began)
        piece.done.set_result(None)

    def _let_pass(self) -> None:
        """The pieces nobody reads any more leave the memory."""
        now = time.monotonic()
        with self._lock:
            for key in [k for k, p in self._passing.items() if p.done.done() and now - p.used > PASSING_FOR]:
                del self._passing[key]

    # -- what is ordered -------------------------------------------------------------------------------------

    def order(self, orders: Sequence[Order]) -> None:
        """What is wanted here before anybody asks, the most wanted first. It replaces what was ordered before."""
        with self._lock:
            self._orders = {order.remote.sha256: order for order in orders}
            self._refused &= set(self._orders)
            self._ready, self.waits = True, False

    def now(self) -> None:
        """Read what is ordered now, whatever the hour, until all of it is here."""
        with self._lock:
            self._now = True
            self._rests.clear()

    def _open_now(self) -> bool:
        first, last, hour = self.plan.ahead_from, self.plan.ahead_to, time.localtime().tm_hour
        if self._now or first == last:
            return True
        return first <= hour < last if first < last else hour >= first or hour < last

    def fill(self) -> None:
        """Gives each shop the next ordered game to read, when the hour allows it."""
        now = time.time()
        with self._lock:
            left = [o for s, o in self._orders.items() if (g := self._games.get(s)) is None or 0 in g.have]
            if not left:
                self._now = False
            if not self._open_now():
                left = [o for o in left if o.always]
            going = self.plan.enabled and self._db is not None and self._ready and not self.trouble
        chosen: dict[str, tuple[_Game, Remote]] = {}
        refused: set[str] = set()
        for order in left if going else ():
            source = order.remote.source
            if source in chosen or self._rests.get(source, 0.0) > time.monotonic():
                continue
            game = self._place(order.remote, now)
            if game is None:
                refused.add(order.remote.sha256)
            else:
                chosen[source] = game, order.remote
        with self._lock:
            if going:
                self._refused = refused
                if left and len(refused) == len(left):
                    self._now = False
            for lane in self._lanes.values():
                lane.fill = None
            for source, one in chosen.items():
                self._lanes.setdefault(source, _Lane(most=one[1].most)).fill = one
            self._pump()

    def _place(self, remote: Remote, now: float) -> _Game | None:
        """The place of an ordered game; None without room for it."""
        with self._files:
            if not self._make_room(remote.sha256, remote.size, now, early=True):
                return None
            with self._lock:
                game = self._games.get(remote.sha256)
            if game is None:
                game = self._begin(remote)
                if game is None:
                    return None
                game.used = now
                with self._lock:
                    self._games[remote.sha256] = game
            game.reserved, game.remote = True, remote
            return game

    def _next_fill(self, lane: _Lane) -> _Fetch | None:
        """The next piece of the game a shop is to give before anybody asks (`_lock` is held)."""
        if lane.fill is None:
            return None
        game, remote = lane.fill
        n = -1
        if self._games.get(game.sha256) is game and game.sha256 in self._orders:
            n = game.have.find(0)
            while n >= 0 and n in game.fetches:
                n = game.have.find(0, n + 1)
        if n < 0:
            lane.fill = None
            return None
        fetch = game.fetches[n] = _Fetch(game, n, remote, wanted=False, fill=True)
        return fetch

    def _holds(self, game: _Game) -> bool:
        with self._lock:
            return self._games.get(game.sha256) is game

    def _leave(self, game: _Game) -> None:
        with self._lock:
            game.readers -= 1
            game.used, game.dirty = time.time(), True
            self._pump()  # what was to be read ahead of it is not, unless somebody else takes it

    def _count(self, *, sent: int) -> None:
        with self._lock:
            self._sent += sent

    def _was_read(self, remote: Remote, n: int, count: int, took: float, *, early: bool = False) -> None:
        """A shop gave `count` bytes of the piece `n`."""
        with self._lock:
            at, had = self._missed.get(remote.sha256, (0.0, b""))
            again = n < len(had) and bool(had[n]) and time.time() - at <= MISSED_FOR
            self._read += count
            self._early += count if early else 0
            self._again += count if again else 0
        if self.meter is not None:
            self.meter(remote.source, count, took, again=again)

    def _piece(self, sending: Sending, game: _Game, n: int, ahead: bool) -> _Fetch | str:
        """Where a piece is: `here`, `unchecked` (since the bridge started), on its way, or `missing` for good."""
        with self._lock:
            if game.have[n]:
                state: _Fetch | str = "here" if n in game.checked else "unchecked"
            elif n not in game.fetches and not sending.grows:
                return "missing"
            else:
                state = self._want(game, n, sending.remote)
            if ahead and sending.grows and not game.whole:
                lane = self._lanes.setdefault(sending.remote.source, _Lane(most=sending.remote.most))
                for m in range(n + 1, min(n + 1 + AHEAD, len(game.have))):
                    if not game.have[m] and m not in game.fetches:
                        game.fetches[m] = fetch = _Fetch(game, m, sending.remote, wanted=False)
                        lane.ahead.append(fetch)
            self._pump()
            return state

    # -- what is read from the shops ------------------------------------------------------------------------

    def _want(self, game: _Game, n: int, remote: Remote) -> _Fetch:
        lane = self._lanes.setdefault(remote.source, _Lane(most=remote.most))
        fetch = game.fetches.get(n)
        if fetch is None:
            fetch = game.fetches[n] = _Fetch(game, n, remote, wanted=True)
            lane.wanted.append(fetch)
        elif not fetch.wanted:
            fetch.wanted = True
            if not fetch.started:
                fetch.remote = remote
                lane = self._lanes[fetch.remote.source]
                for other in self._lanes.values():
                    if fetch in other.ahead:
                        other.ahead.remove(fetch)
                lane.wanted.append(fetch)
        return fetch

    def _pump(self) -> None:
        """Starts what may be read now (`_lock` is held)."""
        for lane in self._lanes.values():
            while lane.wanted and lane.active < lane.most and self._active < MOST_READS:
                self._start(lane, lane.wanted.popleft())
            while (
                lane.ahead
                and not lane.wanted
                and lane.active < min(READS_AHEAD, lane.most)
                and self._active < MOST_READS
            ):
                fetch = lane.ahead.popleft()
                if fetch.game.readers:
                    self._start(lane, fetch)
                else:  # nobody takes it any more
                    self._end(fetch, UpstreamError("nobody waits for it"))
            while (
                not lane.wanted
                and not lane.ahead
                and lane.filling < FILLS
                and self._fills < MOST_FILLS
                and self._active < MOST_READS
                and (filled := self._next_fill(lane)) is not None
            ):
                lane.filling += 1
                self._fills += 1
                self._start(lane, filled)

    def _start(self, lane: _Lane, fetch: _Fetch) -> None:
        fetch.started = True
        lane.active += 1
        self._active += 1
        try:
            self._pool.submit(self._fetch, lane, fetch)
        except RuntimeError:  # the bridge is stopping
            self._over(lane, fetch)
            lane.fill = None
            self._end(fetch, UpstreamError("the bridge is stopping"))

    def _over(self, lane: _Lane, fetch: _Fetch) -> None:
        lane.active -= 1
        self._active -= 1
        if fetch.fill:
            lane.filling -= 1
            self._fills -= 1

    @staticmethod
    def _end(fetch: _Fetch, error: Exception | None) -> None:
        fetch.error = error
        fetch.game.fetches.pop(fetch.n, None)
        fetch.done.set_result(None)

    def _hurry(self, fetch: _Fetch) -> None:
        """A console has waited long enough: its piece does not wait for its turn any more."""
        with self._lock:
            lane = self._lanes[fetch.remote.source]
            if not fetch.started and self._active < MOST_READS and fetch in lane.wanted:
                lane.wanted.remove(fetch)
                self._start(lane, fetch)

    def _fetch(self, lane: _Lane, fetch: _Fetch) -> None:
        game, digest = fetch.game, b""
        error: Exception | None = None
        try:
            for attempt in (1, 2):
                try:
                    digest = self._bring(fetch)
                except Mismatch:
                    if attempt == 2:
                        raise
                    log.info("source %s: a piece arrived damaged; reading it again", fetch.remote.source)
                    continue
                break
        except Mismatch as caught:
            error = caught
            log.warning("source %s: a file is not the one that was hashed any more", fetch.remote.source)
            fetch.remote.changed()
        except (UpstreamError, OSError) as caught:
            error = caught
            log.debug("source %s: a piece cannot be kept: %s", fetch.remote.source, caught)
        except Exception as caught:  # whoever waits for it has to be told, whatever happened
            log.debug("source %s: a piece cannot be read", fetch.remote.source, exc_info=True)
            error = UpstreamError(f"the shop cannot be read ({type(caught).__name__})")
        with self._lock:
            if error is None:
                game.have[fetch.n] = 1
                game.checked.add(fetch.n)
                if not game.proven:
                    game.digests[fetch.n * 32 : fetch.n * 32 + 32] = digest
                elif 0 not in game.have:
                    game.whole = True
                game.dirty = True
            self._over(lane, fetch)
            if fetch.fill and error is not None:  # this shop is left alone for a while, the consoles apart
                lane.fill = None
                self._rests[fetch.remote.source] = time.monotonic() + REST
            self._end(fetch, error)
            self._pump()

    def _bring(self, fetch: _Fetch) -> bytes:
        """Reads a piece from its shop into its file; its digest."""
        game, n, length = fetch.game, fetch.n, fetch.game.length(fetch.n)
        disk = shutil.disk_usage(self.folder)
        if disk.free - length < disk.total * SPARE:
            self.trouble = "full"
            raise OSError(28, "the disk is almost full")
        due = self._due(fetch)
        digest, fetch.arrived = hashlib.sha256(), 0
        began, held = time.perf_counter(), 0.0
        pieces = fetch.remote.read(n * PIECE, length)
        with self.path(game.sha256).open("r+b", buffering=0) as file:
            file.seek(n * PIECE)
            for data in pieces:
                if self._stop.is_set():
                    raise UpstreamError("the bridge is stopping")
                part = data[: length - fetch.arrived]
                digest.update(part)
                view = memoryview(part)
                while view:
                    view = view[file.write(view) :]
                fetch.arrived += len(part)
                if fetch.fill:
                    held += self._slow_down(fetch, time.perf_counter() - began)
        self._was_read(fetch.remote, n, fetch.arrived, time.perf_counter() - began - held, early=fetch.fill)
        if fetch.arrived != length:
            raise UpstreamError("the shop closed the file early")
        if due is not None and digest.digest() != due:
            raise Mismatch("the shop sent another file than the one that was hashed")
        return digest.digest()

    @staticmethod
    def _due(fetch: _Fetch) -> bytes | None:
        """The digest a piece must have: the one that was proven, else the one its source gives. The latter only finds a
        damaged piece early: the whole game is still compared with its own hash before it counts as whole."""
        game, n = fetch.game, fetch.n
        if game.proven:
            return game.digest(n)
        with game.asking:
            if game.told is None:
                told = fetch.remote.told() or b""
                game.told = told if len(told) == 32 * len(game.have) else b""
        return game.told[n * 32 : n * 32 + 32] or None

    def _slow_down(self, fetch: _Fetch, took: float) -> float:
        """Keeps to the pace of what nobody waits for, until a console does; the seconds spent on that."""
        spent = 0.0
        while self.pace and not fetch.wanted and not self._stop.is_set():
            left = fetch.arrived * max(1, self._fills) / self.pace - took - spent
            if left <= 0:
                break
            began = time.perf_counter()
            self._stop.wait(min(left, 0.25))
            spent += time.perf_counter() - began
        return spent

    # -- checks ------------------------------------------------------------------------------------------------

    def _check(self, game: _Game, n: int) -> bool:
        """Compares a piece on the disk with its digest; one that differs is forgotten, and read again."""
        digest, left = hashlib.sha256(), game.length(n)
        try:
            with self.path(game.sha256).open("rb", buffering=0) as file:
                file.seek(n * PIECE)
                while left and (data := file.read(min(CHUNK, left))):
                    digest.update(data)
                    left -= len(data)
        except OSError:
            left = 1
        if not left and digest.digest() == game.digest(n):
            with self._lock:
                game.checked.add(n)
            return True
        log.warning("a piece of a kept game was damaged on the disk; it is read again")
        self._lost(game, n)
        return False

    def _lost(self, game: _Game, n: int) -> None:
        with self._lock:
            game.have[n], game.whole, game.dirty = 0, False, True
            game.checked.discard(n)
        path = self.path(game.sha256)
        if not path.exists():  # the whole file went: a new one takes the pieces
            with self._files, self._lock:
                if self._games.get(game.sha256) is game and not path.exists():
                    game.have[:] = bytes(len(game.have))
                    game.checked.clear()
                    try:
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.open("wb").close()
                    except OSError as error:
                        log.warning("a game cannot be kept: %s", error.strerror or error)

    def _prove(self, game: _Game) -> None:
        """A game that is all here, and whose pieces were never compared with anything: is it the one it should be?"""
        whole = hashlib.sha256()
        try:
            with self.path(game.sha256).open("rb", buffering=0) as file:
                while data := file.read(1 << 20):
                    if self._stop.is_set():
                        return
                    whole.update(data)
        except OSError as error:
            log.warning("a kept game cannot be read back: %s", error.strerror or error)
        if whole.hexdigest() == game.sha256:
            with self._lock:
                game.proven = game.whole = game.dirty = True
            self.learn(game.sha256, game.size, bytes(game.digests))
            return
        log.warning("a kept game is not the file the library lists; it is dropped")
        with self._files:
            with self._lock:
                if self._games.get(game.sha256) is not game:
                    return
                del self._games[game.sha256]
            self._delete([game])
        if game.remote is not None:
            game.remote.changed()

    def learn(self, sha256: str, size: int, digests: bytes) -> None:
        """The digests of the pieces of a file, from the very read that gave its SHA-256."""
        raw = index_document(sha256, size, digests)
        ref = IndexRef(size, len(raw), hashlib.sha256(raw).hexdigest())
        with self._lock:
            now = time.monotonic()
            self._learned = {s: at for s, at in self._learned.items() if now - at < FRESH} | {sha256: now}
        if self._write(
            ("INSERT OR REPLACE INTO pieces VALUES (?, ?, ?)", [(sha256, size, digests)]),
            ("INSERT OR REPLACE INTO indexes VALUES (?, ?, ?)", [(sha256, ref.size, ref.sha256)]),
        ):
            with self._lock:
                self._indexed[sha256] = ref

    def listed(self, relayed: Collection[str], known: Collection[str]) -> None:
        """What the library offers from a shop now, and every hash it knows: what left it goes a day later."""
        now, kept = time.time(), set(relayed)
        with self._lock:
            for game in self._games.values():
                game.gone = None if game.sha256 in kept else (game.gone or now)
        here, recent = set(known), time.monotonic() - FRESH
        with self._lock:
            unknown = [s for s in self._indexed if s not in here and self._learned.get(s, recent) <= recent]
            for sha256 in unknown:
                del self._indexed[sha256]
        if unknown:
            gone: list[tuple[object, ...]] = [(sha256,) for sha256 in unknown]
            self._write(("DELETE FROM pieces WHERE sha256 = ?", gone), ("DELETE FROM indexes WHERE sha256 = ?", gone))

    # -- the chunk indexes of the files -----------------------------------------------------------------------------

    def _load_indexes(self) -> None:
        found = self._rows(
            "SELECT p.sha256, p.size, i.size, i.digest FROM pieces p LEFT JOIN indexes i ON i.sha256 = p.sha256"
        )
        made: list[tuple[object, ...]] = []
        for sha256, of, size, digest in found:
            if not isinstance(of, int):
                continue
            if not isinstance(size, int) or not isinstance(digest, str):  # learned by an older bridge
                raw = self._document(str(sha256), of)
                if raw is None:
                    continue
                size, digest = len(raw), hashlib.sha256(raw).hexdigest()  # noqa: PLW2901
                made.append((sha256, size, digest))
            self._indexed[str(sha256)] = IndexRef(of, size, digest)
        if made:
            self._write(("INSERT OR REPLACE INTO indexes VALUES (?, ?, ?)", made))

    def _document(self, sha256: str, size: int) -> bytes | None:
        rows = self._rows("SELECT digests FROM pieces WHERE sha256 = ? AND size = ?", sha256, size)
        digests = rows[0][0] if rows else None
        if not isinstance(digests, bytes) or len(digests) != 32 * -(-size // PIECE):
            return None
        return index_document(sha256, size, digests)

    def knows(self, sha256: str) -> bool:
        """Whether the digests of the pieces of this file are known."""
        return sha256 in self._indexed

    def chunks_of(self, sha256: str, size: int) -> IndexRef | None:
        """What to say of the chunk index of a file; None when it has none, or is a single piece, of which its own
        SHA-256 says as much."""
        ref = self._indexed.get(sha256)
        return ref if ref is not None and ref.of == size and PIECE < size <= PIECE * CHUNKS_LIMIT else None

    def chunk_index(self, sha256: str) -> bytes | None:
        """The bytes of the chunk index of a file."""
        ref = self._indexed.get(sha256)
        if ref is None:
            return None
        with self._documents_lock:  # a thousand consoles ask for the same one together: it is made once
            raw = self._documents.pop(sha256, None) or self._document(sha256, ref.of)
            if raw is not None:
                self._documents[sha256] = raw  # it goes back in last: the first is the oldest
                while len(self._documents) > INDEXES:
                    del self._documents[next(iter(self._documents))]
            return raw

    # -- by itself -----------------------------------------------------------------------------------------------

    def start(self) -> None:
        """Runs what the cache does by itself; once, whatever the number of settings reloads."""
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="lantern-bridge-cache", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        tended = 0.0
        while not self._stop.wait(WRITE_EVERY):
            try:
                self.save()
                if time.monotonic() - tended >= TEND_EVERY:
                    tended = time.monotonic()
                    self.tend()
                self.fill()
                self._let_pass()
                self.prove()
            except Exception:
                log.exception("the kept games could not be looked after; trying again")

    def prove(self) -> None:
        with self._lock:
            waiting = [g for g in self._games.values() if not g.proven and not g.fetches and 0 not in g.have]
        for game in waiting:
            self._prove(game)

    def save(self) -> None:
        """Writes down what changed. What a crash loses is read again."""
        with self._lock:
            games = [
                (g.sha256, g.size, bytes(g.have), bytes(g.digests), int(g.whole), g.used)
                for g in self._games.values()
                if g.dirty
            ]
            for game in self._games.values():
                game.dirty = False
            asked = [(sha256, *self._asked[sha256]) for sha256 in self._asked_dirty if sha256 in self._asked]
            self._asked_dirty.clear()
        if games or asked:
            self._write(
                ("INSERT OR REPLACE INTO games VALUES (?, ?, ?, ?, ?, ?)", list(games)),
                ("INSERT OR REPLACE INTO asked VALUES (?, ?, ?)", list(asked)),
            )

    def tend(self, now: float | None = None) -> None:
        """Keeps to the room there is, and lets go of what the library does not list any more."""
        now = time.time() if now is None else now
        if not self.plan.enabled or self._db is None:
            return
        with self._files:
            self._look()
            with self._lock:
                made_room: list[_Game] = []
                leaving = [
                    g
                    for g in self._games.values()
                    if g.gone is not None and now - g.gone > GONE and not self._busy(g, now)
                ]
                total = sum(g.held for g in self._games.values()) - sum(g.held for g in leaving)
                rest = [g for g in self._games.values() if g not in leaving and not self._busy(g, now)]
                for game in sorted(rest, key=lambda g: (g.gone is None, self._score(g.sha256, now), g.used)):
                    if total <= self._room or self.waits:
                        break
                    leaving.append(game)
                    made_room.append(game)
                    total -= game.held
                    self._dropped += 1
                for game in leaving:
                    del self._games[game.sha256]
                old = [s for s in self._asked if self._score(s, now) < 0.01 and s not in self._games]
                for sha256 in old:
                    del self._asked[sha256]
            self._miss(made_room, now)
            self._delete(leaving)
            if old:
                self._write(("DELETE FROM asked WHERE sha256 = ?", [(s,) for s in old]))

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
        self._pool.shutdown(wait=False, cancel_futures=True)
        self.save()
        with self._db_lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def standing(self) -> Standing:
        with self._lock:
            whole = sum(g.whole for g in self._games.values())
            return Standing(
                on=self.plan.enabled,
                games=whole,
                parts=sum(1 in g.have for g in self._games.values()) - whole,
                held=sum(g.held for g in self._games.values()),
                room=self._room,
                sent=self._sent,
                read=self._read,
                dropped=self._dropped,
                again=self._again,
                early=self._early,
                waiting=sum(
                    s not in self._refused and ((g := self._games.get(s)) is None or 0 in g.have) for s in self._orders
                ),
                no_room=len(self._refused),
                filling=self._fills > 0,
                open=self._open_now(),
                folder=self.folder,
                trouble=self.trouble,
            )

    def kept(self) -> list[Kept]:
        """The games here, and those ordered that are not here yet."""
        now = time.time()
        with self._lock:
            filling = {lane.fill[0].sha256 for lane in self._lanes.values() if lane.fill is not None}
            sizes = {s: o.remote.size for s, o in self._orders.items()} | {
                g.sha256: g.size for g in self._games.values() if 1 in g.have or g.sha256 in filling
            }
            return [
                Kept(
                    s,
                    size,
                    game.held if (game := self._games.get(s)) is not None else 0,
                    game is not None and game.whole,
                    self._lately(s, now),
                    self._orders[s].worth if s in self._orders else 0.0,
                    game.used if game is not None else None,
                    s in filling,
                    s in self._refused,
                )
                for s, size in sizes.items()
            ]
