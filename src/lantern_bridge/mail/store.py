# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the e-mail keeps (``mail.sqlite3``): the addresses people confirmed, the codes of the links on their way, the
messages to send, and what became of those of the last days.

The file is for its owner only (0600) and in no backup. An address is optional, never in a log, and goes with its
account. A message waits here sealed, address and links included, and is erased once it left or was given up: what stays
says which kind it was, for which account, when, and what became of it, never the address nor a word of it. A code is
only kept as its hash. The file carries its schema number: one of a newer bridge is left alone, and there is no e-mail
then.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import sqlite3
import threading
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("lantern_bridge.mail")

FILE = "mail.sqlite3"
SCHEMA = 1
#: Days what became of a message is kept.
KEEP_DAYS = 30
#: Messages that may wait at once: past it, a new one is refused rather than filling the disk.
MAX_WAITING = 2000
#: Browsers remembered for one account: past it, the oldest is forgotten.
MAX_BROWSERS = 20

#: The states of a message: to be sent (again), on its way now, taken by the service, given up.
WAITING, SENDING, SENT, FAILED = "waiting", "sending", "sent", "failed"

_TABLES = """
CREATE TABLE IF NOT EXISTS people (name TEXT NOT NULL, created TEXT NOT NULL, address TEXT NOT NULL,
    lang TEXT NOT NULL, since REAL NOT NULL, PRIMARY KEY (name, created));
CREATE TABLE IF NOT EXISTS codes (hash TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL,
    created TEXT NOT NULL, address TEXT NOT NULL, lang TEXT NOT NULL, stamp TEXT NOT NULL, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS browsers (hash TEXT NOT NULL, name TEXT NOT NULL, created TEXT NOT NULL,
    at REAL NOT NULL, PRIMARY KEY (hash, name, created));
CREATE TABLE IF NOT EXISTS letters (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, key TEXT UNIQUE,
    kind TEXT NOT NULL, name TEXT NOT NULL, created TEXT NOT NULL, state TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0, made REAL NOT NULL, next_at REAL NOT NULL, until REAL NOT NULL,
    way TEXT NOT NULL DEFAULT '', last_at REAL, why TEXT NOT NULL DEFAULT '', content TEXT);
CREATE INDEX IF NOT EXISTS letters_due ON letters (state, next_at);
CREATE TABLE IF NOT EXISTS secrets (about TEXT PRIMARY KEY, sealed TEXT NOT NULL);
"""
_LETTER = "id, kind, name, created, state, attempts, made, next_at, until, way, last_at, why, content"


class MailOff(RuntimeError):
    """The file cannot be used: nothing is kept, and nothing is sent."""


@dataclass(frozen=True, slots=True)
class Person:
    """An account and the moment it was made, which tells it from another one of the same name."""

    name: str
    created: str


@dataclass(frozen=True, slots=True)
class Mailbox:
    address: str
    lang: str
    since: float


@dataclass(frozen=True, slots=True)
class Code:
    """What a link that was sent is for."""

    kind: str  # "check" (the address), "reset" (the password), "first" (the first access)
    person: Person
    address: str
    lang: str
    stamp: str
    expires: float


@dataclass(frozen=True, slots=True)
class Letter:
    id: str
    kind: str
    person: Person
    state: str
    attempts: int
    made: float
    next_at: float
    until: float  # not sent any more after it
    way: str  # how it was last tried
    last_at: float | None
    why: str  # a word: why it waits again, or was given up
    content: str | None  # sealed; None once it left


