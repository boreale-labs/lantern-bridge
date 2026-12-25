# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the e-mail keeps (``mail.sqlite3``): the addresses people confirmed, the codes of the links on their way, the
messages to send, and what became of those of the last days.

The file is for its owner only (0600), and in the sealed copy. An address is optional, never in a log, and goes with its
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
import secrets
import sqlite3
import threading
import time
from collections.abc import Collection, Iterator
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("lantern_bridge.mail")

FILE = "mail.sqlite3"
SCHEMA = 1
#: Days what became of a message is kept.
KEEP_DAYS = 30
#: After what the secret of a service is kept for: the one its events are signed with.
EVENTS = ":events"
#: Messages that may wait at once: past it, a new one is refused rather than filling the disk.
MAX_WAITING = 2000
#: Browsers remembered for one account: past it, the oldest is forgotten.
MAX_BROWSERS = 20

#: The states of a message: to be sent (again), on its way now, taken by the service, given up.
WAITING, SENDING, SENT, FAILED = "waiting", "sending", "sent", "failed"
#: The state of an account that is no longer to get a message sent to many (mailings.py).
LEFT_OUT = "out"

#: The kinds a person chose to get (notice_mail.py), one each time or in the summary of a day or a week. They leave
#: after all the others, and never take the place of a link or of a word about security.
NOTICE, DAY, WEEK = "notice", "digest_day", "digest_week"
#: A message of the operators to many (mailings.py), for those who chose to get such messages at once.
MESSAGE = "message"
#: What goes wrong on the bridge, for an operator who chose to know it at once (alerts.py): the first of them to leave.
ALERT = "alert"
CHOSEN = (NOTICE, DAY, WEEK, MESSAGE, ALERT)
#: What stops the messages to an address: it takes none (nothing leaves any more but the link that confirms it again),
#: or its reader called one spam (what a person chose stops; what concerns security goes on, or whoever holds the
#: mailbox could silence it).
REFUSED, COMPLAINT = "refused", "complaint"
#: What still leaves for an address that is refused: the links that confirm one, and prove that it works.
_PROVING = ("check", "first", "code")
#: Before the name of an operator, who may have the name of an account: no account can be called so.
_OPERATOR = "@operator/"
#: Days the id of an event is kept, so that it is heard once: Resend tries for 28 hours.
HEARD_DAYS = 3
_CHOSEN = "('" + "', '".join(CHOSEN) + "')"
#: How many of them may wait at once.
MAX_CHOSEN = 5000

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
CREATE INDEX IF NOT EXISTS letters_person ON letters (name, created, made);
CREATE INDEX IF NOT EXISTS letters_last ON letters (last_at);
CREATE TABLE IF NOT EXISTS stops (code TEXT PRIMARY KEY, name TEXT NOT NULL, created TEXT NOT NULL,
    UNIQUE (name, created));
CREATE TABLE IF NOT EXISTS stopped (name TEXT NOT NULL, created TEXT NOT NULL, why TEXT NOT NULL, at REAL NOT NULL,
    PRIMARY KEY (name, created));
