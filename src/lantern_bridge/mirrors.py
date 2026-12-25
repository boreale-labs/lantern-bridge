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
(`probe`): first those of the console's own network, then the least busy, in another order for each console. A console
of the bridge's own network is not sent far away. The bridge goes on serving every file itself.

A device that is revoked, or suspended, is a mirror no more from the next question on; its copies go when it hears it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from math import inf, log2
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx
from lantern._base import JSONObject, JSONValue
from lantern._generated.models import GrantSource
from lantern.digest import digest_sha256
from lantern.grants import is_private, mirror_ok
from lantern.server.sources import SourceQuery, spread
from lantern.vocabulary import SHA256

from lantern_bridge.game_cache import fading
from lantern_bridge.mirroring import EVERY, MOST, SOON, TALK, mark
from lantern_bridge.network import Names, network_of
from lantern_bridge.sources.certificates import Door, Guard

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
#: What is asked for less than that is not hot: a console three weeks ago, or none.
HOT = 0.5
PINNED = 1e6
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
    extra: dict[str, Any] = field(default_factory=dict)
    # said by it, never written down
    heard: float = -inf  # monotonic
    at: float | None = None  # unix time
    address: str = ""
    version: str = ""
    load: str = "medium"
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

    def row(self) -> dict[str, Any]:
        row = {**self.extra, "device": self.device, "name": self.name, "account": self.account, "state": self.state}
        return {**row, "url": self.url, "spki": self.spki, "added": self.added}

    @property
    def quiet(self) -> bool:
        return time.monotonic() - self.heard > SILENT

    @property
    def standing(self) -> str:
        """For the pages: `waiting`, `moved`, `paused`, `refused`, `quiet`, `unreached`, or `on`."""
        if self.state != "on":
            return self.state
        return "moved" if self.moved else "quiet" if self.quiet else "unreached" if self.reached is False else "on"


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
    )


