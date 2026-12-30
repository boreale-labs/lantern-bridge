# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""How the holder of a Lantern account signs in, the roles it holds, and the sessions open for it.

One account for a person, whatever they do here: ``people.json`` (0600, versioned by ``schema``) keeps its way in
and, under ``roles``, the names of the roles that open the administration to it. An account with no role is a
player's. An account is in the file once it has a role, or once somebody made it a first-access link. The link holds
a code that serves once; it lets its holder choose a password, or tie the account to the single sign-on the bridge
is set up with. Neither the password nor the code is kept, only their hashes.

Somebody from outside is tied to an account by what never goes to somebody else: under ``sso`` the issuer and the
subject of an OpenID Connect provider, under ``proxy`` the name a trusted proxy gives. Never by a name that happens
to be the account's. The roles their groups give are not the account's: they are on the session, for as long as the
groups say so, and ``vouched`` keeps the last ones heard, so that nobody weaker changes an account whose person runs
the bridge.

A session is the same on every page. While its account holds a role it lives by the shorter times of the
administration.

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

from lantern_bridge.account.errors import PeopleSchemaError
from lantern_bridge.admin.auth import IDLE_SECONDS as DESK_IDLE_SECONDS
from lantern_bridge.admin.auth import MIN_LENGTH, OUTSIDE, hash_password, password_matches, short
from lantern_bridge.admin.auth import SESSION_SECONDS as DESK_SECONDS
from lantern_bridge.admin.roles import Granted, RoleStore
from lantern_bridge.passkeys import Keyring, Passkey
from lantern_bridge.sealing import Sealer
from lantern_bridge.second import Gate, Second

SCHEMA = 1
HIDDEN_MOST = 500  # suggestions a person put aside, the oldest forgotten beyond
#: The cookie of a session, sent to every page of the bridge: the account's own and the administration's.
COOKIE = "lb_signed"
SESSION_SECONDS = 24 * 3600
#: A session nobody used for this long ends, whatever is left of its day.
IDLE_SECONDS = 2 * 3600
LINK_DAYS = 7
CODE_SYMBOLS = 24  # 120 bits
MAX_SESSIONS = 20  # open at once for one account: past it, the oldest ends
#: Seconds the roles that the groups of somebody from outside gave at their last sign-in still count for who may
#: change their account, and for what they are told (as long as `notices.VOUCHED`).
VOUCHED = 30 * 86400.0
TIED_ELSEWHERE = "This single sign-on is already tied to another account."
LAST_WAY_IN = "This is the only way in to this account: choose a password or add a passkey first."

#: What no password opens, so that an unknown name costs as long as a wrong password does.
_NO_ONE = hash_password(secrets.token_hex(16))


@dataclass(frozen=True, slots=True)
class Access:
    """What an operator sees of an account's way in."""

    password: bool = False
    sso: str | None = None  # the name the provider gave, None when the account is not tied to it
    proxy: str | None = None  # the name a trusted proxy gives its person, None when it is tied to none
    link: float | None = None  # until when its first-access link serves, by the clock on the wall
    second: Second = field(default_factory=Second)
    passkeys: tuple[Passkey, ...] = ()

    @property
    def any(self) -> bool:
        return self.password or self.sso is not None or self.proxy is not None


@dataclass(slots=True)
class PersonSession:
    name: str
    created: str  # when the account was made: tells it from another one of the same name
    stamp: str
    csrf: str
    expires: float
    seen: float
    source: str  # "password", "passkey", "sso" or "proxy"
    #: When this person last proved who they are, for the changes that ask it again.
    gate: Gate = field(default_factory=Gate, repr=False)
    #: When it was opened, by the monotonic clock.
    opened: float = field(default_factory=time.monotonic)
    #: Where it came from, for the list of open sessions (never the token, which only the cookie holds).
    address: str = ""
    agent: str = ""
    signed: float = field(default_factory=time.time)  # when it was opened, by the clock on the wall
    #: The roles the groups of somebody from outside give this session, beside those of its account. A provider says
    #: them once, when the person signs in; a proxy at every request.
    extra: tuple[str, ...] = ()
    #: The name the proxy gave when the session opened: the administration serves it while the proxy still says it.
    outside: str = ""


