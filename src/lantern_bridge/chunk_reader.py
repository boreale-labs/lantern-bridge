# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The files hashed before the bridge kept the digests of their pieces: read again, slowly, for their chunk index.

A chunk index (SPEC.md § 22.4, § 22.5) lets a client check a file piece by piece as it comes. A new file gets its own
from the read that gives its hash. The others are read here, once, and only where that costs nobody anything:

- **the files of the folders that are near.** Those of a shop, or of a folder the settings say is slow, are left
  alone: they get their index when the cache has them whole (`GameCache._prove`), without another read there;
- **a piece at a time**, the file closed in between, resting after each as long as it took, and nine times as long
  while a file is being sent: the slower the disk answers, the less it is asked. New files are hashed first;
- **one file after another, the smallest first.** What is learned is written at once, so that a bridge that starts
  again goes on with the next file; only the one being read is begun again.

Each change of the library makes every console read a part of it again. What is learned is therefore said at once, when
nothing is left to read, or once a day while there is (`BridgeLibrary.announce_chunks`).
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from typing import TYPE_CHECKING, NamedTuple

from lantern.server.file_index import Row

from lantern_bridge import game_cache
from lantern_bridge.game_cache import Pieces
from lantern_bridge.split import stat_of
from lantern_bridge.upstream import BridgeLibrary

if TYPE_CHECKING:
    from lantern_bridge.runtime import Runtime

log = logging.getLogger("lantern_bridge.chunks")

#: How long to rest after a piece, in times what it took: when nothing is being sent, and when something is.
REST, REST_SENDING = 1.0, 9.0
#: The longest rest, in seconds.
REST_MOST = 30.0
#: Seconds between two looks at what there is to read, once there is nothing.
IDLE = 60.0
#: Seconds before a file that could not be read is tried again.
RETRY = 3600.0
#: Seconds between two announcements: once all is read, and while there is still something to read.
SAID_EVERY, SAID_MEANWHILE = 3600.0, 86400.0


class Standing(NamedTuple):
    known: int  # files whose index is known
    left: int  # files to read again
    left_bytes: int
    far: int  # files of a shop or a slow folder, which wait until they are kept here


class ChunkReader:
    def __init__(self, runtime: Runtime) -> None:
        self.runtime = runtime
        self._failed: dict[tuple[str, str], float] = {}  # file -> when to try again (monotonic)
        self._began = time.monotonic()
        self._said: float | None = None

    def _sorted(self) -> tuple[int, dict[str, list[Row]], int]:
        """How many files have an index, the copies of each that may be read for it, and how many are far."""
        cache, near = self.runtime.cache, set(self.runtime.roots) - self.runtime.projection.slow
        known: set[str] = set()
        far: set[str] = set()
        left: dict[str, list[Row]] = {}
        for row in self.runtime.index.hashed() if cache is not None else ():
            if cache is None or row.sha256 is None or row.size <= game_cache.PIECE:
                continue
            if cache.knows(row.sha256):
                known.add(row.sha256)
            elif row.source in near:
                left.setdefault(row.sha256, []).append(row)
            else:
                far.add(row.sha256)
        return len(known), left, len(far - set(left))

    def standing(self) -> Standing:
        known, left, far = self._sorted()
        return Standing(known, len(left), sum(rows[0].size for rows in left.values()), far)

    def next(self) -> Row | None:
        """The file to read now: the smallest."""
        now = time.monotonic()
        ready = [
            row
            for rows in self._sorted()[1].values()
            for row in rows
            if self._failed.get((row.source, row.path), 0.0) <= now
        ]
        return min(ready, key=lambda row: (row.size, row.source, row.path), default=None)

    def run(self, stop: threading.Event) -> None:
        while not self.runtime.listed and not stop.wait(1.0):
            pass  # the library is being filled for the first time
        while not stop.is_set():
            wait = IDLE
            try:
                row = self.next()
                if row is not None:
                    self.read(row, stop)
                    wait = 0.0
                self.say(finished=row is None)
            except Exception:
                log.exception("the files could not be read again for their chunk index; trying again")
                wait = IDLE
            stop.wait(wait)

    def read(self, row: Row, stop: threading.Event) -> bool:
        """Reads a file again; whether its index is known now. One that is not what its hash says is hashed again."""
        cache, root = self.runtime.cache, self.runtime.roots[row.source]
        if cache is None or row.sha256 is None:
            return False
        whole, pieces, at = hashlib.sha256(), Pieces(), 0
        try:
            same = stat_of(root, row.path) == (row.size, row.mtime_ns)
            while same and at < row.size:
                while self.runtime.hashing and not stop.is_set():
                    stop.wait(1.0)
                if stop.is_set():
                    return False
                began = time.monotonic()
                for data in self.runtime.projection.read(row, at, min(game_cache.PIECE, row.size - at)):
                    whole.update(data)
                    pieces.update(data)
                    at += len(data)
                took = time.monotonic() - began
                stop.wait(min(REST_MOST, took * (REST_SENDING if self.runtime.traffic.sending() else REST)))
                same = stat_of(root, row.path) == (row.size, row.mtime_ns)
        except OSError as error:
            log.debug("source %s: %s cannot be read again: %s", row.source, row.path, error)
            same = False
        if not same:  # the next scan sees what became of it
            self._failed[(row.source, row.path)] = time.monotonic() + RETRY
            return False
        if whole.hexdigest() != row.sha256:
            log.warning("source %s: a file is not the one that was hashed any more; it is hashed again", row.source)
            self.runtime.rehash([(row.source, row.path)])
            return False
        cache.learn(row.sha256, row.size, pieces.digests())
        log.debug("source %s: read %s again for its chunk index", row.source, row.path)
        return True

    def say(self, *, finished: bool) -> int:
        """Announces what was learned, when it is time to; how many files."""
        library, now = self.runtime.projection.library, time.monotonic()
        since = now - (self._began if self._said is None else self._said)
        due = SAID_MEANWHILE if not finished else 0.0 if self._said is None else SAID_EVERY
        if since < due or not isinstance(library, BridgeLibrary) or not (count := library.announce_chunks()):
            return 0
        self._said = now
        log.info("the chunk indexes of %d files are announced", count)
        return count
