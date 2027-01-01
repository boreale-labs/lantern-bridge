# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A bridge whose place another one can take: it leaves its sealed copies there, closes when its place was taken, and
takes it back.

**Leaving copies.** For each source that has `copies`, the bridge says how it is once a minute (`deposits` is the other
end), and leaves a complete copy (`complete`), sealed with the operator's recovery key: at most every `COPY_EVERY`
seconds when something changed, and once a day all the same. Who may come in is left alone within a minute of a change.

**Closing.** Each restoration counts one more than the one before. A bridge that hears of a higher number than its own,
or of its own number held by another machine, is the old one: it closes. It then answers the consoles with 503 and
starts nothing, no message and no call leaves, and its pages show one page. It looks before it opens, and every minute
after. One that hears nobody opens: a dead line must not close a house.

**Coming back** is asked on that page, with the recovery key, which is kept in memory for that time alone. The bridge
that holds the place hears it, closes, and leaves a last copy with all it has; this one takes it, checks it, stops, puts
it in place and starts again with a number above. The other one hears that, and is the old one in turn. If no last copy
comes, the page offers the latest there is.

**Nothing is merged in silence.** The accounts, the consoles and the apps' backups that were made here after the copy
the other one started from, and that it never had, are listed (`strays`), to be taken back one by one.

What it remembers is in ``standby.json`` (0600, `schema` 1), in no copy: `machine` names this very one.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import secrets
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from math import inf
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from lantern._base import JSONObject
from lantern.models import AppBackup
from lantern.server.http import ProblemError

from lantern_bridge import __version__, age, complete, nearby, twins
from lantern_bridge import services as registry
from lantern_bridge.backup import BackupError
from lantern_bridge.config import LanternSource
from lantern_bridge.copies import Record, when
from lantern_bridge.deposits import ACCESS, COPY, EVERY, SOON, TALK
from lantern_bridge.sources.lantern import PIECE, LanternShop
from lantern_bridge.sources.tinfoil import UpstreamError

if TYPE_CHECKING:
    from lantern_bridge.runtime import Runtime

log = logging.getLogger("lantern_bridge.standby")

FILE, FOLDER = "standby.json", "standby"
SCHEMA = 1
COPY_EVERY, DAILY = 900.0, 86400.0
#: Seconds the first look may hold the start, and between two looks at the bridge's own address.
FIRST, LOOK_EVERY = 8.0, 600.0
#: Seconds the bridge waits for a last copy before the page offers the latest.
PATIENCE = 300.0
#: Seconds a bridge that closed for another to come back stays closed when it hears nothing more of it.
HANDING = 1800.0
#: The most lines of a list of strays.
MOST = 200

#: Why it is closed: another took its place, or it leaves it to the one that comes back.
SUPERSEDED, LEAVING = "superseded", "leaving"
#: What may go wrong, as the pages translate it.
NO_KEY = "no_key"
WRONG_KEY, OTHER_BRIDGE, GONE = "wrong_key", "other_bridge", "gone"
FULL, DAMAGED = "full", "damaged"

#: Databases whose change makes a new copy worth it; the others change all the time, and are worth less.
_TELLING = (complete.MESSAGES, "requests.sqlite3", complete.SYNC, complete.PICKUPS)


@dataclass(eq=False, slots=True)
class Place:
    """A bridge where this one leaves its copies."""

    source: str
    shop: LanternShop = field(repr=False)
    whole: bool = False
    name: str = ""
    state: str = ""  # `waiting`, `on`, `refused`, `superseded`; empty before it answered
    error: str = ""
    heard: float | None = None
    due: float = -inf
    copies: list[dict[str, Any]] = field(default_factory=list)  # as it says they are there
    room: int | None = None
    sending: float | None = None  # how far a copy on its way is

    @property
    def last(self) -> dict[str, Any] | None:
        return next((c for c in self.copies if c["kind"] == COPY), None)


