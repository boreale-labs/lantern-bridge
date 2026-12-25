# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What needs the operators' attention, over time: when each problem began, changed and ended.

The home page (``admin/attention.py``) says what is wrong now. ``admin/watching.py`` gives it here with each pass, for
whoever is told away from the pages: the operators' feed (``feeds/``) reads `Watch.listed()`, their notifications and
e-mails (``alerts.py``) what goes on and what they were told of it, and `Watch.look()` gives back what just changed.

A problem is one line for as long as it lasts, however often it is met. It ends once it was gone for `SETTLED`
seconds, and one that comes back within `AGAIN` is the same one: a source that flickers makes one line, not fifty.
What waits for somebody (requests, pairings, messages) is one problem with a number, whatever the number.

Nothing here names a person, a console, a game or a token, nor holds a path, an address or the words of an error: a text
of the catalogs, the id of a source, the name of a mirror or the number of a version, and a count.

``problems.sqlite3`` (0600, ``user_version`` is its schema) is not in the bridge's backup. One of a newer schema is left
alone, and nothing is then followed.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from collections.abc import Collection
from dataclasses import dataclass, replace
from pathlib import Path

log = logging.getLogger("lantern_bridge.problems")

FILE = "problems.sqlite3"
SCHEMA = 1
SETTLED = 300.0  # seconds a problem must be gone for before it is over
AGAIN = 3600.0  # seconds after its end in which it is the same one that comes back
KEEP = 30 * 86400.0  # those that are over
MOST = 200  # given at once

_COLUMNS = "key, level, text, name, count, page, private, began, changed, ended"


class ProblemsOff(RuntimeError):
    """The file cannot be used: written by a newer version, or not readable."""


@dataclass(frozen=True, slots=True)
class Seen:
    """A problem as it is met now."""

    key: str  # what it is about: the same as long as it is the same problem
    level: str  # as on the home page: bad, wait or info
    text: str  # English, translated by the reader
    page: str  # where to deal with it
    name: str = ""  # fills {name}: the id of a source, the name of a mirror, or a version
    count: int = 0  # how many wait, when that is what it says
    private: bool = False  # only for who may open `page`


@dataclass(frozen=True, slots=True)
class Problem:
    seen: Seen
    began: float
    changed: float  # when it began, turned into something else, came back or ended: never for a mere count
    ended: float | None  # None: it goes on

    @property
    def id(self) -> str:
        """The same for good, whatever becomes of it."""
        return f"{self.seen.key} {int(self.began)}"


@dataclass(frozen=True, slots=True)
class Alert:
    """What the operators were told of a problem, for as long as it matters (``alerts.py``)."""

    subjects: tuple[str, ...] = ()  # those under which it was told, and not yet told to be over
    ends: tuple[float, ...] = ()  # when it was told to be over, in the last day


# -- what became of it -----------------------------------------------------------------------------------------------


def _problem(row: tuple[str, str, str, str, int, str, int, float, float, float | None]) -> Problem:
    key, level, text, name, count, page, private, began, changed, ended = row
    return Problem(Seen(key, level, text, page, name, count, bool(private)), began, changed, ended)


