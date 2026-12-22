# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the devices of an account did, for that account and nobody else's: signed in and out, downloaded a title,
sent a save backup, asked for a game.

It is the SDK's ``ActivityStore`` (Lantern spec § 5.8): the SDK writes each line as it happens, and gives them to the
account's apps. The bridge adds what the protocol does not carry, for the account's own page: which parts of a title
went (the game, its update, a DLC) and how many bytes; and, for each version that went, when it last did. The page does
not list the versions but says that they are kept. All of it hangs on the download's line and goes with it.

It is kept for a number of days (`[account_pages] activity_days`, 30 by default; 0 keeps nothing and erases what was
there), its person can erase it, and it goes with the account. No address is in it. The administration pages never
read it, but whoever runs the machine can open the file (``diary.sqlite3``).
"""

from __future__ import annotations

import contextlib
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lantern.server.accounts import utc
from lantern.server.activity import StoredActivity, new_activity_id

log = logging.getLogger("lantern_bridge.account")

SCHEMA = 3
MAX_LINES = 2000  # for one account
FLUSH = 15.0  # seconds between two writes of the bytes going out
DAY = 86400

_TABLES = (
    """CREATE TABLE activity (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL, account TEXT NOT NULL,
        born TEXT NOT NULL, kind TEXT NOT NULL, time TEXT NOT NULL, device TEXT NOT NULL, device_id TEXT NOT NULL,
        platform TEXT, title_id TEXT, homebrew TEXT, name TEXT)""",
    "CREATE INDEX activity_account ON activity (account, seq)",
    "CREATE INDEX activity_time ON activity (time)",
    # `content` and `code` as in `Content`; `last`: when the latest request that read it ended (NULL: schema 2).
    """CREATE TABLE sent (seq INTEGER NOT NULL REFERENCES activity (seq) ON DELETE CASCADE, part TEXT NOT NULL,
        content TEXT NOT NULL, code INTEGER NOT NULL, version TEXT, sent INTEGER NOT NULL, last TEXT,
        PRIMARY KEY (seq, part, content, code)) WITHOUT ROWID""",
)
_COLUMNS = "id, account, kind, time, device, device_id, platform, title_id, homebrew, name"


@dataclass(frozen=True, slots=True)
class Content:
    """A version of something a file holds."""

    id: str = ""  # the application id (a game, its update, a DLC) or the homebrew's id; empty: not known
    code: int = -1  # its version code, or the homebrew's build; -1: not known
    version: str | None = None  # as it is shown, when the file says it


@dataclass(frozen=True, slots=True)
class Line:
    """A line of the account's own page."""

    kind: str
    time: str
    device: str  # its name then, or empty
    title_id: str | None
    homebrew: str | None
    name: str | None
    parts: tuple[str, ...]  # among base, update, dlc, homebrew
    sent: int


def _at(seconds: float) -> str:
    return utc(datetime.fromtimestamp(seconds, UTC))


