# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What is kept of a message sent to the consoles somebody chose (targeting.py): its filters, to say later how many of
these consoles no longer answer them (effects.py), and what a sending that goes on needs to reach those that come later.

``sendings.sqlite3`` (0600, ``schema`` 1, beside ``messages.sqlite3`` and like it out of the backup: a restoration must
not write to people again) holds, for each sending:

- its filters, and how recent the news of a console had to be;
- which accounts it wrote to, by the mark the SDK puts on their message (`mark_of`), never by their name;
- for one that goes on, the message itself with its image, who started it, and the day it ends. Both are erased as soon
  as it ends.

A sending is erased with the last of its messages. One whose filters say nothing of what became of a console
(effects.measurable) is not kept at all, unless it goes on. A file of a newer schema is left alone: nothing goes on, and
no effect is shown.

**A sending that goes on** (`Follower`) judges every console that may be chosen again, whenever one sent news and every
few minutes, as the page did. It writes to an account once, whatever becomes of its consoles; it leaves alone who
already holds the same text; it ends by itself on its day, and at once when somebody stops it, or when what it needs is
turned off. Turned on again, it does not start again.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from lantern.server.accounts import utc
from lantern.server.messages import StoredMessage

from lantern_bridge.conditions import Rule, RuleError, dumps, loads
from lantern_bridge.fleet import FIELDS

log = logging.getLogger("lantern_bridge.sendings")

FILE = "sendings.sqlite3"
SCHEMA = 1
#: For how many days a sending may go on, and how many may at once.
SPANS = (7, 30, 60, 90)
MOST = 20
#: A sending whose messages are still being written has none yet.
_YOUNG = timedelta(hours=1)
_EVERY = 300.0

_TABLES = """
CREATE TABLE IF NOT EXISTS sendings (
    id TEXT PRIMARY KEY, created TEXT NOT NULL, rule TEXT NOT NULL, age INTEGER NOT NULL,
    until TEXT, ended TEXT, by TEXT NOT NULL DEFAULT '', shown TEXT NOT NULL DEFAULT '', draft TEXT, image BLOB
);
CREATE TABLE IF NOT EXISTS written (
    sending TEXT NOT NULL, mark TEXT NOT NULL, PRIMARY KEY (sending, mark)
) WITHOUT ROWID;
"""


