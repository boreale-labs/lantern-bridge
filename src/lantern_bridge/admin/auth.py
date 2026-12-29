# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The operators of the pages: local accounts with a role, a session in a cookie.

The accounts live in ``admin.json`` (0600, versioned by ``schema``). The first one, the owner, is made once, with
a one-time code the server writes in its log, so that whoever reaches the page first does not become the owner.
The owner then adds the others.

Four roles, each able to everything the one before can: ``observer`` (looks at a few pages, changes nothing),
``manager`` (decides on consoles, accounts and invitations), ``admin`` (sources, settings, the library) and
``owner`` (the operators, backups and imports as well). What each may open is in ``permissions.py``; the roles one makes
beside these four are in ``roles.py``.

Nobody gives what they do not have, nor touches someone stronger: `by`, on the methods that change an operator, is
what who asks holds (None: the command line, on the machine itself).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from lantern_bridge.admin.permissions import ROLES
from lantern_bridge.admin.roles import BEYOND, Granted, RoleStore, covers
from lantern_bridge.passkeys import Keyring
from lantern_bridge.sealing import Sealer
from lantern_bridge.second import Gate

SCHEMA = 2
__all__ = ["ROLES", "AdminSchemaError", "AdminStore", "Session", "rank"]
SESSION_SECONDS = 8 * 3600
#: A session nobody used for this long ends, whatever is left of its eight hours.
IDLE_SECONDS = 30 * 60
#: What operators had before Argon2id (RFC 9106). Only read, to check a password once more and replace the entry;
#: this goes when no ``admin.json`` with a scrypt entry is left to open (the bridge has had no release yet).
_SCRYPT = {"n": 2**14, "r": 8, "p": 1}
_ARGON2 = PasswordHasher()  # the RFC 9106 defaults: Argon2id, 64 MiB, three passes
#: The fewest characters an operator's password may have (a length, not a secret).
MIN_LENGTH = 10


def rank(role: str | None) -> int:
    """How far a role goes (0 for none, or a role this version does not know)."""
    return ROLES.index(role) + 1 if role in ROLES else 0


#: An entry no password opens, so that an unknown name costs as long as a wrong password does.
_NO_ONE: dict[str, Any] = {"kdf": "argon2id", "hash": _ARGON2.hash(secrets.token_hex(16))}


class AdminSchemaError(RuntimeError):
    """``admin.json`` comes from a newer version, or cannot be read; it is left exactly as it is."""


def _hash(password: str, salt: bytes, n: int, r: int, p: int) -> str:
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=32).hex()


def hash_password(password: str) -> str:
    """The Argon2id hash of a password, its salt and settings in it."""
    return _ARGON2.hash(password)


def password_matches(hashed: str, password: str) -> bool:
    try:
        return _ARGON2.verify(hashed, password)
    except (VerificationError, InvalidHashError):
        return False


def _made(name: str, role: str, password: str) -> dict[str, Any]:
    # ``kdf`` names how ``hash`` was made; an entry without it is scrypt (``salt`` and ``scrypt`` beside ``hash``).
    return {"name": name, "role": role, "kdf": "argon2id", "hash": _ARGON2.hash(password), "created": time.time()}


@dataclass(frozen=True, slots=True)
class Operator:
    name: str
    role: str
    created: float
    last: float | None  # the last sign-in, by the clock on the wall


@dataclass(slots=True)
class Session:
    name: str
    csrf: str
    expires: float
    seen: float = 0.0
    #: A role's name; kept in step with the account when the owner changes it.
    role: str = "admin"
    #: Where it came from, for the list of open sessions (never the token, which only the cookie holds).
    address: str = ""
    agent: str = ""
    signed: float = 0.0  # when it was opened, by the clock on the wall
    #: "local" (an operator of the bridge, with a password), "proxy" or "oidc" (a name and a role given from outside:
    #: it says nothing about the operators, whose names it may share).
    source: str = "local"
    #: When this person last proved who they are, for the changes that ask it again.
    gate: Gate = field(default_factory=Gate, repr=False)


