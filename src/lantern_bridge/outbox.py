# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the administrators write before it leaves: their drafts, and the messages that wait for their time.

``outbox.sqlite3`` (0600, ``schema`` 1, beside ``messages.sqlite3`` and like it out of the backup: a restoration must
not write to people) holds one row for each message being written: the fields of its form, its image, and once somebody
sends it the moment it leaves. A message sent at once waits too, for `HOLD` seconds, so that it can be stopped: there is
one way out, and a message that is stopped is a draft again, whole.

The id of a draft is the ``client_id`` of its message. The SDK's store never holds two messages of one such id, which is
what keeps a message from leaving twice whatever happens to the bridge in between.

**`Postman`** sends what is due. A message is claimed before it is written (`Outbox.claim`), and `Outbox.stop` only
takes one that is not: it is stopped, or it leaves, never both. A bridge that was off at the time sends the message if
that was less than `GRACE` ago; later it asks (`missed`), since what was said of an evening may be wrong the day after.

A draft belongs to the operator who writes it. A message that waits is everybody's to see and to stop. Both are erased
with the account they are for; a draft also once it is as old as a message may be. A file of a newer schema is left
alone: nothing is kept, nothing waits.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

log = logging.getLogger("lantern_bridge.outbox")

FILE = "outbox.sqlite3"
SCHEMA = 1
#: For how many seconds a message sent at once can still be stopped.
HOLD = 10.0
#: How late a message may still leave by itself, in seconds.
GRACE = 3600.0
#: How far ahead one may wait, and how many messages one operator may have here.
AHEAD = timedelta(days=366)
MOST = 100
_LOOK = 30.0  # the clock of the machine may be set meanwhile: it is read again this often

#: The fields of the form that make a message; the others (who asks, what the page showed) are not kept.
_FIELDS = re.compile(
    r"title|body|escaped|level|display|days|author|image|to|user|mail|filter|age|go_on|follow|leaves|when|at|zone"
    r"|action[1-3](_(label|answer[1-4]|open_screen|open_title|get_title|open_homebrew|link))?"
)
IDENT = re.compile(r"[A-Za-z0-9_-]{16,64}")

_TABLES = """
CREATE TABLE IF NOT EXISTS outbox (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL, fields TEXT NOT NULL, image BLOB, revision INTEGER NOT NULL,
    changed REAL NOT NULL, page TEXT NOT NULL DEFAULT '', turn INTEGER NOT NULL DEFAULT 0,
    leaves REAL, held INTEGER NOT NULL DEFAULT 0, approved TEXT, started REAL, missed TEXT
);
"""
_COLUMNS = "id, owner, fields, revision, changed, leaves, held, approved, started, missed"


class OutboxError(Exception):
    """What was asked cannot be done; the message is one of the fixed texts of the pages."""


@dataclass(frozen=True, slots=True)
class Item:
    id: str
    owner: str  # who writes it, or who sent it
    fields: Mapping[str, str] = field(default_factory=dict)
    revision: int = 1
    changed: float = 0.0
    leaves: float | None = None  # None: a draft
    held: bool = False  # sent at once: it waits only to be stopped
    approved: frozenset[str] | None = None  # the marks (sendings.mark_of) of the accounts the page showed
    started: float | None = None  # it is leaving
    missed: str = ""  # why it did not leave: one of the fixed texts

    @property
    def waits(self) -> bool:
        return self.leaves is not None and not self.missed

    @property
    def to(self) -> str:
        """``everyone``, ``one`` or ``consoles``."""
        found = self.fields.get("to", "")
        return found if found in ("one", "consoles") else "everyone"


def kept_fields(fields: Mapping[str, str]) -> dict[str, str]:
    """What is kept of a form."""
    return {k: v for k, v in fields.items() if v and _FIELDS.fullmatch(k)}


