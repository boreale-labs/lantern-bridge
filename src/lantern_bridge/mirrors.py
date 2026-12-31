# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The mirrors of this bridge: other machines that hold copies of what is asked for the most here, and to which it sends
its consoles.

A mirror is a device somebody let in here, like any console, that says it would serve as one (`note`, once a minute:
`mirroring` is the other end). **Somebody here accepts it, at the address it gives**; until then it is given no list and
named to nobody, and a new address waits again. What was accepted is in ``mirrors.json`` (0600, `schema` 1); what a
mirror holds, and how busy it is, is only what it said last.

**What it is given** (`wanted`): the games that are hot, which is what this machine has at hand and its consoles ask
for: pinned games, updates many are expected to take, and what was taken lately. Never a game that would have to be read
at a shop for that, nor one its account may not see. What it holds already stays on the list while there is room.

**Whom it is named to** (`sources`, SPEC.md § 19.7): in the answer to a console that asks for a grant, among the mirrors
that hold the file, were heard of less than `SILENT` seconds ago, and that this bridge reached itself at their address
(`probe`): first those of the console's own network, then the others, then those that can take no more. Between mirrors
that would do as well, each gets consoles by what its line has left: what it says it can send, less what it says it is
sending, less what the consoles sent there since will take. A console of the bridge's own network is not sent far away,
unless somebody said that a named network takes its games at a given mirror (`Mirror.places`): it is then sent there and
nowhere else. The bridge goes on serving every file itself.

**Whom a pass names** (`takers`, SPEC.md § 27.1): the mirrors that take passes (`passes`), for the days this bridge does
not answer: at an https address, and asking for what was withdrawn (`asked`). A console of the bridge's own network is
then told of those further away too, after its own: nobody else is left to give it a game.

**Whether it works** is seen from here: every few minutes a piece taken at random in a file it holds is compared with
the same piece of this machine's own. `STEADY` failures in a row and nobody is sent there any more, `STEADY` successes
and they are again. One that gives something else than the file is left out until somebody decides: the consoles check
what they get and would refuse it, but each would lose its time there.

A device that is revoked, or suspended, is a mirror no more from the next question on; its copies go when it hears it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import random
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from math import inf, log2
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx
from lantern._base import JSONObject, JSONValue
from lantern._generated.models import GrantSource
from lantern.digest import digest_sha256
from lantern.grants import is_private, mirror_ok
from lantern.offline import MIRRORS_LIMIT, OfflineSource
from lantern.server.files import FileRef
from lantern.server.offline import MirrorQuery
from lantern.server.sources import SourceQuery
from lantern.vocabulary import SHA256

from lantern_bridge.config import MBPS
from lantern_bridge.game_cache import fading
from lantern_bridge.mirroring import EVERY, MOST, SOON, TALK, mark
from lantern_bridge.network import Names, network_of
from lantern_bridge.pacing import renamed
from lantern_bridge.sources.certificates import Door, Guard
from lantern_bridge.sources.tinfoil import UpstreamError

if TYPE_CHECKING:
    from lantern.server.accounts import Device

    from lantern_bridge.runtime import Runtime

log = logging.getLogger("lantern_bridge.mirrors")

FILE = "mirrors.json"
SCHEMA = 1
#: Seconds without a word after which a mirror is not named any more, and after which one that waits is forgotten.
SILENT, FORGOTTEN = 3.5 * EVERY, 3600.0
#: The most mirrors kept, and the most that may wait for somebody to look at them.
MAX_MIRRORS, MAX_WAITING = 32, 16
#: Seconds between two looks at the address of a mirror that answers there, and of one that does not.
LOOK, LOOK_AGAIN = 300.0, 60.0
#: Looks in a row that change what is thought of a mirror, and the seconds between them while they may.
STEADY, SURE = 3, 15.0
#: Bytes compared at each look, and the most mirrors looked at together.
PIECE, TOGETHER = 256 << 10, 8
#: Bytes a second a console is expected to take when its usual speed is not known: a Switch on a good Wi-Fi.
PACE = 10_000_000
#: Seconds a console counts as sent to a mirror, and those before what the mirror says of its line holds it.
SENT_THERE, STARTS = 900.0, 10.0
#: What is left of a mirror's line, by how busy it says it is, when it does not say more.
LEFT = {"low": 0.75, "medium": 0.35, "high": 0.1}
#: Why no console is sent to a mirror that should have some.
SILENCE, UNREACHED, WRONG = "silent", "unreached", "wrong"
WHY = {
    SILENCE: "it says nothing any more",
    UNREACHED: "this bridge does not get a file at its address",
    WRONG: "it gave something else than a file it says it holds",
}
#: The compressed formats: a console that installed one cannot give the same bytes to another.
PACKED = ("nsz", "xcz")
#: What is asked for less than that is not hot: a console three weeks ago, or none.
HOT = 0.5
PINNED = 1e6
#: Seconds without asking for what was withdrawn, while it still speaks, after which a mirror takes no pass any more.
NO_LIST = 600.0
#: Seconds the count of the games no mirror has is kept.
COUNTED = 10.0
#: Seconds what the accounts say of a device is taken as it is.
FRESH = 5.0


