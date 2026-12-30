# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the administration pages remember across restarts: the traffic by day, the machines seen, the journal.

The traffic is counters only (requests, bytes sent, errors) by day and by machine; no path, no query, no token,
no body. The journal is the events worth a line (a scan that found changes, a source gone and back, a device
paired, a setting saved...): a kind, a subject (a source id, an account) and a short detail, never a path or a
title. A day older than `KEEP_DAYS` is dropped.

Beside them, and kept for good, is when this server first offered each version of the library (`arrivals`): its
application id, its version code and the time, nothing about anybody. A file's own date says when it was made, not
when it could be taken here.

The file is its own (``activity.sqlite3``) and carries its schema
number: a newer one is left alone and the pages simply start from nothing; an older one is emptied.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

log = logging.getLogger(__name__)

SCHEMA = 2
KEEP_DAYS = 90
MAX_ADDRESSES = 200  # machines known by their address alone
MAX_DEVICES = 10_000  # paired devices, beside them
MAX_EVENTS = 50_000
PRUNE_EVERY = 1000  # lines written between two looks at the size of the journal
_MOST = (("key LIKE 'device:%'", MAX_DEVICES), ("key NOT LIKE 'device:%'", MAX_ADDRESSES))


def machine_of(account: str, device: str = "") -> str:
    """How a console is written down: its name and its account. No name of an account has a space."""
    return f"{device} · {account}"


@dataclass(frozen=True, slots=True)
class Delta:
    """What one machine did since the last flush."""

    key: str  # "device:<id>" for a paired device, "addr:<address>" otherwise
    label: str  # the device's name and account (`machine_of`), or empty
    address: str
    agent: str
    first: float
    last: float
    requests: int
    sent: int
    errors: int


@dataclass(frozen=True, slots=True)
class Event:
    ts: float
    kind: str  # started, scan, source_down, source_up, index_corrupt, update, settings, paired...
    subject: str  # a source id or an account, or empty
    detail: str  # short (300 characters at most); never a path or a title
    actor: str = ""  # the operator who did it, from the pages or the command line; empty when the bridge did it itself


@dataclass(frozen=True, slots=True)
class Day:
    day: str
    requests: int
    sent: int
    errors: int


@dataclass(frozen=True, slots=True)
class Seen:
    key: str
    label: str
    address: str
    agent: str
    first: float
    last: float
    requests: int
    sent: int


def today(now: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if now is None else now, UTC).strftime("%Y-%m-%d")


def drop_tables(db: sqlite3.Connection) -> None:
    """Empties a file of an older schema, which nothing reads any more: it starts afresh."""
    names = db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'").fetchall()
    for (name,) in names:
        db.execute(f'DROP TABLE "{name}"')