def something(fields: Mapping[str, str]) -> bool:
    """Whether a form holds anything one would miss."""
    return any(fields.get(k, "").strip() for k in ("title", "body", "image", "action1", "action2", "action3"))


class Outbox:
    def __init__(self, path: Path, now: Callable[[], float] = time.time) -> None:
        self.now = now
        self._guard = threading.RLock()
        self._db: sqlite3.Connection | None = None
        #: Set when something is to leave sooner than what the postman waits for.
        self.changed = threading.Event()
        try:
            os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
            db = sqlite3.connect(path, check_same_thread=False)
            if db.execute("PRAGMA user_version").fetchone()[0] > SCHEMA:
                log.warning("%s is of a newer version: no draft is kept and no message waits", path.name)
                db.close()
                return
            db.executescript(_TABLES)
            db.execute("PRAGMA secure_delete = ON")
            db.execute(f"PRAGMA user_version = {SCHEMA}")
            self._db = db
        except (OSError, sqlite3.Error) as error:
            log.warning("no draft is kept: %s cannot be used (%s)", path.name, type(error).__name__)

    @contextlib.contextmanager
    def _file(self) -> Iterator[sqlite3.Connection]:
        with self._guard:
            if self._db is None:
                raise OutboxError("The drafts cannot be used: the log of the bridge says why.")
            with self._db:
                yield self._db

    @property
    def usable(self) -> bool:
        return self._db is not None

    def close(self) -> None:
        with self._guard:
            if self._db is not None:
                self._db.close()
                self._db = None

    # -- the drafts --------------------------------------------------------------------------

    def save(  # noqa: PLR0917 (they are the columns, in their order)
        self,
        ident: str,
        owner: str,
        fields: Mapping[str, str],
        image: bytes | None,
        revision: int | None = None,
        page: tuple[str, int] = ("", 0),
    ) -> int:
        """Keeps a draft and gives its new revision. `revision`: the one the page has, 0 for one never kept; a draft
        changed, sent or erased since is left as it is (OutboxError). None: whatever it is, short of being sent.
        `page`: a name the open page gave itself and the number of this save. It goes over its own earlier ones, whose
        answer it may never have had, as when one leaves while a save is on its way; never over a later one."""
        if IDENT.fullmatch(ident) is None:
            raise OutboxError("This form is out of date: open the page again.")
        held = kept_fields(fields)
        with self._file() as db:
            before = self.get(ident)
            if before is not None and before.owner != owner:
                raise OutboxError("This draft is somebody else's.")
            if before is not None and before.leaves is not None and not before.missed:
                raise OutboxError("This message waits to leave: stop it before you change it.")
            known = db.execute("SELECT page, turn FROM outbox WHERE id = ?", (ident,)).fetchone() or ("", 0)
            own = bool(page[0]) and known[0] == page[0]
            if own and page[1] == known[1] and before is not None:
                return before.revision  # the same save, twice on the way
            if own and page[1] < known[1]:
                raise OutboxError("This draft was changed in another window: open it again.")
            if not own and revision is not None and revision != (before.revision if before is not None else 0):
                raise OutboxError(
                    "This draft was changed in another window: open it again."
                    if before is not None
                    else "This draft was sent or erased in another window."
                )
            if before is None and len(self._select("owner = ?", (owner,))) >= MOST:
                raise OutboxError("You have too many drafts: erase some first.")
            new = before.revision + 1 if before is not None else 1
            db.execute(
                "INSERT OR REPLACE INTO outbox (id, owner, fields, image, revision, changed, page, turn) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (ident, owner, json.dumps(held, ensure_ascii=False), image, new, self.now(), *page),
            )
            return new

    def erase(self, ident: str, owner: str) -> bool:
        """A draft of this operator, or a message of anybody's that did not leave."""
        with self._file() as db:
            done = db.execute(
                "DELETE FROM outbox WHERE id = ? AND ((owner = ? AND leaves IS NULL) OR missed IS NOT NULL)",
                (ident, owner),
            )
            return done.rowcount > 0

    # -- what waits --------------------------------------------------------------------------

    def leave(
        self, ident: str, at: float, *, held: bool = False, approved: Collection[str] | None = None, owner: str = ""
    ) -> bool:
        """A draft is sent: it leaves at this moment, unless it is stopped before. `owner`: who sends it, when that is
        somebody else. False when it left, or is leaving."""
        marks = json.dumps(sorted(approved)) if approved is not None else None
        with self._file() as db:
            done = db.execute(
                "UPDATE outbox SET leaves = ?, held = ?, approved = ?, missed = NULL, owner = COALESCE(?, owner) "
                "WHERE id = ? AND started IS NULL",
                (at, held, marks, owner or None, ident),
            )
        self.changed.set()
        return done.rowcount > 0

    def stop(self, ident: str, owner: str) -> bool:
        """It is a draft again, of the operator who stops it; False when it left, or is leaving."""
        with self._file() as db:
            done = db.execute(
                "UPDATE outbox SET leaves = NULL, held = 0, approved = NULL, missed = NULL, owner = ?, changed = ?, "
                "page = '', revision = revision + 1 WHERE id = ? AND leaves IS NOT NULL AND started IS NULL",
                (owner, self.now(), ident),
            )
            return done.rowcount > 0

    def claim(self, ident: str, due: float) -> bool:
        """The postman takes it, once: it cannot be stopped any more. `due`: when it was to leave, as it was read; one
        stopped and sent again for another time meanwhile is not taken."""
        with self._file() as db:
            done = db.execute(
                "UPDATE outbox SET started = ? WHERE id = ? AND leaves = ? AND started IS NULL AND missed IS NULL",
                (self.now(), ident, due),
            )
            return done.rowcount > 0

    def done(self, ident: str) -> None:
        with self._file() as db:
            db.execute("DELETE FROM outbox WHERE id = ?", (ident,))

    def miss(self, ident: str, why: str) -> None:
        with self._file() as db:
            db.execute("UPDATE outbox SET missed = ?, started = NULL, held = 0 WHERE id = ?", (why, ident))

    # -- what is read ------------------------------------------------------------------------

    def _select(self, where: str, args: tuple[object, ...] = ()) -> list[Item]:
        with self._guard:
            if self._db is None:
                return []
            rows = self._db.execute(f"SELECT {_COLUMNS} FROM outbox WHERE {where}", args).fetchall()  # noqa: S608
        return [
            Item(i, owner, json.loads(f), rev, at, leaves, bool(held), _marks(marks), started, missed or "")
            for i, owner, f, rev, at, leaves, held, marks, started, missed in rows
        ]

    def get(self, ident: str) -> Item | None:
        found = self._select("id = ?", (ident,))
        return found[0] if found else None

    def drafts(self, owner: str) -> list[Item]:
        """Those of an operator, the last changed first."""
        return self._select("owner = ? AND leaves IS NULL ORDER BY changed DESC, id", (owner,))

    def waiting(self) -> list[Item]:
        """What leaves next first."""
        return self._select("leaves IS NOT NULL AND missed IS NULL ORDER BY leaves, id")

    def missed(self) -> list[Item]:
        return self._select("missed IS NOT NULL ORDER BY leaves, id")

    def held(self, owner: str) -> list[Item]:
        """What this operator just sent and can still stop."""
        return self._select("owner = ? AND held AND missed IS NULL ORDER BY leaves, id", (owner,))

    def image(self, ident: str) -> bytes | None:
        with self._guard:
            if self._db is None:
                return None
            row = self._db.execute("SELECT image FROM outbox WHERE id = ?", (ident,)).fetchone()
        return bytes(row[0]) if row is not None and row[0] is not None else None

    # -- what goes with something else ---------------------------------------------------------

    def forget(self, user: str) -> None:
        """An account is deleted: what was for it goes too, since another of the same name is somebody else."""
        for one in self._select("1"):
            if one.to == "one" and one.fields.get("user") == user:
                self.done(one.id)

    def forget_operator(self, name: str) -> None:
        """Their drafts; what they sent still leaves, and everybody can stop it."""
        with contextlib.suppress(OutboxError), self._file() as db:
            db.execute("DELETE FROM outbox WHERE owner = ? AND leaves IS NULL", (name,))

    def prune(self, days: int) -> None:
        """Erases the drafts nobody touched for `days`, and what did not leave as long ago."""
        limit = self.now() - days * 86400
        with contextlib.suppress(OutboxError), self._file() as db:
            db.execute(
                "DELETE FROM outbox WHERE changed < ? AND (leaves IS NULL OR (missed IS NOT NULL AND leaves < ?))",
                (limit, limit),
            )


