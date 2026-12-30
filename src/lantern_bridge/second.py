# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The second factor of a password: codes from an app (TOTP, RFC 6238) and recovery codes.

It lives in the entry of its person, in ``people.json``, under
``second``: the secret sealed (`sealing.py`), the last time step that served, so that a code never serves twice, and
the hashes of the recovery codes that are left. A second factor that cannot be read stays on and refuses its codes: it
is never taken for none.

`Kept` is what both stores share: they say where an entry is and how it is written back. `Steps` holds the sign-ins
whose password was right and whose code is awaited; `Gate` the forms that wait for a fresh check. Both live in memory.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import secrets
import threading
import time
from collections.abc import Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pyotp
from lantern.server.accounts import new_code, typed_code
from pyotp.exceptions import OTPVerificationError

from lantern_bridge.config import TwoFactor
from lantern_bridge.sealing import Sealer, SealError

#: Steps of 30 seconds before and after now whose code is taken: a clock that is a little off, a slow hand.
WINDOW = 1
CODES = 10  # recovery codes, made together
CODE_SYMBOLS = 16  # 80 bits each: a plain hash of one gives nothing back
#: How long a sign-in counts as a fresh check, and a confirmed one too.
FRESH_SECONDS = 10 * 60
#: How long a sign-in waits for its code, and how many wrong ones it takes before the password is asked again.
STEP_SECONDS = 5 * 60
STEP_TRIES = 5
#: How far a clock is looked for when the first code is wrong, to say so.
_DRIFT_STEPS = 40
_TOLD = 5  # things to say to a person that are kept

WRONG = "This code is not right. Codes change every 30 seconds, and each one serves once."
UNSEALED = "The bridge cannot keep a secret: its key cannot be read or written. Look at the logs."


@dataclass(frozen=True, slots=True)
class Second:
    """What the pages say of somebody's second factor."""

    on: bool = False
    since: float | None = None
    codes: int = 0  # recovery codes left


def new_secret() -> str:
    return pyotp.random_base32()


def issuer(name: str) -> str:
    """The server's name as an authenticator app shows it: a colon would end it early (Key URI format)."""
    return " ".join(name.replace(":", " ").split()) or "Lantern"


def address(secret: str, person: str, server: str) -> str:
    """The ``otpauth://`` address that a QR code holds and that a password manager opens."""
    return pyotp.TOTP(secret).provisioning_uri(name=" ".join(person.replace(":", " ").split()), issuer_name=server)


def digits(typed: str) -> str:
    """A code as it was meant: spaces and dashes do not count."""
    return "".join(c for c in typed if not c.isspace() and c != "-")


def _step(secret: str, typed: str, window: int = WINDOW) -> int | None:
    """The time step whose code this is, or None."""
    code = digits(typed)
    if len(code) != 6 or not (code.isascii() and code.isdigit()):
        return None
    try:
        return pyotp.TOTP(secret).verify_and_get_timecode(code, for_time=time.time(), valid_window=window)
    except OTPVerificationError:
        return None


