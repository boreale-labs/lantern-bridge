# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The accounts of the owner's main bridge, copied here so that their consoles may go on with this bridge when that one
is down.

The main bridge is a device somebody let in, like any console, that says once a minute who its accounts are (`note`:
`companions` is the other end). **Somebody here accepts it**; until then nothing is copied. What was accepted is in
``copied.json`` (0600, `schema` 1). There is one main bridge at most, and a bridge that copies its own accounts
elsewhere has none.

**What is copied** of an account: its name, its rights without `admin`, its age limit, and whether it is frozen. It
changes there and not here (`people` asks `holds`). No token, no password, no console comes: a console pairs here with
an invitation the main bridge asked for in its name (`invite`), and what is done to that console over there, revoked,
suspended or limited, is done here at the next word.

**Nothing is merged nor erased by itself.** An account of the same name that was here before is left alone, and listed
(`clashes`), until somebody says that it is the same person. One that is deleted over there is frozen here, and stays
until somebody deletes it: it may hold saves and messages. One that is made again over there under that name is another
account (`since`), listed like the others.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from math import inf
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lantern._base import JSONObject, JSONValue
from lantern.errors import LanternError
from lantern.models import RatingCap
from lantern.server.accounts import ACCOUNT_NAME, SCOPES, AccountError, ordered_scopes, utc

from lantern_bridge import people
from lantern_bridge.actions import Refused

if TYPE_CHECKING:
    from lantern.server.accounts import Device, User

    from lantern_bridge.accounts import BridgeAccounts
    from lantern_bridge.runtime import Runtime

log = logging.getLogger("lantern_bridge.companions")

FILE, SCHEMA = "copied.json", 1
#: The schema of what the two bridges say to each other.
TALK = 1
#: Seconds between two words of the main bridge, and while it waits to be accepted.
EVERY, SOON = 60.0, 10.0
#: Seconds without a word after which it is thought to be down, and after which one that waits is forgotten.
SILENT, FORGOTTEN = 3.5 * EVERY, 3600.0
MAX_WAITING = 8
MOST_ACCOUNTS = 20_000
#: The largest document of accounts.
MAX_SAID = 8 << 20
#: How long an invitation is good for: an hour at most (Lantern spec, L-26.2-1), less what the two clocks may differ by.
LIFETIME = timedelta(minutes=50)
_DEVICE = re.compile(r"[A-Za-z0-9_-]{1,64}")
#: The rights that may be copied. `admin` never is.
RIGHTS = frozenset(SCOPES) - {"admin"}

ONE_ALREADY = "The accounts of another bridge are copied here: stop that first."
ITSELF = "This bridge copies its own accounts to another one: it cannot take those of a third."
HERE, GONE = "here", "gone"
_KEPT = ("device", "uid", "name", "account", "state", "added", "number", "address", "accounts", "since", "consoles")


@dataclass(frozen=True, slots=True)
class Person:
    """An account, as the main bridge says it is."""

    name: str
    scopes: tuple[str, ...]
    frozen: bool
    cap: RatingCap | None
    created: str = ""  # over there; empty when it does not say


@dataclass(eq=False, slots=True)
class Main:
    """A bridge that would have its accounts copied here. Its state: `waiting`, `on` or `refused`."""

    device: str
    uid: str = ""
    name: str = ""
    account: str = ""  # the one it comes in with
    state: str = "waiting"
    added: float = 0.0
    number: int = 0  # how many restorations it comes from: a higher one took its place
    address: str = ""  # where its people reach it, when it says so
    accounts: dict[str, str] = field(default_factory=dict)  # those copied here, and whether they are over there still
    #: When each of them was made over there: one made again under its name is somebody else, until a person says so.
    since: dict[str, str] = field(default_factory=dict)
    #: The consoles invited in its name: the invitation -> the console `there`, and what was last done of it (`told`).
    consoles: dict[str, dict[str, str]] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)
    # not written down
    heard: float = -inf  # monotonic
    at: float | None = None  # the same, unix time
    count: int = 0  # the accounts it last named
    clashes: list[str] = field(default_factory=list)

    @property
    def quiet(self) -> bool:
        return time.monotonic() - self.heard > SILENT

    @property
    def gone(self) -> list[str]:
        """The accounts that were deleted over there, and stay here."""
        return sorted(name for name, state in self.accounts.items() if state == GONE and name not in self.clashes)

    def row(self) -> dict[str, Any]:
        return {**self.extra, **{k: getattr(self, k) for k in _KEPT}}