@dataclass(eq=False, slots=True)
class Mirror:
    """A machine that says it is a mirror. Its state: `waiting`, `on`, `paused` or `refused`."""

    device: str
    name: str = ""
    account: str = ""
    state: str = "waiting"
    url: str = ""  # accepted, or to be
    spki: str | None = None
    added: float = 0.0
    places: tuple[str, ...] = ()  # the named networks whose consoles are sent there, and nowhere else
    mbps: int = 0  # what somebody here says its line can send; 0: what it says itself
    wrong: bool = False  # it gave something else than a file: nobody is sent there until somebody decides
    down: str = ""  # the trouble that was told of (a key of `WHY`)
    since: float | None = None  # since when (unix time)
    extra: dict[str, Any] = field(default_factory=dict)
    listens: bool = False  # it asks for what was withdrawn: it takes the passes
    # said by it, never written down
    heard: float = -inf  # monotonic
    asked: float = -inf  # when it last asked for what was withdrawn (monotonic)
    asked_at: float | None = None  # likewise, since this bridge started (unix time)
    at: float | None = None  # unix time
    address: str = ""
    version: str = ""
    load: str = "medium"
    capacity: int = 0  # bytes a second its line can send; 0: it does not know
    rate: int | None = None  # bytes a second it sends now; None: it does not say
    room: int = 0
    size: int = 0
    sending: int = 0
    trouble: str = ""
    moved: str = ""  # another address than the one accepted
    held: frozenset[str] = frozenset()
    known: str = ""  # the mark of `held`; empty before it was said
    # seen by the bridge
    reached: bool | None = None
    looked: float = -inf
    proved: bool = False  # it was reached once at this address
    hits: int = 0  # looks in a row that went well, or did not
    misses: int = 0
    checked: float | None = None  # unix time of the last look
    took: float = 0.0  # seconds it then needed to begin
    emptying: bool = False  # it is being told to erase its copies, and to take them again
    # the consoles sent there: when, and the bytes a second each should take; and those its `rate` does not count yet
    named: dict[str, tuple[float, float]] = field(default_factory=dict)
    booked: float = 0.0

    def row(self) -> dict[str, Any]:
        row = {**self.extra, "device": self.device, "name": self.name, "account": self.account, "state": self.state}
        row |= {"url": self.url, "spki": self.spki, "added": self.added, "places": list(self.places)}
        row |= {"mbps": self.mbps, "wrong": self.wrong, "down": self.down, "since": self.since}
        return {**row, "listens": self.listens}

    @property
    def takes_passes(self) -> bool:
        """Whether a console finds its games there with a pass, for all that is known here."""
        return self.listens and self.url.startswith("https:") and self.heard - self.asked < NO_LIST

    @property
    def quiet(self) -> bool:
        return time.monotonic() - self.heard > SILENT

    @property
    def standing(self) -> str:
        """For the pages: `waiting`, `moved`, `paused`, `refused`, `wrong`, `quiet`, `unreached`, or `on`."""
        if self.state != "on":
            return self.state
        if self.moved or self.wrong:
            return "moved" if self.moved else "wrong"
        return "quiet" if self.quiet else "unreached" if self.reached is False else "on"

    @property
    def ill(self) -> str:
        """Why nobody is sent there though somebody accepted it (a key of `WHY`); empty when all is well, or when it is
        not known yet. What was told of holds until it is reached again."""
        found = {"wrong": WRONG, "quiet": SILENCE, "unreached": UNREACHED}.get(self.standing, "")
        return found or (self.down if self.standing == "on" and not self.reached else "")

    @property
    def most(self) -> int:
        """Bytes a second its line can send, as far as anybody said; 0: nobody did."""
        return self.mbps * MBPS or self.capacity

    @property
    def taking(self) -> int:
        """The consoles sent there in the last quarter of an hour."""
        now = time.monotonic()
        return sum(1 for at, _ in list(self.named.values()) if now - at < SENT_THERE)

    @property
    def sends(self) -> float:
        """Bytes a second it sends now, by its own word."""
        return self.rate if self.rate is not None else self.most * (1 - LEFT[self.load])

    def left(self, who: str) -> float | None:
        """Bytes a second it could give this console; None when what its line can do is not known. What the console
        takes there already is its own."""
        if not self.most:
            return None
        return self.most - self.sends - self.booked + self.named.get(who, (0.0, 0.0))[1]

    def full(self, who: str) -> bool:
        """Whether it can take no more: a console it serves already does not make it full for itself."""
        left = self.left(who)
        return (left is not None and left <= 0) or (self.load == "high" and who not in self.named)

    def send(self, who: str, pace: float) -> None:
        """A console was just told to go there first."""
        if who not in self.named:
            self.booked += pace
        self.named[who] = time.monotonic(), pace

    def count(self) -> None:
        """It just said what it sends: only the consoles that have hardly begun are not in it."""
        now = time.monotonic()
        self.named = {who: one for who, one in self.named.items() if now - one[0] < SENT_THERE}
        self.booked = sum(pace for at, pace in self.named.values() if now - at < STARTS)

    def afresh(self) -> None:
        """Nothing is known of it at this address."""
        self.reached, self.proved, self.looked, self.hits, self.misses = None, False, -inf, 0, 0


