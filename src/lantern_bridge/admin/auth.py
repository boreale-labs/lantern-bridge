# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Who runs the bridge: the accounts that hold a role, and the sessions that come from outside.

There is one account for a person (``account/store.py``): its way in and its roles are in ``people.json``. The first
owner is made once, with a one-time code the server writes in its log, so that whoever reaches the page first does not
become the owner. Roles are then given on an account's page.

Four roles are built in, each able to everything the one before can: ``observer`` (looks at a few pages, changes
nothing), ``manager`` (decides on consoles, accounts and invitations), ``admin`` (sources, settings, the library) and
``owner`` (the roles, backups and imports as well). What each may open is in ``permissions.py``; the roles one makes
beside these four are in ``roles.py``. An account may hold several: its session has what they add up to.

Somebody a trusted proxy or a single sign-on names gets the session of the account they are tied to, with the roles
of that account and those their groups give (``account/store.py``). Until they are tied to one, they have a session
of their own, with a name and the role their groups give: `Office` keeps those, in memory, and the pages offer them
to make their account.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from lantern.server.accounts import ACCOUNT_NAME, AccountError

from lantern_bridge.admin.permissions import ROLES
from lantern_bridge.second import Gate

if TYPE_CHECKING:
    from lantern.server.accounts import Accounts

    from lantern_bridge.account.store import PeopleStore
    from lantern_bridge.admin.roles import RoleStore

__all__ = ["OUTSIDE", "ROLES", "Office", "Session", "rank"]
#: The ways in to an account that come from outside: `sso` (an OpenID Connect provider) and `proxy` (a trusted proxy).
OUTSIDE = ("sso", "proxy")
SESSION_SECONDS = 8 * 3600
#: A session nobody used for this long ends, whatever is left of its eight hours.
IDLE_SECONDS = 30 * 60
_ARGON2 = PasswordHasher()  # the RFC 9106 defaults: Argon2id, 64 MiB, three passes
#: The fewest characters a password may have (a length, not a secret).
MIN_LENGTH = 10


def rank(role: str | None) -> int:
    """How far a role goes (0 for none, or a role this version does not know)."""
    return ROLES.index(role) + 1 if role in ROLES else 0


def hash_password(password: str) -> str:
    """The Argon2id hash of a password, its salt and settings in it."""
    return _ARGON2.hash(password)


def password_matches(hashed: str, password: str) -> bool:
    try:
        return _ARGON2.verify(hashed, password)
    except (VerificationError, InvalidHashError):
        return False


@dataclass(slots=True)
class Session:
    name: str
    csrf: str
    expires: float
    seen: float = 0.0
    #: What the roles of its account add up to, read again at each request.
    role: str = "admin"
    #: Where it came from, for the list of open sessions (never the token, which only the cookie holds).
    address: str = ""
    agent: str = ""
    signed: float = 0.0  # when it was opened, by the clock on the wall
    #: "local" (an account of the bridge that holds a role), "proxy" or "oidc" (a name and a role given from outside:
    #: it says nothing about the accounts, whose names it may share).
    source: str = "local"
    #: When this person last proved who they are, for the changes that ask it again.
    gate: Gate = field(default_factory=Gate, repr=False)
    #: The account of a local one (a `User`), as it was when the request came.
    user: Any = None
    #: How a local one proved who it is: "password", "passkey", "sso" or "proxy".
    way: str = ""
    #: The roles the groups gave somebody from outside, by name: they follow to the account this person makes.
    given: tuple[str, ...] = ()
    #: Who a provider says this is (issuer, subject): what an account is tied to, never the name.
    subject: tuple[str, str] | None = None

    @property
    def outside(self) -> bool:
        """Whether a proxy or a provider said who this is, tied to an account or not."""
        return self.source != "local" or self.way in OUTSIDE


def short(token: str) -> str:
    """A session's name in the pages and in their forms: enough to tell it from the others, useless as a cookie."""
    return hashlib.sha256(token.encode()).hexdigest()[:12]


class Office:
    def __init__(self, people: PeopleStore) -> None:
        self.people = people
        self._lock = threading.RLock()
        self._sessions: dict[str, Session] = {}
        self._setup_code: str | None = None
        #: Why nothing may be read or written, when the operators of before could not be taken over (takeover.py).
        self.blocked: str | None = None
        #: Told of each session that opens, by whichever way in.
        self.opened: Callable[[Session], None] | None = None

    @property
    def roles(self) -> RoleStore:
        return self.people.roles

    @property
    def locked(self) -> str | None:
        """Why the accounts cannot be read (``people.json`` of a newer version, or unreadable), or None. The pages
        stay off; the file is never written, and nobody can set up an owner over it."""
        return self.blocked or self.people.locked

    @property
    def configured(self) -> bool:
        return self.people.owned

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

    def create(self, code: str, name: str, password: str, accounts: Accounts) -> tuple[str, str] | None:
        """Makes the owner's account; the field that is wrong ("" for none of them) and what to say, or None when it is
        done. The code counts as it was typed: neither the case, the spaces nor the dash matter. The account holds
        no right of a console, like the one made for an operator of before (`takeover.py`): its owner gives it those
        on its page, like to anybody, and it then is not sent to the bridges that copy the accounts of this one."""

        name, code = name.strip(), "".join(c for c in code.upper() if c.isascii() and c.isalnum())
        with self._lock:
            if self.configured:
                return "", "An administrator exists already."
            if self._setup_code is None or not secrets.compare_digest(code, self._setup_code.replace("-", "")):
                return "code", "That is not the setup code."
            if not ACCOUNT_NAME.match(name):
                return "name", "An account name is letters, digits, - _ and . (64 at most)."
            if len(password) < MIN_LENGTH:
                return "password", f"Pick a password of at least {MIN_LENGTH} characters."
            if any(user.name.lower() == name.lower() for user in accounts.users()):
                return "name", "An account has that name already."
            try:
                user = accounts.create_user(name, ())
            except AccountError as error:
                return "name", error.detail
            self.people.give(user, ("owner",))
            self.people.set_password(user, password, None)
            self._setup_code = None
            return None

    # -- the sessions a trusted proxy or a single sign-on opens ------------------

    def login(
        self,
        name: str,
        role: str = "admin",
        address: str = "",
        agent: str = "",
        source: str = "proxy",
        *,
        subject: tuple[str, str] | None = None,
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
            given=tuple(getattr(role, "names", ())),
            subject=subject,
        )
        with self._lock:
            self._sessions = {t: s for t, s in self._sessions.items() if s.expires > time.monotonic()}
            self._sessions[token] = session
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
        """The sessions opened from outside, newest first: who, from where, since when."""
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