@dataclass(frozen=True, slots=True)
class Said:
    """What a bridge says of itself, and of its accounts."""

    uid: str
    name: str
    number: int
    address: str
    people: tuple[Person, ...]
    consoles: Mapping[str, JSONObject | None]  # those asked about: None for one that is no longer let in there


def cap_of(value: object) -> RatingCap | None:
    """An age limit; ValueError for one this version cannot read."""
    if value is None:
        return None
    try:
        return RatingCap.from_json(value)  # type: ignore[arg-type]
    except (LanternError, TypeError) as error:
        raise ValueError("an age limit cannot be read") from error


def _readable(word: JSONObject) -> bool:
    """Whether the age limit in what is said of a console is one this version can read."""
    try:
        cap_of(word.get("rating_cap"))
    except ValueError:
        return False
    return True


def read_said(document: object) -> Said | None:
    """The word of a bridge; None when it is not one this version understands. A single account that cannot be read
    makes the whole unreadable: to leave it out would freeze it here."""
    if not isinstance(document, dict) or document.get("schema") != TALK:
        return None

    def text(key: str, most: int) -> str:
        value = document.get(key)
        return value[:most] if isinstance(value, str) and value.isprintable() else ""

    uid, number, address = text("uid", 64), document.get("number"), text("address", 500)
    rows, consoles = document.get("accounts"), document.get("consoles", {})
    if not uid or not isinstance(number, int) or isinstance(number, bool) or not 0 <= number < 1 << 31:
        return None
    if not isinstance(rows, list) or len(rows) > MOST_ACCOUNTS or not isinstance(consoles, dict):
        return None
    found = []
    try:
        for row in rows:
            scopes = row["scopes"]
            if not isinstance(row["name"], str) or not ACCOUNT_NAME.match(row["name"]) or not isinstance(scopes, list):
                return None
            rights = ordered_scopes([s for s in scopes if s in RIGHTS])
            created = row.get("created")
            created = created[:40] if isinstance(created, str) and created.isprintable() else ""
            cap = cap_of(row.get("rating_cap"))
            found.append(Person(row["name"], tuple(rights), row.get("state") != "active", cap, created))
    except (KeyError, TypeError, ValueError):
        return None
    if len({p.name.lower() for p in found}) != len(found):
        return None
    asked = {k: v for k, v in consoles.items() if _DEVICE.fullmatch(k) and (v is None or isinstance(v, dict))}
    return Said(
        uid, text("name", 64), number, address if address.startswith("https://") else "", tuple(found), asked
    )  # fmt: skip


