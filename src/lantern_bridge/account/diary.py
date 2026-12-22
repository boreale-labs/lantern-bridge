# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the devices of an account did, for that account's own page and nobody else's: signed in and out, downloaded
a title, sent a save backup, asked for a game.

It is kept for a number of days (`[account_pages] activity_days`, 30 by default; 0 keeps nothing and erases what was
there), its person can erase it, and it goes with the account. No address is in it. The administration pages never
read it, but whoever runs the machine can open the file (``diary.sqlite3``).
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("lantern_bridge.account")

SCHEMA = 1
MAX_LINES = 2000  # for one account
#: A title asked for again within this long is the same download (a console reads a file in many ranges).
SAME = 6 * 3600.0
FLUSH = 15.0  # seconds between two writes of the downloads going on
KINDS = ("signed_in", "signed_out", "download", "save", "request")


@dataclass(frozen=True, slots=True)
class Line:
    kind: str  # one of KINDS
    device: str  # its name then, or empty
    what: str  # a title id or a homebrew's id, or empty
    name: str
    part: str  # base, update, dlc, homebrew, or empty
    sent: int
    first: float
    last: float


@dataclass(slots=True)
class _Going:
    name: str
    sent: int
    first: float
    last: float


class Diary:
    def __init__(self, path: Path, days: int) -> None:
        self.days = days
        self._lock = threading.RLock()
        self._going: dict[tuple[str, str, str, str, str], _Going] = {}
        self._flushed = self._pruned = time.monotonic()
        self._db: sqlite3.Connection | None = None
        try:
            if not path.exists():
                os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))
            db = sqlite3.connect(path, check_same_thread=False)
            if db.execute("PRAGMA user_version").fetchone()[0] > SCHEMA:  # a newer bridge's: left alone
                log.warning("%s is of a newer version: the accounts' activity is off", path.name)
                db.close()
                return
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS lines (id INTEGER PRIMARY KEY, account TEXT NOT NULL, born TEXT NOT NULL,
                    kind TEXT NOT NULL, device TEXT NOT NULL, what TEXT NOT NULL, name TEXT NOT NULL,
                    part TEXT NOT NULL, sent INTEGER NOT NULL, first REAL NOT NULL, last REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS lines_account ON lines (account, last);
                """
            )
            db.execute(f"PRAGMA user_version = {SCHEMA}")
            self._db = db
            self._prune()
        except (OSError, sqlite3.Error) as error:
            log.warning("the accounts' activity is off: %s", error)

    @property
    def on(self) -> bool:
        return self._db is not None and self.days > 0

    def _prune(self) -> None:
        if self._db is None:
            return
        self._pruned = time.monotonic()
        with self._lock, self._db:
            self._db.execute("DELETE FROM lines WHERE last < ?", (time.time() - self.days * 86400,))

    def note(
        self,
        account: str,
        born: str,
        kind: str,
        *,
        device: str = "",
        what: str = "",
        name: str = "",
        part: str = "",
        sent: int = 0,
        now: float | None = None,
    ) -> None:
        """One line for the account made at `born`; nothing when the activity is off."""
        if not self.on:
            return
        when = time.time() if now is None else now
        with self._lock:
            if kind == "download":
                going = self._going.setdefault(
                    (account, born, device[:64], what[:64], part), _Going(name[:200], 0, when, when)
                )
                going.sent += sent
                going.last = max(going.last, when)
                if time.monotonic() - self._flushed >= FLUSH:
                    self.flush()
                return
            self._insert(account, born, kind, device[:64], what[:64], name[:200], part, sent, when, when)

    def _insert(self, *row: str | int | float) -> None:
        if self._db is None:
            return
        try:
            with self._db:
                self._db.execute(
                    "INSERT INTO lines (account, born, kind, device, what, name, part, sent, first, last) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    row,
                )
                self._db.execute(
                    "DELETE FROM lines WHERE account = ? AND id NOT IN "
                    "(SELECT id FROM lines WHERE account = ? ORDER BY last DESC, id DESC LIMIT ?)",
                    (row[0], row[0], MAX_LINES),
                )
        except sqlite3.Error as error:
            log.warning("an account's activity could not be written: %s", error)
        if time.monotonic() - self._pruned > 3600:
            self._prune()

    def flush(self) -> None:
        """Writes the downloads going on: into the line they continue, else into a new one."""
        with self._lock:
            going, self._going, self._flushed = self._going, {}, time.monotonic()
            if self._db is None:
                return
            for (account, born, device, what, part), g in going.items():
                try:
                    with self._db:
                        done = self._db.execute(
                            "UPDATE lines SET sent = sent + ?, last = MAX(last, ?) WHERE id = (SELECT id FROM lines "
                            "WHERE account = ? AND born = ? AND kind = 'download' AND device = ? AND what = ? "
                            "AND part = ? AND last > ? ORDER BY last DESC LIMIT 1)",
                            (g.sent, g.last, account, born, device, what, part, g.first - SAME),
                        ).rowcount
                except sqlite3.Error as error:
                    log.warning("an account's activity could not be written: %s", error)
                    return
                if not done:
                    self._insert(account, born, "download", device, what, g.name, part, g.sent, g.first, g.last)

    def lines(self, account: str, born: str) -> list[Line]:
        """What is kept for the account, newest first."""
        if not self.on or self._db is None:
            return []
        with self._lock:
            self.flush()
            rows = self._db.execute(
                "SELECT kind, device, what, name, part, sent, first, last FROM lines "
                "WHERE account = ? AND born = ? AND last >= ? ORDER BY last DESC, id DESC",
                (account, born, time.time() - self.days * 86400),
            ).fetchall()
        return [Line(*r) for r in rows]

    def keep(self, accounts: Iterable[tuple[str, str]]) -> None:
        """Erases what is kept for accounts that are no longer there."""
        there = set(accounts)
        with self._lock:
            if self._db is None:
                return
            with self._db:
                for name, born in self._db.execute("SELECT DISTINCT account, born FROM lines").fetchall():
                    if (name, born) not in there:
                        self._db.execute("DELETE FROM lines WHERE account = ? AND born = ?", (name, born))

    def forget(self, account: str) -> None:
        """Erases what is kept for an account."""
        with self._lock:
            self._going = {k: v for k, v in self._going.items() if k[0] != account}
            if self._db is not None:
                with self._db:
                    self._db.execute("DELETE FROM lines WHERE account = ?", (account,))

    def close(self) -> None:
        with self._lock:
            self.flush()
            if self._db is not None:
                self._db.close()
                self._db = None