class Watch:
    """The problems of a bridge, looked at with each pass."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._gone: dict[str, float] = {}  # key -> since when a problem that goes on is not met any more
        self._met: set[str] = set()  # those of the last look
        self._db: sqlite3.Connection | None = None
        self.locked: str | None = None  # why the file cannot be used
        try:
            self._db = self._open()
        except (OSError, sqlite3.Error, ProblemsOff) as error:
            self.locked = str(error) if isinstance(error, ProblemsOff) else f"{path.name}: {type(error).__name__}"
            log.warning("the problems are not followed: %s", self.locked)

    def _open(self) -> sqlite3.Connection:
        os.close(os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600))  # SQLite gives its journal the same mode
        db = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
        try:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA:
                raise ProblemsOff(f"{self.path.name} is of schema {version}, this version reads up to {SCHEMA}")
            db.execute(
                "CREATE TABLE IF NOT EXISTS problems (key TEXT NOT NULL, level TEXT NOT NULL, text TEXT NOT NULL, "
                "name TEXT NOT NULL, count INTEGER NOT NULL, page TEXT NOT NULL, private INTEGER NOT NULL, "
                "began REAL NOT NULL, changed REAL NOT NULL, ended REAL, PRIMARY KEY (key, began))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS alerts (key TEXT PRIMARY KEY, subjects TEXT NOT NULL, ends TEXT NOT NULL)"
            )
            db.execute(f"PRAGMA user_version = {SCHEMA}")
            db.commit()
        except BaseException:
            db.close()
            raise
        return db

    def _ready(self) -> sqlite3.Connection:
        if self._db is None:
            raise ProblemsOff(self.locked or f"{self.path.name} is closed")
        return self._db

    def _read(self, where: str, *values: object) -> list[Problem]:
        rows = self._ready().execute(f"SELECT {_COLUMNS} FROM problems WHERE {where}", values)  # noqa: S608
        return [_problem(row) for row in rows.fetchall()]

    def look(self, found: Collection[Seen], unsure: Collection[str] = (), at: float | None = None) -> list[Problem]:
        """Notes what is wrong now, and gives back what began, changed, came back or ended since the last look."""
        at = time.time() if at is None else at
        met = {one.key: one for one in found}
        with self._lock:
            self._met = set(met)
            going = {p.seen.key: p for p in self._read("ended IS NULL")}
            kept: list[Problem] = []  # as they were but for a number: nobody is told
            told: list[Problem] = []
            for key, one in met.items():
                self._gone.pop(key, None)
                was = going.get(key) or self._lately(key, at)
                if was is None:
                    told.append(Problem(one, at, at, None))
                elif was.ended is not None or replace(was.seen, count=one.count) != one:
                    told.append(replace(was, seen=one, changed=at, ended=None))
                elif was.seen != one:
                    kept.append(replace(was, seen=one))
            for key, was in going.items():
                if key in met or key in unsure:
                    continue
                since = self._gone.setdefault(key, at)
                if at - since >= SETTLED:
                    del self._gone[key]
                    told.append(replace(was, changed=at, ended=since))
            self._write([*kept, *told], at)
        return told

    def _lately(self, key: str, at: float) -> Problem | None:
        """The last one of this key, when it ended so little ago that it is the same."""
        return next(iter(self._read("key = ? AND ended >= ? ORDER BY began DESC LIMIT 1", key, at - AGAIN)), None)

    def _write(self, problems: Collection[Problem], at: float) -> None:
        if not problems:
            return
        rows = [
            (s.key, s.level, s.text, s.name, s.count, s.page, int(s.private), p.began, p.changed, p.ended)
            for p in problems
            for s in (p.seen,)
        ]
        with self._ready() as db:
            db.executemany(f"INSERT OR REPLACE INTO problems ({_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?)", rows)  # noqa: S608
            db.execute("DELETE FROM problems WHERE ended < ?", (at - KEEP,))

    def listed(self) -> list[Problem]:
        """Those that go on, then those that ended in the last thirty days, each the latest first."""
        with self._lock:
            return self._read("1 ORDER BY ended IS NOT NULL, changed DESC, key LIMIT ?", MOST)

    # -- what the operators are told of them -----------------------------------------------------------------------

    def going(self) -> list[tuple[Problem, bool]]:
        """Those that are not over, the latest first, each with whether the last look met it: one that flickers, or
        that cannot be told yet, goes on without being met."""
        with self._lock:
            found = self._read("ended IS NULL ORDER BY changed DESC, key")
            return [(p, p.seen.key in self._met) for p in found]

    def last(self, key: str) -> Problem | None:
        """The last problem of this key."""
        with self._lock:
            return next(iter(self._read("key = ? ORDER BY began DESC LIMIT 1", key)), None)

    def find(self, ident: str) -> Problem | None:
        """The problem of this `Problem.id`; None once it was erased."""
        key, _, began = ident.rpartition(" ")
        if not began.isdecimal():
            return None
        with self._lock:
            return next(iter(self._read("key = ? AND CAST(began AS INTEGER) = ?", key, int(began))), None)

    def alerts(self) -> dict[str, Alert]:
        with self._lock:
            rows = self._ready().execute("SELECT key, subjects, ends FROM alerts").fetchall()
        return {key: Alert(tuple(subjects.split()), tuple(map(float, ends.split()))) for key, subjects, ends in rows}

    def note(self, key: str, alert: Alert) -> None:
        """Keeps what was told of a problem; one with nothing in it is forgotten."""
        with self._lock, self._ready() as db:
            if alert == Alert():
                db.execute("DELETE FROM alerts WHERE key = ?", (key,))
            else:
                said = (key, " ".join(alert.subjects), " ".join(map(str, alert.ends)))
                db.execute("INSERT OR REPLACE INTO alerts VALUES (?,?,?)", said)

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None
