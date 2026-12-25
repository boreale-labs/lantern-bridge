# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Where the webhooks are kept (`api-events.sqlite3`): the events of the last days, the destinations, and what was sent
to each.

The file is for its owner only (0600), sealed in the copies: it holds the secret each destination checks the calls with,
and the address of a destination is often a secret itself (Home Assistant's is), so neither is ever logged. It has its
schema number: one of a newer bridge is left alone, and there are no webhooks then.

It stays small whatever happens: `KEEP_DAYS` of events or `MAX_EVENTS` of them, the first reached, and `MAX_WAITING`
calls waiting for one destination, beyond which the oldest are given up.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import secrets
import sqlite3
import threading
import time
from base64 import b64encode
from collections.abc import Collection, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from lantern_bridge.hook_events import NAMING, TYPES, without

log = logging.getLogger("lantern_bridge.webhooks")

FILE = "api-events.sqlite3"
SCHEMA = 1
KEEP_DAYS = 7
MAX_EVENTS = 100_000
MAX_DESTINATIONS = 20
MAX_WAITING = 1000
MAX_URL = 2048
MAX_NAME = 64
#: Seconds a secret that was replaced still signs, beside the new one.
OLD_SECRET = 24 * 3600.0

#: The states of a delivery: to be sent (again), taken, given up after the last try, given up to make room or because
#: its destination was turned off.
WAITING, DONE, FAILED, DROPPED = "waiting", "done", "failed", "dropped"

_TABLES = """
CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, type TEXT NOT NULL,
    ts REAL NOT NULL, body TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS events_ts ON events (ts);
CREATE TABLE IF NOT EXISTS destinations (id TEXT PRIMARY KEY, name TEXT NOT NULL, url TEXT NOT NULL,
    secret TEXT NOT NULL, old_secret TEXT, old_until REAL, types TEXT NOT NULL, agreed TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1, off_because TEXT, created REAL NOT NULL, failures INTEGER NOT NULL DEFAULT 0,
    failing_since REAL, resume_at REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS deliveries (id INTEGER PRIMARY KEY AUTOINCREMENT,
    event INTEGER NOT NULL REFERENCES events(seq) ON DELETE CASCADE,
    destination TEXT NOT NULL REFERENCES destinations(id) ON DELETE CASCADE,
    state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL, last_at REAL, code INTEGER,
    ms INTEGER, why TEXT);
CREATE INDEX IF NOT EXISTS deliveries_due ON deliveries (destination, state, next_at);
CREATE INDEX IF NOT EXISTS deliveries_event ON deliveries (event);
CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY);
"""
_DESTINATION = (
    "id, name, url, secret, old_secret, old_until, types, agreed, enabled, off_because, created, failures, "
    "failing_since, resume_at"
)


class HookError(ValueError):
    """What was asked of a destination cannot be, said by a word (`code`) a page puts in its reader's language."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class Destination:
    id: str
    name: str
    url: str = field(repr=False)
    secret: str = field(repr=False)
    old_secret: str | None = field(repr=False)
    old_until: float | None
    types: frozenset[str]
    agreed: frozenset[str]  # the addresses of the house somebody agreed to for it
    enabled: bool
    off_because: str | None  # the bridge turned it off: `gone` (it answered 410) or `failing` (days of failures)
    created: float
    failures: int  # calls that failed in a row
    failing_since: float | None
    resume_at: float  # not called before

    @property
    def host(self) -> str:
        """What a page or a log may show of its address."""
        return urlsplit(self.url).hostname or ""

    def secrets(self, now: float) -> list[str]:
        """What signs a call now."""
        old = [self.old_secret] if self.old_secret and self.old_until and now < self.old_until else []
        return [self.secret, *old]


@dataclass(frozen=True, slots=True)
class Delivery:
    id: int
    destination: str
    event: str  # the id that travels as `webhook-id`
    type: str
    at: float  # when the event happened
    state: str
    attempts: int
    next_at: float
    last_at: float | None
    code: int | None  # what the last call was answered
    ms: int | None  # and how long it took
    why: str | None  # why it failed, in a word


@dataclass(frozen=True, slots=True)
class Kept:
    """An event as it was written down, for whoever follows them (`Store.after`)."""

    seq: int
    id: str
    type: str
    body: str


def new_secret() -> str:
    return "whsec_" + b64encode(secrets.token_bytes(32)).decode()


def check_url(raw: str) -> str:
    """The address of a destination, tidied. Where it leads is judged at each call, not here."""
    url = raw.strip()
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise HookError("bad_address") from None
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or port == 0
        or len(url) > MAX_URL
        or not url.isprintable()
        or " " in url
    ):
        raise HookError("bad_address")
    if parts.username is not None or parts.password is not None:
        raise HookError("credentials_in_address")
    return url.partition("#")[0]


def _check_types(types: Collection[str]) -> str:
    if not types:
        raise HookError("no_event")
    if not TYPES.issuperset(types):
        raise HookError("unknown_event")
    return json.dumps(sorted(set(types)))


def _check_name(name: str) -> str:
    tidy = " ".join(name.split())
    if not tidy or len(tidy) > MAX_NAME or not tidy.isprintable():
        raise HookError("bad_name")
    return tidy


def check(name: str, url: str | None, types: Collection[str]) -> None:
    """HookError for what a destination cannot have; `url` is None when it keeps its own."""
    _check_name(name)
    if url is not None:
        check_url(url)
    _check_types(types)


def _destination(row: tuple[object, ...]) -> Destination:
    texts = [frozenset(str(t) for t in json.loads(str(row[i]))) for i in (6, 7)]
    return Destination(
        id=str(row[0]),
        name=str(row[1]),
        url=str(row[2]),
        secret=str(row[3]),
        old_secret=str(row[4]) if row[4] is not None else None,
        old_until=float(str(row[5])) if row[5] is not None else None,
        types=texts[0],
        agreed=texts[1],
        enabled=bool(row[8]),
        off_because=str(row[9]) if row[9] is not None else None,
        created=float(str(row[10])),
        failures=int(str(row[11])),
        failing_since=float(str(row[12])) if row[12] is not None else None,
        resume_at=float(str(row[13])),
    )


class Store:
    """Safe from several threads. A method raises `sqlite3.Error` when the disk fails; nothing is half done then."""

    def __init__(self, path: Path) -> None:
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        self._cache: list[Destination] | None = None
        try:
            os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
            db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        except (OSError, sqlite3.Error) as error:
            log.warning("webhooks are off: %s cannot be used (%s)", path.name, type(error).__name__)
            return
        try:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA:
                log.warning("webhooks are off: %s was written by a newer version", path.name)
                db.close()
                return
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA secure_delete = ON")  # a secret, or a name, that is erased is erased
            db.executescript(_TABLES)
            db.execute(f"PRAGMA user_version = {SCHEMA}")
        except sqlite3.Error as error:
            log.warning("webhooks are off: %s cannot be used (%s)", path.name, type(error).__name__)
            db.close()
            return
        self._db = db

    @property
    def usable(self) -> bool:
        return self._db is not None

    @contextlib.contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """Everything it does, or nothing."""
        with self._lock:
            if self._db is None:
                raise HookError("off")
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            else:
                self._db.execute("COMMIT")
            finally:
                self._cache = None

    def _read(self, sql: str, values: tuple[object, ...] = ()) -> list[tuple[object, ...]]:
        with self._lock:
            return self._db.execute(sql, values).fetchall() if self._db is not None else []

    # -- the destinations ----------------------------------------------------------------------------------------

    def destinations(self) -> list[Destination]:
        """The oldest first."""
        with self._lock:
            if self._cache is None:
                rows = self._read(f"SELECT {_DESTINATION} FROM destinations ORDER BY created, id")  # noqa: S608
                self._cache = [_destination(row) for row in rows]
            return list(self._cache)

    def destination(self, ident: str) -> Destination | None:
        return next((d for d in self.destinations() if d.id == ident), None)

    def _known(self, ident: str) -> Destination:
        found = self.destination(ident)
        if found is None:
            raise HookError("unknown_destination")
        return found

    def add(self, name: str, url: str, types: Collection[str], agreed: Collection[str] = ()) -> Destination:
        """A new destination, with a secret of its own. `agreed`: the addresses of the house somebody agreed to."""
        values = (_check_name(name), check_url(url), _check_types(types), json.dumps(sorted(set(agreed))))
        ident = "wh_" + secrets.token_urlsafe(9)
        with self._write() as db:
            if db.execute("SELECT COUNT(*) FROM destinations").fetchone()[0] >= MAX_DESTINATIONS:
                raise HookError("too_many")
            db.execute(
                "INSERT INTO destinations (id, name, url, types, agreed, secret, created) VALUES (?,?,?,?,?,?,?)",
                (ident, *values, new_secret(), time.time()),
            )
        return self._known(ident)

    def change(
        self,
        ident: str,
        *,
        name: str | None = None,
        url: str | None = None,
        types: Collection[str] | None = None,
        agreed: Collection[str] | None = None,
    ) -> Destination:
        """Changes what is given. A new address starts afresh: what was agreed to for the old one is not for it."""
        before = self._known(ident)
        moved = url is not None and check_url(url) != before.url
        agreed = agreed if agreed is not None else () if moved else before.agreed
        with self._write() as db:
            db.execute(
                "UPDATE destinations SET name = ?, url = ?, types = ?, agreed = ? WHERE id = ?",
                (
                    before.name if name is None else _check_name(name),
                    before.url if url is None else check_url(url),
                    _check_types(before.types if types is None else types),
                    json.dumps(sorted(set(agreed))),
                    ident,
                ),
            )
            db.execute(
                "UPDATE destinations SET failures = 0, failing_since = NULL, resume_at = 0 WHERE id = ?", (ident,)
            )
            # what waited for its next try may well pass now
            db.execute(
                "UPDATE deliveries SET next_at = ? WHERE destination = ? AND state = ?", (time.time(), ident, WAITING)
            )
        return self._known(ident)

    def turn(self, ident: str, on: bool, because: str | None = None) -> Destination:
        """On or off. What waited when it is turned off is given up: it does not all leave the day it is on again."""
        self._known(ident)
        with self._write() as db:
            self._turn(db, ident, on, because)
        return self._known(ident)

    @staticmethod
    def _turn(db: sqlite3.Connection, ident: str, on: bool, because: str | None) -> None:
        db.execute(
            "UPDATE destinations SET enabled = ?, off_because = ?, failures = 0, failing_since = NULL, resume_at = 0 "
            "WHERE id = ?",
            (int(on), None if on else because, ident),
        )
        if not on:
            db.execute("UPDATE deliveries SET state = ? WHERE destination = ? AND state = ?", (DROPPED, ident, WAITING))

    def renew_secret(self, ident: str) -> Destination:
        """A new secret; the one it replaces signs beside it for a day."""
        before = self._known(ident)
        with self._write() as db:
            db.execute(
                "UPDATE destinations SET secret = ?, old_secret = ?, old_until = ? WHERE id = ?",
                (new_secret(), before.secret, time.time() + OLD_SECRET, ident),
            )
        return self._known(ident)

    def remove(self, ident: str) -> None:
        """What was sent to it goes with it."""
        with self._write() as db:
            db.execute("DELETE FROM destinations WHERE id = ?", (ident,))

    # -- the events ----------------------------------------------------------------------------------------------

    def record(self, kind: str, at: float, body: str, *, only: str | None = None) -> str:
        """Writes an event down, to be sent to the destinations that chose it (or to `only` this one)."""
        ident, now = "evt_" + secrets.token_urlsafe(18), time.time()
        to = [
            d.id for d in self.destinations() if d.enabled and (d.id == only if only is not None else kind in d.types)
        ]
        with self._write() as db:
            seq = db.execute(
                "INSERT INTO events (id, type, ts, body) VALUES (?,?,?,?)", (ident, kind, at, body)
            ).lastrowid
            for one in to:
                db.execute(
                    "INSERT INTO deliveries (event, destination, state, next_at) VALUES (?,?,?,?)",
                    (seq, one, WAITING, now),
                )
                waiting = db.execute(
                    "SELECT COUNT(*) FROM deliveries WHERE destination = ? AND state = ?", (one, WAITING)
                ).fetchone()[0]
                if waiting > MAX_WAITING:
                    db.execute(
                        "UPDATE deliveries SET state = ?, why = 'too_many' WHERE id IN (SELECT id FROM deliveries "
                        "WHERE destination = ? AND state = ? ORDER BY id LIMIT ?)",
                        (DROPPED, one, WAITING, waiting - MAX_WAITING),
                    )
        return ident

    def after(self, seq: int, limit: int = 100) -> list[Kept]:
        """The events written down after this one, the oldest first."""
        rows = self._read("SELECT seq, id, type, body FROM events WHERE seq > ? ORDER BY seq LIMIT ?", (seq, limit))
        return [Kept(int(str(r[0])), str(r[1]), str(r[2]), str(r[3])) for r in rows]

    def run(self, on: bool) -> None:
        """A run is a time during which every event is written down, chosen by a destination or not. It begins, unless
        one goes on already, or ends: what a stream left in it can then no longer be taken up without a hole."""
        if self._db is not None and bool(self._read("SELECT 1 FROM runs")) != on:
            with self._write() as db:
                db.execute("DELETE FROM runs")
                if on:
                    db.execute("INSERT INTO runs VALUES (?)", (secrets.token_hex(6),))

    def span(self) -> tuple[str, int, int]:
        """The run going on, and the first and last events kept (the first is one more than the last when none is)."""
        with self._lock:
            run = self._read("SELECT id FROM runs")
            if not run:
                raise HookError("off")
            first, last = self._read("SELECT MIN(seq), MAX(seq) FROM events")[0]
            if last is None:
                erased = self._read("SELECT seq FROM sqlite_sequence WHERE name = 'events'")
                last = int(str(erased[0][0])) if erased else 0
                first = last + 1
            return str(run[0][0]), int(str(first)), int(str(last))

    def follow(self, run: str, seq: int, kinds: Collection[str], limit: int) -> tuple[list[Kept], int] | None:
        """The next events of these types after `seq`, `limit` at most, and the place reached: what is before it was
        given or is of another type. None when some of what follows `seq` is erased."""
        marks = ",".join("?" * len(kinds))
        with self._lock:
            now, first, last = self.span()
            if now != run or seq < first - 1:
                return None
            rows = self._read(
                f"SELECT seq, id, type, body FROM events WHERE seq > ? AND type IN ({marks}) "  # noqa: S608
                "ORDER BY seq LIMIT ?",
                (seq, *sorted(kinds), limit),
            )
        found = [Kept(int(str(r[0])), str(r[1]), str(r[2]), str(r[3])) for r in rows]
        return found, found[-1].seq if len(found) == limit else last

    def prune(self, now: float | None = None) -> int:
        """Erases the events that are too old, or too many, and their deliveries; returns how many."""
        now = time.time() if now is None else now
        with self._write() as db:
            last = db.execute("SELECT MAX(seq) FROM events").fetchone()[0] or 0
            return db.execute(
                "DELETE FROM events WHERE ts < ? OR seq <= ?", (now - KEEP_DAYS * 86400, last - MAX_EVENTS)
            ).rowcount

    def forget(self, account: str) -> None:
        """An account is deleted: the events kept no longer name it (nor do those still to be sent)."""
        marks = ",".join("?" * len(NAMING))
        with self._write() as db:
            rows = db.execute(
                f"SELECT seq, body FROM events WHERE type IN ({marks}) AND instr(body, ?) > 0",  # noqa: S608
                (*sorted(NAMING), json.dumps(account, ensure_ascii=False)),
            ).fetchall()
            for seq, text in rows:
                document = json.loads(text)
                document["data"]["items"] = without(document["data"]["items"], account)
                changed = json.dumps(document, ensure_ascii=False, separators=(",", ":"))
                db.execute("UPDATE events SET body = ? WHERE seq = ?", (changed, seq))

    # -- what is sent --------------------------------------------------------------------------------------------

    def next_for(self, ident: str, now: float) -> tuple[Delivery, str] | None:
        """The delivery to make now for this destination, with the body to send."""
        rows = self._read(
            "SELECT d.id, d.destination, e.id, e.type, e.ts, d.state, d.attempts, d.next_at, d.last_at, d.code, d.ms, "
            "d.why, e.body FROM deliveries d JOIN events e ON e.seq = d.event "
            "WHERE d.destination = ? AND d.state = ? AND d.next_at <= ? ORDER BY d.next_at, d.id LIMIT 1",
            (ident, WAITING, now),
        )
        return (_delivery(rows[0]), str(rows[0][12])) if rows else None

    def next_time(self, ident: str) -> float | None:
        """When the next delivery of this destination is due."""
        rows = self._read("SELECT MIN(next_at) FROM deliveries WHERE destination = ? AND state = ?", (ident, WAITING))
        return float(str(rows[0][0])) if rows and rows[0][0] is not None else None

    def taken(self, delivery: Delivery, code: int, ms: int, now: float) -> None:
        """The destination took it: it is well."""
        with self._write() as db:
            db.execute(
                "UPDATE deliveries SET state = ?, attempts = attempts + 1, last_at = ?, code = ?, ms = ?, why = NULL "
                "WHERE id = ?",
                (DONE, now, code, ms, delivery.id),
            )
            db.execute(
                "UPDATE destinations SET failures = 0, failing_since = NULL, resume_at = 0 WHERE id = ?",
                (delivery.destination,),
            )

    def refused(
        self,
        delivery: Delivery,
        url: str,
        *,
        why: str,
        code: int | None,
        ms: int,
        now: float,
        again: float | None,
        resume: float,
        off: str | None,
    ) -> None:
        """It did not: to be sent `again` then (None: that was the last try), and the destination is left alone until
        `resume`, or turned `off`. What belongs to an address it no longer has (`url`) does not count against it."""
        with self._write() as db:
            db.execute(
                "UPDATE deliveries SET state = ?, attempts = attempts + 1, next_at = ?, last_at = ?, code = ?, ms = ?, "
                "why = ? WHERE id = ? AND state = ?",
                (WAITING if again else FAILED, again or delivery.next_at, now, code, ms, why, delivery.id, WAITING),
            )
            counted = db.execute(
                "UPDATE destinations SET failures = failures + 1, failing_since = COALESCE(failing_since, ?), "
                "resume_at = ? WHERE id = ? AND url = ? AND enabled = 1",
                (now, resume, delivery.destination, url),
            ).rowcount
            if counted and off is not None:
                self._turn(db, delivery.destination, False, off)

    def deliveries(self, ident: str, limit: int = 50, before: int | None = None) -> list[Delivery]:
        """What was sent to a destination or is to be, the latest first; `before`: those older than this one."""
        rows = self._read(
            "SELECT d.id, d.destination, e.id, e.type, e.ts, d.state, d.attempts, d.next_at, d.last_at, d.code, d.ms, "
            "d.why FROM deliveries d JOIN events e ON e.seq = d.event "
            "WHERE d.destination = ? AND d.id < ? ORDER BY d.id DESC LIMIT ?",
            (ident, before if before is not None else 1 << 62, limit),
        )
        return [_delivery(row) for row in rows]

    def last(self, ident: str) -> Delivery | None:
        """The delivery of this destination that was tried last, whatever came of it."""
        rows = self._read(
            "SELECT d.id, d.destination, e.id, e.type, e.ts, d.state, d.attempts, d.next_at, d.last_at, d.code, d.ms, "
            "d.why FROM deliveries d JOIN events e ON e.seq = d.event "
            "WHERE d.destination = ? AND d.last_at IS NOT NULL ORDER BY d.last_at DESC, d.id DESC LIMIT 1",
            (ident,),
        )
        return _delivery(rows[0]) if rows else None

    def again(self, delivery: int, ident: str) -> bool:
        """Sends one of this destination again, as if for the first time (the same event, so the same id). False when it
        is not kept any more, still waits, or when its destination is off."""
        with self._write() as db:
            return (
                db.execute(
                    "UPDATE deliveries SET state = ?, attempts = 0, next_at = ? WHERE id = ? AND state != ? AND "
                    "destination IN (SELECT id FROM destinations WHERE enabled = 1 AND id = ?)",
                    (WAITING, time.time(), delivery, WAITING, ident),
                ).rowcount
                > 0
            )

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None
                self._cache = None


def _delivery(row: tuple[object, ...]) -> Delivery:
    return Delivery(
        id=int(str(row[0])),
        destination=str(row[1]),
        event=str(row[2]),
        type=str(row[3]),
        at=float(str(row[4])),
        state=str(row[5]),
        attempts=int(str(row[6])),
        next_at=float(str(row[7])),
        last_at=float(str(row[8])) if row[8] is not None else None,
        code=int(str(row[9])) if row[9] is not None else None,
        ms=int(str(row[10])) if row[10] is not None else None,
        why=str(row[11]) if row[11] is not None else None,
    )
