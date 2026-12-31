# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The sealed copies other bridges leave here, so that one of them can go on from here when its machine dies.

A bridge that would leave its copies is a device somebody let in, like any console, that says so once a minute (`note`:
`standby` is the other end). **Somebody here accepts it**; until then it leaves nothing. What was accepted is in
``deposits.json`` (0600, `schema` 1), the copies are in ``deposits/<device>/``. They are sealed for a key this bridge
never has: it checks that each one arrived whole, and can say nothing of what is in it.

**One bridge at a time.** Each restoration of a bridge counts one more than the one before (`copies.Record`), and says
its number here. The highest one heard is the bridge (`holder`); one that comes with less, or with the same from
another machine, is told that its place was taken, and closes by itself. It may then ask to come back: the holder hears
it in its next answer, closes, and leaves a last copy, which the other takes (`last`).

**What is kept**: the `NEWEST` last copies, then one for each of the `DAYS` days before, and the newest accesses. Only
the device that left them may read them back, and only while it may come in here at all.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from math import inf
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lantern._base import JSONObject, JSONValue
from lantern.vocabulary import SHA256

from lantern_bridge import age
from lantern_bridge.sources.lantern import PIECE

if TYPE_CHECKING:
    from lantern.server.accounts import Device

log = logging.getLogger("lantern_bridge.deposits")

FILE, FOLDER = "deposits.json", "deposits"
SCHEMA = 1
#: The schema of what the two bridges say to each other.
TALK = 1
#: Seconds between two words of a bridge, and while somebody waits for something.
EVERY, SOON = 60.0, 10.0
#: Seconds without a word after which a bridge is thought to be down, and after which one that waits is forgotten.
SILENT, FORGOTTEN = 3.5 * EVERY, 3600.0
MAX_DEPOSITS, MAX_WAITING = 16, 8
NEWEST, DAYS = 3, 3
#: The largest copy taken.
MAX_COPY = 64 << 30
#: Seconds a wish to come back holds without being said again: the time to take a large copy, and to restore it.
BACK = 900.0
COPY, ACCESS = "copy", "access"
_NAME = re.compile(r"(copy|access)-(\d{1,12})-([0-9a-f]{64})\.age")
_DEVICE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_KEY = re.compile(r"age1[02-9ac-hj-np-z]{58}")


@dataclass(frozen=True, slots=True)
class Left:
    """A sealed file, as it lies here. `at`: when it was made, as its bridge says."""

    kind: str
    at: float
    sha256: str
    size: int
    path: Path


@dataclass(eq=False, slots=True)
class Deposit:
    """A bridge that leaves its copies here. Its state: `waiting`, `on` or `refused`."""

    device: str
    name: str = ""
    account: str = ""
    uid: str = ""
    state: str = "waiting"
    added: float = 0.0
    number: int = 0
    holder: str = ""  # which machine has the number
    key: str = ""  # the public half of the key its copies open with
    address: str = ""  # where its people reach it, when it says so
    extra: dict[str, Any] = field(default_factory=dict)
    # not written down
    heard: float = -inf  # its holder, monotonic
    at: float | None = None  # the same, unix time
    version: str = ""
    back: float = -inf  # when the one that was replaced last asked to come back
    last: str = ""  # the copy made for that, once it is whole here
    lock: threading.Lock = field(default_factory=threading.Lock)

    def row(self) -> dict[str, Any]:
        known = {k: getattr(self, k) for k in _KEPT}
        return {**self.extra, **known}

    @property
    def quiet(self) -> bool:
        return time.monotonic() - self.heard > SILENT

    @property
    def coming(self) -> bool:
        return time.monotonic() - self.back < BACK


_KEPT = ("device", "name", "account", "uid", "state", "added", "number", "holder", "key", "address")


@dataclass(frozen=True, slots=True)
class Said:
    """What a bridge says of itself."""

    uid: str
    holder: str
    number: int
    name: str
    key: str
    address: str
    version: str
    closed: bool
    back: bool