def _digest(code: str) -> str:
    return hashlib.sha256(typed_code(code).encode("utf-8", "surrogatepass")).hexdigest()


def too_short(password: str) -> str | None:
    """Why this cannot be a password, or None."""
    return f"Pick a password of at least {MIN_LENGTH} characters." if len(password) < MIN_LENGTH else None


class PeopleStore(Keyring[User]):
    kind = "account"

    def __init__(self, path: Path, roles: RoleStore | None = None) -> None:
        self.path = path
        self.roles = roles or RoleStore(path.with_name("roles.json"))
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

    # -- the roles ---------------------------------------------------------------

    @staticmethod
    def _roles(entry: dict[str, Any] | None) -> tuple[str, ...]:
        found = (entry or {}).get("roles")
        if not isinstance(found, list):
            return ()
        return tuple(dict.fromkeys(name for name in found if isinstance(name, str) and name))

    @classmethod
    def _opens(cls, entry: dict[str, Any] | None) -> bool:
        """Whether something signs this entry in: a password, a single sign-on or a passkey. Not the name a proxy
        gives: it opens something only while that proxy stands in front, which this file cannot know."""
        return bool(entry and (entry.get("hash") or entry.get("sso") or cls._held(entry)))

    def roles_of(self, user: User | None) -> tuple[str, ...]:
        """The names of the roles this account holds; none when the file cannot be read."""
        try:
            return self._roles(self._of(self._entries(self._read()), user))
        except PeopleSchemaError:
            return ()

    def granted(self, user: User | None) -> Granted | None:
        """What its roles add up to, read again each time; None for a player's account."""
        return self.roles.combine(self.roles_of(user))

    def granted_with(self, user: User | None, extra: tuple[str, ...]) -> Granted | None:
        """What a session of this account holds: its own roles and those the groups of its person give it."""
        return self.roles.combine((*self.roles_of(user), *extra))

    @staticmethod
    def _vouched(entry: dict[str, Any] | None, now: float) -> tuple[str, ...]:
        found = (entry or {}).get("vouched")
        if not isinstance(found, dict) or not isinstance(found.get("roles"), list):
            return ()
        at = found.get("at")
        if isinstance(at, bool) or not isinstance(at, (int, float)) or at < now - VOUCHED:
            return ()
        return tuple(dict.fromkeys(name for name in found["roles"] if isinstance(name, str) and name))

    def standing(self, user: User | None) -> Granted | None:
        """What this person runs the bridge with: the roles of the account, and those their groups gave at their last
        sign-in from outside. It gives nothing: it says who is not to be changed by somebody weaker, and who is still
        told what the administration tells."""
        try:
            entry = self._of(self._entries(self._read()), user)
        except PeopleSchemaError:
            return None
        return self.roles.combine((*self._roles(entry), *self._vouched(entry, time.time())))

    def vouch(self, user: User, names: tuple[str, ...]) -> None:
        """Keeps the roles the groups of this account's person just gave. Written only when they changed, or when what
        is kept is a day old: a proxy says them at every request."""
        now = time.time()
        with self._lock:
            data = self._read()
            entries = self._entries(data)
            entry = self._of(entries, user)
            if entry is None:
                return
            found = entry.get("vouched")
            before = self._vouched(entry, now)
            fresh = isinstance(found, dict) and float(found.get("at") or 0) > now - 86400
            if tuple(names) == before and (fresh or not names):
                return
            if names:
                entry["vouched"] = {"roles": list(dict.fromkeys(names)), "at": now}
            else:
                entry.pop("vouched", None)
            self._write(data, entries)

    def holders(self) -> list[tuple[str, str, tuple[str, ...], bool]]:
        """Every account with a role: its name, when it was made, the roles, and whether it has a way to sign in."""
        try:
            entries = self._entries(self._read())
        except PeopleSchemaError:
            return []
        return [
            (str(e["name"]), str(e.get("created", "")), held, self._opens(e))
            for e in entries
            if (held := self._roles(e))
        ]

    @property
    def owned(self) -> bool:
        """Whether an account holds the owner's role: until one does, the setup page makes the first."""
        return any("owner" in held for _, _, held, _ in self.holders())

    def opens(self, user: User | None) -> bool:
        try:
            return self._opens(self._of(self._entries(self._read()), user))
        except PeopleSchemaError:
            return False

    def renamed(self) -> dict[str, str]:
        """The operators of before whose account has another name than theirs, until each has signed in once
        (takeover.py): the sign-in page says which name to type."""
        try:
            found = self._read().get("renamed")
        except PeopleSchemaError:
            return {}
        return {str(k): str(v) for k, v in found.items()} if isinstance(found, dict) else {}

    def arrived(self, user: User) -> None:
        """This account signed in: its person knows its name."""
        with self._lock:
            data = self._read()
            found = data.get("renamed")
            if isinstance(found, dict) and user.name in found.values():
                left = {k: v for k, v in found.items() if v != user.name}
                data.pop("renamed")
                self._write({**data, **({"renamed": left} if left else {})}, self._entries(data))

    def give(self, user: User, names: tuple[str, ...], keep: str | None = None) -> None:
        """Sets the roles of an account. Roles that open more end its sessions, but for the one of the cookie `keep`;
        what they open less counts from its next request, since the roles are read each time."""
        with self._lock:
            data = self._read()
            entries = [e for e in self._entries(data) if e["name"] != user.name or e.get("created") == user.created]
            entry = self._of(entries, user)
            if entry is None:
                if not names:
                    return
                entry = {"name": user.name, "created": user.created, "stamp": secrets.token_hex(8)}
                entries.append(entry)
            before, after = self.roles.combine(self._roles(entry)), self.roles.combine(names)
            more = after is not None and not set(after.permissions) <= set(before.permissions if before else ())
            if names:
                entry["roles"] = list(dict.fromkeys(names))
            else:
                entry.pop("roles", None)
            if more:
                self._end_sessions(user, entry, keep)
            self._write(data, entries)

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
        sso, link, proxy = entry.get("sso"), entry.get("link"), entry.get("proxy")
        until = float(link["expires"]) if isinstance(link, dict) else 0.0
        return Access(
            password=bool(entry.get("hash")),
            sso=str(sso.get("name", "")) if isinstance(sso, dict) else None,
            proxy=str(proxy.get("name", "")) if isinstance(proxy, dict) else None,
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
        sso, second, proxy = entry.get("sso"), self.second(user) if entry else Second(), entry.get("proxy")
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
            "proxy": {"name": str(proxy.get("name", ""))} if isinstance(proxy, dict) else None,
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

    def shut(self, user: User) -> bool:
        """Takes the way in of an account away: its password, its tie, its link, its second factor, its passkeys and
        its sessions. Its roles stay, and open nothing until it has a way in again."""
        with self._lock:
            self._sessions = {t: s for t, s in self._sessions.items() if s.name != user.name}
            try:
                data = self._read()
            except PeopleSchemaError:
                return False
            entries = self._entries(data)
            entry = self._of(entries, user)
            if entry is None:
                return False
            held = self._roles(entry)
            kept = [e for e in entries if e is not entry]
            if held:
                kept.append(
                    {"name": user.name, "created": user.created, "stamp": secrets.token_hex(8), "roles": list(held)}
                )
            self._write(data, kept)
            return True

    def remove(self, name: str) -> bool:
        """Forgets an account that is deleted: its way in, its roles and its sessions."""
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

    # -- the suggestions of their home page (picks.py) --------------------------

    def suggestions(self, user: User) -> tuple[bool, tuple[str, ...]]:
        """Whether this person put the section away, and the games they said no to."""
        try:
            entry = self._of(self._entries(self._read()), user) or {}
        except PeopleSchemaError:
            return True, ()  # what they chose cannot be known: nothing is proposed
        found = entry.get("suggestions")
        if not isinstance(found, dict):
            return False, ()
        hidden = found.get("hidden")
        ids = hidden if isinstance(hidden, list) else []
        return bool(found.get("off")), tuple(i for i in ids if isinstance(i, str))

    def suggest(self, user: User, *, off: bool | None = None, hide: str = "", again: bool = False) -> None:
        """Puts the section away or back (`off`), a game aside (`hide`), or all of those back (`again`)."""
        with self._lock:
            data = self._read()
            entries = [e for e in self._entries(data) if e["name"] != user.name or e.get("created") == user.created]
            entry = self._of(entries, user)
            if entry is None:
                entry = {"name": user.name, "created": user.created, "stamp": secrets.token_hex(8)}
                entries.append(entry)
            found = entry.get("suggestions")
            found = dict(found) if isinstance(found, dict) else {}
            if off is not None:
                found["off"] = off
            if hide:
                before = found.get("hidden")
                before = before if isinstance(before, list) else []
                found["hidden"] = [*(i for i in before if i != hide), hide][-HIDDEN_MOST:]
            if again:
                found.pop("hidden", None)
            entry["suggestions"] = found
            self._write(data, entries)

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
                    return TIED_ELSEWHERE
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

    @staticmethod
    def _proxied(entry: dict[str, Any], name: str) -> bool:
        proxy = entry.get("proxy")
        return isinstance(proxy, dict) and bool(name) and proxy.get("name") == name

    def proxied(self, name: str) -> tuple[str, str] | None:
        """The account (its name, when it was made) tied to the person a trusted proxy calls `name`, letter for
        letter. Never the account that merely has that name."""
        for entry in self._entries(self._read()):
            if self._proxied(entry, name):
                return str(entry["name"]), str(entry.get("created", ""))
        return None

    def tie(
        self,
        user: User,
        *,
        sso: tuple[str, str, str] | None = None,
        proxy: str | None = None,
        keep: str | None = None,
    ) -> str | None:
        """Ties an account to somebody from outside: `sso` (issuer, subject, name) or the name a `proxy` gives. The
        text of what is wrong, or None when it is done. Its other sessions end: its way in changed."""
        with self._lock:
            data = self._read()
            entries = [e for e in self._entries(data) if e["name"] != user.name or e.get("created") == user.created]
            entry = self._of(entries, user)
            others = [e for e in entries if e is not entry]
            if sso is not None and any(self._tied(e, sso[0], sso[1]) for e in others):
                return TIED_ELSEWHERE
            if proxy is not None and any(self._proxied(e, proxy) for e in others):
                return TIED_ELSEWHERE
            if entry is None:
                entry = {"name": user.name, "created": user.created}
                entries.append(entry)
            if sso is not None:
                entry["sso"] = {"issuer": sso[0], "subject": sso[1], "name": sso[2]}
            if proxy is not None:
                entry["proxy"] = {"name": proxy}
            self._end_sessions(user, entry, keep)
            self._write(data, entries)
            return None

    def untie(self, user: User, way: str, keep: str | None = None) -> str | None:
        """Takes a tie away (`sso` or `proxy`), with what its groups last gave. Refused when nothing else would sign
        the account in. Its other sessions end."""
        with self._lock:
            data = self._read()
            entries = self._entries(data)
            entry = self._of(entries, user)
            if entry is None or way not in OUTSIDE or way not in entry:
                return None
            if not (entry.get("hash") or self._held(entry)):
                return LAST_WAY_IN
            entry.pop(way)
            if not any(other in entry for other in OUTSIDE):
                entry.pop("vouched", None)
            self._end_sessions(user, entry, keep)
            for token, session in list(self._sessions.items()):
                if token == keep and self._by(session) == (user.name, user.created):
                    session.extra, session.outside = (), ""
                    if session.source in OUTSIDE:
                        session.source = "password"
            self._write(data, entries)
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

    def open(
        self,
        user: User,
        source: str,
        *,
        address: str = "",
        agent: str = "",
        extra: tuple[str, ...] = (),
        outside: str = "",
    ) -> str:
        """A session for this account; the value of its cookie. `extra`: the roles the groups of its person give it,
        `outside`: the name the proxy gave."""
        token, now = secrets.token_urlsafe(32), time.monotonic()
        with self._lock:
            entries = self._entries(self._read())
            entry = self._of(entries, user)
            stamp = str(entry.get("stamp", "")) if entry is not None else ""
            held = self._held_by(entries)
            self._sessions = {
                t: s for t, s in self._sessions.items() if self._alive(s, now, self._by(s) in held or bool(s.extra))
            }
            own = sorted((s.seen, t) for t, s in self._sessions.items() if s.name == user.name)
            for _, old in own[: max(0, len(own) - MAX_SESSIONS + 1)]:
                del self._sessions[old]
            session = PersonSession(
                user.name, user.created, stamp, secrets.token_urlsafe(24), now + SESSION_SECONDS, now, source
            )
            session.address, session.agent = address[:64], agent[:160]
            session.extra, session.outside = tuple(extra), outside
            self._sessions[token] = session
        return token

    @staticmethod
    def _by(session: PersonSession) -> tuple[str, str]:
        return session.name, session.created

    def _held_by(self, entries: list[dict[str, Any]]) -> set[tuple[str, str]]:
        """The accounts that hold a role, whose sessions live by the times of the administration."""
        return {(str(e["name"]), str(e.get("created", ""))) for e in entries if self._roles(e)}

    @staticmethod
    def _alive(session: PersonSession, now: float, held: bool = False) -> bool:
        """`held`: its account has a role, so it ends as soon as a session of the administration does."""
        if held and (now - session.opened >= DESK_SECONDS or now - session.seen > DESK_IDLE_SECONDS):
            return False
        return session.expires > now and now - session.seen <= IDLE_SECONDS

    def session(self, token: str | None, touch: bool = True) -> PersonSession | None:
        """The session of a cookie. Using it keeps it alive; `touch=False` (a page already open, asking again by
        itself) does not, so an open tab does not hold a session for ever."""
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
            held = bool(self._roles(entry)) or bool(found.extra)
            if not self._alive(found, now, held) or entry is None or entry.get("stamp") != found.stamp:
                del self._sessions[token]
                return None
            if touch:
                found.seen = now
            return found

    # -- the sessions of who holds a role, for the administration's page ----------

    def listing(self, current: str | None = None) -> list[dict[str, Any]]:
        """The open sessions that reach the administration, newest first: who, from where, since when. Those of the
        accounts that hold a role, and those the groups of somebody from outside give one."""
        now, wall = time.monotonic(), time.time()
        with self._lock:
            try:
                entries = self._entries(self._read())
            except PeopleSchemaError:
                return []
            by = {(str(e["name"]), str(e.get("created", ""))): e for e in entries}
            rows = [
                {
                    "id": short(token),
                    "name": s.name,
                    "role": str(self.roles.combine((*self._roles(by[self._by(s)]), *s.extra)) or ""),
                    "source": {"sso": "oidc", "proxy": "proxy"}.get(s.source, "local"),
                    "address": s.address,
                    "agent": s.agent,
                    "signed": s.signed,
                    "last": wall - (now - s.seen),
                    "current": token == current,
                }
                for token, s in self._sessions.items()
                if self._by(s) in by
                and (self._roles(by[self._by(s)]) or s.extra)
                and self._alive(s, now, True)
                and by[self._by(s)].get("stamp") == s.stamp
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
        """Ends every session of an account that holds a role, but the one of this cookie; how many there were."""
        with self._lock:
            try:
                held = self._held_by(self._entries(self._read()))
            except PeopleSchemaError:
                return 0
            gone = [t for t, s in self._sessions.items() if t != current and (self._by(s) in held or s.extra)]
            for token in gone:
                del self._sessions[token]
            return len(gone)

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
