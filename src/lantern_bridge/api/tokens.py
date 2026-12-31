# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The tokens of the API: ``api-tokens.sqlite3`` (0600, ``user_version`` is its schema), beside the settings.

A token is ``lbr_`` and 256 random bits. It is shown once, when it is made; only its SHA-256 is kept, which is enough
for a secret nobody chose. It belongs to the bridge, or to a member: the holder of an account, named with the moment
that account was made, so that another account of the same name later takes nothing over.

It may be limited to some addresses (`addresses.py`), and a token of the bridge to some sources of games and some
accounts. Once made, it can only be narrowed. An account is kept with the moment it was made, as for a member's token:
a limit never passes to another account of the same name, and an emptied account leaves the token limited, not free.

The file is not in the bridge's backup. One of a newer schema is left alone, and the API then opens to nobody.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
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

from lantern.server.accounts import User

from lantern_bridge.api import addresses
from lantern_bridge.api.rights import MEMBERS_ONLY, RIGHTS, for_member, ordered, taken_over

log = logging.getLogger("lantern_bridge.api")

FILE = "api-tokens.sqlite3"
#: 2: one right for each action (see `rights.taken_over`). 3: the addresses a token is limited to; an older bridge
#: would take it from anywhere, so it opens to nobody instead. 4: the sources and accounts it is limited to, likewise.
SCHEMA = 4
PREFIX = "lbr_"
#: Days a token may live; None: without an end, for a token of the bridge only.
LIFETIMES = (30, 90, 365, None)
DEFAULT_DAYS = 90
MAX_BRIDGE = 100
MAX_MEMBER = 5  # for one account
NAME_LENGTH = 40
#: An expired token stays in the lists this long, to be told from one that never was.
KEEP_EXPIRED = 30 * 86400
#: The address of the last use is written at most this often (the day of it, when it changes).
NOTE_EVERY = 60.0

_FORM = re.compile(r"lbr_[A-Za-z0-9_-]{43}")
_COLUMNS = (
    "id, name, account, account_created, rights, made_by, created, expires, used, address, networks, sources, accounts"
)


class TokenError(ValueError):
    """A token that cannot be made; the text says why. `text` has places for `values`, so that a page can translate
    it; `field` is what is wrong: ``name``, ``rights``, ``days``, or nothing."""

    def __init__(self, text: str, field: str = "", **values: object) -> None:
        super().__init__(text.format(**values))
        self.text, self.field, self.values = text, field, values


class TokensOff(RuntimeError):
    """The file cannot be used: written by a newer version, or not readable."""


@dataclass(frozen=True, slots=True)
class Token:
    """A token as it is kept, without its hash."""

    id: str
    name: str
    account: str  # empty: the bridge's own
    account_created: str
    rights: tuple[str, ...]
    made_by: str
    created: int
    expires: int | None
    used: int | None
    address: str
    networks: tuple[str, ...] = ()  # empty: from anywhere the API answers
    sources: tuple[str, ...] = ()  # empty: every source
    accounts: tuple[tuple[str, str], ...] = ()  # name and moment it was made; empty: every account

    @property
    def account_names(self) -> tuple[str, ...]:
        return tuple(name for name, _ in self.accounts)

    @property
    def limited(self) -> bool:
        return bool(self.sources or self.accounts)

    @property
    def member(self) -> bool:
        return bool(self.account)

    def expired(self, now: float | None = None) -> bool:
        return self.expires is not None and self.expires <= (time.time() if now is None else now)


def _token(row: tuple[str, str, str, str, str, str, int, int | None, int | None, str, str, str, str]) -> Token:
    return Token(
        row[0],
        row[1],
        row[2],
        row[3],
        ordered(row[4].split()),
        *row[5:10],
        tuple(row[10].split()),
        tuple(json.loads(row[11] or "[]")),
        tuple((name, created) for name, created in json.loads(row[12] or "[]")),
    )


def _kept(entries: Collection[object]) -> str:
    return json.dumps(entries, ensure_ascii=False, separators=(",", ":")) if entries else ""


def _accounts(users: Collection[User]) -> tuple[tuple[str, str], ...]:
    return tuple(sorted({(user.name, user.created) for user in users}))


def _listed(networks: str | Collection[str]) -> tuple[str, ...]:
    try:
        found = addresses.parse(networks)
    except ValueError as error:
        raise TokenError("Not an address or a network: {given}.", "networks", given=str(error)[:64]) from None
    if len(found) > addresses.MOST:
        raise TokenError("A token takes {most} addresses at most.", "networks", most=addresses.MOST)
    return found