class Copied:
    """The main bridge, and those that ask to be. Shared by the settings' reloads; safe between threads."""

    def __init__(self, state_dir: Path) -> None:
        self.path = state_dir / FILE
        self._lock = threading.RLock()
        self._found: dict[str, Main] = {}
        self._document: dict[str, Any] = {}
        #: Why the file cannot be used (then nothing is copied), or None.
        self.locked: str | None = None
        #: Set by the application with the companions: accounts copied here are then changed here again.
        self.off = False
        self.runtime: Runtime | None = None
        self.lantern: Any = None
        self.accounts: BridgeAccounts | None = None
        self._born = time.monotonic()
        self._load()

    def configure(self, runtime: Runtime, lantern: Any, accounts: BridgeAccounts) -> None:
        with self._lock:
            self.runtime, self.lantern, self.accounts = runtime, lantern, accounts

    # -- the file ------------------------------------------------------------------------------------------------

    def _load(self) -> None:
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as error:
            self._lock_out(f"it cannot be read ({type(error).__name__})")
            return
        schema = document.get("schema") if isinstance(document, dict) else None
        rows = document.get("bridges") if isinstance(document, dict) else None
        if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1 or not isinstance(rows, list):
            self._lock_out("it is not a file of copied accounts")
            return
        if schema > SCHEMA:
            self._lock_out(f"it has schema {schema}, this version reads up to {SCHEMA}")
            return
        self._document = {k: v for k, v in document.items() if k not in ("schema", "bridges")}
        for row in rows:
            if not isinstance(row, dict) or not _DEVICE.fullmatch(str(row.get("device") or "")):
                continue
            one = Main(str(row["device"]), state="on" if row.get("state") == "on" else "refused")
            for key in ("uid", "name", "account", "address"):
                setattr(one, key, str(row.get(key) or ""))
            number, added, names, consoles = (row.get(k) for k in ("number", "added", "accounts", "consoles"))
            one.number = number if isinstance(number, int) and not isinstance(number, bool) else 0
            one.added = float(added) if isinstance(added, (int, float)) else 0.0
            if isinstance(names, dict):
                one.accounts = {str(k): GONE if v == GONE else HERE for k, v in names.items()}
            if isinstance(since := row.get("since"), dict):
                one.since = {str(k): str(v) for k, v in since.items() if k in one.accounts}
            if isinstance(consoles, dict):
                one.consoles = {
                    str(k): {str(x): str(y) for x, y in v.items()}
                    for k, v in consoles.items()
                    if isinstance(v, dict) and v.get("there")
                }
            one.extra = {k: v for k, v in row.items() if k not in _KEPT}
            self._found[one.device] = one

    def _lock_out(self, why: str) -> None:
        self.locked = why
        log.error("%s is left as it is: %s; no account is copied", self.path.name, why)

    def _save(self) -> None:
        """Writes those somebody decided on (`_lock` is held). Raises `OSError`."""
        if self.locked is not None:
            raise OSError(f"{self.path.name} is left as it is: {self.locked}")
        rows = [one.row() for one in self._found.values() if one.state != "waiting"]
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({**self._document, "schema": SCHEMA, "bridges": rows}, handle, indent=2, ensure_ascii=False)
            tmp.replace(self.path)
        finally:
            tmp.unlink(missing_ok=True)

    # -- which there are -----------------------------------------------------------------------------------------

    @property
    def main(self) -> Main | None:
        """The bridge whose accounts are copied here, None when there is none."""
        with self._lock:
            return next((m for m in self._found.values() if m.state == "on"), None)

    @property
    def silent(self) -> bool:
        """Whether the main bridge is not heard of, once this one has run long enough to know."""
        main = self.main
        return main is not None and main.quiet and time.monotonic() - self._born > SILENT

    def ids(self) -> list[str]:
        """The devices of the bridges that have their accounts copied here, or asked to."""
        with self._lock:
            return list(self._found)

    def waiting(self) -> list[Main]:
        if self.off:
            return []
        with self._lock:
            for one in [m for m in self._found.values() if m.state == "waiting"]:
                if time.monotonic() - one.heard > FORGOTTEN:
                    del self._found[one.device]
            return [m for m in self._found.values() if m.state == "waiting" and not m.quiet]

    def refused(self) -> list[Main]:
        with self._lock:
            return [m for m in self._found.values() if m.state == "refused"]

    def holds(self, name: str) -> str | None:
        """The name of the main bridge when this account is kept in step with it, and changes there alone."""
        main = None if self.off else self.main
        return (main.name or main.account) if main is not None and main.accounts.get(name) == HERE else None

    def there(self, device: Device | None) -> Main | None:
        """The main bridge, when this console came from it."""
        main = self.main
        return main if main is not None and device is not None and device.invitation in main.consoles else None

    # -- what somebody decides -----------------------------------------------------------------------------------

    def accept(self, device_id: str) -> Main | None:
        """Raises `Refused`, or `OSError`: nothing is changed."""
        with self._lock:
            one = self._found.get(device_id)
            if one is None:
                return None
            if (main := self.main) is not None and main is not one:
                raise Refused("conflict", ONE_ALREADY)
            if self.elsewhere:
                raise Refused("conflict", ITSELF)
            before = one.state, one.added
            one.state, one.added = "on", time.time()
            try:
                self._save()
            except OSError:
                one.state, one.added = before
                raise
            return one

    def refuse(self, device_id: str) -> Main | None:
        """Refuses a bridge, or stops copying its accounts: they stay, and are from now on changed here."""
        with self._lock:
            one = self._found.get(device_id)
            if one is None:
                return None
            before = one.state, one.accounts, one.since, one.consoles
            one.state, one.accounts, one.since, one.consoles, one.clashes = "refused", {}, {}, {}, []
            try:
                self._save()
            except OSError:
                one.state, one.accounts, one.since, one.consoles = before
                raise
            return one

    def forget(self, device_id: str) -> Main | None:
        """Forgets a bridge that was refused: it waits again when it comes back."""
        with self._lock:
            one = self._found.get(device_id)
            if one is None or one.state == "on":
                return None
            del self._found[device_id]
            self._save()
            return one

    def same(self, name: str) -> bool:
        """Says that the account of this name is the same person here and there: it follows the main bridge."""
        with self._lock:
            main = self.main
            if main is None or name not in main.clashes or not self._mergeable(name):
                return False
            before = dict(main.accounts), dict(main.since)
            main.accounts[name] = HERE
            main.since.pop(name, None)  # when it was made is learnt again at the next word
            try:
                self._save()
            except OSError:
                main.accounts, main.since = before
                raise
            main.clashes.remove(name)
            return True

    def deleted(self, name: str) -> None:
        """An account is deleted here."""
        with self._lock:
            touched = [m for m in self._found.values() if name in m.accounts]
            for one in touched:
                del one.accounts[name]
                one.since.pop(name, None)
            if touched:
                self._try_to_save()

    def _try_to_save(self) -> None:
        try:
            self._save()
        except OSError as error:
            log.error("%s cannot be written: %s", self.path.name, error)

    @property
    def elsewhere(self) -> bool:
        """Whether this bridge copies its own accounts to another one."""
        from lantern_bridge.config import LanternSource

        sources = self.runtime.config.sources if self.runtime is not None else ()
        return any(isinstance(s, LanternSource) and s.companion for s in sources)

    # -- what the main bridge says -------------------------------------------------------------------------------

    def note(self, device: Device, document: object, *, uid: str, name: str) -> JSONObject | None:
        """What a bridge says of its accounts, and the answer; None when it cannot be read."""
        said = read_said(document)
        if said is None or said.uid == uid or not _DEVICE.fullmatch(device.id):
            return None
        answer: JSONObject = {"schema": TALK, "name": name, "every": EVERY, "state": "refused"}
        with self._lock:
            if self.elsewhere:
                return {**answer, "state": "itself"}
            one = self._found.get(device.id)
            if one is None:
                waiting = [m for m in self._found.values() if m.state == "waiting"]
                if len(waiting) >= MAX_WAITING:
                    del self._found[min(waiting, key=lambda m: m.heard).device]
                if self.locked is not None:
                    return answer
                one = self._found[device.id] = Main(device.id, uid=said.uid)
                log.info("a bridge asks to have its accounts copied here: %s", said.name or device.device[:64])
            if one.state == "waiting":
                one.uid, one.number = said.uid, said.number
            elif one.uid != said.uid:  # another bridge with the access of the one that was accepted
                return answer
            if said.number < one.number:  # another machine took its place: it is the old one
                return {**answer, "state": "superseded"}
            before = json.dumps(one.row(), sort_keys=True)
            one.number, one.name, one.account = said.number, said.name or device.device[:64], device.user
            one.address, one.count = said.address, len(said.people)
            one.heard, one.at = time.monotonic(), time.time()
            answer["state"] = one.state
            if one.state == "waiting":
                return {**answer, "every": SOON}
            if one.state == "on":
                self._follow(one, said.people)
                self._follow_consoles(one, said.consoles)
                consoles: list[JSONValue] = [*sorted({c["there"] for c in one.consoles.values()})]
                answer |= {"clashes": [*one.clashes], "consoles": consoles}
            if json.dumps(one.row(), sort_keys=True) != before:
                self._try_to_save()
        return answer

    def _mergeable(self, name: str) -> bool:
        runtime, accounts = self.runtime, self.accounts
        user = accounts.user(name) if accounts is not None else None
        return (
            runtime is not None
            and user is not None
            and runtime.shares.of(name) is None
            and not (runtime.people is not None and runtime.people.roles_of(user))  # who runs this bridge stays its own
        )

    def mergeable(self, name: str) -> bool:
        """Whether the account in the way may be said to be the same person: its name is the same to the letter, it is
        not the one of a linked bridge and it holds no role here (the main bridge would decide for who runs this)."""
        return self._mergeable(name)

    def _follow(self, one: Main, named: Iterable[Person]) -> None:
        """Puts the copied accounts in step (`_lock` is held)."""
        accounts, runtime = self.accounts, self.runtime
        if accounts is None or runtime is None:
            return
        here = {u.name: u for u in accounts.users()}
        lower = {name.lower() for name in here}
        clashes, left, frozen = [], set(one.accounts), False
        for person in named:
            if not person.scopes:  # it only administers over there
                continue
            user = here.get(person.name)
            made = one.since.get(person.name)
            if user is not None and made and person.created and made != person.created:
                clashes.append(person.name)  # it was deleted and made again: ours is frozen, like one that is gone
                continue
            left.discard(person.name)
            if person.name not in one.accounts and person.name.lower() in lower:
                clashes.append(person.name)
                continue
            try:
                frozen |= self._put(accounts, runtime, one, person, user)
            except AccountError as error:
                log.warning("an account of %s could not be copied: %s", one.name, error.detail)
                continue
            one.accounts[person.name] = HERE
            if person.created:
                one.since[person.name] = person.created
        for name in left:
            user = here.get(name)
            if user is None:
                del one.accounts[name]
                one.since.pop(name, None)
                continue
            if one.accounts[name] == HERE:
                one.accounts[name] = GONE
                accounts.update_user(name, state="frozen")
                runtime.history.event("account_changed", name, "deleted on the main bridge", actor=one.name)
                frozen = True
        if clashes != one.clashes:
            log.info("%d account(s) of %s have the name of another one here", len(clashes), one.name)
        one.clashes = clashes
        if frozen and self.lantern is not None and self.lantern.hub is not None:
            self.lantern.hub.wake()  # the streams of a frozen account end now

    @staticmethod
    def _put(accounts: BridgeAccounts, runtime: Runtime, one: Main, person: Person, user: User | None) -> bool:
        """Makes an account, or puts it in step; whether it is frozen now and was not."""
        state = "frozen" if person.frozen else "active"
        if user is None:
            # held until its age limit is set: nothing gets in between
            accounts.create_user(person.name, person.scopes, "frozen")
            accounts.update_user(person.name, rating_cap=person.cap, state=state)
            runtime.history.event("account_added", person.name, "copied from the main bridge", actor=one.name)
            return False
        if (user.scopes, user.rating_cap, "frozen" if user.frozen else "active") == (person.scopes, person.cap, state):
            return False
        accounts.update_user(person.name, scopes=person.scopes, rating_cap=person.cap, state=state)
        runtime.history.event("account_changed", person.name, "as on the main bridge", actor=one.name)
        return person.frozen and not user.frozen

    def _follow_consoles(self, one: Main, said: Mapping[str, JSONObject | None]) -> None:
        """Does to the consoles invited for the main bridge what was done to them there (`_lock` is held)."""
        accounts, runtime = self.accounts, self.runtime
        if accounts is None or runtime is None or not one.consoles:
            return
        paired: dict[str, list[Device]] = {}
        for device in accounts.devices():
            if device.invitation in one.consoles:
                paired.setdefault(str(device.invitation), []).append(device)
        open_ones = {i.id for i in accounts.invitations()}
        newest = {c["there"]: ident for ident, c in one.consoles.items() if ident in paired}
        for ident, console in list(one.consoles.items()):
            there, devices = console["there"], paired.get(ident, [])
            over = there in said and said[there] is None
            if over or newest.get(there, ident) != ident:  # not let in there any more, or it paired again
                people.revoke_devices(self.lantern, runtime, [d.id for d in devices], actor=one.name)
                accounts.revoke_invitation(ident)
                del one.consoles[ident]
            elif not devices:
                if ident not in open_ones:
                    del one.consoles[ident]
            elif (word := said.get(there)) is not None:
                told = json.dumps(word, sort_keys=True)
                if told != (before := console.get("told")):
                    self._limit(accounts, runtime, one, devices, word, before=json.loads(before) if before else {})
                    console["told"] = told

    def _limit(
        self,
        accounts: BridgeAccounts,
        runtime: Runtime,
        one: Main,
        devices: Iterable[Device],
        word: JSONObject,
        *,
        before: JSONObject,
    ) -> None:
        """Limits the consoles as the main bridge says. One that was suspended here by somebody stays so: only what the
        word `before` held back is let go."""

        def left(device: Device, said: JSONObject) -> tuple[str, ...]:
            scopes = said.get("scopes")
            return tuple(s for s in device.scopes if not isinstance(scopes, list) or s in scopes)

        def holds(device: Device, said: JSONObject) -> bool:
            return said.get("suspended") is True or not left(device, said) or not _readable(said)

        if not _readable(word):
            log.warning("the age limit of a console of %s cannot be read: it is held back", one.name)
        for device in devices:
            held, kept = holds(device, word), left(device, word)
            cap = cap_of(word.get("rating_cap")) if _readable(word) else device.rating_cap
            if kept and (kept != device.scopes or cap != device.rating_cap):
                accounts.update_device(device.id, scopes=kept, rating_cap=cap)
                runtime.history.event("device_changed", device.user, device.device[:64], actor=one.name)
            if held or holds(device, before):
                people.suspend_devices(self.lantern, runtime, [device.id], held, actor=one.name)

    # -- an invitation for one of its consoles -------------------------------------------------------------------

    def invite(self, device: Device, document: object) -> JSONObject | None:
        """An invitation for one console of the main bridge; None when there is none to give. `ValueError` when the
        document cannot be read."""
        if not isinstance(document, dict) or document.get("schema") != TALK:
            raise ValueError("not an ask for an invitation")
        name, there, scopes = document.get("user"), document.get("device"), document.get("scopes")
        if not isinstance(name, str) or not isinstance(there, str) or not _DEVICE.fullmatch(there):
            raise ValueError("no account or no console is named")
        if not isinstance(scopes, list):
            raise ValueError("no right is named")
        cap = cap_of(document.get("rating_cap"))
        called = document.get("device_name")
        with self._lock:
            one, accounts, runtime = self._found.get(device.id), self.accounts, self.runtime
            if one is None or one.state != "on" or accounts is None or runtime is None:
                return None
            user = accounts.user(name) if one.accounts.get(name) == HERE else None
            if user is None or user.frozen:
                return None
            rights = tuple(s for s in user.scopes if s in scopes and s in RIGHTS)
            if not rights:
                return None
            open_ones = {i.id for i in accounts.invitations()}
            for ident in [i for i, c in one.consoles.items() if c["there"] == there and i in open_ones]:
                accounts.revoke_invitation(ident)
                del one.consoles[ident]
            note = called[:64] if isinstance(called, str) and called.isprintable() else None
            until = utc(datetime.now(UTC) + LIFETIME)
            made = accounts.create_invitation(name, rights, until, 1, rating_cap=cap, note=note)
            one.consoles[made.id] = {"there": there}
            try:
                self._save()
            except OSError:
                accounts.revoke_invitation(made.id)
                del one.consoles[made.id]
                raise
            runtime.history.event("account_changed", name, "invitation made", actor=one.name)
            return {"schema": TALK, "code": made.code, "expires": made.expires}