@dataclass(frozen=True, slots=True)
class Said:
    """What a mirror says of itself."""

    url: str
    spki: str | None
    version: str
    load: str
    room: int
    size: int
    sending: int
    trouble: str
    edition: str
    mark: str
    held: frozenset[str] | None
    capacity: int = 0
    rate: int | None = None


def read_said(document: object) -> Said | None:
    """The document of a mirror; None when it is not one this version understands."""
    if not isinstance(document, dict) or document.get("schema") != TALK:
        return None
    url, spki, held = document.get("url"), document.get("spki"), document.get("held")
    if not isinstance(url, str) or len(url) > 500 or not mirror_ok(url) or any(c in url for c in "?#"):
        return None

    def count(key: str) -> int:
        value = document.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 1 << 60 else 0

    def text(key: str, most: int = 64) -> str:
        value = document.get(key)
        return value[:most] if isinstance(value, str) and value.isprintable() else ""

    load = text("load")
    return Said(
        url=url.rstrip("/"),
        spki=spki if url.startswith("https:") and isinstance(spki, str) and SHA256.match(spki) else None,
        version=text("version"),
        load=load if load in ("low", "medium", "high") else "medium",
        room=count("room"),
        size=count("size"),
        sending=count("sending"),
        trouble=text("trouble"),
        edition=text("edition"),
        mark=text("mark"),
        held=frozenset(s for s in held[:MOST] if isinstance(s, str) and SHA256.match(s))
        if isinstance(held, list)
        else None,
        capacity=count("capacity"),
        rate=count("rate") if "rate" in document else None,
    )


@dataclass(frozen=True, slots=True)
class Coverage:
    """What is left of the library while this bridge is down."""

    games: int  # that are hashed
    alone: frozenset[str] = frozenset()  # the title ids of those no mirror has
    size: int = 0  # bytes of these
    files: int = 0  # of the library
    packed: int = 0  # those that are compressed


def shared[S: (GrantSource, OfflineSource)](found: Iterable[tuple[S, float]], who: str) -> list[S]:
    """These in an order of this console's own, that gives each the first place as often as its weight says: with 300
    and 100, three consoles in four. A console that asks again finds the same order while the weights hold."""

    def rank(one: tuple[S, float]) -> float:
        mixed = hashlib.sha256(f"{who}\n{one[0].url}".encode()).digest()
        return -math.log((int.from_bytes(mixed[:8]) + 1) / (2**64 + 1)) / max(one[1], 1.0)

    return [source for source, _ in sorted(found, key=rank)]


def read_file(ref: FileRef, first: int, length: int) -> Iterable[bytes]:
    """Bytes of a file of the library. Raises `OSError` or `UpstreamError`."""
    if ref.read is not None:
        yield from ref.read(first, length)
        return
    with Path(ref.path).open("rb") as handle:
        handle.seek(first)
        while length and (data := handle.read(min(1 << 20, length))):
            length -= len(data)
            yield data


