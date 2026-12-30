# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The feeds and their private addresses: ``feeds.sqlite3`` (0600, ``user_version`` is its schema).

A feed reader cannot sign in, so the address is the secret: 256 random bits, shown once, when it is made. Only its
SHA-256 is kept, which is enough for a secret nobody chose. A feed belongs to an account, named with the moment that
account was made, so that another account of the same name later takes nothing over.

A feed that gets a new address stays the same feed: its `id`, which its document carries, does not change, and a
reader that is given the new address shows nothing twice.

The feed of what needs attention (`WATCH`) belongs to who runs the bridge: an account that holds a role (its name and
the moment it was added), or somebody a proxy or a provider vouches for (`notices.Reader`).

The file is not in the bridge's backup. One of a newer schema is left alone, and no feed then opens.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from collections.abc import Collection, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from lantern.server.accounts import User

log = logging.getLogger("lantern_bridge.feeds")

FILE = "feeds.sqlite3"
SCHEMA = 1
MAX_FEEDS = 5  # for one account
#: What comes to the library, and the answers to the account's requests.
LIBRARY, REQUESTS = "library", "requests"
#: When the server is in maintenance.
MAINTENANCE = "maintenance"
#: What needs the attention of the operators, for one of them.
WATCH = "watch"
#: The right of the account each kind of feed needs, as on a console.
SCOPES = {LIBRARY: "library", REQUESTS: "requests", MAINTENANCE: "library"}
#: What the feed of the library may tell of, as the library names the parts of a game.
PARTS = ("base", "update", "dlc")

_SECRET = re.compile(r"[A-Za-z0-9_-]{43}")
_COLUMNS = "id, account, account_created, kind, parts, lang, created, renewed, used"


class Owner(Protocol):
    """An account, or an operator (`WATCH`)."""

    @property
    def name(self) -> str: ...

    @property
    def created(self) -> str: ...


class FeedError(ValueError):
    """A feed that cannot be made; the text says why."""


class FeedsOff(RuntimeError):
    """The file cannot be used: written by a newer version, or not readable."""


@dataclass(frozen=True, slots=True)
class Feed:
    """A feed as it is kept, without the hash of its address."""

    id: str
    account: str
    account_created: str
    kind: str
    parts: tuple[str, ...]  # of the library's feed only
    lang: str  # the one it is written in
    created: int
    renewed: int  # when its address was made
    used: int | None  # the day it was last read


def _feed(row: tuple[str, str, str, str, str, str, int, int, int | None]) -> Feed:
    return Feed(row[0], row[1], row[2], row[3], tuple(row[4].split()), *row[5:])


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


class FeedStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        self.locked: str | None = None  # why the file cannot be used
        try:
            self._db = self._open()
        except (OSError, sqlite3.Error, FeedsOff) as error:
            self.locked = str(error) if isinstance(error, FeedsOff) else f"{path.name}: {type(error).__name__}"
            log.warning("no feed opens: %s", self.locked)

    def _open(self) -> sqlite3.Connection:
        os.close(os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600))  # SQLite gives its journal the same mode
        db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=10)
        try:
            db.execute("BEGIN IMMEDIATE")  # the server and the command line may both be the first
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA:
                raise FeedsOff(f"{self.path.name} is of schema {version}, this version reads up to {SCHEMA}")
            if version == 0:
                db.execute(
                    "CREATE TABLE feeds (id TEXT PRIMARY KEY, hash TEXT NOT NULL UNIQUE, account TEXT NOT NULL, "
                    "account_created TEXT NOT NULL, kind TEXT NOT NULL, parts TEXT NOT NULL, lang TEXT NOT NULL, "
                    "created INTEGER NOT NULL, renewed INTEGER NOT NULL, used INTEGER)"
                )
                db.execute("CREATE INDEX feeds_account ON feeds (account)")
                db.execute(f"PRAGMA user_version = {SCHEMA}")
            db.execute("COMMIT")
        except BaseException:
            db.close()
            raise
        return db

    @contextlib.contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """One change, whole or not at all, alone even beside another process."""
        with self._lock:
            db = self._ready()
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    def _ready(self) -> sqlite3.Connection:
        if self._db is None:
            raise FeedsOff(self.locked or f"{self.path.name} is closed")
        return self._db

    # -- making and ending them ------------------------------------------------------------------

    def create(self, owner: User, kind: str, parts: Collection[str] = (), *, lang: str) -> tuple[str, Feed]:
        """A new feed: the secret of its address, which is not kept, and what is."""
        if kind not in SCOPES or set(parts) - set(PARTS) or (kind != LIBRARY and parts):
            raise ValueError(f"no such feed: {kind}")
        if kind == LIBRARY and not parts:
            raise FeedError("Choose at least one thing to be told of.")
        if owner.state != "active" or SCOPES[kind] not in owner.scopes:
            raise FeedError("Your account may not have this feed.")
        return self._make(owner, kind, tuple(p for p in PARTS if p in parts), lang)

    def watch(self, operator: Owner, *, lang: str) -> tuple[str, Feed]:
        """The feed of what needs attention, for an operator: they have one."""
        return self._make(operator, WATCH, (), lang)

    def _make(self, owner: Owner, kind: str, parts: tuple[str, ...], lang: str) -> tuple[str, Feed]:
        secret, now = secrets.token_urlsafe(32), int(time.time())
        made = Feed(
            id="f_" + secrets.token_hex(16),
            account=owner.name,
            account_created=owner.created,
            kind=kind,
            parts=parts,
            lang=lang,
            created=now,
            renewed=now,
            used=None,
        )
        with self._write() as db:
            db.execute(  # those of an older account, or operator, of that name
                "DELETE FROM feeds WHERE account = ? AND account_created <> ? AND (kind = ?) = ?",
                (owner.name, owner.created, WATCH, kind == WATCH),
            )
            mine = self.of(owner)
            if any((f.kind, f.parts) == (made.kind, made.parts) for f in mine):
                raise FeedError("You already have this feed. If you lost its address, give it a new one.")
            if len(mine) >= MAX_FEEDS:
                raise FeedError("You have as many feeds as an account may: delete one first.")
            db.execute(
                f"INSERT INTO feeds (hash, {_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?)",  # noqa: S608  (our own names)
                (
                    _digest(secret),
                    made.id,
                    made.account,
                    made.account_created,
                    made.kind,
                    " ".join(made.parts),
                    made.lang,
                    made.created,
                    made.renewed,
                    made.used,
                ),
            )
        return secret, made

    def renew(self, owner: Owner, ident: str, *, lang: str) -> tuple[str, Feed] | None:
        """A new address for a feed of this account; the old one stops at once. None when there is no such feed."""
        secret, now = secrets.token_urlsafe(32), int(time.time())
        with self._write() as db:
            found = next((f for f in self.of(owner) if f.id == ident), None)
            if found is None:
                return None
            db.execute(
                "UPDATE feeds SET hash = ?, renewed = ?, lang = ?, used = NULL WHERE id = ?",
                (_digest(secret), now, lang, ident),
            )
        return secret, replace(found, renewed=now, lang=lang, used=None)

    def delete(self, owner: Owner, ident: str) -> bool:
        with self._write() as db:
            done = db.execute(
                "DELETE FROM feeds WHERE id = ? AND account = ? AND account_created = ?",
                (ident, owner.name, owner.created),
            )
            return done.rowcount > 0

    def forget(self, account: str, created: str = "") -> None:
        """Ends every feed of a deleted account: its own, and the one of what needs attention it had by a role (told
        apart from that of somebody of that name a proxy or a provider vouches for by the moment it was added)."""
        if self._db is not None:
            with self._write() as db:
                db.execute(
                    "DELETE FROM feeds WHERE account = ? AND (kind <> ? OR account_created = ?)",
                    (account, WATCH, created),
                )

    def remove(self, ident: str) -> Feed | None:
        """Ends any feed, whoever it belongs to; None when there is no such feed."""
        with self._write() as db:
            row = db.execute(f"SELECT {_COLUMNS} FROM feeds WHERE id = ?", (ident,)).fetchone()  # noqa: S608
            db.execute("DELETE FROM feeds WHERE id = ?", (ident,))
        return _feed(row) if row is not None else None

    # -- reading them ----------------------------------------------------------------------------

    def of(self, owner: Owner) -> list[Feed]:
        """The feeds of an account, the oldest first."""
        with self._lock:
            rows = (
                self._ready()
                .execute(
                    f"SELECT {_COLUMNS} FROM feeds WHERE account = ? AND account_created = ? "  # noqa: S608
                    "ORDER BY created, rowid",
                    (owner.name, owner.created),
                )
                .fetchall()
            )
        return [_feed(row) for row in rows]

    def everyone(self) -> list[Feed]:
        """Every feed, the oldest first."""
        with self._lock:
            rows = self._ready().execute(f"SELECT {_COLUMNS} FROM feeds ORDER BY created, rowid").fetchall()  # noqa: S608
        return [_feed(row) for row in rows]

    def standing(self) -> tuple[int, float | None]:
        """How many there are, and the day one was last used."""
        with self._lock:
            count, used = self._ready().execute("SELECT count(*), max(used) FROM feeds").fetchone()
        return count, used

    def find(self, secret: str) -> Feed | None:
        """The feed at this address."""
        if _SECRET.fullmatch(secret) is None:
            return None
        with self._lock:
            row = (
                self._ready()
                .execute(f"SELECT {_COLUMNS} FROM feeds WHERE hash = ?", (_digest(secret),))  # noqa: S608
                .fetchone()
            )
        return _feed(row) if row is not None else None

    def note(self, feed: Feed) -> None:
        """Keeps the day it was last read, with one write a day."""
        day = int(time.time() // 86400) * 86400
        if feed.used == day:
            return
        try:
            with self._lock:
                self._ready().execute("UPDATE feeds SET used = ? WHERE id = ?", (day, feed.id))
        except (sqlite3.Error, FeedsOff) as error:  # a full disk is no reason to refuse the reader
            log.warning("the last reading of a feed could not be kept: %s", type(error).__name__)

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None