@dataclass(eq=False, slots=True)
class Return:
    """Somebody asked this bridge to take its place back."""

    source: str
    private: str = field(repr=False)
    since: float = field(default_factory=time.monotonic)
    #: The latest copy will do: nobody waits for a last one.
    anyway: bool = False
    step: str = "asked"  # then `taking`, `ready`
    share: float = 0.0


@dataclass(frozen=True, slots=True)
class Ready:
    """A copy taken back, to be put in place once the bridge is stopped."""

    copy: Path
    access: Path | None
    private: str = field(repr=False)
    number: int


def _copies(said: object) -> list[dict[str, Any]]:
    found = []
    for c in said if isinstance(said, list) else []:
        if isinstance(c, dict) and c.get("kind") in (COPY, ACCESS) and isinstance(c.get("sha256"), str):
            size, at = c.get("size"), when(c, "at")
            if isinstance(size, int) and not isinstance(size, bool) and at is not None and len(c["sha256"]) == 64:
                found.append({"kind": c["kind"], "sha256": c["sha256"], "size": size, "at": at})
    return found[:32]


class Standby:
    """Shared by the settings' reloads: one for the process, until it starts again."""

    def __init__(self, state_dir: Path, config_path: Path) -> None:
        self.state_dir, self.config_path = state_dir, config_path
        self.path, self.folder = state_dir / FILE, state_dir / FOLDER
        self.record = Record(state_dir)
        self._lock = threading.RLock()
        self._document: dict[str, Any] = {}
        #: Why the file cannot be used, or None. This bridge then neither leaves copies nor closes.
        self.locked: str | None = None
        self._load()
        self.runtime: Runtime | None = None
        self.places: dict[str, Place] = {}
        self.coming: Return | None = None
        self.ready: Ready | None = None
        #: What went wrong with the last attempt to come back.
        self.failed = ""
        #: Stops the web server so that the process starts the bridge again; the command line sets it.
        self.restart: Callable[[], None] | None = None
        self.again = False
        self._looked = -inf
        self._turning, self._opening, self._opened = threading.Lock(), False, True
        self._stop, self._wake = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None
        shutil.rmtree(self.folder, ignore_errors=True)  # what a stop left half made

    # -- the file ------------------------------------------------------------------------------------------------

    def _load(self) -> None:
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            document = {"schema": SCHEMA}
        except (OSError, ValueError) as error:
            self.locked = f"it cannot be read ({type(error).__name__})"
            document = None
        if self.locked is None:
            schema = document.get("schema") if isinstance(document, dict) else None
            if not isinstance(schema, int) or isinstance(schema, bool) or not 1 <= schema <= SCHEMA:
                self.locked = f"it has schema {schema!r}, this version reads up to {SCHEMA}"
        if self.locked is not None:
            log.error("%s is left as it is: %s; no copy leaves this bridge", FILE, self.locked)
            return
        self._document = dict(document)

    def _keep(self, **changes: Any) -> None:
        """Writes some of what it knows; None takes an entry out."""
        with self._lock:
            if self.locked is not None:
                return
            document = {k: v for k, v in {**self._document, **changes}.items() if v is not None}
            self._document = {**document, "schema": SCHEMA}
            tmp = self.path.with_name(f".{FILE}.tmp")
            try:
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(self._document, handle, indent=2, ensure_ascii=False)
                os.replace(tmp, self.path)
            except OSError as error:
                log.error("%s cannot be written: %s", FILE, type(error).__name__)

    def _entry(self, name: str) -> dict[str, Any]:
        found = self._document.get(name)
        return dict(found) if isinstance(found, dict) else {}

    @property
    def me(self) -> str:
        """The name of this very machine, among those that may live with the identity of the bridge."""
        with self._lock:
            if not isinstance(self._document.get("machine"), str):
                self._keep(machine=new_self())
            return str(self._document.get("machine") or "")

    @property
    def closed(self) -> dict[str, Any] | None:
        """Why this bridge serves nobody: `why`, and what is known of the other one. None: it is open."""
        return self._entry("closed") or None

    # -- the settings --------------------------------------------------------------------------------------------

    def configure(self, runtime: Runtime) -> None:
        """Takes the settings and the shops of a runtime that is about to run."""
        self.runtime = runtime
        found: dict[str, Place] = {}
        for source in runtime.config.sources:
            shop = runtime.shops.get(source.id)
            if isinstance(source, LanternSource) and source.copies is not None and isinstance(shop, LanternShop):
                one = self.places.get(source.id) or Place(source.id, shop)
                one.shop, one.whole, one.due = shop, source.copies == "whole", -inf
                found[source.id] = one
        # Off, no copy is left. It still looks whether another took its place: two bridges must not run as one.
        self.places = found if registry.on(runtime.config, "standby") else {}
        self._wake.set()

    # -- by itself -----------------------------------------------------------------------------------------------

    def start(self, opened: bool = True) -> None:
        """`opened`: whether the bridge was started, or stays closed."""
        self._opened = opened
        if self._thread is None and self.locked is None:
            self._thread = threading.Thread(target=self._run, name="lantern-bridge-standby", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            wait = EVERY
            try:
                wait = self.turn()
            except Exception:
                log.exception("the copies left elsewhere could not be looked after")
            self._start_again()
            if self.again:
                return
            self._wake.wait(wait)
            self._wake.clear()

    def close(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=5)  # a piece on its way ends with the process

    def wake(self) -> None:
        for one in self.places.values():
            one.due = -inf
        self._wake.set()

    def turn(self) -> float:
        """Speaks with each bridge it is time to speak with. Returns the seconds until the next."""
        with self._turning:
            return self._turn()

    def _turn(self) -> float:
        for one in list(self.places.values()):
            if self._stop.is_set() or self.again:
                break
            if time.monotonic() >= one.due:
                one.due = time.monotonic() + self._speak(one)
        self._look()
        self._weary()
        return max(1.0, min([one.due for one in self.places.values()] + [time.monotonic() + EVERY]) - time.monotonic())

    def _look(self) -> None:
        """Asks the bridge's own address who lives there. Only an answer behind a certificate that proves itself may
        close a bridge: `twins` looks everywhere, and only warns."""
        runtime = self.runtime
        if runtime is None or self.closed is not None or time.monotonic() - self._looked < LOOK_EVERY:
            return
        self._looked = time.monotonic()
        places = [a for a in twins.addresses(runtime.config) if a.startswith("https://")]
        if not places:
            return
        with httpx.Client(timeout=3.0, follow_redirects=False, headers={"User-Agent": "lantern-bridge"}) as client:
            for address in places:
                found = twins.ask(address, runtime.config.uid, client)
                if found is not None and found.restored > self.record.restorations:
                    self._shut(SUPERSEDED, number=found.restored, address=address)
                    return

    def _weary(self) -> None:
        """A bridge that closed for another to come back does not stay closed for ever."""
        closed = self.closed
        if closed and closed.get("why") == LEAVING and time.time() - (when(closed, "heard") or 0.0) > HANDING:
            log.warning("the bridge that was to come back said nothing more: this one opens again")
            self._open()

    # -- what is said, and heard ---------------------------------------------------------------------------------

    def _speak(self, one: Place) -> float:
        runtime = self.runtime
        if runtime is None:
            return EVERY
        config, closed, coming = runtime.config, self.closed, self.coming
        document: JSONObject = {
            "schema": TALK,
            "uid": config.uid,
            "machine": self.me,
            "number": self.record.restorations,
            "name": config.name,
            "key": config.backup.key or "",
            "address": next((a for a in twins.addresses(config) if a.startswith("https://")), ""),
            "version": __version__,
            "closed": closed is not None and closed.get("why") == SUPERSEDED,
            "back": coming is not None and coming.source == one.source,
        }
        try:
            said = one.shop.report(document)
            if not isinstance(said, dict) or said.get("schema") != TALK:
                raise UpstreamError("the answer is not one this version understands")
            one.error, one.heard = "", time.time()
            return self._heard(one, said)
        except UpstreamError as error:
            one.error = str(error)
            log.info("copies left at %s: %s", one.source, error)
        except (BackupError, OSError, sqlite3.Error) as error:
            one.error = str(error)
            log.warning("no copy could be left at %s: %s", one.source, error)
        finally:
            one.sending = None
        return EVERY

    def _heard(self, one: Place, said: dict[str, Any]) -> float:
        one.state = str(said.get("state") or "")
        one.name = str(said.get("name") or "")[:64] or one.source
        one.copies = _copies(said.get("copies"))
        room, every, number = said.get("room"), said.get("every"), said.get("number")
        one.room = room if isinstance(room, int) else None
        wait = min(max(float(every), SOON), 3600.0) if isinstance(every, (int, float)) else EVERY
        if nearby.HOST is not None:  # it stands in on the very machine it speaks to: who comes back does not wait
            wait = min(wait, SOON)
        closed, coming = self.closed, self.coming
        if one.state == "superseded" and isinstance(number, int):
            other = {"number": number, "source": one.source, "address": str(said.get("address") or "")[:500]}
            other |= {"name": one.name, "key": str(said.get("key") or "")[:100], "heard": when(said, "heard")}
            if closed is None or closed.get("why") == LEAVING:
                self._shut(SUPERSEDED, **other)
            elif number >= (closed.get("number") or 0) and {**closed, **other} != closed:
                self._keep(closed={**closed, **other})
            if coming is not None and coming.source == one.source:
                self._fetch(one, coming, str(said.get("last") or ""), number)
                return SOON
            return wait
        if one.state != "on" or (closed is not None and closed.get("why") == SUPERSEDED):
            return wait
        if said.get("back") is True:
            if closed is None:
                log.info("the bridge this one stands for comes back: this one closes")
                self._shut(LEAVING, source=one.source, name=one.name, heard=time.time())
            else:
                self._keep(closed={**closed, "heard": time.time()})
                if closed.get("left") is not True and self._leave(one, last=True):
                    self._keep(closed={**(self.closed or {}), "left": True})
            return SOON
        if closed is not None and closed.get("source") == one.source:  # it does not come back after all
            self._open()
            return SOON
        if closed is None:
            self._leave(one)
        return wait

    # -- closing and opening -------------------------------------------------------------------------------------

    def _shut(self, why: str, **known: Any) -> None:
        """From now on nobody is served; the process then starts the bridge again, closed (`_run`)."""
        self._keep(closed={"why": why, "at": time.time(), **known})
        if why == SUPERSEDED:
            log.warning(
                "another bridge took the place of this one (%s): this one is closed, see its page",
                known.get("address") or known.get("name") or "no address known",
            )
            if self.runtime is not None:
                self.runtime.history.event("superseded", "", str(known.get("address") or ""))

    def _open(self) -> None:
        self._keep(closed=None)
        self._wake.set()

    def _start_again(self) -> None:
        """The bridge that runs is one that must stop, or the other way round, or a copy is ready to be put in place:
        the process starts it again."""
        if (self.ready is not None or (self.closed is None) is not self._opened) and self.restart is not None:
            self.again = True
            self.restart()

    def first(self) -> None:
        """Looks once before the bridge opens. What it learns closes it before it served anybody."""
        self._opening = True  # no copy is made while the bridge waits
        try:
            self.turn()
        finally:
            self._opening = False
            for one in self.places.values():
                one.due = -inf

    def open_anyway(self) -> None:
        """Somebody decided that this bridge goes on as it is: it counts more than the one that took its place."""
        number = max(self.record.restorations, int((self.closed or {}).get("number") or 0)) + 1
        if not self.record.set(kept={"at": time.time(), "count": number}):
            raise OSError("the number of this bridge cannot be written")
        self.coming = None
        self._open()

    # -- leaving a copy ------------------------------------------------------------------------------------------

    def _mark(self, whole: bool) -> str:
        """What changes when something worth a copy does."""
        digest = hashlib.sha256(complete.access_digest(self.state_dir).encode())
        named = [self.config_path, *(self.state_dir / name for name in complete.DOCUMENTS)]
        named += [self.state_dir / f"{name}{end}" for name in _TELLING for end in ("", "-wal")]
        if whole:
            named.append(self.state_dir / complete.APP_BACKUPS / "index.json")
        for path in named:
            with contextlib.suppress(OSError):
                info = path.stat()
                if info.st_size:  # an empty journal says nothing
                    digest.update(f"{path.name}\0{info.st_size}\0{info.st_mtime_ns}\0".encode())
        return digest.hexdigest()

    def _leave(self, one: Place, last: bool = False) -> bool:
        """Leaves what is due: the accesses, or a whole copy. Says whether something left."""
        runtime = self.runtime
        key = runtime.config.backup.key if runtime is not None else None
        if runtime is None or self._opening:
            return False
        if key is None:
            one.error = NO_KEY
            return False
        sent = self._entry("sent")
        before = sent.get(one.source)
        before = before if isinstance(before, dict) else {}
        there, now = one.last, time.time()
        access, mark = complete.access_digest(self.state_dir), self._mark(one.whole)
        old = now - there["at"] if there is not None else inf
        full = last or not before.get("mark") or old >= DAILY or (old >= COPY_EVERY and mark != before["mark"])
        if full:
            whole = one.whole or last
            self._send(one, COPY, lambda to: self._make(to, key, whole), at=now, last=last)
        elif access != before.get("access"):
            self._send(one, ACCESS, lambda to: self._accesses(to, key), at=now, last=last)
        else:
            return False
        said = {**before, "access": access, **({"mark": mark} if full else {})}
        self._keep(sent={**self._entry("sent"), one.source: said})
        return True

    def _make(self, to: Path, key: str, whole: bool) -> None:
        opens = complete.make(self.state_dir, self.config_path, to, key, app_backups=whole)
        complete.check(to, self.state_dir, file_key=opens)

    def _accesses(self, to: Path, key: str) -> None:
        complete.write_access(self.state_dir, self.config_path, to.parent, key)
        os.replace(to.parent / complete.ACCESS, to)

    def _send(self, one: Place, kind: str, make: Callable[[Path], None], *, at: float, last: bool) -> None:
        with self._scratch() as folder:
            path = folder / f"{kind}.age"
            make(path)
            size = path.stat().st_size
            with path.open("rb") as file:
                sha256 = hashlib.file_digest(file, "sha256").hexdigest()
                said: dict[str, str | int] = {
                    "kind": kind,
                    "size": size,
                    "at": int(at),
                    "number": self.record.restorations,
                    "machine": self.me,
                }
                offset, stuck = 0, 0
                while not self._stop.is_set():
                    one.sending = offset / size
                    file.seek(offset)
                    answer = one.shop.leave(sha256, file.read(PIECE), offset=offset, last=int(last), **said)
                    have = answer.get("have") if isinstance(answer, dict) else None
                    if not isinstance(have, int) or not 0 <= have <= size or answer.get("why"):
                        raise UpstreamError(FULL if (answer or {}).get("why") == "full" else DAMAGED)
                    if answer.get("done") is True:
                        break
                    stuck = stuck + 1 if have <= offset else 0
                    if stuck > 3:
                        raise UpstreamError(DAMAGED)
                    offset = have
                else:
                    raise UpstreamError("the bridge stops")
        one.copies.insert(0, {"kind": kind, "sha256": sha256, "size": size, "at": at})
        log.info("a sealed copy was left at %s (%s, %d bytes)", one.name, kind, size)

    @contextlib.contextmanager
    def _scratch(self) -> Iterator[Path]:
        folder = self.folder / secrets.token_hex(4)
        folder.mkdir(parents=True, mode=0o700)
        try:
            yield folder
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    # -- coming back ---------------------------------------------------------------------------------------------

    def come_back(self, private: str, *, anyway: bool = False) -> str | None:
        """Asks for the place back, with the recovery key. Returns why not, or None when it is asked."""
        closed = self.closed or {}
        source = str(closed.get("source") or "")
        if closed.get("why") != SUPERSEDED or source not in self.places:
            return GONE
        try:
            private = age.private_in(private)
        except age.AgeError:
            return WRONG_KEY
        if closed.get("key") and age.public_of(private) != closed["key"]:
            return WRONG_KEY
        self.failed, self.coming = "", Return(source, private, anyway=anyway)
        self.wake()
        return None

    def take_latest(self) -> None:
        """No last copy came: the latest there is will do."""
        if self.coming is not None:
            self.coming.anyway = True
            self.wake()

    def give_up(self) -> None:
        self.coming = None
        self.wake()

    def _fetch(self, one: Place, coming: Return, last: str, number: int) -> None:
        """Takes the last copy once it is there, and has it put in place."""
        copies = [c for c in one.copies if c["kind"] == COPY]
        chosen = next((c for c in copies if c["sha256"] == last), copies[0] if copies and coming.anyway else None)
        if chosen is None or coming.step == "ready":
            return
        coming.step = "taking"
        folder = self.folder / "back"
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True, mode=0o700)
        copy = self._pull(one, chosen, folder, coming)
        accesses = next((c for c in one.copies if c["kind"] == ACCESS), None)
        access = self._pull(one, accesses, folder, None) if accesses is not None else None
        if self.coming is not coming:  # given up meanwhile
            return
        try:
            described, _ = complete.settings_in(copy, coming.private)
            runtime = self.runtime
            if runtime is None or described.uid != runtime.config.uid:
                raise BackupError(OTHER_BRIDGE)
            for path, kind in ((copy, complete.COMPLETE), (access, complete.ACCESSES)):
                if path is not None and not complete.ours(path, coming.private, self.state_dir, kind):
                    raise BackupError(OTHER_BRIDGE)
            complete.check(copy, self.state_dir, coming.private)
        except BackupError as error:
            self.failed = WRONG_KEY if isinstance(error, complete.OtherKey) else str(error)
            self.coming = None
            log.error("the copy that came back cannot be used: %s", error)
            return
        coming.step = "ready"
        self.ready = Ready(copy, access, coming.private, number + 1)

    def _pull(self, one: Place, copy: dict[str, Any], folder: Path, coming: Return | None) -> Path:
        path, size, have = folder / f"{copy['kind']}.age", int(copy["size"]), 0
        digest = hashlib.sha256()
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as out:
            while have < size:
                data = one.shop.take_back(copy["sha256"], have)
                if not data or have + len(data) > size:
                    raise UpstreamError(DAMAGED)
                out.write(data)
                digest.update(data)
                have += len(data)
                if coming is not None:
                    coming.share = have / size
        if digest.hexdigest() != copy["sha256"]:
            raise UpstreamError(DAMAGED)
        return path

    def settle(self) -> bool:
        """Between two starts, when nothing of the state is open: puts the copy that came back in place. Says whether
        it did."""
        ready, self.ready = self.ready, None
        if ready is None:
            return False
        try:
            done = complete.restore(
                ready.copy, self.state_dir, self.config_path, ready.private, number=ready.number, access=ready.access
            )
        except (BackupError, OSError) as error:
            log.error("the copy that came back could not be put in place: %s", error)
            self._keep(closed={**(self.closed or {}), "failed": str(error)[:300]})
            return False
        finally:
            shutil.rmtree(self.folder, ignore_errors=True)
        self._put_back(done.copy)
        found = strays(self.state_dir, done.copy)
        self._keep(closed=None, sent=None, strays=found or None, told=None)
        from lantern_bridge.history import History

        history = History(self.state_dir / "activity.sqlite3")
        history.event("came_back")
        history.close()
        log.info("this bridge took its place back")
        return True

    def _put_back(self, copy: complete.Copy) -> None:
        """The apps' backups that the other one never had, since its copy was a light one, come back by themselves."""
        if copy.came_whole:
            return
        before = copy.came_made or 0.0
        for row in _backups_aside(self.state_dir, copy):
            if (_time(row["created"]) or 0.0) <= before:
                with contextlib.suppress(ProblemError, OSError, ValueError, KeyError):
                    _take_backup(self.state_dir, row["user"], row["id"])

    # -- what was made here meanwhile ----------------------------------------------------------------------------

    @property
    def strays(self) -> list[dict[str, Any]]:
        found = self._document.get("strays")
        return [s for s in found if isinstance(s, dict)] if isinstance(found, list) else []

    def take_stray(self, ident: str) -> bool:
        """Takes one back. Raises `OSError`, `sqlite3.Error` or `ProblemError` when it does not fit."""
        one = next((s for s in self.strays if s.get("id") == ident), None)
        if one is None:
            return False
        if one["kind"] == "backup":
            _take_backup(self.state_dir, one["user"], one["id"])
        else:
            _take_person(self.state_dir, one)
        self.drop_stray(ident)
        return True

    def drop_stray(self, ident: str = "") -> None:
        """Leaves one where it is, or all of them."""
        self._keep(strays=[s for s in self.strays if ident and s.get("id") != ident] or None)


