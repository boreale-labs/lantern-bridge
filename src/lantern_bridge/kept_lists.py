# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The list of their own games a person made on a web site, kept here for the site to find it on their other devices.

A site such as Atlas keeps what a visitor marks in their browser and has no account. Its page opens one of this bridge's
(`/account/site-list`), where the person signs in and presses a button; the two pages then talk to each other
(`site-list.js`), and the site asks this server nothing itself. ``docs/site-lists.md`` is the contract.

The bridge does not read the list: it is the site's document, of which only the form is checked. The site joins the two
lists. For that it is told which version it reads (`token`) and those before (`past`): with a version of its own among
them, it knows what changed on each side since; without, it only adds. A token is drawn at random, so that a list
erased, restored from an old copy or of another account is never taken for the one a device knew.

``site-lists.sqlite3`` (0600, ``user_version`` is its schema) is in the complete copy. A file of a newer schema is left
alone, and no list is then kept.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

log = logging.getLogger("lantern_bridge.site_lists")

FILE = "site-lists.sqlite3"
SCHEMA = 1
#: The longest list, as it is sent. A site keeps some 20,000 games at most, of less than 300 bytes each.
MOST_BYTES = 8 << 20
MOST_GAMES = 50_000
#: The versions a device may have stayed at and still be told apart from one that never saw the list.
PAST = 200
_FORMAT = re.compile(r"[a-z][a-z0-9-]{0,39}")


class Owner(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def created(self) -> str: ...


class Changed(Exception):
    """Another device wrote the list since it was read."""


@dataclass(frozen=True, slots=True)
class Kept:
    """What a page says of a list, without reading it."""

    origin: str
    games: int
    updated: float

    @property
    def site(self) -> str:
        return self.origin.partition("://")[2]


def _constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def read(body: bytes) -> tuple[bytes, int] | None:
    """A list as it is kept, and how many games it has; None when it has not the form of one."""
    if len(body) > MOST_BYTES:
        return None
    try:
        doc = json.loads(body, parse_constant=_constant)
        if not isinstance(doc, dict):
            return None
        schema, form, games = doc.get("schema"), doc.get("format"), doc.get("games")
        if type(schema) is not int or schema < 1 or not isinstance(form, str) or not _FORMAT.fullmatch(form):
            return None
        if not isinstance(games, list) or len(games) > MOST_GAMES or not all(isinstance(g, dict) for g in games):
            return None
        # what cannot be written again (half a character, a number without end) is refused here, not when it is read
        return json.dumps(doc, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(), len(games)
    except (ValueError, RecursionError):
        return None


class KeptLists:
    """``site-lists.sqlite3``. Safe between threads, and beside the command line."""

    def __init__(self, path: Path) -> None:
        self._lock = threading.RLock()
        os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))  # SQLite gives its journal the same mode
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=10)
        try:
            with self._write() as db:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version > SCHEMA:
                    raise ValueError(f"{path.name} is of schema {version}, this version reads up to {SCHEMA}")
                if version == 0:
                    db.execute(
                        "CREATE TABLE lists (account TEXT NOT NULL, account_created TEXT NOT NULL, "
                        "origin TEXT NOT NULL, token TEXT NOT NULL, past TEXT NOT NULL, updated REAL NOT NULL, "
                        "games INTEGER NOT NULL, document BLOB NOT NULL, "
                        "PRIMARY KEY (account, account_created, origin))"
                    )
                    db.execute(f"PRAGMA user_version = {SCHEMA}")
        except BaseException:
            self._db.close()
            raise

    @contextlib.contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def of(self, user: Owner) -> list[Kept]:
        """The lists of this account, by site."""
        with self._lock:
            rows = self._db.execute(
                "SELECT origin, games, updated FROM lists WHERE account = ? AND account_created = ? ORDER BY origin",
                (user.name, user.created),
            ).fetchall()
        return [Kept(*row) for row in rows]

    def message(self, user: Owner, origin: str) -> dict[str, Any]:
        """What the site is told, once its person said yes: the list, its version and those before it."""
        with self._lock:
            row = self._db.execute(
                "SELECT token, past, document FROM lists WHERE account = ? AND account_created = ? AND origin = ?",
                (user.name, user.created, origin),
            ).fetchone()
        if row is None:
            return {"token": None, "past": [], "list": None}
        return {"token": row[0], "past": row[1].split(), "list": json.loads(zlib.decompress(row[2]))}

    def keep(self, user: Owner, origin: str, token: str | None, document: bytes, games: int) -> str:
        """Keeps a list over the version `token` (None: over nothing) and returns its own. `Changed` when it is not
        that one any more."""
        key = (user.name, user.created, origin)
        with self._write() as db:
            row = db.execute(
                "SELECT token, past, document FROM lists WHERE account = ? AND account_created = ? AND origin = ?", key
            ).fetchone()
            if (row[0] if row is not None else None) != token:
                raise Changed
            if row is not None and zlib.decompress(row[2]) == document:
                return str(row[0])  # nothing new: the other devices have nothing to read again
            new = secrets.token_urlsafe(9)
            past = [row[0], *row[1].split()][:PAST] if row is not None else []
            db.execute(
                "INSERT OR REPLACE INTO lists VALUES (?,?,?,?,?,?,?,?)",
                (*key, new, " ".join(past), time.time(), games, zlib.compress(document)),
            )
            return new

    def erase(self, user: Owner, origin: str) -> bool:
        with self._write() as db:
            done = db.execute(
                "DELETE FROM lists WHERE account = ? AND account_created = ? AND origin = ?",
                (user.name, user.created, origin),
            )
            return done.rowcount > 0

    def forget(self, name: str) -> None:
        """Everything of an account that is deleted."""
        with self._write() as db:
            db.execute("DELETE FROM lists WHERE account = ?", (name,))

    def close(self) -> None:
        with self._lock:
            self._db.close()


def open_lists(state_dir: Path) -> KeptLists | None:
    """The store; None, and the file left alone, when a newer bridge wrote it or it cannot be read."""
    try:
        return KeptLists(state_dir / FILE)
    except (OSError, sqlite3.Error, ValueError) as error:
        why = str(error) if isinstance(error, ValueError) else f"{FILE} cannot be used ({type(error).__name__})"
        log.warning("no list of a web site is kept: %s", why)
    return None