class Mirrors:
    """The mirrors, and what each holds. Shared by the settings' reloads; safe between threads."""

    def __init__(self, state_dir: Path) -> None:
        self.path = state_dir / FILE
        self._lock = threading.RLock()
        self._found: dict[str, Mirror] = {}
        self._document: dict[str, Any] = {}
        #: Why the file cannot be used (then there is no mirror, and none can be accepted), or None.
        self.locked: str | None = None
        #: Set by the application while the service is off: no console is sent to any, and none is heard.
        self.off = False
        self._devices: dict[str, tuple[float, Device | None]] = {}
        #: A device as the accounts know it now, and whether its account is active; the application sets it.
        self.device: Callable[[str], Device | None] = lambda _id: None
        self.runtime: Runtime | None = None
        #: Makes the grant with which a mirror is looked at (its hash, its size); None: no grant can be made.
        self.grant: Callable[[str, int], str] | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._counted: tuple[float, Coverage] | None = None
        self._load()

    # -- the file ----------------------------------------------------------------------------------------------

    def _load(self) -> None:
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as error:
            self._lock_out(f"it cannot be read ({type(error).__name__})")
            return
        schema = document.get("schema") if isinstance(document, dict) else None
        rows = document.get("mirrors") if isinstance(document, dict) else None
        if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1 or not isinstance(rows, list):
            self._lock_out("it is not a file of mirrors")
            return
        if schema > SCHEMA:
            self._lock_out(f"it has schema {schema}, this version reads up to {SCHEMA}")
            return
        self._document = {k: v for k, v in document.items() if k not in ("schema", "mirrors")}
        known = set(Mirror("").row())
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("device"), str) or not mirror_ok(row.get("url")):
                continue
            spki, added, places, mbps = row.get("spki"), row.get("added"), row.get("places"), row.get("mbps")
            down, since = str(row.get("down") or ""), row.get("since")
            now = time.monotonic()  # it has as long as any other to say something before it is silent
            self._found[row["device"]] = Mirror(
                row["device"],
                str(row.get("name") or ""),
                str(row.get("account") or ""),
                state if (state := row.get("state")) in ("on", "paused") else "refused",
                str(row["url"]),
                spki if isinstance(spki, str) else None,
                float(added) if isinstance(added, (int, float)) else 0.0,
                tuple(p for p in places if isinstance(p, str)) if isinstance(places, list) else (),
                mbps if isinstance(mbps, int) and not isinstance(mbps, bool) and mbps > 0 else 0,
                row.get("wrong") is True,
                down if down in WHY else "",
                float(since) if isinstance(since, (int, float)) else None,
                {k: v for k, v in row.items() if k not in known},
                listens=row.get("listens") is True,
                heard=now,
                asked=now,
            )

    def _lock_out(self, why: str) -> None:
        self.locked = why
        log.error("%s is left as it is: %s; no mirror is used", self.path.name, why)

    def _save(self) -> None:
        """Writes the mirrors somebody decided on (`_lock` is held). Raises `OSError`."""
        if self.locked is not None:
            raise OSError(f"{self.path.name} is left as it is: {self.locked}")
        rows = [m.row() for m in self._found.values() if m.state != "waiting"]
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({**self._document, "schema": SCHEMA, "mirrors": rows}, handle, indent=2, ensure_ascii=False)
            tmp.replace(self.path)
        finally:
            tmp.unlink(missing_ok=True)

    # -- which there are -----------------------------------------------------------------------------------------

    def _let_in(self, device_id: str) -> bool:
        """Whether this device may still come in here."""
        now = time.monotonic()
        with self._lock:
            known = self._devices.get(device_id)
        if known is None or now - known[0] >= FRESH:
            known = now, self.device(device_id)
            with self._lock:
                self._devices[device_id] = known
        return known[1] is not None and not known[1].frozen

    def all(self) -> list[Mirror]:
        """The mirrors, those that wait first; without the devices that were taken away, which leave the file too."""
        with self._lock:
            found = list(self._found.values())
        self._devices.clear()
        gone = [m for m in found if self.device(m.device) is None]
        gone += [m for m in found if m.state == "waiting" and time.monotonic() - m.heard > FORGOTTEN]
        if gone:
            with self._lock:
                for one in gone:
                    self._found.pop(one.device, None)
                try:
                    if any(m.state != "waiting" for m in gone):
                        self._save()
                except OSError as error:
                    log.error("%s cannot be written: %s", self.path.name, error)
        return sorted((m for m in found if m not in gone), key=lambda m: (m.state != "waiting", m.added, m.name))

    def ids(self) -> list[str]:
        """The devices that are mirrors, or asked to be one, whatever became of it."""
        with self._lock:
            return list(self._found)

    def any(self) -> bool:
        """Whether there is a mirror to send consoles to."""
        if self.off:
            return False
        with self._lock:
            on = [m.device for m in self._found.values() if m.state == "on"]
        return any(map(self._let_in, on))

    def waiting(self) -> list[Mirror]:
        """Those somebody has to look at: a new one, or one whose address changed."""
        if self.off:
            return []
        with self._lock:
            found = list(self._found.values())
        return [m for m in found if (m.state == "waiting" or m.moved) and not m.quiet and self._let_in(m.device)]

    def accepted(self) -> list[Mirror]:
        """Those somebody accepted, paused or not, in the order they were: what follows them asks often, and nothing of
        the disk is read for it."""
        if self.off:
            return []
        with self._lock:
            found = [m for m in self._found.values() if m.state in ("on", "paused")]
        return sorted((m for m in found if self._let_in(m.device)), key=lambda m: (m.added, m.name))

    def is_on(self, device_id: str | None) -> bool:
        if self.off:
            return False
        with self._lock:
            one = self._found.get(device_id or "")
        return one is not None and one.state in ("on", "paused") and self._let_in(one.device)

    def set(self, device_id: str, state: str) -> Mirror | None:
        """Accepts a mirror (`on`), at the address it gives now; pauses it, or refuses it. None: it is not known.
        Raises `OSError` when that cannot be written: nothing is changed then."""
        with self._lock:
            one = self._found.get(device_id)
            if one is None or not self._let_in(device_id):
                return None
            before = one.state, one.url, one.added, one.moved, one.wrong, one.places
            if state == "on" and one.moved:
                one.url, one.moved = one.moved, ""
                one.afresh()
            if state == "refused":  # its copies go: whatever was wrong goes with them
                one.wrong, one.places = False, ()
                one.afresh()
            one.state, one.added = state, one.added or time.time()
            try:
                self._save()
            except OSError:
                one.state, one.url, one.added, one.moved, one.wrong, one.places = before
                raise
            if state == "refused":
                one.held, one.known = frozenset(), ""
            return one

    def plan(self, device_id: str, places: Iterable[str], mbps: int) -> Mirror | None:
        """Says which networks take their games there and nowhere else, and what its line can send (0: its own word).
        None: it is not known. Raises `OSError`."""
        with self._lock:
            one = self._found.get(device_id)
            if one is None or one.state not in ("on", "paused"):
                return None
            before = one.places, one.mbps
            one.places, one.mbps = tuple(sorted(set(places))), max(0, mbps)
            try:
                self._save()
            except OSError:
                one.places, one.mbps = before
                raise
            return one

    def rename(self, before: Mapping[str, str], after: Mapping[str, str]) -> None:
        """The networks have other names: what was said of one follows its ranges."""
        with self._lock:
            found = {m.device: tuple(sorted(renamed(dict.fromkeys(m.places, 1), before, after))) for m in self.placed()}
            if not any(self._found[device].places != places for device, places in found.items()):
                return
            for device, places in found.items():
                self._found[device].places = places
            self._write_down()

    def placed(self) -> list[Mirror]:
        """Those some networks are sent to."""
        with self._lock:
            return [m for m in self._found.values() if m.places]

    def again(self, device_id: str) -> Mirror | None:
        """Has a mirror erase its copies and take them again. Nobody is sent there until it has some, nor, when it gave
        something wrong, before it erased them. None: it is not known."""
        with self._lock:
            one = self._found.get(device_id)
            if one is None or one.state not in ("on", "paused"):
                return None
            one.emptying, one.held, one.known = True, frozenset(), ""
            return one

    def _write_down(self) -> None:
        """Writes what the bridge found by itself (`_lock` is held): lost at the next restart when it cannot be."""
        try:
            self._save()
        except OSError as error:
            log.error("%s cannot be written: %s", self.path.name, error)

    def remove(self, device_id: str) -> Mirror | None:
        """Forgets a mirror: it waits again when it comes back. Raises `OSError`."""
        with self._lock:
            one = self._found.pop(device_id, None)
            if one is None:
                return None
            try:
                self._save()
            except OSError:
                self._found[device_id] = one
                raise
            return one

    # -- what a mirror says, and is told ----------------------------------------------------------------------------

    def note(
        self, device: Device, address: str, document: object, *, uid: str, key: str, hidden: Callable[[str, str], bool]
    ) -> JSONObject | None:
        """What a mirror says of itself, and the answer; None when it cannot be read."""
        said = read_said(document)
        if said is None:
            return None
        answer: JSONObject = {"schema": TALK, "uid": uid, "key": key, "every": EVERY, "time": time.time()}
        with self._lock:
            one = self._found.get(device.id)
            if one is None:
                waiting = [m for m in self._found.values() if m.state == "waiting"]
                if len(waiting) >= MAX_WAITING:
                    oldest = min(waiting, key=lambda m: m.heard)
                    del self._found[oldest.device]
                if self.locked is not None or len(self._found) >= MAX_MIRRORS + MAX_WAITING:
                    return {**answer, "state": "refused"}
                one = self._found[device.id] = Mirror(device.id, url=said.url, spki=said.spki)
                log.info("a mirror waits to be accepted: %s", device.device[:64])
            one.name, one.account = device.device[:64], device.user
            one.heard, one.at, one.address = time.monotonic(), time.time(), address
            one.version, one.load, one.room, one.size = said.version, said.load, said.room, said.size
            one.sending, one.trouble = said.sending, said.trouble
            one.capacity, one.rate = said.capacity, said.rate
            one.count()
            if one.state == "waiting":
                one.url, one.spki = said.url, said.spki
            else:
                one.moved = said.url if said.url != one.url else ""
                if not one.moved and one.spki != said.spki:  # its certificate was renewed: it says so itself, signed
                    one.spki, one.looked = said.spki, -inf
                    self._write_down()
            if one.state in ("waiting", "refused"):
                return {**answer, "state": one.state, "every": SOON if one.state == "waiting" else EVERY}
            if one.emptying:
                if said.mark != mark(()):
                    return {**answer, "state": one.state, "edition": "none", "wanted": []}
                one.emptying = False
                one.afresh()
                if one.wrong:
                    one.wrong = False
                    self._write_down()
            if said.held is not None:
                one.held, one.known = said.held, mark(said.held)
            answer["again"] = one.known != said.mark
            answer["state"] = one.state
            held = one.held
        if self.runtime is None or not self.runtime.listed:  # just started: its games are not known yet, none is gone
            return {**answer, "edition": said.edition, "every": SOON}
        rows = self.wanted(held, said.room, hidden)
        edition = hashlib.sha256(
            json.dumps([[r["sha256"], r["file"], round(log2(1 + float(str(r["worth"]))))] for r in rows]).encode()
        ).hexdigest()[:32]
        answer["edition"] = edition
        if edition != said.edition:
            answer["wanted"] = list[JSONValue](rows)
        return answer

    def listened(self, device_id: str | None) -> None:
        """A device asked for what was withdrawn: when it is a mirror, it takes the passes."""
        with self._lock:
            one = self._found.get(device_id or "")
            if one is None:
                return
            one.asked, one.asked_at = time.monotonic(), time.time()
            if not one.listens and one.state != "waiting":
                one.listens = True
                log.info("mirror %s: it takes the passes of the consoles", one.name)
                self._write_down()

    def wanted(self, held: Iterable[str], room: int, hidden: Callable[[str, str], bool]) -> list[JSONObject]:
        """The files a mirror is to hold: the hot ones this machine has at hand, the most wanted first, as many as it
        has room for."""
        runtime = self.runtime
        cache = runtime.cache if runtime is not None else None
        if runtime is None or cache is None:
            return []
        projection, has = runtime.projection, frozenset(held)
        pinned, late = set(runtime.keeper.pins.all()), runtime.keeper.late()
        newest: dict[str, int] = {}
        apps = projection.library.apps()
        for app in apps:
            newest[app.app_id] = max(app.version_code, newest.get(app.app_id, 0))
        now = time.time()
        found: list[tuple[float, bool, JSONObject]] = []
        for app in apps:
            if hidden(app.platform, app.title_id):
                continue
            there = app.sha256 in has
            if not there and app.sha256 in projection.far and not cache.whole(app.sha256):
                continue  # it is not at hand: reading it at a shop is for the consoles that ask
            worth = PINNED if app.title_id in pinned else cache.score(app.sha256)
            if app.type == "update" and app.version_code == newest[app.app_id] and (many := late.get(app.title_id)):
                came = runtime.history.arrival(app.app_id, app.version_code)
                worth = max(worth, many * fading(now - came) if came is not None else 0.0)
            worth = min(PINNED, worth)
            if worth >= HOT or there:
                row: JSONObject = {"sha256": app.sha256, "size": app.size, "file": app.file, "name": app.name or ""}
                found.append((worth, there, {**row, "worth": round(worth, 2)}))
        found.sort(key=lambda one: (-round(one[0], 1), not one[1], str(one[2]["sha256"])))
        out: list[JSONObject] = []
        for _, _, row in found:
            size = int(str(row["size"]))
            if size <= room and len(out) < MOST:
                room -= size
                out.append(row)
        return out

    def gives(self, sha256: str) -> bool:
        """Whether a copy of this file may be read here now: it is at hand."""
        runtime = self.runtime
        if runtime is None or runtime.cache is None:
            return False
        return sha256 not in runtime.projection.far or runtime.cache.whole(sha256)

    # -- where the consoles are sent ----------------------------------------------------------------------------------

    def sources(self, query: SourceQuery) -> Sequence[GrantSource]:
        """The mirrors to name to who asks for a file, the best first."""
        if self.off:
            return []
        network = self.runtime.network if self.runtime is not None else None
        names = network.names if network is not None else Names()
        here = names.of(network_of(query.address))
        # each console its own order, not each address: a hundred of them at one place share it
        console = query.account.device or query.account.name or ""
        who = f"{query.address} {console}"
        usual = network.usual(f"device:{console}") if network is not None and query.account.device else None
        with self._lock:
            on = [m for m in self._found.values() if m.state == "on" and not m.moved]
            holding = [m for m in on if query.sha256 in m.held]
        its_own = {m.device for m in on if here and here in m.places and self._let_in(m.device)}
        ready: list[tuple[int, Mirror]] = []  # 0: next door, 1: further away
        for one in holding:
            if one.quiet or one.wrong or one.reached is not True or not self._let_in(one.device):
                continue
            near = bool(here) and names.of(network_of(one.address)) == here
            if (one.device in its_own) if its_own else (near or not is_private(query.address)):
                ready.append((0 if near else 1, one))
        with self._lock:
            known = [m.most for _, m in ready if m.most]
            typical = median(known) if known else 1e6
            groups: dict[tuple[bool, int], list[tuple[GrantSource, float]]] = {}
            for far, one in ready:
                left, full = one.left(who), one.full(who)
                # one that says nothing of its line counts as a usual one
                weight = left if left is not None and not full else (one.most or typical) * LEFT[one.load]
                load = "high" if full else one.load
                source = GrantSource(url=f"{one.url}/v1/blobs/sha256/{query.sha256}", spki=one.spki, load=load)
                groups.setdefault((full, far), []).append((source, weight))
            # one next door is left for one further away only when it can take no more
            out = [source for group in sorted(groups) for source in shared(groups[group], f"{who} {query.sha256}")]
            for _, one in ready:
                if out and out[0].url.startswith(f"{one.url}/v1/"):
                    one.send(who, usual.rate if usual is not None else PACE)
                    break
        return out

    def takers(self, query: MirrorQuery) -> list[OfflineSource]:
        """The mirrors to name in a pass, the best first: where this console finds its games while this bridge does not
        answer. What each holds is not known by then, so each console has them in an order of its own."""
        if self.off:
            return []
        network = self.runtime.network if self.runtime is not None else None
        names = network.names if network is not None else Names()
        here, private = names.of(network_of(query.address)), is_private(query.address)
        with self._lock:
            on = [m for m in self._found.values() if m.state == "on" and not m.moved and not m.wrong]
        on = [m for m in on if self._let_in(m.device)]
        if here and any(here in m.places for m in on):
            on = [m for m in on if here in m.places]
        on = [m for m in on if m.takes_passes and (private or not is_private(urlsplit(m.url).hostname or ""))]
        known = [m.most for m in on if m.most]
        typical = median(known) if known else 1e6
        groups: dict[tuple[bool, bool], list[tuple[OfflineSource, float]]] = {}
        for one in on:
            far = not here or names.of(network_of(one.address)) != here
            ill = one.quiet or one.reached is False
            groups.setdefault((ill, far), []).append((OfflineSource(one.url, one.spki), one.most or typical))
        who = f"{query.address} {query.account.device or query.account.name or ''}"
        return [source for group in sorted(groups) for source in shared(groups[group], who)][:MIRRORS_LIMIT]

    def coverage(self) -> Coverage | None:
        """What the consoles would still find while this bridge is down; None before the library is read."""
        runtime = self.runtime
        if runtime is None or not runtime.listed:
            return None
        now = time.monotonic()
        with self._lock:
            if self._counted is not None and now - self._counted[0] < COUNTED:
                return self._counted[1]
            on = [m for m in self._found.values() if m.standing == "on"]
            held = frozenset[str]().union(*(m.held for m in on if self._let_in(m.device)))
        games: set[str] = set()
        alone: set[str] = set()
        size = files = packed = 0
        for title in runtime.browser.catalog().titles.values():
            served = {f.sha256: f for f in title.files if f.served and f.sha256 is not None}
            files += len(served)
            packed += sum(f.format in PACKED for f in served.values())
            bases = [sha256 for sha256, f in served.items() if f.type == "base"]
            if not bases:
                continue
            games.add(title.title_id)
            if held.isdisjoint(bases):
                alone.add(title.title_id)
                size += sum(served[sha256].size for sha256 in bases)
        found = Coverage(len(games), frozenset(alone), size, files, packed)
        with self._lock:
            self._counted = now, found
        return found

    # -- by itself ---------------------------------------------------------------------------------------------------

    def probe(self, one: Mirror) -> bool:
        """Looks at a mirror as a console would, at its address: a piece taken at random in a file it holds is to be the
        one of this machine. Whether consoles are sent there after that."""
        if self.grant is None or self.runtime is None or not one.held:
            return False
        with self._lock:
            held = one.held
        found = {a.sha256: a.size for a in self.runtime.projection.library.apps() if a.sha256 in held}
        if not found:
            return False
        # what is at hand here can be compared; of the rest, only that something comes
        sha256 = random.choice([s for s in found if self.gives(s)] or list(found))  # noqa: S311
        size = found[sha256]
        length = min(PIECE, size)
        first = random.randint(0, size - length)  # noqa: S311
        began = time.monotonic()
        why, data = self._take(one, sha256, size, first, length)
        took = time.monotonic() - began
        if data is not None and (mine := self._mine(sha256, first, length)) is not None and mine != data:
            was, one.reached = one.reached, None  # nobody is sent there while it is looked at closer
            if self._is_right_here(sha256):
                self._withdraw(one)
                return False
            one.reached = was
            log.error("a file of the library is not what it was when it was read: a mirror has the right one")
        self._judge(one, why, took)
        return one.reached is True

    def _take(self, one: Mirror, sha256: str, size: int, first: int, length: int) -> tuple[str, bytes | None]:
        """A piece of a file, taken at a mirror; or why it did not come. Neither: it is busy, and there."""
        if self.grant is None:
            return "no grant can be made", None
        parts = urlsplit(one.url)
        host, port = parts.hostname or "", parts.port or (443 if parts.scheme == "https" else 80)
        door = Door(Guard(), (one.device, host, port), one.spki) if parts.scheme == "https" else True
        headers = {"Lantern-Grant": self.grant(sha256, size), "Range": f"bytes={first}-{first + length - 1}"}
        try:
            with (
                httpx.Client(timeout=10.0, follow_redirects=False, verify=door) as client,
                client.stream("GET", f"{one.url}/v1/blobs/sha256/{sha256}", headers=headers) as answer,
            ):
                if answer.status_code == 429:
                    return "", None
                if answer.status_code != 206:
                    return f"it answered {answer.status_code}", None
                data, until = bytearray(), time.monotonic() + 30.0
                for part in answer.iter_raw(64 << 10):
                    data += part
                    if len(data) > length or time.monotonic() > until:
                        break
                right = digest_sha256(answer.headers.get("Repr-Digest")) == sha256
                if len(data) != length or not right:
                    return "it does not give the piece asked for", None
                return "", bytes(data)
        except (httpx.HTTPError, OSError, ValueError) as error:
            return type(error).__name__, None

    def _own(self, sha256: str) -> FileRef | None:
        """The file as it is at hand here; None when it is not."""
        runtime = self.runtime
        if runtime is None or not self.gives(sha256):
            return None
        if (file := runtime.projection.here(sha256)) is not None:
            return file
        path = runtime.cache.path(sha256) if runtime.cache is not None and runtime.cache.whole(sha256) else None
        return FileRef(str(path), path.stat().st_size, sha256) if path is not None and path.exists() else None

    def _mine(self, sha256: str, first: int, length: int) -> bytes | None:
        """The same piece here; None when it cannot be read."""
        ref = self._own(sha256)
        try:
            return b"".join(read_file(ref, first, length)) if ref is not None else None
        except (OSError, UpstreamError):
            return None

    def _is_right_here(self, sha256: str) -> bool:
        """Whether the file here still has its hash: a disk that fails here is no fault of a mirror. It is read whole,
        which takes a while, and is hardly ever needed."""
        ref, seen = self._own(sha256), hashlib.sha256()
        try:
            for part in read_file(ref, 0, ref.size) if ref is not None else ():
                if self._stop.is_set():
                    return False
                seen.update(part)
        except (OSError, UpstreamError):
            return False
        return seen.hexdigest() == sha256

    def _withdraw(self, one: Mirror) -> None:
        with self._lock:
            one.wrong, one.checked, one.looked = True, time.time(), time.monotonic()
            self._write_down()
        log.error("mirror %s: it gave something else than a file it holds, no console is sent there", one.name)

    @staticmethod
    def _judge(one: Mirror, why: str, took: float) -> None:
        """What a look says of a mirror: one that worked is not left at the first failure, nor taken back at the first
        success; one that never did is told apart at once."""
        one.looked, one.checked, one.took = time.monotonic(), time.time(), took
        one.hits, one.misses = (0, one.misses + 1) if why else (one.hits + 1, 0)
        if not why and one.reached is not True and (not one.proved or one.hits >= STEADY):
            one.reached = one.proved = True
            log.info("mirror %s: reached at its address, consoles are sent there", one.name)
        elif why and one.reached is not False and (one.reached is None or one.misses >= STEADY):
            one.reached = False
            log.warning("mirror %s: not reached at its address, no console is sent there (%s)", one.name, why)
        elif why:
            log.info("mirror %s: a look at it failed (%s)", one.name, why)

    @staticmethod
    def _wait(one: Mirror) -> float:
        """Seconds between the last look at a mirror and the next."""
        if one.reached:
            return SURE if one.misses else LOOK
        return SURE if one.hits else LOOK_AGAIN

    def look(self) -> None:
        """Looks at the mirrors it is time to look at."""
        if self.off:
            return
        now = time.monotonic()
        with self._lock:
            due = [
                m
                for m in self._found.values()
                if m.standing in ("on", "unreached") and m.held and now - m.looked >= self._wait(m)
            ]
        if due:
            with ThreadPoolExecutor(min(TOGETHER, len(due)), "lantern-bridge-mirror-look") as pool:
                list(pool.map(self.probe, due))

    def tell(self) -> None:
        """Writes in the journal the mirrors that stopped serving, and those that serve again: the webhooks and the
        alerts follow from there."""
        history = self.runtime.history if self.runtime is not None else None
        changed = False
        for one in self.accepted():
            ill = one.ill
            if ill == one.down:
                continue
            was, one.down, changed = one.down, ill, True
            one.since = (one.since if was else time.time()) if ill else None
            if history is None:
                continue
            if ill and (not was or ill == WRONG):
                history.event("mirror_down", one.name, WHY[ill])
            elif not ill and one.standing == "on":  # not one that was paused, or whose address changed, meanwhile
                history.event("mirror_up", one.name)
        if changed:
            with self._lock:
                self._write_down()

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="lantern-bridge-mirrors", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(2.0):
            try:
                self.look()
                self.tell()
            except Exception:
                log.exception("the mirrors could not be looked at")

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=12)