def read_said(document: object) -> Said | None:
    """The word of a bridge; None when it is not one this version understands."""
    if not isinstance(document, dict) or document.get("schema") != TALK:
        return None

    def text(key: str, most: int = 64) -> str:
        value = document.get(key)
        return value[:most] if isinstance(value, str) and value.isprintable() else ""

    uid, holder, number = text("uid"), text("machine"), document.get("number")
    address, key = text("address", 500), text("key", 100)
    if not uid or not holder or not isinstance(number, int) or isinstance(number, bool) or not 0 <= number < 1 << 31:
        return None
    return Said(
        uid,
        holder,
        number,
        text("name"),
        key if _KEY.fullmatch(key) else "",
        address if address.startswith("https://") else "",
        text("version"),
        document.get("closed") is True,
        document.get("back") is True,
    )


class Deposits:
    """The bridges that leave copies here. Shared by the settings' reloads; safe between threads."""

    def __init__(self, state_dir: Path) -> None:
        self.path, self.folder = state_dir / FILE, state_dir / FOLDER
        self._lock = threading.RLock()
        self._found: dict[str, Deposit] = {}
        self._document: dict[str, Any] = {}
        #: Why the file cannot be used (then nothing is taken), or None.
        self.locked: str | None = None
        #: Set by the application while the standby is off: no copy is taken, those kept stay.
        self.off = False
        #: A device as the accounts know it now, and whether its account is active; the application sets it.
        self.device: Callable[[str], Device | None] = lambda _id: None
        #: Bytes the disk must keep free; the application sets it from the settings.
        self.floor = 500 << 20
        #: Called when a higher number is heard: whoever stood in for that bridge here is done.
        self.raised: Callable[[Deposit], None] = lambda _deposit: None
        self._born = time.monotonic()
        self._load()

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
        rows = document.get("deposits") if isinstance(document, dict) else None
        if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1 or not isinstance(rows, list):
            self._lock_out("it is not a file of deposits")
            return
        if schema > SCHEMA:
            self._lock_out(f"it has schema {schema}, this version reads up to {SCHEMA}")
            return
        self._document = {k: v for k, v in document.items() if k not in ("schema", "deposits")}
        for row in rows:
            if not isinstance(row, dict) or not _DEVICE.fullmatch(str(row.get("device") or "")):
                continue
            number, added = row.get("number"), row.get("added")
            one = Deposit(str(row["device"]), state="on" if row.get("state") == "on" else "refused")
            for key in ("name", "account", "uid", "holder", "key", "address"):
                setattr(one, key, str(row.get(key) or ""))
            one.number = number if isinstance(number, int) and not isinstance(number, bool) else 0
            one.added = float(added) if isinstance(added, (int, float)) else 0.0
            one.extra = {k: v for k, v in row.items() if k not in _KEPT}
            self._found[one.device] = one

    def _lock_out(self, why: str) -> None:
        self.locked = why
        log.error("%s is left as it is: %s; no copy is taken", self.path.name, why)

    def _save(self) -> None:
        """Writes the deposits somebody decided on (`_lock` is held). Raises `OSError`."""
        if self.locked is not None:
            raise OSError(f"{self.path.name} is left as it is: {self.locked}")
        rows = [one.row() for one in self._found.values() if one.state != "waiting"]
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({**self._document, "schema": SCHEMA, "deposits": rows}, handle, indent=2, ensure_ascii=False)
            tmp.replace(self.path)
        finally:
            tmp.unlink(missing_ok=True)

    # -- which there are -----------------------------------------------------------------------------------------

    def _let_in(self, device_id: str) -> bool:
        found = self.device(device_id)
        return found is not None and not found.frozen

    def all(self) -> list[Deposit]:
        """The deposits, those that wait first. One whose device was taken away stays, with its copies: they may be all
        that is left of a bridge, and only a person erases them."""
        with self._lock:
            for one in [
                m for m in self._found.values() if m.state == "waiting" and time.monotonic() - m.heard > FORGOTTEN
            ]:
                del self._found[one.device]
            found = list(self._found.values())
        return sorted(found, key=lambda m: (m.state != "waiting", m.added, m.name))

    def ids(self) -> list[str]:
        """The devices of the bridges that leave their copies here, or asked to."""
        with self._lock:
            return list(self._found)

    def get(self, device_id: str) -> Deposit | None:
        with self._lock:
            return self._found.get(device_id)

    def waiting(self) -> list[Deposit]:
        if self.off:
            return []
        with self._lock:
            found = list(self._found.values())
        return [m for m in found if m.state == "waiting" and not m.quiet and self._let_in(m.device)]

    def silent(self) -> list[Deposit]:
        """Those that are not heard of, once this bridge has run long enough to know."""
        if self.off or time.monotonic() - self._born <= SILENT:
            return []
        with self._lock:
            return [m for m in self._found.values() if m.state == "on" and m.quiet]

    def set(self, device_id: str, state: str) -> Deposit | None:
        """Accepts a bridge (`on`) or refuses it, which erases its copies. Raises `OSError`: nothing is changed."""
        with self._lock:
            one = self._found.get(device_id)
            if one is None or (state == "on" and not self._let_in(device_id)):
                return None
            before = one.state, one.added
            one.state, one.added = state, one.added or time.time()
            try:
                self._save()
            except OSError:
                one.state, one.added = before
                raise
        if state == "refused":
            self._erase(one)
        return one

    def remove(self, device_id: str) -> Deposit | None:
        """Forgets a bridge, and erases its copies: it waits again when it comes back. Raises `OSError`."""
        with self._lock:
            one = self._found.pop(device_id, None)
            if one is None:
                return None
            try:
                self._save()
            except OSError:
                self._found[device_id] = one
                raise
        self._erase(one)
        return one

    def _erase(self, one: Deposit) -> None:
        with one.lock:
            shutil.rmtree(self.folder / one.device, ignore_errors=True)

    # -- what a bridge says, and is told -------------------------------------------------------------------------

    def note(self, device: Device, document: object, *, uid: str, name: str) -> JSONObject | None:
        """What a bridge says of itself, and the answer; None when it cannot be read."""
        said = read_said(document)
        if said is None or said.uid == uid or not _DEVICE.fullmatch(device.id):
            return None
        answer: JSONObject = {"schema": TALK, "name": name, "every": EVERY, "time": time.time(), "state": "refused"}
        raised = False
        with self._lock:
            one = self._found.get(device.id)
            if one is None:
                waiting = [m for m in self._found.values() if m.state == "waiting"]
                if len(waiting) >= MAX_WAITING:
                    del self._found[min(waiting, key=lambda m: m.heard).device]
                if self.locked is not None or len(self._found) >= MAX_DEPOSITS + MAX_WAITING:
                    return answer
                one = self._found[device.id] = Deposit(device.id, uid=said.uid)
                log.info("a bridge asks to leave its copies here: %s", said.name or device.device[:64])
            if one.state == "waiting":
                one.uid, one.number, one.holder = said.uid, said.number, said.holder
            elif one.uid != said.uid:  # another bridge with the access of the one that was accepted
                return answer
            if said.number < one.number or (said.number == one.number and said.holder != one.holder) or said.closed:
                state = "superseded" if said.holder != one.holder or said.number < one.number else one.state
                if state == "superseded" and one.state == "on":
                    if said.back and not one.coming:
                        log.info("%s asks to come back in its place", one.name)
                        one.last = ""
                    one.back = time.monotonic() if said.back else -inf
                    answer["every"] = SOON if said.back else EVERY
                return {**answer, **self._told(one), "state": state}
            before = one.row()
            raised = said.number > one.number
            if raised:
                one.back, one.last = -inf, ""
            one.number, one.holder = said.number, said.holder
            one.name, one.account = said.name or device.device[:64], device.user
            one.key, one.address = said.key or one.key, said.address or one.address
            one.heard, one.at, one.version = time.monotonic(), time.time(), said.version
            if one.state != "waiting" and one.row() != before:
                try:
                    self._save()
                except OSError as error:
                    log.error("%s cannot be written: %s", self.path.name, error)
            answer["state"] = one.state
            if one.state == "on":
                answer |= {**self._told(one), "back": one.coming}
            if one.state == "waiting" or one.coming:
                answer["every"] = SOON
        if raised:
            self.raised(one)
        return answer

    def _told(self, one: Deposit) -> JSONObject:
        copies: list[JSONObject] = [
            {"kind": c.kind, "sha256": c.sha256, "at": c.at, "size": c.size} for c in self.left(one)
        ]
        holder: JSONObject = {
            "number": one.number,
            "address": one.address,
            "bridge": one.name,
            "key": one.key,
            "heard": one.at,
        }
        return {**holder, "copies": list[JSONValue](copies), "last": one.last, "room": self.room()}

    def claim(self, device_id: str, number: int, holder: str) -> None:
        """This very machine starts the bridge again: what comes with less is the old one. Raises `OSError`."""
        with self._lock:
            one = self._found[device_id]
            before = one.number, one.holder
            one.number, one.holder = number, holder
            try:
                self._save()
            except OSError:
                one.number, one.holder = before
                raise
            one.heard, one.back, one.last = time.monotonic(), -inf, ""

    # -- the copies ----------------------------------------------------------------------------------------------

    def room(self) -> int:
        """How many bytes the disk still takes."""
        try:
            return max(0, shutil.disk_usage(self.path.parent).free - self.floor)
        except OSError:
            return 0

    def left(self, one: Deposit) -> list[Left]:
        """What lies here for a bridge, the newest first."""
        found = []
        try:
            for path in (self.folder / one.device).iterdir():
                if (named := _NAME.fullmatch(path.name)) is not None:
                    found.append(Left(named[1], float(named[2]), named[3], path.stat().st_size, path))
        except OSError:
            pass
        return sorted(found, key=lambda c: (-c.at, c.kind, c.sha256))

    def copies(self, one: Deposit) -> list[Left]:
        return [c for c in self.left(one) if c.kind == COPY]

    def take(
        self,
        one: Deposit,
        sha256: str,
        offset: int,
        data: bytes,
        *,
        kind: str,
        size: int,
        at: float,
        last: bool = False,
    ) -> JSONObject:
        """A piece of a copy. The answer says how much of it is here (`have`), and `done` once it is whole; `why` says
        that it is not taken."""
        folder = self.folder / one.device
        partial = folder / f".{sha256}.partial"
        with one.lock:
            if any(c.sha256 == sha256 for c in self.left(one)):
                one.last = sha256 if last and kind == COPY else one.last
                return {"have": size, "done": True}
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            have = partial.stat().st_size if partial.exists() else 0
            if offset != have:
                return {"have": have, "done": False}
            if have == 0:
                for other in folder.glob(".*.partial"):  # one that was given up
                    other.unlink(missing_ok=True)
            if size > MAX_COPY or size - have > self.room():
                return {"have": have, "done": False, "why": "full"}
            if have + len(data) > size:
                partial.unlink(missing_ok=True)
                return {"have": 0, "done": False, "why": "damaged"}
            fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "ab") as out:
                out.write(data)
            have += len(data)
            if have < size:
                return {"have": have, "done": False}
            with partial.open("rb") as file:
                sealed = file.read(len(age.INTRO)) == age.INTRO
                file.seek(0)
                whole = sealed and hashlib.file_digest(file, "sha256").hexdigest() == sha256
            if not whole:
                partial.unlink(missing_ok=True)
                return {"have": 0, "done": False, "why": "damaged"}
            made = int(min(max(at, 0.0), time.time() + 60))
            os.replace(partial, folder / f"{kind}-{made}-{sha256}.age")
            if kind == COPY and last:
                one.last = sha256
            self._thin(one)
            log.debug("a sealed copy of %s arrived: %d bytes", one.name, size)
            return {"have": size, "done": True}

    def _thin(self, one: Deposit) -> None:
        found = self.left(one)
        going = [c for c in found if c.kind == ACCESS][1:]
        copies = [c for c in found if c.kind == COPY]
        days = {int(c.at // 86400) for c in copies[:NEWEST]}
        kept = 0
        for copy in copies[NEWEST:]:
            day = int(copy.at // 86400)
            if day in days or kept >= DAYS or copy.sha256 == one.last:
                if copy.sha256 != one.last:
                    going.append(copy)
                continue
            days.add(day)
            kept += 1
        for copy in going:
            copy.path.unlink(missing_ok=True)

    def piece(self, one: Deposit, sha256: str, offset: int) -> bytes | None:
        """The next bytes of a copy; None when it is not here."""
        found = next((c for c in self.left(one) if c.sha256 == sha256), None)
        if found is None:
            return None
        try:
            with found.path.open("rb") as file:
                file.seek(offset)
                return file.read(PIECE)
        except OSError:
            return None


def is_hash(text: str) -> bool:
    return SHA256.match(text) is not None