def drift(secret: str, typed: str) -> int | None:
    """By how many minutes the clocks differ, when this is the right code of another time; None otherwise. Only for a
    secret that is being set up: a wrong code must teach nothing afterwards."""
    found = _step(secret, typed, _DRIFT_STEPS)
    return max(1, round(abs(found - int(time.time() // 30)) / 2)) if found is not None else None


def _digest(code: str) -> str:
    return hashlib.sha256(b"recovery:" + typed_code(code).encode("utf-8", "surrogatepass")).hexdigest()


class Kept[Who]:
    """The second factor of the entries of a store."""

    kind: str  # "operator" or "account": a secret sealed for one does not open for the other
    sealer: Sealer

    def _entry(self, who: Who) -> dict[str, Any] | None:
        """The entry as it is in the file now, or None."""
        raise NotImplementedError

    def _editing(self, who: Who) -> AbstractContextManager[dict[str, Any] | None]:
        """The same under the store's lock; what it holds at the end is written."""
        raise NotImplementedError

    def _end_sessions(self, who: Who, entry: dict[str, Any], keep: str | None) -> None:
        """Ends the sessions of this person, but for the one of the cookie `keep`."""
        raise NotImplementedError

    def _about(self, entry: dict[str, Any]) -> str:
        return f"two-factor:{self.kind}:{entry['name']}:{entry.get('created')}"

    @staticmethod
    def _second(entry: dict[str, Any] | None) -> dict[str, Any] | None:
        """The second factor of an entry; anything written there counts as one, even what this version cannot read."""
        found = (entry or {}).get("second")
        if found is None:
            return None
        return found if isinstance(found, dict) else {}

    def second(self, who: Who) -> Second:
        found = self._second(self._entry(who))
        if found is None:
            return Second()
        since, left = found.get("since"), found.get("recovery")
        return Second(
            True, float(since) if isinstance(since, (int, float)) else None, len(left) if isinstance(left, list) else 0
        )

    def turn_on(self, who: Who, secret: str, typed: str, keep: str | None) -> list[str] | None:
        """Keeps this secret once its first code is right: the recovery codes, shown once; None for a wrong code, or
        when there is a second factor already. The other sessions of the person end. SealError: it cannot be kept."""
        step = _step(secret, typed)
        if step is None:
            return None
        with self._editing(who) as entry:
            if entry is None or self._second(entry) is not None:
                return None
            codes = [new_code(CODE_SYMBOLS) for _ in range(CODES)]
            entry["second"] = {
                "secret": self.sealer.seal(secret, self._about(entry)),
                "step": step,
                "since": time.time(),
                "recovery": [_digest(code) for code in codes],
            }
            self._end_sessions(who, entry, keep)
        return codes

    def try_code(self, who: Who, typed: str) -> str | None:
        """ "code" or "recovery" when this one serves, and it is used up; None otherwise."""
        with self._editing(who) as entry:
            second = self._second(entry)
            if entry is None or not second:
                return None
            last = second.get("step")
            secret = self.sealer.open(str(second.get("secret", "")), self._about(entry))
            step = _step(secret, typed) if secret is not None else None
            if step is not None:
                if not isinstance(last, int) or step <= last:  # it served already, or an older one than it
                    return None
                second["step"] = step
                return "code"
            wanted, left = _digest(typed), second.get("recovery")
            if not isinstance(left, list):
                return None
            kept = [one for one in left if not secrets.compare_digest(str(one), wanted)]  # every one is compared
            if len(kept) == len(left):
                return None
            second["recovery"] = kept
            self._tell(entry, "recovery")
            return "recovery"

    def new_codes(self, who: Who) -> list[str] | None:
        """New recovery codes; those from before serve no more."""
        with self._editing(who) as entry:
            second = self._second(entry)
            if not second:
                return None
            codes = [new_code(CODE_SYMBOLS) for _ in range(CODES)]
            second["recovery"] = [_digest(code) for code in codes]
        return codes

    def turn_off(self, who: Who, keep: str | None = None, *, by: str | None = None) -> bool:
        """Takes the second factor away; False when there was none. `by`: the operator who did it for somebody else,
        whose sessions all end and who is told."""
        with self._editing(who) as entry:
            if entry is None or self._second(entry) is None:
                return False
            del entry["second"]
            if by is not None:
                self._tell(entry, "reset", by)
            self._end_sessions(who, entry, keep)
        return True

    @staticmethod
    def _tell(entry: dict[str, Any], what: str, by: str = "") -> None:
        told = entry.get("told")
        kept = told if isinstance(told, list) else []
        entry["told"] = [*kept, {"what": what, "at": time.time(), "by": by}][-_TOLD:]

    def told(self, who: Who) -> list[dict[str, Any]]:
        """What happened to the way in of this person since they last said they had read it."""
        found = (self._entry(who) or {}).get("told")
        return [one for one in found if isinstance(one, dict)] if isinstance(found, list) else []

    def read(self, who: Who) -> None:
        with self._editing(who) as entry:
            if entry is not None:
                entry.pop("told", None)

    def mark(self, who: Who) -> str:
        """Changes when the password or the second factor does: a sign-in half made does not outlive either."""
        entry = self._entry(who) or {}
        second = self._second(entry) or {}
        said = json.dumps([entry.get("hash"), entry.get("stamp"), entry.get("created"), second.get("secret")])
        return hashlib.sha256(said.encode()).hexdigest()


@contextlib.contextmanager
def sealed() -> Iterator[list[str]]:
    """Puts in the list what to say when the bridge cannot keep a secret."""
    problems: list[str] = []
    try:
        yield problems
    except SealError:
        problems.append(UNSEALED)


# -- a sign-in between its password and its code -------------------------------------------------------------------


@dataclass(slots=True)
class Step:
    who: str
    mark: str
    source: str
    expires: float
    ahead: str = ""  # where the sign-in leads
    welcome: bool = False
    tries: int = 0
    #: What a sign-in from outside brings to the session once the code is right (`PersonSession.extra`, `.outside`).
    extra: tuple[str, ...] = ()
    outside: str = ""


class Steps:
    """The sign-ins that wait for a code. Bounded: past `most`, the oldest is forgotten."""

    def __init__(self, most: int = 1000) -> None:
        self._lock = threading.Lock()
        self._most = most
        self._steps: dict[str, Step] = {}

    def begin(
        self,
        who: str,
        mark: str,
        source: str,
        *,
        ahead: str = "",
        welcome: bool = False,
        extra: tuple[str, ...] = (),
        outside: str = "",
    ) -> str:
        token, now = secrets.token_urlsafe(32), time.monotonic()
        with self._lock:
            self._steps = {t: s for t, s in self._steps.items() if s.expires > now}
            while len(self._steps) >= self._most:
                del self._steps[next(iter(self._steps))]
            self._steps[token] = Step(
                who, mark, source, now + STEP_SECONDS, ahead, welcome, extra=tuple(extra), outside=outside
            )
        return token

    def get(self, token: str | None) -> Step | None:
        with self._lock:
            found = self._steps.get(token or "")
            if found is None or found.expires <= time.monotonic():
                self._steps.pop(token or "", None)
                return None
            return found

    def missed(self, token: str) -> bool:
        """Counts a wrong code; True when it was the last one this sign-in could try."""
        with self._lock:
            found = self._steps.get(token)
            if found is None:
                return True
            found.tries += 1
            if found.tries < STEP_TRIES:
                return False
            del self._steps[token]
            return True

    def end(self, token: str | None) -> None:
        with self._lock:
            self._steps.pop(token or "", None)


# -- a fresh check before a sensitive change --------------------------------------------------------------------------


@dataclass(slots=True)
class _Held:
    path: str
    fields: dict[str, str] = field(repr=False)  # may hold a password or a secret address: never written, never logged
    expires: float = 0.0


@dataclass(slots=True)
class Gate:
    """Of one session: when its person last proved who they are, and the forms that wait for them to do it again."""

    checked: float = field(default_factory=time.monotonic)
    held: dict[str, _Held] = field(default_factory=dict, repr=False)
    #: The secret being set up, until its first code is right.
    enrolling: str | None = field(default=None, repr=False)
    #: Until when a passkey may be added, once the check was made.
    adding: float = 0.0

    @property
    def fresh(self) -> bool:
        return time.monotonic() - self.checked < FRESH_SECONDS

    def hold(self, path: str, fields: dict[str, str]) -> str:
        """Keeps a form until the check is made; its name for the page that asks."""
        now = time.monotonic()
        self.held = {k: h for k, h in self.held.items() if h.expires > now}
        while len(self.held) >= 3:
            del self.held[next(iter(self.held))]
        name = secrets.token_urlsafe(12)
        self.held[name] = _Held(path, fields, now + STEP_SECONDS)
        return name

    def waiting(self, name: str, path: str) -> bool:
        found = self.held.get(name)
        return found is not None and found.path == path and found.expires > time.monotonic()

    def release(self, name: str) -> dict[str, str]:
        """The form, once, and the check that was just made counts from now."""
        self.checked = time.monotonic()
        return self.held.pop(name).fields


# -- who has to have one ----------------------------------------------------------------------------------------------


def due(plan: TwoFactor, kind: str) -> date | None:
    """From which day an ``operator`` or an ``account`` needs a second factor; None when they do not."""
    if plan.required == "everyone" or (plan.required == "operators" and kind == "operator"):
        return plan.starts or date.min
    return None


def must(plan: TwoFactor, kind: str, today: date | None = None) -> bool:
    """Whether that day has come."""
    starts = due(plan, kind)
    return starts is not None and starts <= (today or date.today())