def short(token: str) -> str:
    """A session's name in the pages and in their forms: enough to tell it from the others, useless as a cookie."""
    return hashlib.sha256(token.encode()).hexdigest()[:12]


class AdminStore(Keyring[str]):
    kind = "operator"

    def __init__(self, path: Path) -> None:
        self.path = path
        self.roles = RoleStore(path.with_name("roles.json"))
        self.sealer = Sealer(path.parent)
        self._lock = threading.RLock()
        self._sessions: dict[str, Session] = {}
        self._setup_code: str | None = None
        #: Told of each session that opens, by whichever way in.
        self.opened: Callable[[Session], None] | None = None

    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as error:
            raise AdminSchemaError(
                f"{self.path} cannot be read ({type(error).__name__}): it is left as it is"
            ) from error
        if not isinstance(data, dict):
            raise AdminSchemaError(f"{self.path} is not a document this version reads: it is left as it is")
        schema = data.get("schema", SCHEMA)
        if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1 or schema > SCHEMA:
            raise AdminSchemaError(f"{self.path} has schema {schema!r}, this version reads up to {SCHEMA}")
        return dict(data) if schema == SCHEMA else {}  # an older one is not read: the next owner's file replaces it

    @property
    def locked(self) -> str | None:
        """Why the file cannot be used (a newer schema, or unreadable), or None. The pages stay off; the file is
        never written, and nobody can set up an owner over it."""
        try:
            self._read()
        except AdminSchemaError as error:
            return str(error)
        return None

    def _write(self, data: dict[str, Any]) -> None:
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({**data, "schema": SCHEMA}, handle, indent=2)
            tmp.replace(self.path)
        finally:
            tmp.unlink(missing_ok=True)

    def _entries(self, data: dict[str, Any]) -> list[dict[str, Any]]:
        found = data.get("operators")
        return [e for e in found if isinstance(e, dict) and e.get("name")] if isinstance(found, list) else []

    # -- the second factor and the passkeys (see `Kept`, `Keyring`) ------------

    def _people(self) -> list[dict[str, Any]]:
        return self._entries(self._read())

    def _entry(self, who: str) -> dict[str, Any] | None:
        return next((e for e in self._entries(self._read()) if e["name"] == who), None)

    @contextlib.contextmanager
    def _editing(self, who: str) -> Iterator[dict[str, Any] | None]:
        with self._lock:
            data = self._read()
            entries = self._entries(data)
            found = next((e for e in entries if e["name"] == who), None)
            before = json.dumps(found)
            yield found
            if found is not None and json.dumps(found) != before:
                data["operators"] = entries
                self._write(data)

    def _end_sessions(self, who: str, entry: dict[str, Any], keep: str | None) -> None:
        self._drop(who, keep)

    @property
    def configured(self) -> bool:
        return any(e.get("role") == "owner" for e in self._entries(self._read()))

    def setup_code(self) -> str | None:
        """The one-time code (made on first ask), or None once an owner exists."""
        with self._lock:
            if self.configured:
                self._setup_code = None
                return None
            if self._setup_code is None:
                raw = secrets.token_hex(4).upper()
                self._setup_code = f"{raw[:4]}-{raw[4:]}"
            return self._setup_code

    @staticmethod
    def _problem(name: str, password: str) -> str | None:
        # printable: a name goes in the log and in the journal, where a line break would forge a line
        if not name or len(name) > 64 or not name.isprintable():
            return "Pick a name of 64 characters at most."
        if len(password) < MIN_LENGTH:
            return f"Pick a password of at least {MIN_LENGTH} characters."
        return None

    def create(self, code: str, name: str, password: str) -> tuple[str, str] | None:
        """Make the owner; the field that is wrong ("" for none of them) and what to say, or None when it is done. The
        code counts as it was typed: neither the case, the spaces nor the dash matter."""
        name, code = name.strip(), "".join(c for c in code.upper() if c.isascii() and c.isalnum())
        with self._lock:
            if self.configured:
                return "", "An administrator exists already."
            if self._setup_code is None or not secrets.compare_digest(code, self._setup_code.replace("-", "")):
                return "code", "That is not the setup code."
            if problem := self._problem(name, password):
                return "name" if self._problem(name, "." * MIN_LENGTH) else "password", problem
            data = self._read()
            data["operators"] = [*self._entries(data), _made(name, "owner", password)]
            self._write(data)
            self._setup_code = None
            return None

    @staticmethod
    def _matches(entry: dict[str, Any], password: str) -> bool:
        kdf = entry.get("kdf", "scrypt")
        if kdf == "argon2id":
            return password_matches(str(entry.get("hash", "")), password)
        if kdf != "scrypt":  # made by a version that knows more: nobody signs in with it here
            return False
        params = entry.get("scrypt", _SCRYPT)
        candidate = _hash(password, bytes.fromhex(entry["salt"]), params["n"], params["r"], params["p"])
        return secrets.compare_digest(candidate, entry["hash"])

    def _rehash(self, name: str, password: str) -> None:
        """Replaces an old entry's hash (scrypt, or Argon2id with weaker settings) by a current one, once the
        password has been checked. Best effort: the sign-in does not depend on it."""
        with self._lock:
            try:
                data = self._read()
                entries = self._entries(data)
                found = next((e for e in entries if e["name"] == name), None)
                if found is None or not self._matches(found, password):
                    return
                if found.get("kdf") == "argon2id" and not _ARGON2.check_needs_rehash(str(found["hash"])):
                    return
                for key in ("salt", "scrypt"):
                    found.pop(key, None)
                found.update({k: v for k, v in _made(name, "", password).items() if k in ("kdf", "hash")})
                data["operators"] = entries
                self._write(data)
            except (OSError, AdminSchemaError):
                return

    def identify(self, name: str, password: str) -> str | None:
        """The role of the operator this name and password open, else None. An unknown name costs as long as a
        wrong password does."""
        name = name.strip()
        found = next((e for e in self._entries(self._read()) if e["name"] == name), None)
        if found is None:
            self._matches(_NO_ONE, password)
            return None
        role = self.roles.resolve(str(found.get("role", "")))
        if not self._matches(found, password) or role is None:
            return None
        if found.get("kdf") != "argon2id" or _ARGON2.check_needs_rehash(str(found.get("hash", ""))):
            self._rehash(name, password)
        return role

    def operators(self) -> list[Operator]:
        """The operators, the owners first and then by name."""
        rows = [
            Operator(str(e["name"]), self._role_of(e), float(e.get("created") or 0), e.get("last"))
            for e in self._entries(self._read())
        ]
        return sorted(rows, key=lambda o: (-rank(o.role), o.name.casefold()))

    def _owners(self, entries: list[dict[str, Any]]) -> int:
        return sum(1 for e in entries if e.get("role") == "owner")

    def _role_of(self, entry: dict[str, Any]) -> str:
        """An operator's role with what it gives; its bare name, which gives nothing, when it is no role any more."""
        name = str(entry.get("role", ""))
        return self.roles.resolve(name) or name

    def _stronger(self, entry: dict[str, Any], by: Granted | None) -> str | None:
        if by is None or covers(by, self.roles.resolve(str(entry.get("role", "")))):
            return None
        return "This person holds rights that yours does not: somebody who has them does it."

    def beyond(self, name: str, by: Granted | None) -> str | None:
        """Why who holds `by` may not touch this operator, or None."""
        found = self._entry(name)
        return None if found is None else self._stronger(found, by)

    def holders(self, role: str) -> list[str]:
        """The operators who hold this role."""
        return [str(e["name"]) for e in self._entries(self._read()) if e.get("role") == role]

    def add(self, name: str, role: str, password: str, *, by: Granted | None = None) -> str | None:
        """Adds an operator; the error to show, or None when it is done."""
        name = name.strip()
        with self._lock:
            data = self._read()
            entries = self._entries(data)
            if not entries:
                return "There is no administrator yet."
            given = self.roles.resolve(role)
            if given is None or role not in {r.name for r in self.roles.every()}:
                return "Choose a role from the list."
            if by is not None and not covers(by, given):
                return BEYOND
            if problem := self._problem(name, password):
                return problem
            if any(str(e["name"]).casefold() == name.casefold() for e in entries):
                return "An operator has that name already."
            data["operators"] = [*entries, _made(name, role, password)]
            self._write(data)
            return None

    def set_role(self, name: str, role: str, *, by: Granted | None = None) -> str | None:
        with self._lock:
            data = self._read()
            entries = self._entries(data)
            found = next((e for e in entries if e["name"] == name), None)
            if found is None:
                return "No such operator."
            given = self.roles.resolve(role)
            if given is None or role not in {r.name for r in self.roles.every()}:
                return "Choose a role from the list."
            if problem := self._stronger(found, by):
                return problem
            if by is not None and not covers(by, given):
                return BEYOND
            if found.get("role") == "owner" and role != "owner" and self._owners(entries) < 2:
                return "This is the only owner: make someone else an owner first."
            found["role"] = role
            data["operators"] = entries
            self._write(data)
            for session in self._sessions.values():
                if session.name == name and session.source == "local":
                    session.role = role
            return None

    def set_password(
        self, name: str, password: str, keep: str | None = None, *, by: Granted | None = None
    ) -> str | None:
        """A new password for an operator; the sessions it had end, but for the one of the cookie `keep`."""
        with self._lock:
            data = self._read()
            entries = self._entries(data)
            found = next((e for e in entries if e["name"] == name), None)
            if found is None:
                return "No such operator."
            if problem := self._stronger(found, by):
                return problem
            if len(password) < MIN_LENGTH:
                return f"Pick a password of at least {MIN_LENGTH} characters."
            for key in ("salt", "scrypt"):
                found.pop(key, None)
            found.update({k: v for k, v in _made(name, "", password).items() if k in ("kdf", "hash")})
            data["operators"] = entries
            self._write(data)
            self._drop(name, keep)
            return None

    def change_own_password(self, name: str, current: str, password: str, keep: str | None) -> str | None:
        """An operator's own change: it needs the password it has; its other sessions end."""
        with self._lock:
            found = next((e for e in self._entries(self._read()) if e["name"] == name), None)
            if found is None or not self._matches(found, current):
                return "The current password is not right."
            return self.set_password(name, password, keep)

    # -- the operator's own player account (`own_player`) ------------------------

    def tied(self, name: str) -> tuple[str, str] | None:
        """The player account (its name, when it was made) this operator tied to theirs, or None."""
        found = self._entry(name)
        account = found.get("account") if found is not None else None
        if not isinstance(account, dict) or not account.get("name"):
            return None
        return str(account["name"]), str(account.get("created", ""))

    def tied_by(self, account: str, created: str) -> str | None:
        """The operator this account is tied to, or None."""
        wanted = (account, created)
        return next((str(e["name"]) for e in self._entries(self._read()) if self.tied(str(e["name"])) == wanted), None)

    def tie(self, name: str, account: str, created: str) -> str | None:
        """Ties this player account to the operator; the error to show, or None when it is done."""
        with self._lock:
            if self.tied_by(account, created) not in (None, name):
                return "This account is already tied to another operator."
            with self._editing(name) as entry:
                if entry is None:
                    return "No such operator."
                entry["account"] = {"name": account, "created": created}
            return None

    def untie(self, name: str) -> None:
        with self._editing(name) as entry:
            if entry is not None:
                entry.pop("account", None)

    def untie_account(self, account: str, created: str, *, but: str = "") -> str | None:
        """Takes this account from the operator it is tied to, unless that is `but`; who it was."""
        with self._lock:
            holder = self.tied_by(account, created)
            if holder is None or holder == but:
                return None
            self.untie(holder)
            return holder

    def remove(self, name: str, *, by: Granted | None = None) -> str | None:
        with self._lock:
            data = self._read()
            entries = self._entries(data)
            found = next((e for e in entries if e["name"] == name), None)
            if found is None:
                return "No such operator."
            if problem := self._stronger(found, by):
                return problem
            if found.get("role") == "owner" and self._owners(entries) < 2:
                return "This is the only owner: make someone else an owner first."
            data["operators"] = [e for e in entries if e is not found]
            self._write(data)
            self._drop(name, None)
            return None

    def _drop(self, name: str, keep: str | None) -> None:
        self._sessions = {t: s for t, s in self._sessions.items() if s.name != name or s.source != "local" or t == keep}

    def login(
        self, name: str, role: str = "admin", address: str = "", agent: str = "", source: str = "local"
    ) -> tuple[str, Session]:
        token = secrets.token_urlsafe(32)
        session = Session(
            name,
            secrets.token_urlsafe(24),
            time.monotonic() + SESSION_SECONDS,
            seen=time.monotonic(),
            role=role,
            address=address[:64],
            agent=agent[:160],
            signed=time.time(),
            source=source,
        )
        with self._lock:
            self._sessions = {t: s for t, s in self._sessions.items() if s.expires > time.monotonic()}
            self._sessions[token] = session
            data = self._read()
            entries = self._entries(data)
            if source == "local" and (found := next((e for e in entries if e["name"] == name), None)):
                found["last"] = session.signed
                data["operators"] = entries
                self._write(data)
        if self.opened is not None:
            self.opened(session)
        return token, session

    def session(self, token: str | None, touch: bool = True) -> Session | None:
        """The session of a cookie. Using it keeps it alive; `touch=False` (a page already open, asking again by
        itself) does not, so an open tab does not hold a session for ever."""
        if not token:
            return None
        now = time.monotonic()
        with self._lock:
            found = self._sessions.get(token)
            if found is None or found.expires <= now or now - found.seen > IDLE_SECONDS:
                self._sessions.pop(token, None)
                return None
            if touch:
                found.seen = now
            # read again each time: what a role gives may have changed since
            found.role = self.roles.resolve(found.role) or str(found.role)
            return found

    def logout(self, token: str | None) -> None:
        if token:
            with self._lock:
                self._sessions.pop(token, None)

    def listing(self, current: str | None = None) -> list[dict[str, Any]]:
        """The open sessions, newest first, for the administrator's page: who, from where, since when."""
        now, wall = time.monotonic(), time.time()
        with self._lock:
            self._sessions = {
                t: s for t, s in self._sessions.items() if s.expires > now and now - s.seen <= IDLE_SECONDS
            }
            rows = [
                {
                    "id": short(token),
                    "name": s.name,
                    "role": s.role,
                    "source": s.source,
                    "address": s.address,
                    "agent": s.agent,
                    "signed": s.signed,
                    "last": wall - (now - s.seen),
                    "current": token == current,
                }
                for token, s in self._sessions.items()
            ]
        return sorted(rows, key=lambda r: -r["signed"])

    def revoke(self, sid: str) -> bool:
        """Ends the session called `sid` (see `short`); False when there is none."""
        with self._lock:
            token = next((t for t in self._sessions if short(t) == sid), None)
            if token is None:
                return False
            del self._sessions[token]
            return True

    def revoke_others(self, current: str | None) -> int:
        """Ends every session but the one of this cookie; how many there were."""
        with self._lock:
            keep = {t: s for t, s in self._sessions.items() if t == current}
            ended = len(self._sessions) - len(keep)
            self._sessions = keep
            return ended