def _narrowed_accounts(old: tuple[tuple[str, str], ...], wanted: Collection[User | str]) -> tuple[tuple[str, str], ...]:
    """`wanted`, of a token limited to `old`: its accounts stay with the moment they had, so that a later account of
    the same name never comes in."""
    if not old:
        if any(isinstance(one, str) for one in wanted):
            raise TokenError("No such account.", "accounts")
        return _accounts([one for one in wanted if isinstance(one, User)])
    names = {one if isinstance(one, str) else one.name for one in wanted}
    if names - {name for name, _ in old}:
        raise TokenError("A token is only narrowed: make another one for more accounts.", "accounts")
    return tuple(pair for pair in old if pair[0] in names)


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


class TokenStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._noted: dict[str, tuple[int, str, float]] = {}  # token id -> day, address, when it was written
        self._db: sqlite3.Connection | None = None
        self.locked: str | None = None  # why the file cannot be used
        try:
            self._db = self._open()
        except (OSError, sqlite3.Error, TokensOff) as error:
            self.locked = str(error) if isinstance(error, TokensOff) else f"{path.name}: {type(error).__name__}"
            log.warning("the API opens to nobody: %s", self.locked)

    def _open(self) -> sqlite3.Connection:
        os.close(os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600))  # SQLite gives its journal the same mode
        db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=10)
        try:
            db.execute("BEGIN IMMEDIATE")  # the server and the command line may both be the first
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA:
                raise TokensOff(f"{self.path.name} is of schema {version}, this version reads up to {SCHEMA}")
            if version == 0:
                db.execute(
                    "CREATE TABLE tokens (id TEXT PRIMARY KEY, hash TEXT NOT NULL UNIQUE, name TEXT NOT NULL, "
                    "account TEXT NOT NULL, account_created TEXT NOT NULL, rights TEXT NOT NULL, "
                    "made_by TEXT NOT NULL, created INTEGER NOT NULL, expires INTEGER, used INTEGER, "
                    "address TEXT NOT NULL DEFAULT '', networks TEXT NOT NULL DEFAULT '', "
                    "sources TEXT NOT NULL DEFAULT '', accounts TEXT NOT NULL DEFAULT '')"
                )
                db.execute("CREATE UNIQUE INDEX tokens_name ON tokens (account, name COLLATE NOCASE)")
                db.execute("CREATE TABLE secrets (name TEXT PRIMARY KEY, value BLOB NOT NULL)")
                db.execute("INSERT INTO secrets VALUES ('cursor', ?)", (secrets.token_bytes(32),))
                db.execute(f"PRAGMA user_version = {SCHEMA}")
            elif version < SCHEMA:  # to remove after the first release
                if version == 1:
                    for ident, account, rights in db.execute("SELECT id, account, rights FROM tokens").fetchall():
                        new = " ".join(taken_over(rights.split(), member=bool(account)))
                        db.execute("UPDATE tokens SET rights = ? WHERE id = ?", (new, ident))
                if version < 3:
                    db.execute("ALTER TABLE tokens ADD COLUMN networks TEXT NOT NULL DEFAULT ''")
                db.execute("ALTER TABLE tokens ADD COLUMN sources TEXT NOT NULL DEFAULT ''")
                db.execute("ALTER TABLE tokens ADD COLUMN accounts TEXT NOT NULL DEFAULT ''")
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
            raise TokensOff(self.locked or f"{self.path.name} is closed")
        return self._db

    @property
    def cursor_key(self) -> bytes:
        """What seals the cursors of the lists, so that one still serves after a restart."""
        with self._lock:
            return bytes(self._ready().execute("SELECT value FROM secrets WHERE name = 'cursor'").fetchone()[0])

    # -- making and ending them ------------------------------------------------------------------

    def check(
        self, name: str, rights: Collection[str], *, days: int | None, networks: str | Collection[str] = ()
    ) -> None:
        """Whether a token may be made so, but for what the store holds already and whose it is; TokenError if not."""
        if not name or len(name) > NAME_LENGTH or not name.isprintable():  # it goes in the journal
            raise TokenError("A name has 1 to {most} characters.", "name", most=NAME_LENGTH)
        if unknown := sorted(set(rights) - set(RIGHTS)):
            raise TokenError("No such right: {rights}.", "rights", rights=", ".join(unknown))
        if not rights:
            raise TokenError("A token needs at least one right.", "rights")
        if days not in LIFETIMES:
            raise TokenError("A token lives 30, 90 or 365 days, or has no end.", "days")
        _listed(networks)

    def create(
        self,
        name: str,
        rights: Collection[str],
        *,
        made_by: str,
        days: int | None = DEFAULT_DAYS,
        owner: User | None = None,
        member_rights: Collection[str] = (),
        networks: str | Collection[str] = (),
        sources: Collection[str] = (),
        accounts: Collection[User] = (),
    ) -> tuple[str, Token]:
        """A new token: its secret, which is not kept, and what is. With `owner`, it is that member's, and
        `member_rights` are those the settings let members have."""
        name = name.strip()
        self.check(name, rights, days=days, networks=networks)
        if owner is not None and (sources or accounts):
            raise TokenError("A member's token is limited to its account already.")
        if owner is None and (theirs := sorted(set(rights) & MEMBERS_ONLY)):
            raise TokenError("Only a member's token may have: {rights}.", "rights", rights=", ".join(theirs))
        if owner is not None:
            if owner.state != "active":
                raise TokenError("This account is frozen.")
            if past := sorted(set(rights) - set(for_member(owner.scopes, member_rights))):
                raise TokenError("This account's tokens may not have: {rights}.", "rights", rights=", ".join(past))
            if days is None:
                raise TokenError("A member's token has an end.", "days")
        secret, now = PREFIX + secrets.token_urlsafe(32), int(time.time())
        made = Token(
            id="t_" + secrets.token_hex(8),
            name=name,
            account=owner.name if owner is not None else "",
            account_created=owner.created if owner is not None else "",
            rights=ordered(rights),
            made_by=made_by,
            created=now,
            expires=None if days is None else now + days * 86400,
            used=None,
            address="",
            networks=_listed(networks),
            sources=tuple(sorted(set(sources))),
            accounts=_accounts(accounts),
        )
        limit = MAX_BRIDGE if owner is None else MAX_MEMBER
        with self._write() as db:
            db.execute("DELETE FROM tokens WHERE expires < ?", (now - KEEP_EXPIRED,))
            db.execute(  # those of an older account of that name
                "DELETE FROM tokens WHERE account = ? AND account_created <> ?", (made.account, made.account_created)
            )
            if db.execute("SELECT COUNT(*) FROM tokens WHERE account = ?", (made.account,)).fetchone()[0] >= limit:
                raise TokenError("There are {limit} tokens already: revoke one first.", limit=limit)
            if db.execute(
                "SELECT 1 FROM tokens WHERE account = ? AND name = ? COLLATE NOCASE", (made.account, name)
            ).fetchone():
                raise TokenError("A token has that name already.", "name")
            db.execute(
                f"INSERT INTO tokens (hash, {_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",  # noqa: S608  (our own names)
                (
                    _digest(secret),
                    made.id,
                    made.name,
                    made.account,
                    made.account_created,
                    " ".join(made.rights),
                    made.made_by,
                    made.created,
                    made.expires,
                    None,
                    "",
                    " ".join(made.networks),
                    _kept(made.sources),
                    _kept(made.accounts),
                ),
            )
        return secret, made

    def revoke(self, ident: str) -> Token | None:
        """Ends a token at once: what it was, or None when there is none."""
        with self._write() as db:
            found = self._one("id", ident)
            db.execute("DELETE FROM tokens WHERE id = ?", (ident,))
            self._noted.pop(ident, None)
        return found

    def narrow(
        self,
        ident: str,
        *,
        rights: Collection[str] | None = None,
        networks: str | Collection[str] | None = None,
        sources: Collection[str] | None = None,
        accounts: Collection[User | str] | None = None,
    ) -> tuple[Token, Token] | None:
        """Takes rights from a token, or limits it to fewer addresses, sources or accounts, at once: what it was and
        what it is, or None when there is none. Nothing is ever added: that takes another token. None keeps one as it
        is. In `accounts`, a name alone is one the limit has already, which may be gone since."""
        new_networks = None if networks is None else _listed(networks)
        with self._write() as db:
            old = self._one("id", ident)
            if old is None:
                return None
            kept = old.rights if rights is None else ordered(rights)
            listed = old.networks if new_networks is None else new_networks
            if added := sorted(set(kept) - set(old.rights)):
                raise TokenError("A token takes no new right: {rights}.", "rights", rights=", ".join(added))
            if not kept:
                raise TokenError("A token needs at least one right.", "rights")
            if not addresses.narrows(listed, old.networks):
                raise TokenError("A token is only narrowed: make another one for a wider list.", "networks")
            of_sources = old.sources if sources is None else tuple(sorted(set(sources)))
            of_accounts = old.accounts if accounts is None else _narrowed_accounts(old.accounts, accounts)
            if old.member and (of_sources or of_accounts):
                raise TokenError("A member's token is limited to its account already.")
            if old.sources and not (of_sources and set(of_sources) <= set(old.sources)):
                raise TokenError("A token is only narrowed: make another one for more sources.", "sources")
            if old.accounts and not (of_accounts and set(of_accounts) <= set(old.accounts)):
                raise TokenError("A token is only narrowed: make another one for more accounts.", "accounts")
            db.execute(
                "UPDATE tokens SET rights = ?, networks = ?, sources = ?, accounts = ? WHERE id = ?",
                (" ".join(kept), " ".join(listed), _kept(of_sources), _kept(of_accounts), ident),
            )
        return old, replace(old, rights=kept, networks=listed, sources=of_sources, accounts=of_accounts)

    def forget(self, account: str) -> None:
        """Ends every token of a deleted account."""
        if self._db is not None and account:
            with self._write() as db:
                db.execute("DELETE FROM tokens WHERE account = ?", (account,))

    # -- reading them ----------------------------------------------------------------------------

    def _one(self, column: str, value: str) -> Token | None:
        with self._lock:
            row = (
                self._ready()
                .execute(f"SELECT {_COLUMNS} FROM tokens WHERE {column} = ?", (value,))  # noqa: S608  (our own names)
                .fetchone()
            )
        return _token(row) if row is not None else None

    def standing(self) -> tuple[int, float | None]:
        """How many there are, and the day one was last used."""
        with self._lock:
            count, used = self._ready().execute("SELECT count(*), max(used) FROM tokens").fetchone()
        return count, used

    def find(self, secret: str) -> Token | None:
        """The token of this secret, expired ones included."""
        if _FORM.fullmatch(secret) is None:
            return None
        return self._one("hash", _digest(secret))

    def get(self, ident: str) -> Token | None:
        return self._one("id", ident)

    def page(
        self, account: str | None = None, *, after: tuple[str, str] | None = None, limit: int = 100
    ) -> list[Token]:
        """`limit` tokens at most, by account then id, those `after` this (account, id). `account`: only that one's;
        empty, the bridge's own."""
        clauses, values = ["(account, id) > (?, ?)"], [*(after or ("", ""))]
        if account is not None:
            clauses.append("account = ?")
            values.append(account)
        with self._lock:
            rows = (
                self._ready()
                .execute(
                    f"SELECT {_COLUMNS} FROM tokens WHERE {' AND '.join(clauses)} "  # noqa: S608  (our own names)
                    "ORDER BY account, id LIMIT ?",
                    (*values, limit),
                )
                .fetchall()
            )
        return [_token(row) for row in rows]

    def everyone(self) -> list[Token]:
        """All of them, for the page of the operators, which searches and sorts them."""
        with self._lock:
            rows = self._ready().execute(f"SELECT {_COLUMNS} FROM tokens").fetchall()  # noqa: S608  (our own names)
        return [_token(row) for row in rows]

    def ending(self, within: float) -> list[Token]:
        """The bridge's own tokens that end in less than `within` seconds, the first to end first."""
        now = time.time()
        with self._lock:
            rows = (
                self._ready()
                .execute(
                    f"SELECT {_COLUMNS} FROM tokens WHERE account = '' AND expires > ? AND expires <= ? "  # noqa: S608
                    "ORDER BY expires",
                    (now, now + within),
                )
                .fetchall()
            )
        return [_token(row) for row in rows]

    def note(self, token: Token, address: str) -> None:
        """Keeps the day of the last use and the address it came from, without a write for each request."""
        now = time.time()
        day, address = int(now // 86400), address[:64]
        with self._lock:
            last = self._noted.get(token.id)
            if last is None and token.used is not None:
                last = (token.used // 86400, token.address, 0.0)
            if last is not None and last[0] == day and (last[1] == address or now - last[2] < NOTE_EVERY):
                return
            try:
                self._ready().execute(
                    "UPDATE tokens SET used = ?, address = ? WHERE id = ?", (day * 86400, address, token.id)
                )
            except (sqlite3.Error, TokensOff) as error:  # a full disk is no reason to refuse the request
                log.warning("the last use of a token could not be kept: %s", type(error).__name__)
            self._noted[token.id] = (day, address, now)

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None