def new_self() -> str:
    return secrets.token_hex(8)


def write_self(state_dir: Path) -> str:
    """Names a machine whose state somebody else prepares (`standin`)."""
    me = new_self()
    fd = os.open(state_dir / FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump({"schema": SCHEMA, "machine": me}, handle)
    return me


# -- strays ----------------------------------------------------------------------------------------------------------


def _time(text: object) -> float | None:
    try:
        found = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (found if found.tzinfo else found.replace(tzinfo=UTC)).timestamp()


def _aside(state_dir: Path, name: str) -> Path:
    return state_dir / f"{name}.before-restore"


def _rows(path: Path, asked: str) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    with contextlib.closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(asked)]


def _entries(folder: Path) -> list[dict[str, Any]]:
    try:
        found = json.loads((folder / "index.json").read_text(encoding="utf-8")).get("backups")
    except (OSError, ValueError, AttributeError):
        return []
    return (
        [e for e in found if isinstance(e, dict) and e.get("backup_id") and e.get("user")]
        if isinstance(found, list)
        else []
    )


def _backups_aside(state_dir: Path, copy: complete.Copy) -> list[dict[str, Any]]:
    """The apps' backups of before the restoration that are not here now, of the accounts that are."""
    here = {e["backup_id"] for e in _entries(state_dir / complete.APP_BACKUPS)}
    users = {r["name"] for r in _rows(state_dir / complete.ACCOUNTS, "SELECT name FROM users")}
    return [
        {
            "kind": "backup",
            "id": str(e["backup_id"]),
            "user": str(e["user"]),
            "name": str(e.get("homebrew") or ""),
            "device": str(e.get("device") or ""),
            "created": str(e.get("created") or ""),
            "size": e["size"] if isinstance(e.get("size"), int) else 0,
        }
        for e in _entries(_aside(state_dir, complete.APP_BACKUPS))
        if e["backup_id"] not in here and e["user"] in users
    ]