class History:
    def __init__(self, path: Path) -> None:
        self._lock = threading.Lock()
        self._written = 0
        self._noted: dict[str, float] = {}  # title id -> the date of `taken` this process wrote
        #: Called with each line written to the journal (MQTT, the notifier); one that fails never reaches the caller.
        self.listeners: list[Callable[[Event], None]] = []
        self._db: sqlite3.Connection | None = None
        try:
            db = sqlite3.connect(path, check_same_thread=False)
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA:  # written by a newer bridge: left alone, nothing is read or written
                log.warning("%s is of a newer version: the activity history is off", path.name)
                db.close()
                return
            if version < SCHEMA:
                drop_tables(db)
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS days (day TEXT, key TEXT, requests INTEGER, sent INTEGER, errors INTEGER,
                    PRIMARY KEY (day, key));
                CREATE TABLE IF NOT EXISTS machines (key TEXT PRIMARY KEY, label TEXT, address TEXT, agent TEXT,
                    first REAL, last REAL, requests INTEGER, sent INTEGER);
                CREATE TABLE IF NOT EXISTS events (ts REAL, kind TEXT, subject TEXT, detail TEXT,
                    actor TEXT NOT NULL DEFAULT '');
                CREATE INDEX IF NOT EXISTS events_ts ON events (ts);
                CREATE TABLE IF NOT EXISTS linked (key TEXT PRIMARY KEY) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS taken (title_id TEXT PRIMARY KEY, time REAL NOT NULL) WITHOUT ROWID;
                """
            )
            # the row without a title: since when what is sent is dated
            db.execute("INSERT OR IGNORE INTO taken VALUES ('', ?)", (time.time(),))
            db.commit()
            db.execute(f"PRAGMA user_version = {SCHEMA}")
            self._db = db
            self._prune()
        except sqlite3.Error as error:
            log.warning("the activity history is off: %s", error)

    @property
    def usable(self) -> bool:
        return self._db is not None

    def _prune(self) -> None:
        if self._db is None:
            return
        cutoff = today(time.time() - KEEP_DAYS * 86400)
        with self._lock, self._db:
            self._db.execute("DELETE FROM days WHERE day < ?", (cutoff,))
            self._db.execute("DELETE FROM linked WHERE key NOT IN (SELECT key FROM days)")
            for kind, most in _MOST:
                self._db.execute(
                    f"DELETE FROM machines WHERE {kind} AND key NOT IN "  # noqa: S608  (one of the two constants)
                    f"(SELECT key FROM machines WHERE {kind} ORDER BY last DESC LIMIT ?)",
                    (most,),
                )
            self._db.execute("DELETE FROM events WHERE ts < ?", (time.time() - KEEP_DAYS * 86400,))
            self._db.execute(
                "DELETE FROM events WHERE rowid NOT IN (SELECT rowid FROM events ORDER BY ts DESC LIMIT ?)",
                (MAX_EVENTS,),
            )

    def add(self, deltas: Iterable[Delta], day: str | None = None) -> None:
        if self._db is None:
            return
        day = day or today()
        try:
            with self._lock, self._db:
                for d in deltas:
                    self._db.execute(
                        "INSERT INTO days (day, key, requests, sent, errors) VALUES (?,?,?,?,?) "
                        "ON CONFLICT(day, key) DO UPDATE SET "
                        "requests = requests + excluded.requests, sent = sent + excluded.sent, "
                        "errors = errors + excluded.errors",
                        (day, d.key, d.requests, d.sent, d.errors),
                    )
                    self._db.execute(
                        "INSERT INTO machines (key, label, address, agent, first, last, requests, sent) "
                        "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET "
                        "label = excluded.label, address = excluded.address, "
                        "agent = CASE WHEN excluded.agent = '' THEN agent ELSE excluded.agent END, "
                        "last = excluded.last, requests = requests + excluded.requests, sent = sent + excluded.sent",
                        (d.key, d.label, d.address, d.agent, d.first, d.last, d.requests, d.sent),
                    )
        except sqlite3.Error as error:
            log.warning("the activity history could not be written: %s", error)

    def days(self, count: int = 14) -> list[Day]:
        """The last `count` days, oldest first, the quiet ones as zeros."""
        if self._db is None:
            return []
        first = datetime.now(UTC).date() - timedelta(days=count - 1)
        with self._lock:
            rows = self._db.execute(
                "SELECT day, SUM(requests), SUM(sent), SUM(errors) FROM days WHERE day >= ? GROUP BY day",
                (first.isoformat(),),
            ).fetchall()
        known = {r[0]: Day(r[0], r[1], r[2], r[3]) for r in rows}
        out = []
        for i in range(count):
            name = (first + timedelta(days=i)).isoformat()
            out.append(known.get(name, Day(name, 0, 0, 0)))
        return out

    def machines(self) -> list[Seen]:
        if self._db is None:
            return []
        with self._lock:
            rows = [
                row
                for kind, most in _MOST
                for row in self._db.execute(
                    "SELECT key, label, address, agent, first, last, requests, sent "  # noqa: S608  (likewise)
                    f"FROM machines WHERE {kind} ORDER BY last DESC LIMIT ?",
                    (most,),
                )
            ]
        return sorted((Seen(*r) for r in rows), key=lambda m: -m.last)

    def takers(self, first: str, last: str) -> list[tuple[str, int]]:
        """What each machine was sent between two days, both included: its key and the bytes, the most first."""
        if self._db is None:
            return []
        with self._lock:
            rows = self._db.execute(
                "SELECT key, SUM(sent) AS total FROM days WHERE day BETWEEN ? AND ? GROUP BY key HAVING total > 0 "
                "ORDER BY total DESC, key",
                (first, last),
            ).fetchall()
        return [(str(key), int(sent)) for key, sent in rows]

    def link(self, devices: Iterable[str]) -> None:
        """These paired devices are other bridges, not consoles. It is kept as long as what they took: once a link is
        cut, nothing else says it."""
        if self._db is None:
            return
        try:
            if new := {f"device:{id_}" for id_ in devices} - self.linked():
                with self._lock, self._db:
                    self._db.executemany("INSERT OR IGNORE INTO linked (key) VALUES (?)", [(key,) for key in new])
        except sqlite3.Error as error:
            log.warning("the linked bridges could not be noted: %s", error)

    def linked(self) -> set[str]:
        """The keys of the devices that are bridges, or were."""
        if self._db is None:
            return set()
        with self._lock:
            return {str(key) for (key,) in self._db.execute("SELECT key FROM linked")}

    def machine(self, key: str) -> tuple[Seen | None, list[Day]]:
        """What is kept of one machine: itself, and its days, oldest first."""
        if self._db is None:
            return None, []
        with self._lock:
            row = self._db.execute(
                "SELECT key, label, address, agent, first, last, requests, sent FROM machines WHERE key = ?", (key,)
            ).fetchone()
            days = self._db.execute(
                "SELECT day, requests, sent, errors FROM days WHERE key = ? ORDER BY day", (key,)
            ).fetchall()
        return Seen(*row) if row is not None else None, [Day(*d) for d in days]

    def event(
        self, kind: str, subject: str = "", detail: str = "", now: float | None = None, *, actor: str = ""
    ) -> None:
        """Adds a line to the journal (nothing happens when the file is off)."""
        self.event_each(kind, (subject,), detail, now, actor=actor)

    def event_each(
        self, kind: str, subjects: Sequence[str], detail: str = "", now: float | None = None, *, actor: str = ""
    ) -> None:
        """The same line for each of many, in one write to the disk."""
        if self._db is None:
            return
        at = time.time() if now is None else now
        lines = [Event(at, kind[:32], subject[:64], detail[:300], actor[:64]) for subject in subjects]
        try:
            with self._lock, self._db:
                self._db.executemany(
                    "INSERT INTO events (ts, kind, subject, detail, actor) VALUES (?,?,?,?,?)",
                    [(x.ts, x.kind, x.subject, x.detail, x.actor) for x in lines],
                )
        except sqlite3.Error as error:
            log.warning("the journal could not be written: %s", error)
            return
        before, self._written = self._written, self._written + len(lines)
        if before // PRUNE_EVERY != self._written // PRUNE_EVERY:  # a busy bridge that never restarts
            try:
                self._prune()
            except sqlite3.Error as error:
                log.warning("the old lines of the journal could not be dropped: %s", error)
        for line in lines:
            for listener in list(self.listeners):
                try:
                    listener(line)
                except Exception:
                    log.exception("a journal listener failed")

    def events(self, limit: int = 200, kind: str = "") -> list[Event]:
        """The latest events, newest first."""
        if self._db is None:
            return []
        with self._lock:
            if kind:
                rows = self._db.execute(
                    "SELECT ts, kind, subject, detail, actor FROM events WHERE kind = ? "
                    "ORDER BY ts DESC, rowid DESC LIMIT ?",
                    (kind, limit),
                ).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT ts, kind, subject, detail, actor FROM events ORDER BY ts DESC, rowid DESC LIMIT ?", (limit,)
                ).fetchall()
        return [Event(*r) for r in rows]

    def about(self, subject: str, kinds: Iterable[str]) -> list[Event]:
        """The events of these kinds about one subject, newest first."""
        return [e for _, e in self.lines(kinds=kinds, subject=subject, limit=MAX_EVENTS)]

    @staticmethod
    def _where(
        kinds: Iterable[str] | None, subject: str, since: float | None, until: float | None
    ) -> tuple[str, list[str | float]]:
        parts, args = ["1"], list[str | float]()
        if kinds is not None:
            parts.append(f"kind IN ({','.join('?' * len(some := list(kinds)))})")
            args += some
        for part, value in (("subject = ?", subject[:64] or None), ("ts >= ?", since), ("ts < ?", until)):
            if value is not None:
                parts.append(part)
                args.append(value)
        return " AND ".join(parts), args

    def lines(
        self,
        *,
        kinds: Iterable[str] | None = None,
        subject: str = "",
        since: float | None = None,
        until: float | None = None,
        before: int | None = None,
        limit: int = 200,
    ) -> list[tuple[int, Event]]:
        """The lines that fit, the last written first, each with its number: `before` one, to go on from there. A number
        only serves to go on; it is not a name for the line."""
        if self._db is None:
            return []
        where, args = self._where(kinds, subject, since, until)
        if before is not None:
            where, args = f"{where} AND rowid < ?", [*args, before]
        with self._lock:
            rows = self._db.execute(
                f"SELECT rowid, ts, kind, subject, detail, actor FROM events WHERE {where} "  # noqa: S608
                "ORDER BY rowid DESC LIMIT ?",
                (*args, limit),
            ).fetchall()
        return [(row[0], Event(*row[1:])) for row in rows]

    def count_events(
        self,
        *,
        kinds: Iterable[str] | None = None,
        subject: str = "",
        since: float | None = None,
        until: float | None = None,
    ) -> int:
        """How many lines fit."""
        if self._db is None:
            return 0
        where, args = self._where(kinds, subject, since, until)
        with self._lock:
            (count,) = self._db.execute(f"SELECT COUNT(*) FROM events WHERE {where}", args).fetchone()  # noqa: S608
        return int(count)

    def start_arrivals(self, there: Callable[[], Iterable[tuple[str, int]]]) -> None:
        """Before the first scan: the versions `there` already when the dates begin have none (NULL), once."""
        if self._db is None:
            return
        try:
            with self._lock, self._db:
                if self._db.execute("SELECT 1 FROM sqlite_master WHERE name = 'arrivals'").fetchone():
                    return
                known = list(there())
                self._db.execute("BEGIN IMMEDIATE")  # the table and what it starts with, or neither
                self._db.execute(
                    "CREATE TABLE arrivals (app_id TEXT NOT NULL, version_code INTEGER NOT NULL, time REAL, "
                    "PRIMARY KEY (app_id, version_code)) WITHOUT ROWID"
                )
                self._db.executemany("INSERT OR IGNORE INTO arrivals (app_id, version_code) VALUES (?, ?)", known)
        except sqlite3.Error as error:
            log.warning("the versions could not be dated: %s", error)

    def arrived(self, versions: Iterable[tuple[str, int]], quiet: Collection[tuple[str, int]] = ()) -> dict[str, bool]:
        """The library offers these versions (application id, version code) now: those never seen get this date, but the
        `quiet` ones, which are no news and get none. The applications that have a newer one than ever before, and
        whether it is their first."""
        if self._db is None:
            return {}
        now, versions = time.time(), list(versions)
        try:
            with self._lock, self._db:
                newest: dict[str, int] = {}
                for app_id, code in versions:
                    if (app_id, code) not in quiet:
                        newest[app_id] = max(code, newest.get(app_id, 0))
                new = {}
                for app_id, code in newest.items():
                    (known,) = self._db.execute(
                        "SELECT MAX(version_code) FROM arrivals WHERE app_id = ?", (app_id,)
                    ).fetchone()
                    if known is None or code > known:
                        new[app_id] = known is None
                self._db.executemany(
                    "INSERT OR IGNORE INTO arrivals (app_id, version_code, time) VALUES (?, ?, ?)",
                    [(app_id, code, None if (app_id, code) in quiet else now) for app_id, code in versions],
                )
        except sqlite3.Error as error:
            log.warning("the versions could not be dated: %s", error)
            return {}
        return new

    def arrival(self, app_id: str, code: int) -> float | None:
        """Since when this version can be had here; None when it never could, or was there before the dates."""
        if self._db is None:
            return None
        with self._lock:
            if not self._dated():
                return None
            row = self._db.execute(
                "SELECT time FROM arrivals WHERE app_id = ? AND version_code = ?", (app_id, code)
            ).fetchone()
        return row[0] if row is not None else None

    def latest_arrivals(self, count: int) -> list[tuple[str, int, float]]:
        """The last versions to come here that have a date, the newest first: application id, version code, time."""
        if self._db is None:
            return []
        with self._lock:
            if not self._dated():
                return []
            return self._db.execute(
                "SELECT app_id, version_code, time FROM arrivals WHERE time IS NOT NULL "
                "ORDER BY time DESC, app_id, version_code LIMIT ?",
                (count,),
            ).fetchall()

    def arrivals(self) -> dict[tuple[str, int], float]:
        """When each version that has a date came here: (application id, version code) -> time."""
        if self._db is None:
            return {}
        with self._lock:
            if not self._dated():
                return {}
            rows = self._db.execute("SELECT app_id, version_code, time FROM arrivals WHERE time IS NOT NULL").fetchall()
        return {(app_id, code): at for app_id, code, at in rows}

    def _dated(self) -> bool:
        """Whether the dates have begun: the table is made with the first scan."""
        found = self._db.execute("SELECT 1 FROM sqlite_master WHERE name = 'arrivals'") if self._db else None
        return found is not None and found.fetchone() is not None

    def sent_title(self, title_id: str) -> None:
        """A file of this game was sent: its date, the only thing kept of it (no account, no console), to the hour."""
        self._sent_title(title_id, time.time())

    def _sent_title(self, title_id: str, now: float) -> None:
        if self._db is None or now - self._noted.get(title_id, 0.0) < 3600:
            return
        try:
            with self._lock, self._db:
                self._db.execute("INSERT OR REPLACE INTO taken VALUES (?, ?)", (title_id, now))
            self._noted[title_id] = now
        except sqlite3.Error as error:
            log.warning("a download could not be dated: %s", error)

    def taken(self) -> tuple[float | None, dict[str, float]]:
        """Since when what is sent is dated (None: it is not), and when each game was last sent."""
        if self._db is None:
            return None, {}
        with self._lock:
            rows = dict(self._db.execute("SELECT title_id, time FROM taken").fetchall())
        return rows.pop("", None), rows

    def forget(self, account: str) -> None:
        """An account is deleted: its consoles go, those not paired any more too, with their addresses. What was sent
        each day still counts, and the journal keeps its lines."""
        if self._db is None:
            return
        tail = machine_of(account)
        try:
            with self._lock, self._db:
                self._db.execute(
                    "DELETE FROM machines WHERE key LIKE 'device:%' AND substr(label, -length(?)) = ?", (tail, tail)
                )
        except sqlite3.Error as error:
            log.error("the consoles of a deleted account are still kept: %s", type(error).__name__)

    def close(self) -> None:
        if self._db is not None:
            with self._lock:
                self._db.close()
                self._db = None