class Diary:
    def __init__(self, path: Path, days: int, *, limit: int = MAX_LINES) -> None:
        self.days, self.limit = days, limit
        #: When the account of this name was made, None when there is none. An account made again under the same name
        #: does not find the lines of the one before.
        self.born: Callable[[str], str | None] = lambda _: ""
        self._lock = threading.RLock()
        #: account, device id, title, part, version -> bytes, when the last ones went
        self._going: dict[tuple[str, str, str, str, Content], tuple[int, str]] = {}
        self._flushed = time.monotonic()
        self._db: sqlite3.Connection | None = None
        db: sqlite3.Connection | None = None
        try:
            if not path.exists():
                os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))
            db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
            if self._ready(db):
                self._db = db
                self.purge(_at(time.time() - days * DAY))
                return
            log.warning("%s is of a newer version: the accounts' activity is off", path.name)
        except (OSError, sqlite3.Error) as error:
            log.warning("the accounts' activity is off: %s", error)
            self._db = None
        if db is not None:
            db.close()

    @staticmethod
    def _ready(db: sqlite3.Connection) -> bool:
        """Makes the tables, or takes up those of an older schema; False for a file of a newer version, left alone."""
        if db.execute("PRAGMA user_version").fetchone()[0] > SCHEMA:
            return False
        db.execute("PRAGMA foreign_keys = ON")
        with _writing(db):
            found = db.execute("PRAGMA user_version").fetchone()[0]  # again: another process may have been faster
            if found < SCHEMA:
                if found == 2:
                    _add_versions(db)
                else:
                    for statement in _TABLES:
                        db.execute(statement)
                if found == 1:
                    _take_up(db)
                db.execute(f"PRAGMA user_version = {SCHEMA}")
        return True

    @property
    def on(self) -> bool:
        return self._db is not None and self.days > 0

    # -- the SDK's ActivityStore. A line is not worth an error to the device: what cannot be written is only logged.

    def add(self, item: StoredActivity, since: str) -> bool:
        born = self.born(item.user)
        with self._lock:
            if not self.on or self._db is None or born is None:
                return False
            try:
                with _writing(self._db) as db:
                    if (
                        item.kind == "download"
                        and db.execute(
                            "SELECT 1 FROM activity WHERE account = ? AND born = ? AND kind = 'download' AND time > ? "
                            "AND device_id = ? AND platform IS ? AND title_id IS ? AND homebrew IS ?",
                            (item.user, born, since, item.device_id, item.platform, item.title_id, item.homebrew),
                        ).fetchone()
                    ):
                        return False
                    _insert(db, item, born)
                    db.execute(
                        "DELETE FROM activity WHERE account = ? AND seq <= "
                        "(SELECT seq FROM activity WHERE account = ? ORDER BY seq DESC LIMIT 1 OFFSET ?)",
                        (item.user, item.user, self.limit),
                    )
            except sqlite3.Error as error:
                log.warning("an account's activity could not be written: %s", error)
                return False
        return True

    def activity(self, user: str, since: str) -> list[StoredActivity]:
        born = self.born(user)
        with self._lock:
            if not self.on or self._db is None or born is None:
                return []
            try:
                rows = self._db.execute(
                    f"SELECT {_COLUMNS}, seq FROM activity WHERE account = ? AND born = ? AND time > ? "  # noqa: S608
                    "ORDER BY seq DESC",
                    (user, born, since),
                ).fetchall()
            except sqlite3.Error as error:
                log.warning("an account's activity could not be read: %s", error)
                return []
        return [StoredActivity(*r) for r in rows]

    def purge(self, until: str) -> None:
        with self._lock:
            if self._db is None:
                return
            try:
                self._db.execute("DELETE FROM activity WHERE time <= ?", (until,))
            except sqlite3.Error as error:
                log.warning("the accounts' old activity could not be erased: %s", error)

    def forget(self, user: str) -> None:
        """Erases what is kept for an account. This one does fail aloud: nobody is told of an erasure not done."""
        with self._lock:
            self._going = {k: v for k, v in self._going.items() if k[0] != user}
            if self._db is not None:
                self._db.execute("DELETE FROM activity WHERE account = ?", (user,))

    # -- what the bridge adds ---------------------------------------------------------

    def sent(
        self, user: str, device_id: str, what: str, part: str, size: int, *, held: Sequence[Content] = (Content(),)
    ) -> None:
        """Bytes of a title (or a homebrew) that just went to a device: they count on its latest download of it.
        `held`: the versions in the file, its own first; the bytes are counted on that one."""
        now = _at(time.time())
        with self._lock:
            if not self.on:
                return
            for n, content in enumerate(held):
                key = (user, device_id, what, part, content)
                self._going[key] = (self._going.get(key, (0, ""))[0] + (0 if n else size), now)
            if time.monotonic() - self._flushed >= FLUSH:
                self.flush()

    def flush(self) -> None:
        """Writes the bytes gone out since the last time."""
        with self._lock:
            going, self._going, self._flushed = self._going, {}, time.monotonic()
            if self._db is None or not going:
                return
            try:
                with _writing(self._db) as db:
                    for (user, device_id, what, part, content), (size, last) in going.items():
                        db.execute(
                            "INSERT INTO sent (seq, part, content, code, version, sent, last) "
                            "SELECT seq, ?, ?, ?, ?, ?, ? FROM activity WHERE account = ? "
                            "AND kind = 'download' AND device_id = ? AND COALESCE(title_id, homebrew) = ? "
                            "ORDER BY seq DESC LIMIT 1 "
                            "ON CONFLICT (seq, part, content, code) DO UPDATE "
                            "SET sent = sent + excluded.sent, version = excluded.version, last = excluded.last",
                            (part, content.id, content.code, content.version, size, last, user, device_id, what),
                        )
            except sqlite3.Error as error:
                log.warning("an account's activity could not be written: %s", error)

    def lines(self, user: str, born: str) -> list[Line]:
        """What is kept for the account made at `born`, newest first, for its own page."""
        with self._lock:
            if not self.on or self._db is None:
                return []
            self.flush()
            rows = self._db.execute(
                "SELECT kind, time, device, title_id, homebrew, name, "
                "(SELECT GROUP_CONCAT(DISTINCT part) FROM sent WHERE sent.seq = activity.seq), "
                "(SELECT COALESCE(SUM(sent), 0) FROM sent WHERE sent.seq = activity.seq) "
                "FROM activity WHERE account = ? AND born = ? AND time > ? ORDER BY seq DESC",
                (user, born, _at(time.time() - self.days * DAY)),
            ).fetchall()
        return [
            Line(kind, at, device, title_id, homebrew, name, tuple(parts.split(",")) if parts else (), sent)
            for kind, at, device, title_id, homebrew, name, parts, sent in rows
        ]

    def whole(self, user: str, born: str) -> list[tuple[StoredActivity, list[dict[str, Any]]]]:
        """Everything kept for the account made at `born`, newest first, for the copy its person takes: each line, and
        for a download what went of each version (`part`, `id`, `version_code`, `version`, `sent`, `last`; None: not
        known)."""
        with self._lock:
            if not self.on or self._db is None:
                return []
            self.flush()
            rows = self._db.execute(
                f"SELECT seq, {_COLUMNS} FROM activity WHERE account = ? AND born = ? AND time > ? ORDER BY seq DESC",  # noqa: S608
                (user, born, _at(time.time() - self.days * DAY)),
            ).fetchall()
            went: dict[int, list[dict[str, Any]]] = {}
            for seq, part, content, code, version, sent, last in self._db.execute(
                "SELECT seq, part, content, code, version, sent, last FROM sent "
                "WHERE seq IN (SELECT seq FROM activity WHERE account = ? AND born = ?) "
                "ORDER BY seq, part, content, code",
                (user, born),
            ):
                known = {"id": content or None, "version_code": code if code >= 0 else None, "version": version}
                went.setdefault(seq, []).append({"part": part, **known, "sent": sent, "last": last})
        return [(StoredActivity(*row[1:]), went.get(row[0], [])) for row in rows]

    def keep(self, accounts: Iterable[tuple[str, str]]) -> None:
        """Erases what is kept for accounts that are no longer there."""
        there = set(accounts)
        with self._lock:
            if self._db is None:
                return
            for name, born in self._db.execute("SELECT DISTINCT account, born FROM activity").fetchall():
                if (name, born) not in there:
                    self._db.execute("DELETE FROM activity WHERE account = ? AND born = ?", (name, born))

    def close(self) -> None:
        with self._lock:
            self.flush()
            if self._db is not None:
                self._db.close()
                self._db = None