def strays(state_dir: Path, copy: complete.Copy) -> list[dict[str, Any]]:
    """What was made here after the copy the other bridge started from, and that it never had."""
    after = max(copy.came_made or 0.0, copy.came_access or 0.0)

    def made_since(created: object, moment: float) -> bool:
        return (_time(created) or 0.0) >= moment - 1  # times are in seconds

    asked = "SELECT name, created FROM users"
    now = {(r["name"], r["created"]) for r in _rows(state_dir / complete.ACCOUNTS, asked)}
    old = _aside(state_dir, complete.ACCOUNTS)
    people = [r for r in _rows(old, asked) if (r["name"], r["created"]) not in now and made_since(r["created"], after)]
    found: list[dict[str, Any]] = []
    for r in people:
        found.append({"kind": "account", "id": f"account:{r['name']}", "name": r["name"], "created": r["created"]})
    new, names = {r["name"] for r in people}, {name for name, _ in now}
    asked = "SELECT id, user, device, created FROM devices"
    held = {r["id"] for r in _rows(state_dir / complete.ACCOUNTS, asked)}
    for r in _rows(old, asked):
        if r["id"] not in held and r["user"] in names - new and made_since(r["created"], after):
            device = {"user": r["user"], "name": r["device"], "created": r["created"]}
            found.append({"kind": "console", "id": f"console:{r['id']}", **device})
    backups = _backups_aside(state_dir, copy)
    # a bridge that started from a light copy had none of them: whatever could not be put back is said
    found += [b for b in backups if not copy.came_whole or made_since(b["created"], copy.came_made or 0.0)]
    # the backups of an account that is itself in the list come once it is taken back
    asides = _entries(_aside(state_dir, complete.APP_BACKUPS))
    for entry in found:
        if entry["kind"] == "account":
            entry["backups"] = sum(1 for e in asides if e["user"] == entry["name"])
    return found[:MOST]


