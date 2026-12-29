# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""How the holder of a Lantern account signs in to its own pages, and the sessions open there.

Nothing here is an operator's: another file (``people.json``, 0600, versioned by ``schema``), other sessions,
another cookie. An account is in the file only once an operator has made it a first-access link. The link holds a
code that serves once; it lets its holder choose a password, or tie the account to the single sign-on the bridge is
set up with. Neither the password nor the code is kept, only their hashes.

An entry names its account and the moment that account was made: one deleted and made again under the same name does
not take up the old password. Its ``stamp`` changes when the way in changes, which ends the sessions open before,
even when another process (the command line) wrote the file.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lantern.server.accounts import User, new_code, typed_code

from lantern_bridge.admin.auth import MIN_LENGTH, hash_password, password_matches
from lantern_bridge.passkeys import Keyring, Passkey
from lantern_bridge.sealing import Sealer
from lantern_bridge.second import Gate, Second

SCHEMA = 1
SESSION_SECONDS = 24 * 3600
#: A session nobody used for this long ends, whatever is left of its day.
IDLE_SECONDS = 2 * 3600
LINK_DAYS = 7
CODE_SYMBOLS = 24  # 120 bits
MAX_SESSIONS = 20  # open at once for one account: past it, the oldest ends

#: What no password opens, so that an unknown name costs as long as a wrong password does.
_NO_ONE = hash_password(secrets.token_hex(16))


class PeopleSchemaError(RuntimeError):
    """``people.json`` comes from a newer version, or cannot be read; it is left exactly as it is."""


@dataclass(frozen=True, slots=True)
class Access:
    """What an operator sees of an account's way in."""

    password: bool = False
    sso: str | None = None  # the name the provider gave, None when the account is not tied to it
    link: float | None = None  # until when its first-access link serves, by the clock on the wall
    second: Second = field(default_factory=Second)
    passkeys: tuple[Passkey, ...] = ()

    @property
    def any(self) -> bool:
        return self.password or self.sso is not None


@dataclass(slots=True)
class PersonSession:
    name: str
    created: str  # when the account was made: tells it from another one of the same name
    stamp: str
    csrf: str
    expires: float
    seen: float
    source: str  # "password", "passkey", "sso", or "operator" (the switch from the administration, `own_player`)
    #: When this person last proved who they are, for the changes that ask it again.
    gate: Gate = field(default_factory=Gate, repr=False)
    #: When it was opened, by the monotonic clock: a tie asked later is not proven by it.
    opened: float = field(default_factory=time.monotonic)
    #: For an `operator` one: who switched, and the administration session it came from.
    operator: str = ""
    by: str = ""


def _digest(code: str) -> str:
    return hashlib.sha256(typed_code(code).encode("utf-8", "surrogatepass")).hexdigest()


def too_short(password: str) -> str | None:
    """Why this cannot be a password, or None."""
    return f"Pick a password of at least {MIN_LENGTH} characters." if len(password) < MIN_LENGTH else None