def _person(one: Item) -> str:
    """Whom the journal names: the one person it is for."""
    return one.fields.get("user", "") if one.to == "one" else ""


def _marks(text: str | None) -> frozenset[str] | None:
    return frozenset(json.loads(text)) if text is not None else None


class Postman:
    """Sends what is due, from a thread of its own.

    `deliver(item, since)` writes the message and gives what the journal says of it; it may be called again for one
    a cut stopped half-way, and OutboxError says why it cannot leave. `since`: when it left. `written(item)`: whether
    any of it reached somebody. `tell(kind, account, detail, actor)` adds a line to the journal."""

    OFF = "The bridge was off when it was to leave."
    FAILED = "The bridge could not write it: its log says why."

    def __init__(
        self,
        outbox: Outbox,
        deliver: Callable[[Item, float], str],
        written: Callable[[Item], bool],
        tell: Callable[[str, str, str, str], None],
    ) -> None:
        self.outbox, self.deliver, self.written, self.tell = outbox, deliver, written, tell
        self._stop = threading.Event()
        self._lock = threading.Lock()  # one pass at a time
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="lantern-bridge-postman", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.outbox.changed.set()
        if self._thread is not None:
            self._thread.join(timeout=10)

    def _run(self) -> None:
        while not self._stop.is_set():
            self.outbox.changed.clear()
            try:
                self.send_due()
                following = next((one.leaves for one in self.outbox.waiting() if one.started is None), None)
            except (sqlite3.Error, OutboxError) as error:
                log.warning("the messages that wait could not be read: %s", type(error).__name__)
                following = None
            except Exception:  # what waits still has to leave at its time
                log.exception("the messages that wait could not be sent")
                following = None
            left = following - self.outbox.now() if following is not None else _LOOK
            self.outbox.changed.wait(min(_LOOK, max(0.05, left)))

    def send_due(self) -> None:
        """Everything whose time has come."""
        with self._lock:
            for one in self.outbox.waiting():
                if self._stop.is_set() or one.leaves is None or one.leaves > self.outbox.now():
                    return
                self._send(one, one.leaves)

    def _send(self, one: Item, due: float) -> None:
        now = self.outbox.now()
        late = now - (one.started if one.started is not None else due) > GRACE
        if one.started is not None and late and self.written(one):
            self.outbox.done(one.id)  # some of it left before the cut, and the rest would come too late
            self.tell("message_sent", _person(one), "cut half-way", one.owner)
            return
        if late:
            self._missed(one, self.OFF)
            return
        if one.started is None and not self.outbox.claim(one.id, due):
            return  # stopped at this very moment
        try:
            said = self.deliver(one, one.started if one.started is not None else now)
        except OutboxError as error:
            self._missed(one, str(error))
        except Exception:
            log.exception("a message could not leave")
            self._missed(one, self.FAILED)
        else:
            self.outbox.done(one.id)
            self.tell("message_sent", _person(one), said, one.owner)

    def _missed(self, one: Item, why: str) -> None:
        self.outbox.miss(one.id, why)
        self.tell("message_missed", _person(one), why, one.owner)