def _take_person(state_dir: Path, one: dict[str, Any]) -> None:
    """Puts an account back with its consoles, its password and its apps' backups; or one console."""
    old = _aside(state_dir, complete.ACCOUNTS)
    account = one["kind"] == "account"
    key = str(one["name"]) if account else str(one["id"]).partition(":")[2]
    with contextlib.closing(sqlite3.connect(state_dir / complete.ACCOUNTS, timeout=10)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        for table, column in (("users", "name"), ("devices", "user")) if account else (("devices", "id"),):
            known = {str(r[1]) for r in db.execute(f"PRAGMA table_info({table})")}
            for found in _rows_of(old, table, column, key):
                row = {k: v for k, v in found.items() if k in known}
                marks = ", ".join("?" * len(row))
                db.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({marks})", tuple(row.values()))  # noqa: S608
    if not account:
        return
    from lantern_bridge.account.store import PeopleStore

    PeopleStore(state_dir / complete.PEOPLE).take_over(_aside(state_dir, complete.PEOPLE), key)
    for entry in _entries(_aside(state_dir, complete.APP_BACKUPS)):
        if entry["user"] == key:
            _take_backup(state_dir, key, str(entry["backup_id"]))


def _rows_of(path: Path, table: str, column: str, key: str) -> list[dict[str, Any]]:
    with contextlib.closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        return [dict(r) for r in db.execute(f"SELECT * FROM {table} WHERE {column} = ?", (key,))]  # noqa: S608


def _take_backup(state_dir: Path, user: str, backup_id: str) -> None:
    from lantern_bridge.app_backups import BridgeAppBackups

    folder = _aside(state_dir, complete.APP_BACKUPS)
    entry = next((e for e in _entries(folder) if e["backup_id"] == backup_id and e["user"] == user), None)
    if entry is None or complete._PART.fullmatch(backup_id) is None:
        raise FileNotFoundError(backup_id)
    data = (folder / "data" / backup_id).read_bytes()
    said = {k: v for k, v in entry.items() if k not in ("user", "seq")}
    BridgeAppBackups(state_dir, None).keep(user, AppBackup.from_json(said), data)