class PeopleStore(Keyring[User]):
    kind = "account"

    def __init__(self, path: Path) -> None:
        self.path = path
        self.sealer = Sealer(path.parent)
        self._lock = threading.RLock()
        self._sessions: dict[str, PersonSession] = {}

    # -- the file --------------------------------------------------------------

    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as error:
            raise PeopleSchemaError(
                f"{self.path} cannot be read ({type(error).__name__}): it is left as it is"
            ) from error
        schema = data.get("schema") if isinstance(data, dict) else None
        if not isinstance(schema, int) or isinstance(schema, bool) or not 1 <= schema <= SCHEMA:
            raise PeopleSchemaError(f"{self.path} has schema {schema!r}, this version reads up to {SCHEMA}")
        return dict(data)

    @property
    def locked(self) -> str | None:
        """Why the file cannot be used, or None. The accounts' pages stay off then, and it is never written."""
        try:
            self._read()
        except PeopleSchemaError as error:
            return str(error)
        return None

    def _write(self, data: dict[str, Any], entries: list[dict[str, Any]]) -> None:
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({**data, "schema": SCHEMA, "people": entries}, handle, indent=2)
            tmp.replace(self.path)
        finally:
            tmp.unlink(missing_ok=True)

    @staticmethod
    def _entries(data: dict[str, Any]) -> list[dict[str, Any]]:
        found = data.get("people")
        return [e for e in found if isinstance(e, dict) and e.get("name")] if isinstance(found, list) else []

    @staticmethod
    def _of(entries: list[dict[str, Any]], user: User | None) -> dict[str, Any] | None:
        if user is None:
            return None
        return next((e for e in entries if e["name"] == user.name and e.get("created") == user.created), None)

    # -- the second factor and the passkeys (see `Kept`, `Keyring`) ------------

    def _people(self) -> list[dict[str, Any]]:
        return self._entries(self._read())

    def _entry(self, who: User) -> dict[str, Any] | None:
        return self._of(self._entries(self._read()), who)

    @contextlib.contextmanager
    def _editing(self, who: User) -> Iterator[dict[str, Any] | None]:
        with self._lock:
            data = self._read()
            entries = self._entries(data)
            found = self._of(entries, who)
            before = json.dumps(found)
            yield found
            if found is not None and json.dumps(found) != before:
                self._write(data, entries)

    def _end_sessions(self, who: User, entry: dict[str, Any], keep: str | None) -> None:
        """By the stamp, which the sessions of a bridge that runs beside a command line are compared with too."""
        entry["stamp"] = secrets.token_hex(8)
        for token, session in self._sessions.items():
            if token == keep and session.name == who.name and session.created == who.created:
                session.stamp = entry["stamp"]

    def take_over(self, other: Path, name: str) -> None:
        """Takes what another file says of an account, when this one says nothing of it (`standby`)."""
        found = [e for e in PeopleStore(other)._people() if e["name"] == name]
        with self._lock:
            data = self._read()
            entries = self._entries(data)
            if found and all(e["name"] != name for e in entries):
                self._write(data, [*entries, found[0]])

    # -- what an operator does -------------------------------------------------

    @property
    def anyone(self) -> bool:
        """Whether at least one account may sign in, or has a link to: without one, nothing leads to the pages."""
        try:
            return bool(self._entries(self._read()))
        except PeopleSchemaError:
            return False

    def access(self, user: User) -> Access:
        try:
            entry = self._of(self._entries(self._read()), user)
        except PeopleSchemaError:
            return Access()
        if entry is None:
            return Access()
        sso, link = entry.get("sso"), entry.get("link")
        until = float(link["expires"]) if isinstance(link, dict) else 0.0
        return Access(
            password=bool(entry.get("hash")),
            sso=str(sso.get("name", "")) if isinstance(sso, dict) else None,
            link=until if until > time.time() else None,
            second=self.second(user),
            passkeys=tuple(self.passkeys(user)),
        )

    def sign_in(self, user: User) -> dict[str, Any]:
        """How the account signs in to its pages, for the copy its person takes: never the hash nor a code."""
        try:
            entry = self._of(self._entries(self._read()), user) or {}
        except PeopleSchemaError:
            entry = {}
        sso, second = entry.get("sso"), self.second(user) if entry else Second()
        return {
            "password": bool(entry.get("hash")),
            "two_factor": {"since": second.since, "recovery_codes_left": second.codes} if second.on else None,
            "passkeys": [
                {"name": one.name, "site": one.rp, "added": one.added, "last_used": one.used}
                for one in (self.passkeys(user) if entry else ())
            ],
            "single_sign_on": {k: str(sso.get(k, "")) for k in ("issuer", "subject", "name")}
            if isinstance(sso, dict)
            else None,
        }

    def stamp(self, user: User) -> str:
        """What changes whenever the way in of an account does: a link to a new password serves as long as it stays."""
        try:
            entry = self._of(self._entries(self._read()), user) or {}
        except PeopleSchemaError:
            entry = {}
        return str(entry.get("stamp", ""))

    def make_link(self, user: User) -> str:
        """The code of a new first-access link for an account (the one it had serves no more). A password or a tie
        it has stays until the link is used."""
        code = new_code(CODE_SYMBOLS)
        with self._lock:
            data = self._read()
            # an entry of an older account of that name goes now
            entries = [e for e in self._entries(data) if e["name"] != user.name or e.get("created") == user.created]
            entry = self._of(entries, user)
            if entry is None:
                entry = {"name": user.name, "created": user.created, "stamp": secrets.token_hex(8)}
                entries.append(entry)
            entry["link"] = {"hash": _digest(code), "expires": time.time() + LINK_DAYS * 86400}
            self._write(data, entries)
        return code

    def remove(self, name: str) -> bool:
        """Takes the way in of an account away: its password, its tie, its link and its sessions."""
        with self._lock:
            self._sessions = {t: s for t, s in self._sessions.items() if s.name != name}
            try:
                data = self._read()
            except PeopleSchemaError:
                return False  # left as it is: an entry whose account is gone opens nothing
            entries = self._entries(data)
            kept = [e for e in entries if e["name"] != name]
            if len(kept) == len(entries):
                return False
            self._write(data, kept)
            return True

    # -- the first access ------------------------------------------------------

    def _linked(self, entries: list[dict[str, Any]], code: str) -> dict[str, Any] | None:
        wanted, found = _digest(code), None
        for entry in entries:  # every one is compared: the time says nothing of which
            link = entry.get("link")
            if isinstance(link, dict) and secrets.compare_digest(str(link.get("hash", "")), wanted):
                found = entry if float(link.get("expires", 0)) > time.time() else None
        return found

    def link_opens(self, code: str) -> tuple[str, str] | None:
        """The account (its name, when it was made) a link's code still serves, or None. Uses nothing up."""
        entry = self._linked(self._entries(self._read()), code)
        return (str(entry["name"]), str(entry.get("created", ""))) if entry is not None else None

    def use_link(
        self, code: str, *, password: str | None = None, sso: tuple[str, str, str] | None = None
    ) -> str | None:
        """Sets the password, or ties the account to `sso` (issuer, subject, name), and uses the link up. The text of
        what is wrong, or None when it is done. The sessions the account had end."""
        if password is not None and (short := too_short(password)) is not None:
            return short
        hashed = hash_password(password) if password is not None else None
        with self._lock:
            data = self._read()
            entries = self._entries(data)
            entry = self._linked(entries, code)
            if entry is None:
                return "This link has expired or was already used. Ask for a new one."
            if hashed is not None:
                entry.update(kdf="argon2id", hash=hashed)
            if sso is not None:
                if any(self._tied(e, sso[0], sso[1]) for e in entries if e is not entry):
                    return "This single sign-on is already tied to another account."
                entry["sso"] = {"issuer": sso[0], "subject": sso[1], "name": sso[2]}
            entry.pop("link", None)
            entry["stamp"] = secrets.token_hex(8)
            self._write(data, entries)
            return None

    # -- signing in ------------------------------------------------------------

    @staticmethod
    def _tied(entry: dict[str, Any], issuer: str, subject: str) -> bool:
        sso = entry.get("sso")
        return isinstance(sso, dict) and sso.get("issuer") == issuer and sso.get("subject") == subject

    def check(self, user: User | None, password: str) -> bool:
        """Whether this password opens the account. No account, or none of its own, costs as long as a wrong one."""
        entry = self._of(self._entries(self._read()), user)
        if entry is None or entry.get("kdf") != "argon2id" or not entry.get("hash"):
            password_matches(_NO_ONE, password)
            return False
        return password_matches(str(entry["hash"]), password)

    def tied(self, issuer: str, subject: str) -> tuple[str, str] | None:
        """The account (its name, when it was made) tied to this person of the provider. Never found by a name, which
        a provider may let people choose."""
        for entry in self._entries(self._read()):
            if self._tied(entry, issuer, subject):
                return str(entry["name"]), str(entry.get("created", ""))
        return None

    def set_password(self, user: User, password: str, keep: str | None) -> str | None:
        """A new password; the sessions of the account end, but for the one of the cookie `keep`."""
        if (short := too_short(password)) is not None:
            return short
        hashed = hash_password(password)
        return None if self._restamp(user, keep, kdf="argon2id", hash=hashed) else "No such account."

    def end_others(self, user: User, keep: str | None) -> None:
        """Ends every session of the account but the one of the cookie `keep`."""
        self._restamp(user, keep)

    def _restamp(self, user: User, keep: str | None, **fields: str) -> bool:
        with self._lock:
            data = self._read()
            entries = self._entries(data)
            entry = self._of(entries, user)
            if entry is None:
                return False
            entry.update(fields)
            entry["stamp"] = secrets.token_hex(8)
            self._write(data, entries)
            held = self._sessions.get(keep or "")
            if held is not None and held.name == user.name:
                held.stamp = entry["stamp"]
            return True

    def open(self, user: User, source: str, *, operator: str = "", by: str = "") -> str:
        """A session for this account; the value of its cookie. `operator` and `by`: for one an operator opens from
        the administration."""
        token, now = secrets.token_urlsafe(32), time.monotonic()
        with self._lock:
            data = self._read()
            entries = self._entries(data)
            entry = self._of(entries, user)
            if entry is None and source == "operator":  # an account with no way in of its own yet: kept from now on
                entries = [e for e in entries if e["name"] != user.name]
                entry = {"name": user.name, "created": user.created, "stamp": secrets.token_hex(8)}
                self._write(data, [*entries, entry])
            stamp = str(entry.get("stamp", "")) if entry is not None else ""
            self._sessions = {t: s for t, s in self._sessions.items() if self._alive(s, now)}
            own = sorted((s.seen, t) for t, s in self._sessions.items() if s.name == user.name)
            for _, old in own[: max(0, len(own) - MAX_SESSIONS + 1)]:
                del self._sessions[old]
            session = PersonSession(
                user.name, user.created, stamp, secrets.token_urlsafe(24), now + SESSION_SECONDS, now, source
            )
            session.operator, session.by = operator, by
            if source == "operator" and self._proves_more(user, entry):
                session.gate.checked = float("-inf")  # the administration's sign-in is not the account's own proof
            self._sessions[token] = session
        return token

    def _proves_more(self, user: User, entry: dict[str, Any] | None) -> bool:
        """Whether the account has something of its own to ask before a change that opens doors."""
        if entry is None:
            return False
        return bool(entry.get("hash") or entry.get("sso") or self.second(user).on or self.passkeys(user))

    def close_from(self, by: str) -> None:
        """Ends the sessions that were opened from this administration session."""
        with self._lock:
            self._sessions = {t: s for t, s in self._sessions.items() if not s.by or s.by != by}

    def close_of_operator(self, operator: str) -> None:
        """Ends the sessions this operator opened by switching."""
        with self._lock:
            self._sessions = {t: s for t, s in self._sessions.items() if s.operator != operator}

    @staticmethod
    def _alive(session: PersonSession, now: float) -> bool:
        return session.expires > now and now - session.seen <= IDLE_SECONDS

    def session(self, token: str | None) -> PersonSession | None:
        """The session of a cookie, kept alive by its use."""
        if not token:
            return None
        now = time.monotonic()
        with self._lock:
            found = self._sessions.get(token)
            if found is None:
                return None
            entry = next(
                (
                    e
                    for e in self._entries(self._read())
                    if e["name"] == found.name and e.get("created") == found.created
                ),
                None,
            )
            if not self._alive(found, now) or entry is None or entry.get("stamp") != found.stamp:
                del self._sessions[token]
                return None
            found.seen = now
            return found

    def others(self, token: str | None) -> int:
        """How many other sessions the account of this cookie has open."""
        now = time.monotonic()
        with self._lock:
            mine = self._sessions.get(token or "")
            if mine is None:
                return 0
            return sum(
                1
                for t, s in self._sessions.items()
                if t != token and s.name == mine.name and s.stamp == mine.stamp and self._alive(s, now)
            )

    def close(self, token: str | None) -> None:
        with self._lock:
            self._sessions.pop(token or "", None)