@contextlib.contextmanager
def _writing(db: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Everything it does, or nothing."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")


def _insert(db: sqlite3.Connection, item: StoredActivity, born: str) -> int:
    row = (item.id, item.user, item.kind, item.time, item.device, item.device_id)
    what = (item.platform, item.title_id, item.homebrew, item.name)
    done = db.execute(
        f"INSERT INTO activity ({_COLUMNS}, born) VALUES (?,?,?,?,?,?,?,?,?,?,?)",  # noqa: S608
        (*row, *what, born),
    )
    return int(done.lastrowid or 0)


def _add_versions(db: sqlite3.Connection) -> None:
    """Gives the bytes of a file of schema 2 their place for a version, which is not known for them. It happens once and
    goes before the first release, with the schema-1 takeovers (plans/lantern/suivi.md)."""
    db.execute("ALTER TABLE sent RENAME TO sent_before")
    db.execute(_TABLES[-1])
    db.execute("INSERT INTO sent (seq, part, content, code, sent) SELECT seq, part, '', -1, sent FROM sent_before")
    db.execute("DROP TABLE sent_before")


def _take_up(db: sqlite3.Connection) -> None:
    """Moves the lines of a file of schema 1 (one per part of a title) into these tables, then drops them. It happens
    once and goes before the first release, with the other schema-1 takeovers (plans/lantern/suivi.md)."""
    downloads: dict[tuple[str, ...], tuple[float, int]] = {}  # the one item of a day each: when it began, its seq
    rows = db.execute(
        "SELECT account, born, kind, device, what, name, part, sent, last FROM lines ORDER BY last, id"
    ).fetchall()
    for account, born, kind, device, what, name, part, sent, last in rows:
        key = (account, born, device, what, str(part == "homebrew"))
        began, seq = downloads.get(key, (0.0, 0))
        if kind != "download" or last - began >= DAY:
            homebrew = part == "homebrew"
            item = StoredActivity(
                id=new_activity_id(),
                user=account,
                kind=kind,
                time=_at(last),
                device=device,
                device_id="",  # schema 1 knew the device by its name alone
                platform="switch" if what else None,
                title_id=what if what and not homebrew else None,
                homebrew=what if what and homebrew else None,
                name=name or None,
            )
            seq = _insert(db, item, born)
            if kind == "download":
                downloads[key] = (last, seq)
        if kind == "download":
            db.execute(
                "INSERT INTO sent (seq, part, content, code, sent) VALUES (?, ?, '', -1, ?) "
                "ON CONFLICT (seq, part, content, code) DO UPDATE SET sent = sent + excluded.sent",
                (seq, part, sent),
            )
    db.execute("DROP TABLE lines")