def mark_of(sending: str, user: str) -> str:
    """The `client_id` LanternApp.write_to_consoles() gives the message of an account."""
    return hashlib.sha256(f"{sending}\n{user}".encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Sending:
    id: str
    created: str
    rule: Rule | None  # None: it cannot be read any more
    age: int  # targeting.Aim.age
    until: str | None = None  # None: it was sent once
    ended: str | None = None
    by: str = ""  # who started it
    shown: str = ""  # for how many days each message is shown, as the form says it
    draft: Mapping[str, Any] = field(default_factory=dict)  # what composer.compose() gave, without its end
    written: int = 0  # accounts

    @property
    def goes_on(self) -> bool:
        return self.until is not None and self.ended is None

    @property
    def title(self) -> str:
        return next((line.strip() for line in str(self.draft.get("body", "")).split("\n") if line.strip()), "")


class Sendings:
    def __init__(self, path: Path) -> None:
        #: Held while the messages of a sending are written: once `end` is back, nothing more leaves. Taken before any
        #: lock of the SDK's; the file has its own, taken last.
        self.lock = threading.RLock()
        self._guard = threading.RLock()
        self._db: sqlite3.Connection | None = None
        try:
            os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
            db = sqlite3.connect(path, check_same_thread=False)
            if db.execute("PRAGMA user_version").fetchone()[0] > SCHEMA:
                log.warning("%s is of a newer version: no sending goes on", path.name)
                db.close()
                return
            db.executescript(_TABLES)
            db.execute("PRAGMA secure_delete = ON")
            db.execute(f"PRAGMA user_version = {SCHEMA}")
            self._db = db
        except (OSError, sqlite3.Error) as error:
            log.warning("no sending goes on: %s cannot be used (%s)", path.name, type(error).__name__)

    @contextlib.contextmanager
    def _file(self) -> Iterator[sqlite3.Connection | None]:
        with self._guard:
            if self._db is None:
                yield None
                return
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

    # -- what is written ------------------------------------------------------------------

    def keep(self, sending: Sending, image: bytes | None = None) -> None:
        """Before its messages are written. The same one again (a form sent twice) stays as it was. `image`: its bytes,
        since the messages' store erases an image that no message shows."""
        if sending.rule is None:
            return
        row = (
            sending.id,
            sending.created,
            dumps(sending.rule),
            sending.age,
            sending.until,
            sending.by,
            sending.shown,
            json.dumps(dict(sending.draft), ensure_ascii=False) if sending.until else None,
            image if sending.until else None,
        )
        with self._file() as db:
            if db is not None:
                db.execute(
                    "INSERT OR IGNORE INTO sendings (id, created, rule, age, until, by, shown, draft, image) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    row,
                )

    def wrote(self, sending: str, marks: Iterable[str]) -> None:
        with self._file() as db:
            if db is not None:
                db.executemany("INSERT OR IGNORE INTO written VALUES (?, ?)", [(sending, m) for m in marks])

    def end(self, sending: str) -> bool:
        """Nothing more leaves for it, and its message is erased from here. Whether it was going on."""
        with self.lock, self._file() as db:
            if db is None:
                return False
            done = db.execute(
                "UPDATE sendings SET ended = ?, draft = NULL, image = NULL "
                "WHERE id = ? AND until IS NOT NULL AND ended IS NULL",
                (utc(), sending),
            )
            return done.rowcount > 0

    def drop(self, sending: str) -> None:
        with self._file() as db:
            if db is not None:
                db.execute("DELETE FROM written WHERE sending = ?", (sending,))
                db.execute("DELETE FROM sendings WHERE id = ?", (sending,))

    def forget(self, user: str) -> None:
        """An account is deleted: another of the same name is somebody else."""
        with self._file() as db:
            if db is not None:
                ids = [i for (i,) in db.execute("SELECT id FROM sendings")]
                db.executemany(
                    "DELETE FROM written WHERE sending = ? AND mark = ?", [(i, mark_of(i, user)) for i in ids]
                )

    def prune(self, marks: Collection[str], now: datetime) -> None:
        """Erases what no message is left of. `marks`: the `client_id` of the messages kept."""
        for one in self.every():
            if one.goes_on or one.created > utc(now - _YOUNG):
                continue
            if not self.marks(one.id) & set(marks):
                self.drop(one.id)

    # -- what is read ----------------------------------------------------------------------

    def every(self) -> list[Sending]:
        """The first started first."""
        with self._file() as db:
            rows = (
                db.execute(
                    "SELECT id, created, rule, age, until, ended, by, shown, draft, "
                    "(SELECT COUNT(*) FROM written w WHERE w.sending = s.id) FROM sendings s ORDER BY created, rowid"
                ).fetchall()
                if db is not None
                else []
            )
        return [_sending(row) for row in rows]

    def going_on(self) -> list[Sending]:
        return [one for one in self.every() if one.goes_on]

    def live(self, sending: str) -> bool:
        """Whether it still goes on."""
        with self._file() as db:
            asked = "SELECT 1 FROM sendings WHERE id = ? AND until IS NOT NULL AND ended IS NULL"
            return db is not None and db.execute(asked, (sending,)).fetchone() is not None

    def image(self, sending: str) -> bytes | None:
        with self._file() as db:
            row = db.execute("SELECT image FROM sendings WHERE id = ?", (sending,)).fetchone() if db else None
        return row[0] if row else None

    def marks(self, sending: str) -> set[str]:
        """Of the messages written for it."""
        with self._file() as db:
            rows = db.execute("SELECT mark FROM written WHERE sending = ?", (sending,)).fetchall() if db else []
        return {mark for (mark,) in rows}

    def of(self, messages: Iterable[StoredMessage]) -> dict[str, str]:
        """The sending of each message that has one, by the message's id."""
        with self._file() as db:
            rows = db.execute("SELECT mark, sending FROM written").fetchall() if db is not None else []
        found = dict(rows)
        return {m.id: found[m.client_id] for m in messages if m.sender == "server" and m.client_id in found}


def _sending(row: tuple[Any, ...]) -> Sending:
    ident, created, rule, age, until, ended, by, shown, draft, written = row
    try:
        read = loads(rule, FIELDS)
    except RuleError:
        read = None
    said = json.loads(draft) if draft else {}
    return Sending(ident, created, read, age, until, ended, by, shown, said, written)


class Follower:
    """What the bridge's background pass calls: it writes to the consoles that came to answer the filters.

    `write(sending, now)` judges them and gives how many accounts it wrote to; it raises ValueError for a sending that
    cannot go on. `news()` changes when a console said something. `tell(kind, detail)` adds a line to the journal."""

    def __init__(
        self,
        sendings: Sendings,
        write: Callable[[Sending, datetime], int],
        *,
        news: Callable[[], object],
        tell: Callable[[str, str], None],
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.sendings, self.write, self.news, self.tell, self.now = sendings, write, news, tell, now
        self._last: tuple[object, float] | None = None

    def __call__(self) -> None:
        going = self.sendings.going_on()
        now = self.now()
        for one in going:
            if one.until is not None and one.until <= utc(now) and self.sendings.end(one.id):
                self.tell("sending_ended", f"its day came, accounts: {one.written}")
        going = [one for one in going if one.until is not None and one.until > utc(now)]
        if not going:
            self._last = None
            return
        news = self.news()
        if self._last is not None and self._last[0] == news and time.monotonic() - self._last[1] < _EVERY:
            return
        self._last = news, time.monotonic()
        for one in going:
            try:
                written = self.write(one, now)
            except ValueError as error:
                log.warning("a sending to consoles stops: %s", error)
                if self.sendings.end(one.id):
                    self.tell("sending_ended", f"it can no longer be sent, accounts: {one.written}")
                continue
            if written:
                self.tell("message_sent", f"to consoles that came to be chosen, accounts: {written}")


def stop_all(sendings: Sendings, tell: Callable[[str], None]) -> None:
    """What they need was turned off: they end, and do not start again with it."""
    for one in sendings.going_on():
        if sendings.end(one.id):
            tell(f"turned off in the settings, accounts: {one.written}")