class Mirrors:
    """The mirrors, and what each holds. Shared by the settings' reloads; safe between threads."""

    def __init__(self, state_dir: Path) -> None:
        self.path = state_dir / FILE
        self._lock = threading.RLock()
        self._found: dict[str, Mirror] = {}
        self._document: dict[str, Any] = {}
        #: Why the file cannot be used (then there is no mirror, and none can be accepted), or None.
        self.locked: str | None = None
        self._devices: dict[str, tuple[float, Device | None]] = {}
        #: A device as the accounts know it now, and whether its account is active; the application sets it.
        self.device: Callable[[str], Device | None] = lambda _id: None
        self.runtime: Runtime | None = None
        #: Makes the grant with which a mirror is looked at (its hash, its size); None: no grant can be made.
        self.grant: Callable[[str, int], str] | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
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
        known = ("device", "name", "account", "state", "url", "spki", "added")
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("device"), str) or not mirror_ok(row.get("url")):
                continue
            spki, added = row.get("spki"), row.get("added")
            self._found[row["device"]] = Mirror(
                row["device"],
                str(row.get("name") or ""),
                str(row.get("account") or ""),
                state if (state := row.get("state")) in ("on", "paused") else "refused",
                str(row["url"]),
                spki if isinstance(spki, str) else None,
                float(added) if isinstance(added, (int, float)) else 0.0,
                {k: v for k, v in row.items() if k not in known},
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
        return known[1] is not None and not known[1].suspended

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

    def any(self) -> bool:
        """Whether there is a mirror to send consoles to."""
        with self._lock:
            on = [m.device for m in self._found.values() if m.state == "on"]
        return any(map(self._let_in, on))

    def waiting(self) -> list[Mirror]:
        """Those somebody has to look at: a new one, or one whose address changed."""
        with self._lock:
            found = list(self._found.values())
        return [m for m in found if (m.state == "waiting" or m.moved) and not m.quiet and self._let_in(m.device)]

    def is_on(self, device_id: str | None) -> bool:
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
            before = one.state, one.url, one.added, one.moved
            if state == "on" and one.moved:
                one.url, one.moved = one.moved, ""
                one.reached, one.looked = None, -inf
            one.state, one.added = state, one.added or time.time()
            try:
                self._save()
            except OSError:
                one.state, one.url, one.added, one.moved = before
                raise
            if state == "refused":
                one.held, one.known = frozenset(), ""
            return one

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
            if one.state == "waiting":
                one.url, one.spki = said.url, said.spki
            else:
                one.moved = said.url if said.url != one.url else ""
                if not one.moved and one.spki != said.spki:  # its certificate was renewed: it says so itself, signed
                    one.spki, one.looked = said.spki, -inf
                    try:
                        self._save()
                    except OSError as error:
                        log.error("%s cannot be written: %s", self.path.name, error)
            if one.state in ("waiting", "refused"):
                return {**answer, "state": one.state, "every": SOON if one.state == "waiting" else EVERY}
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
        names = self.runtime.network.names if self.runtime is not None and self.runtime.network is not None else Names()
        here = names.of(network_of(query.address))
        near: list[GrantSource] = []
        far: list[GrantSource] = []
        with self._lock:
            holding = [m for m in self._found.values() if m.state == "on" and query.sha256 in m.held and not m.moved]
        for one in holding:
            if one.quiet or one.reached is not True or not self._let_in(one.device):
                continue
            source = GrantSource(url=f"{one.url}/v1/blobs/sha256/{query.sha256}", spki=one.spki, load=one.load)
            if here and names.of(network_of(one.address)) == here:
                near.append(source)
            elif not is_private(query.address):
                far.append(source)
        # one next door is left for one further away only when it can take no more
        full, free = ([s for s in near if (s.load == "high") is busy] for busy in (True, False))
        # each console its own order, not each address: a hundred of them at one place share it
        asks = replace(query, address=f"{query.address} {query.account.device or query.account.name or ''}")
        return [*spread(free, asks), *spread(far, asks), *spread(full, asks)]

    # -- by itself ---------------------------------------------------------------------------------------------------

    def probe(self, one: Mirror) -> bool:
        """Looks at a mirror as a console would: the first bytes of a file it holds, at its address."""
        if self.grant is None or self.runtime is None or not one.held:
            return False
        with self._lock:
            held = one.held
        app = next((a for a in self.runtime.projection.library.apps() if a.sha256 in held), None)
        if app is None:
            return False
        parts = urlsplit(one.url)
        host, port = parts.hostname or "", parts.port or (443 if parts.scheme == "https" else 80)
        door = Door(Guard(), (one.device, host, port), one.spki) if parts.scheme == "https" else True
        headers = {"Lantern-Grant": self.grant(app.sha256, app.size), "Range": "bytes=0-1023"}
        why = ""
        try:
            with (
                httpx.Client(timeout=10.0, follow_redirects=False, verify=door) as client,
                client.stream("GET", f"{one.url}/v1/blobs/sha256/{app.sha256}", headers=headers) as answer,
            ):
                if answer.status_code == 206:
                    data = b"".join(answer.iter_raw(1024))[:1025]
                    right = digest_sha256(answer.headers.get("Repr-Digest")) == app.sha256
                    why = "" if len(data) == min(1024, app.size) and right else "it gives something else"
                elif answer.status_code != 429:  # busy, and there
                    why = f"it answered {answer.status_code}"
        except (httpx.HTTPError, OSError, ValueError) as error:
            why = type(error).__name__
        reached = not why
        if one.reached is not reached:
            if reached:
                log.info("mirror %s: reached at its address, consoles are sent there", one.name)
            else:
                log.warning("mirror %s: not reached at its address, no console is sent there (%s)", one.name, why)
        one.reached, one.looked = reached, time.monotonic()
        return reached

    def look(self) -> None:
        """Looks at the mirrors it is time to look at."""
        now = time.monotonic()
        with self._lock:
            due = [
                m
                for m in self._found.values()
                if m.state == "on"
                and m.held
                and not m.quiet
                and not m.moved
                and now - m.looked >= (LOOK if m.reached else LOOK_AGAIN)
            ]
        for one in due:
            self.probe(one)

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="lantern-bridge-mirrors", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(2.0):
            try:
                self.look()
            except Exception:
                log.exception("the mirrors could not be looked at")

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=12)