def hashed(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8", "surrogatepass")).hexdigest()


class Store:
    """Safe between threads, and between the bridge and the command line. A method raises `sqlite3.Error` when the
    disk fails; nothing is half done then."""

    def __init__(self, path: Path) -> None:
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        try:
            os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
            db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        except (OSError, sqlite3.Error) as error:
            log.warning("e-mail is off: %s cannot be used (%s)", path.name, type(error).__name__)
            return
        try:
            if db.execute("PRAGMA user_version").fetchone()[0] > SCHEMA:
                log.warning("e-mail is off: %s was written by a newer version", path.name)
                db.close()
                return
            db.execute("PRAGMA secure_delete = ON")  # an address that is erased is erased
            db.executescript(_TABLES)
            db.execute(f"PRAGMA user_version = {SCHEMA}")
        except sqlite3.Error as error:
            log.warning("e-mail is off: %s cannot be used (%s)", path.name, type(error).__name__)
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
                raise MailOff
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def _read(self, sql: str, values: tuple[object, ...] = ()) -> list[tuple[object, ...]]:
        with self._lock:
            return self._db.execute(sql, values).fetchall() if self._db is not None else []

    # -- the addresses -------------------------------------------------------------------------------------------

    def mailbox(self, person: Person) -> Mailbox | None:
        """The confirmed address of an account, or None."""
        rows = self._read(
            "SELECT address, lang, since FROM people WHERE name = ? AND created = ?", (person.name, person.created)
        )
        return Mailbox(str(rows[0][0]), str(rows[0][1]), float(str(rows[0][2]))) if rows else None

    def at(self, address: str) -> list[Person]:
        """The accounts that confirmed this address. The case does not count: nobody remembers how it was typed."""
        rows = self._read("SELECT name, created FROM people WHERE lower(address) = lower(?)", (address,))
        return [Person(str(name), str(created)) for name, created in rows]

    def tie(self, person: Person, address: str, lang: str, now: float) -> None:
        with self._write() as db:
            self._tie(db, person, address, lang, now)

    @staticmethod
    def _tie(db: sqlite3.Connection, person: Person, address: str, lang: str, now: float) -> None:
        who = (person.name, person.created)
        # what was on its way to the old address opens nothing any more
        db.execute("DELETE FROM codes WHERE name = ? AND created = ?", who)
        db.execute("INSERT OR REPLACE INTO people VALUES (?, ?, ?, ?, ?)", (*who, address, lang, now))

    def untie(self, person: Person) -> Mailbox | None:
        """Removes an address, and every link on its way; what it was."""
        was = self.mailbox(person)
        with self._write() as db:
            for table in ("people", "codes"):
                db.execute(
                    f"DELETE FROM {table} WHERE name = ? AND created = ?",  # noqa: S608
                    (person.name, person.created),
                )
        return was

    def forget(self, name: str) -> None:
        """Erases all there is of an account."""
        with self._write() as db:
            for table in ("people", "codes", "browsers", "letters"):
                db.execute(f"DELETE FROM {table} WHERE name = ?", (name,))  # noqa: S608

    def keep(self, people: Collection[Person]) -> None:
        """Erases what is kept of accounts that are no longer there."""
        held = {(p.name, p.created) for p in people}
        with self._write() as db:
            for table in ("people", "codes", "browsers", "letters"):
                rows = db.execute(f"SELECT DISTINCT name, created FROM {table} WHERE name != ''")  # noqa: S608
                for who in [row for row in rows.fetchall() if tuple(row) not in held]:
                    db.execute(f"DELETE FROM {table} WHERE name = ? AND created = ?", who)  # noqa: S608

    # -- the codes of the links ----------------------------------------------------------------------------------

    def add_code(self, code: str, what: Code) -> None:
        """A code of a kind replaces the one the account had."""
        who = (what.person.name, what.person.created)
        with self._write() as db:
            db.execute("DELETE FROM codes WHERE kind = ? AND name = ? AND created = ?", (what.kind, *who))
            db.execute(
                "INSERT INTO codes VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (hashed(code), what.kind, *who, what.address, what.lang, what.stamp, what.expires),
            )

    def code(self, code: str, kind: str, now: float) -> Code | None:
        """What a code is for, as long as it serves. Uses nothing up."""
        rows = self._read(
            "SELECT kind, name, created, address, lang, stamp, expires FROM codes "
            "WHERE hash = ? AND kind = ? AND expires > ?",
            (hashed(code), kind, now),
        )
        if not rows:
            return None
        said = [str(x) for x in rows[0]]
        return Code(said[0], Person(said[1], said[2]), said[3], said[4], said[5], float(said[6]))

    def use_code(self, code: str, kind: str, now: float) -> Code | None:
        """The same, once: of two who come together, one gets it."""
        with self._lock:
            found = self.code(code, kind, now)
            if found is None:
                return None
            with self._write() as db:
                gone = db.execute("DELETE FROM codes WHERE hash = ? AND kind = ?", (hashed(code), kind)).rowcount
            return found if gone else None

    # -- the browsers an account signed in from ------------------------------------------------------------------

    def seen(self, person: Person, browser: str, now: float) -> bool | None:
        """Whether this browser signed in to this account before; it did from now on. None for the first one of all:
        there is nothing to tell it from."""
        who = (person.name, person.created)
        with self._write() as db:
            if db.execute(
                "UPDATE browsers SET at = ? WHERE hash = ? AND name = ? AND created = ?", (now, hashed(browser), *who)
            ).rowcount:
                return True
            others = db.execute("SELECT count(*) FROM browsers WHERE name = ? AND created = ?", who).fetchone()[0]
            db.execute("INSERT INTO browsers VALUES (?, ?, ?, ?)", (hashed(browser), *who, now))
            db.execute(
                "DELETE FROM browsers WHERE name = ? AND created = ? AND hash NOT IN (SELECT hash FROM browsers "
                "WHERE name = ? AND created = ? ORDER BY at DESC, rowid DESC LIMIT ?)",
                (*who, *who, MAX_BROWSERS),
            )
        return False if others else None

    def browsers(self, person: Person) -> list[float]:
        """When each known browser last signed in to this account."""
        rows = self._read(
            "SELECT at FROM browsers WHERE name = ? AND created = ? ORDER BY at DESC", (person.name, person.created)
        )
        return [float(str(row[0])) for row in rows]

    # -- the messages --------------------------------------------------------------------------------------------

    def add(
        self, ident: str, kind: str, person: Person, content: str, *, now: float, until: float, key: str | None = None
    ) -> bool:
        """Puts a message in the queue. False when one of the same `key` is or was there, or when too many wait."""
        with self._write() as db:
            waiting = db.execute("SELECT count(*) FROM letters WHERE state = ?", (WAITING,)).fetchone()[0]
            if waiting >= MAX_WAITING:
                log.error("a message was not queued: %d wait already", waiting)
                return False
            return bool(
                db.execute(
                    "INSERT OR IGNORE INTO letters (id, key, kind, name, created, state, made, next_at, until, content)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (ident, key, kind, person.name, person.created, WAITING, now, now, until, content),
                ).rowcount
            )

    def _letters(self, where: str, values: tuple[object, ...]) -> list[Letter]:
        rows = self._read(f"SELECT {_LETTER} FROM letters {where}", values)  # noqa: S608
        return [
            Letter(
                id=str(r[0]),
                kind=str(r[1]),
                person=Person(str(r[2]), str(r[3])),
                state=str(r[4]),
                attempts=int(str(r[5])),
                made=float(str(r[6])),
                next_at=float(str(r[7])),
                until=float(str(r[8])),
                way=str(r[9]),
                last_at=float(str(r[10])) if r[10] is not None else None,
                why=str(r[11]),
                content=str(r[12]) if r[12] is not None else None,
            )
            for r in rows
        ]

    def next(self) -> Letter | None:
        """The next message to send, due or not."""
        return next(iter(self._letters("WHERE state = ? ORDER BY next_at, seq LIMIT 1", (WAITING,))), None)

    def interrupted(self) -> list[Letter]:
        """Those that were on their way when the bridge stopped."""
        return self._letters("WHERE state = ?", (SENDING,))

    def recent(self, count: int, person: Person | None = None) -> list[Letter]:
        """What became of the last messages, the newest first."""
        if person is None:
            return self._letters("ORDER BY seq DESC LIMIT ?", (count,))
        where = "WHERE name = ? AND created = ? ORDER BY seq DESC LIMIT ?"
        return self._letters(where, (person.name, person.created, count))

    def made_since(self, person: Person, since: float, kind: str | None = None) -> int:
        """How many messages were made for an account since then."""
        rows = self._read(
            "SELECT count(*) FROM letters WHERE name = ? AND created = ? AND made > ? AND (? IS NULL OR kind = ?)",
            (person.name, person.created, since, kind, kind),
        )
        return int(str(rows[0][0])) if rows else 0

    def counts(self) -> dict[str, int]:
        return {str(state): int(str(n)) for state, n in self._read("SELECT state, count(*) FROM letters GROUP BY 1")}

    def leaving(self, letter: Letter, way: str, now: float) -> bool:
        """Notes that a message is on its way, before it is. False when it is no longer there to send."""
        with self._write() as db:
            return bool(
                db.execute(
                    "UPDATE letters SET state = ?, way = ?, last_at = ? WHERE id = ? AND state = ?",
                    (SENDING, way, now, letter.id, WAITING),
                ).rowcount
            )

    def later(self, letter: Letter, at: float, why: str, *, counts: bool) -> None:
        """It goes again at `at`. `counts`: this was one of its tries, not a trouble of the service."""
        with self._write() as db:
            db.execute(
                "UPDATE letters SET state = ?, next_at = ?, why = ?, attempts = attempts + ? WHERE id = ?",
                (WAITING, at, why, int(counts), letter.id),
            )

    def note(self, ident: str, kind: str, state: str, *, way: str, why: str, now: float) -> None:
        """Writes down a message that did not wait here: the test one."""
        with self._write() as db:
            db.execute(
                "INSERT INTO letters (id, kind, name, created, state, attempts, made, next_at, until, way, last_at,"
                " why) VALUES (?, ?, '', '', ?, 1, ?, ?, ?, ?, ?, ?)",
                (ident, kind, state, now, now, now, way, now, why),
            )

    def expire(self, now: float) -> int:
        """Gives up those whose time is past."""
        with self._write() as db:
            return db.execute(
                "UPDATE letters SET state = ?, why = 'late', last_at = ?, content = NULL "
                "WHERE state = ? AND until <= ?",
                (FAILED, now, WAITING, now),
            ).rowcount

    def over(self, letter: Letter, state: str, why: str, now: float) -> None:
        """It left, or was given up: what it held is erased."""
        with self._write() as db:
            db.execute(
                "UPDATE letters SET state = ?, why = ?, last_at = ?, attempts = attempts + 1, content = NULL "
                "WHERE id = ?",
                (state, why, now, letter.id),
            )

    def prune(self, now: float) -> None:
        with self._write() as db:
            db.execute("DELETE FROM codes WHERE expires <= ?", (now,))
            db.execute(
                "DELETE FROM letters WHERE state IN (?, ?) AND made < ?", (SENT, FAILED, now - KEEP_DAYS * 86400)
            )

    # -- what opens the service ----------------------------------------------------------------------------------

    def secret(self, about: str) -> str | None:
        """Sealed, as it was given."""
        rows = self._read("SELECT sealed FROM secrets WHERE about = ?", (about,))
        return str(rows[0][0]) if rows else None

    def keep_secret(self, about: str, sealed: str | None) -> None:
        """Keeps one secret, and no other: that of a service the bridge no longer uses goes."""
        with self._write() as db:
            db.execute("DELETE FROM secrets")
            if sealed is not None:
                db.execute("INSERT INTO secrets VALUES (?, ?)", (about, sealed))

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None