CREATE TABLE IF NOT EXISTS heard (id TEXT PRIMARY KEY, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS secrets (about TEXT PRIMARY KEY, sealed TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS mailings (id TEXT PRIMARY KEY, made REAL NOT NULL, content TEXT, ready INTEGER NOT NULL
    DEFAULT 0, goes_on INTEGER NOT NULL DEFAULT 0, stopped INTEGER NOT NULL DEFAULT 0, over REAL);
CREATE TABLE IF NOT EXISTS mailing_to (mailing TEXT NOT NULL, name TEXT NOT NULL, created TEXT NOT NULL,
    state TEXT NOT NULL, due REAL NOT NULL, letter TEXT, PRIMARY KEY (mailing, name, created)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS mailing_to_due ON mailing_to (state, due);
CREATE INDEX IF NOT EXISTS mailing_to_letter ON mailing_to (letter);
CREATE TRIGGER IF NOT EXISTS mailing_letter AFTER UPDATE OF state ON letters WHEN NEW.kind = 'message' BEGIN
    UPDATE mailing_to SET state = CASE NEW.state WHEN 'sent' THEN 'sent' WHEN 'failed' THEN 'failed' ELSE 'going' END
    WHERE letter = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS mailing_dropped AFTER DELETE ON letters
    WHEN OLD.kind = 'message' AND OLD.state IN ('waiting', 'sending') BEGIN
    UPDATE mailing_to SET state = 'out' WHERE letter = OLD.id; END;
"""
_OWNED = ("people", "codes", "browsers", "letters", "stops", "stopped", "mailing_to")
_LETTER = "id, kind, name, created, state, attempts, made, next_at, until, way, last_at, why, content"


class MailOff(RuntimeError):
    """The file cannot be used: nothing is kept, and nothing is sent."""


@dataclass(frozen=True, slots=True)
class Person:
    """An account and the moment it was made, which tells it from another one of the same name; or an operator
    (`operator_person`)."""

    name: str
    created: str

    @property
    def operator(self) -> bool:
        return self.name.startswith(_OPERATOR)

    @property
    def shown(self) -> str:
        """The name as its person knows it."""
        return self.name.removeprefix(_OPERATOR)


def operator_person(name: str, created: str) -> Person:
    return Person(_OPERATOR + name, created)


@dataclass(frozen=True, slots=True)
class Mailbox:
    address: str
    lang: str
    since: float
    stopped: str = ""  # REFUSED or COMPLAINT, and since when
    stopped_at: float = 0.0

    @property
    def stopped_day(self) -> str:
        """The day it stopped (`2026-12-21`)."""
        return time.strftime("%Y-%m-%d", time.localtime(self.stopped_at))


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
            "SELECT address, lang, since, coalesce(why, ''), coalesce(at, 0) FROM people "
            "LEFT JOIN stopped USING (name, created) WHERE name = ? AND created = ?",
            (person.name, person.created),
        )
        if not rows:
            return None
        address, lang, since, why, at = map(str, rows[0])
        return Mailbox(address, lang, float(since), why, float(at))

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
        was = db.execute("SELECT address FROM people WHERE name = ? AND created = ?", who).fetchone()
        if was is not None and str(was[0]).lower() != address.lower():
            Store._stop(db, who)
        db.execute("DELETE FROM stopped WHERE name = ? AND created = ?", who)  # it just proved that it works
        db.execute("INSERT OR REPLACE INTO people VALUES (?, ?, ?, ?, ?)", (*who, address, lang, now))

    @staticmethod
    def _stop(db: sqlite3.Connection, who: tuple[str, str]) -> None:
        """An address is left: what was chosen no longer leaves for it, and it stops nothing for the next one."""
        db.execute("DELETE FROM stops WHERE name = ? AND created = ?", who)
        Store._drop_chosen(db, who)

    @staticmethod
    def _drop_chosen(db: sqlite3.Connection, who: tuple[str, str]) -> None:
        db.execute(
            f"DELETE FROM letters WHERE name = ? AND created = ? AND state = ? AND kind IN {_CHOSEN}",  # noqa: S608
            (*who, WAITING),
        )
        db.execute(
            "UPDATE mailing_to SET state = ? WHERE name = ? AND created = ? AND state = ?", (LEFT_OUT, *who, WAITING)
        )

    def untie(self, person: Person) -> Mailbox | None:
        """Removes an address, and every link on its way; what it was."""
        was = self.mailbox(person)
        with self._write() as db:
            for table in ("people", "codes", "stopped"):
                db.execute(
                    f"DELETE FROM {table} WHERE name = ? AND created = ?",  # noqa: S608
                    (person.name, person.created),
                )
            self._stop(db, (person.name, person.created))
        return was

    # -- the link that stops what a person chose -----------------------------------------------------------------

    def stop_code(self, person: Person) -> str:
        """What the link to stop these messages holds: the same in all of them, as long as the address stays. It is
        kept as it is, for it opens nothing."""
        who = (person.name, person.created)
        with self._write() as db:
            db.execute("INSERT OR IGNORE INTO stops VALUES (?, ?, ?)", (secrets.token_hex(16), *who))
            return str(db.execute("SELECT code FROM stops WHERE name = ? AND created = ?", who).fetchone()[0])

    def stops(self, code: str) -> Person | None:
        """Whose messages a link stops."""
        rows = self._read("SELECT name, created FROM stops WHERE code = ?", (code,))
        return Person(str(rows[0][0]), str(rows[0][1])) if rows else None

    def drop_chosen(self, person: Person) -> None:
        """Those that wait do not leave."""
        with self._write() as db:
            self._drop_chosen(db, (person.name, person.created))

    # -- the addresses that take no more mail --------------------------------------------------------------------

    def _halt(self, db: sqlite3.Connection, who: tuple[str, str], why: str, made: float, now: float) -> bool:
        """Stops what leaves for an account, for a message made at `made`. False when it changes nothing: it is stopped
        already, or the address was proved, or let through by an operator, since that message."""
        row = db.execute(
            "SELECT since, coalesce(why, ''), coalesce(at, 0) FROM people LEFT JOIN stopped USING (name, created) "
            "WHERE name = ? AND created = ?",
            who,
        ).fetchone()
        if row is None or made < row[0] or row[1] in (why, REFUSED) or (not row[1] and made < row[2]):
            return False
        db.execute("INSERT OR REPLACE INTO stopped VALUES (?, ?, ?, ?)", (*who, why, now))
        if why == REFUSED:
            db.execute(
                "DELETE FROM letters WHERE name = ? AND created = ? AND state = ? AND kind NOT IN (?, ?, ?)",
                (*who, WAITING, *_PROVING),
            )
        else:
            self._drop_chosen(db, who)
        return True

    def _refused(self, db: sqlite3.Connection, address: str, made: float, now: float) -> list[Person]:
        """An address takes no mail: neither do the accounts that share it."""
        people = self.at(address)
        return [who for who in people if self._halt(db, (who.name, who.created), REFUSED, made, now)]

    def refused(self, letter: Letter, address: str, now: float) -> list[Person]:
        """A server refused the address of a message for good. The accounts this stops."""
        with self._write() as db:
            return self._refused(db, address, letter.made, now)

    def returned(
        self, event: str, ident: str, address: str, *, why: str, stops: str, now: float
    ) -> list[Person] | None:
        """The service tells, in an event it numbers, that a message came back. The accounts this stops. None for an
        event heard before, or about a message that is not, or no longer, here: it does nothing."""
        with self._write() as db:
            if not db.execute("INSERT OR IGNORE INTO heard VALUES (?, ?)", (event, now)).rowcount:
                return None
            row = db.execute("SELECT name, created, made FROM letters WHERE id = ?", (ident,)).fetchone()
            if row is None:
                return None
            name, created, made = row
            # one that is spam to its reader did arrive
            state = SENT if stops == COMPLAINT else FAILED
            db.execute(
                "UPDATE letters SET state = ?, why = ?, last_at = ?, content = NULL WHERE id = ?",
                (state, why, now, ident),
            )
            if stops == REFUSED:
                return self._refused(db, address, made, now)
            if stops == COMPLAINT:
                same = db.execute(
                    "SELECT 1 FROM people WHERE name = ? AND created = ? AND lower(address) = lower(?)",
                    (name, created, address),
                ).fetchone()
                if same is not None and self._halt(db, (name, created), COMPLAINT, made, now):
                    return [Person(name, created)]
            return []

    def resume(self, person: Person, now: float) -> bool:
        """Lets messages leave again. The moment is kept, so that what is still said of older messages stops nothing."""
        with self._write() as db:
            return bool(
                db.execute(
                    "UPDATE stopped SET why = '', at = ? WHERE name = ? AND created = ? AND why != ''",
                    (now, person.name, person.created),
                ).rowcount
            )

    def stopped(self) -> dict[Person, str]:
        """Every account whose messages are stopped, and why. An operator sees it on their own page."""
        rows = self._read("SELECT name, created, why FROM stopped WHERE why != ''")
        people = {Person(str(name), str(created)): str(why) for name, created, why in rows}
        return {who: why for who, why in people.items() if not who.operator}

    def operators(self) -> list[Person]:
        """The operators something is kept of."""
        sql = " UNION ".join(
            f"SELECT name, created FROM {table} WHERE substr(name, 1, ?) = ?"  # noqa: S608
            for table in _OWNED
        )
        rows = self._read(sql, (len(_OPERATOR), _OPERATOR) * len(_OWNED))
        return [Person(str(name), str(created)) for name, created in rows]

    def last_heard(self) -> float | None:
        rows = self._read("SELECT max(at) FROM heard")
        return float(str(rows[0][0])) if rows and rows[0][0] is not None else None

    def last(self, person: Person, kind: str) -> Letter | None:
        """The last message of a kind made for an account."""
        where = "WHERE name = ? AND created = ? AND kind = ? ORDER BY seq DESC LIMIT 1"
        return next(iter(self._letters(where, (person.name, person.created, kind))), None)

    def mailboxes(self) -> dict[Person, str]:
        """Every account with a confirmed address, and why its messages are stopped, if they are."""
        rows = self._read("SELECT name, created, coalesce(why, '') FROM people LEFT JOIN stopped USING (name, created)")
        return {Person(str(name), str(created)): str(why) for name, created, why in rows}

    def forget(self, name: str) -> None:
        """Erases all there is of an account."""
        with self._write() as db:
            for table in _OWNED:
                db.execute(f"DELETE FROM {table} WHERE name = ?", (name,))  # noqa: S608

    def keep(self, people: Collection[Person]) -> None:
        """Erases what is kept of accounts that are no longer there. The operators are not looked at."""
        held = {(p.name, p.created) for p in people}
        with self._write() as db:
            for table in _OWNED:
                rows = db.execute(f"SELECT DISTINCT name, created FROM {table} WHERE name != ''")  # noqa: S608
                gone = [row for row in rows.fetchall() if tuple(row) not in held and not Person(*row).operator]
                for who in gone:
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

    def awaited(self, person: Person, kind: str, now: float) -> str | None:
        """The address a code of a kind is on its way to."""
        rows = self._read(
            "SELECT address FROM codes WHERE name = ? AND created = ? AND kind = ? AND expires > ?",
            (person.name, person.created, kind, now),
        )
        return str(rows[0][0]) if rows else None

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
            chosen = kind in CHOSEN
            waiting = db.execute(
                f"SELECT count(*) FROM letters WHERE state = ? AND (kind IN {_CHOSEN}) = ?",  # noqa: S608
                (WAITING, chosen),
            ).fetchone()[0]
            if waiting >= (MAX_CHOSEN if chosen else MAX_WAITING):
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

    def next(self, now: float | None = None, *, chosen: bool = True, alerts: bool = True) -> Letter | None:
        """The next message to send, due or not. Of those that are due, what a person chose to get comes last, the
        alerts first of it; without `chosen`, it stays, and so do the alerts without `alerts`."""
        where = f"WHERE state = ? AND CASE WHEN kind = '{ALERT}' THEN ? ELSE ? OR kind NOT IN {_CHOSEN} END"
        rank = f"CASE WHEN next_at > ? THEN 0 WHEN kind = '{ALERT}' THEN 1 WHEN kind IN {_CHOSEN} THEN 2 ELSE 0 END"
        at = time.time() if now is None else now
        found = self._letters(
            f"{where} ORDER BY next_at > ?, {rank}, next_at, seq LIMIT 1", (WAITING, alerts, chosen, at, at)
        )
        return next(iter(found), None)

    def chosen_since(self, since: float) -> int:
        """How many messages that people chose were handed over since then."""
        rows = self._read(
            f"SELECT count(*) FROM letters WHERE last_at >= ? AND way != '' AND kind IN {_CHOSEN}",  # noqa: S608
            (since,),
        )
        return int(str(rows[0][0])) if rows else 0

    def chosen_waiting(self) -> int:
        rows = self._read(f"SELECT count(*) FROM letters WHERE state = ? AND kind IN {_CHOSEN}", (WAITING,))  # noqa: S608
        return int(str(rows[0][0])) if rows else 0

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
        """How many messages were made for an account since then: of a kind, or of all but those it chose to get."""
        what, more = (f"kind NOT IN {_CHOSEN}", ()) if kind is None else ("kind = ?", (kind,))
        rows = self._read(
            f"SELECT count(*) FROM letters WHERE name = ? AND created = ? AND made > ? AND {what}",  # noqa: S608
            (person.name, person.created, since, *more),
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
        """It goes again at `at`. `counts`: this was one of its tries, not a trouble of the service. One that came back
        meanwhile (`returned`) did leave: it stays as it is."""
        with self._write() as db:
            db.execute(
                "UPDATE letters SET state = ?, next_at = ?, why = ?, attempts = attempts + ? "
                "WHERE id = ? AND content IS NOT NULL",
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
        """It left, or was given up: what it held is erased. One that came back meanwhile stays as it is."""
        with self._write() as db:
            db.execute(
                "UPDATE letters SET state = ?, why = ?, last_at = ?, attempts = attempts + 1, content = NULL "
                "WHERE id = ? AND content IS NOT NULL",
                (state, why, now, letter.id),
            )

    def prune(self, now: float) -> None:
        with self._write() as db:
            db.execute("DELETE FROM codes WHERE expires <= ?", (now,))
            db.execute(
                "DELETE FROM letters WHERE state IN (?, ?) AND made < ?", (SENT, FAILED, now - KEEP_DAYS * 86400)
            )
            # but the last one, which says that Resend does call
            db.execute(
                "DELETE FROM heard WHERE at < ? AND at < (SELECT max(at) FROM heard)", (now - HEARD_DAYS * 86400,)
            )

    # -- what opens the service ----------------------------------------------------------------------------------

    def secret(self, about: str) -> str | None:
        """Sealed, as it was given."""
        rows = self._read("SELECT sealed FROM secrets WHERE about = ?", (about,))
        return str(rows[0][0]) if rows else None

    def keep_secret(self, about: str, sealed: str | None) -> None:
        """Keeps the secret of one service, with the one its events are signed with (`EVENTS`), and no other: those of a
        service the bridge no longer uses go. None forgets them all."""
        service = about.removesuffix(EVENTS)
        with self._write() as db:
            if sealed is None:
                db.execute("DELETE FROM secrets")
            else:
                db.execute("DELETE FROM secrets WHERE about NOT IN (?, ?)", (service, service + EVENTS))
                db.execute("DELETE FROM secrets WHERE about = ?", (about,))
            if sealed is not None:
                db.execute("INSERT INTO secrets VALUES (?, ?)", (about, sealed))

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None
