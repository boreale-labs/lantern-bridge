# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""This machine as the mirror of another bridge, the *origin*: it keeps copies of what is asked for the most there, and
gives them to the consoles the origin sends.

It speaks with the origin once a minute (`EVERY`), over the access a person let it have there (`neighbours`): it says
where it is, how busy, how much room it has and what it holds; the origin answers whether somebody accepted it, the key
its grants are signed with, and the list of the files wanted here, the most wanted first. The copies are read through
the cache (`game_cache`), like the games of a shop: piece by piece, each compared with its digest, the whole with its
hash. Only what is whole is announced, and given.

**One function says who may have a file**: `Mirroring.right`. A console shows a grant (SPEC.md § 19.3), signed by the
origin for that file and a few minutes, or a pass (§ 27, there a permit), signed for that console and some days, which
lists the file; the key kept here is enough to check either. Nothing is asked of the origin for that, so a mirror goes
on while the origin is down, and after a restart: the key, and what it holds, are in ``mirroring.json`` (0600, `schema`
1). Who may no longer read there gets no new grant there, and the one they have ends by itself; what is withdrawn from a
pass is in a list the origin gives every minute (`holding`).

**The origin's word is followed.** A file that left its list is deleted here at the next exchange; an origin that does
not let this machine in any more, or refuses it as a mirror, has all its copies deleted at once. One that does not
answer is only down: nothing changes.

**A copy comes from the origin and goes to consoles, never to another mirror**: the origin only names files it holds
itself (`mirrors`), and a mirror offers its copies to nobody else. No ring of bridges can form.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from email.utils import formatdate
from math import ceil
from pathlib import Path
from typing import Any

from lantern import LanternError
from lantern._base import JSONObject, JSONValue
from lantern.grants import grant_key, read_grant
from lantern.offline import HEADERS, Asked
from lantern.server import ServerRequest, ServerResponse
from lantern.server.files import FileRef, file_response
from lantern.server.http import ProblemError, json_bytes_response, not_found, problem_response
from lantern.server.pairing import Limiter
from lantern.signatures import NonceCacheFull
from lantern.vocabulary import SHA256

from lantern_bridge import __version__
from lantern_bridge.game_cache import GameCache, Order, Remote
from lantern_bridge.holding import Holdings, Post, in_safety
from lantern_bridge.sources.lantern import NOT_LINKED, READS, LanternShop, NotThere
from lantern_bridge.sources.tinfoil import Later, Unlinked, UpstreamError, Withdrawn

log = logging.getLogger("lantern_bridge.mirroring")

FILE = "mirroring.json"
SCHEMA = 1
#: The schema of what a mirror and its origin say to each other.
TALK = 1
#: Where the copies are, under the address of this machine.
BASE = "/api/mirror"
BLOBS = BASE + "/v1/blobs/sha256/"
#: The digests of the pieces of a file (SPEC.md § 22.1), on the same grant or pass.
CHUNKS = BASE + "/v1/chunks/sha256/"
#: Seconds between two exchanges, and the least between them when what is held, or how busy this is, changed.
EVERY, SOON = 60.0, 10.0
#: Seconds the clock of this machine may be off before it is said: a grant lasts ten minutes.
DRIFT = 60.0
#: The most answers sent at once, and files wanted.
SLOTS, MOST = 256, 5000
#: Refusals an address may get in a minute before it has to wait.
REFUSALS = (30, 60.0)
MAX_SIZE = 1 << 40
#: What the other end may answer.
STATES = ("waiting", "on", "paused", "refused")
#: A copy is worth less than any game the bridge's own consoles asked for: theirs stay, and take its place.
MODEST = 1e-9

SAID_CLOCK = "the clock of this machine and the one of the server differ: set them right"
SAID_NEWER = "the server speaks a newer language to its mirrors: update this bridge"


@dataclass(frozen=True, slots=True)
class Copy:
    """A file the origin wants here."""

    sha256: str
    size: int
    file: str  # its address there
    worth: float
    name: str = ""

    def row(self) -> JSONObject:
        return {"sha256": self.sha256, "size": self.size, "file": self.file, "worth": self.worth, "name": self.name}


@dataclass(frozen=True, slots=True)
class Role:
    """Whose mirror this machine is, as the settings say it. `url`: where the consoles reach this machine; `spki`: the
    key of its certificate when no authority vouches for it."""

    source: str
    shop: LanternShop
    url: str
    spki: str | None = None


@dataclass(eq=False, slots=True)
class Origin:
    """What is known of an origin."""

    source: str
    role: Role | None = None
    uid: str = ""
    key: str = ""  # base64, as the origin gives it
    state: str = "waiting"
    edition: str = ""  # of the list of what is wanted
    copies: dict[str, Copy] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)  # what this version does not know of its entry
    heard: float | None = None  # when it last answered (unix time)
    error: str = ""  # why the last exchange failed
    every: float = EVERY
    told: str = ""  # the mark of what it was last told is held; empty: to be told again
    busy: str = ""  # how busy it was last told this machine is
    stop: threading.Event = field(default_factory=threading.Event)

    def row(self) -> dict[str, Any]:
        copies = [copy.row() for copy in self.copies.values()]
        said = {"source": self.source, "uid": self.uid, "key": self.key, "state": self.state, "edition": self.edition}
        return {**self.extra, **said, "copies": copies}


@dataclass(frozen=True, slots=True)
class Right:
    """Whether somebody may have a file from here."""

    given: bool
    size: int | None = None  # of the file, by the grant
    source: str = ""  # the origin that signed it: only what that one wants here is given on it
    why: str = ""  # it is refused, for the logs alone: what is answered is the same


def mark(held: Iterable[str]) -> str:
    """A short name of a set of files, the same at both ends."""
    return hashlib.sha256("\n".join(sorted(held)).encode()).hexdigest()[:32]


def base_of(url: str) -> str:
    return url.rstrip("/") + BASE


def read_copies(rows: object) -> dict[str, Copy]:
    """The files of a list, without what is not one."""
    found: dict[str, Copy] = {}
    for row in rows[:MOST] if isinstance(rows, list) else ():
        if not isinstance(row, dict):
            continue
        sha256, size, file = row.get("sha256"), row.get("size"), row.get("file")
        worth, name = row.get("worth"), row.get("name")
        if (
            isinstance(sha256, str)
            and SHA256.match(sha256)
            and isinstance(size, int)
            and not isinstance(size, bool)
            and 0 < size <= MAX_SIZE
            and isinstance(file, str)
            and 0 < len(file) <= 500
        ):
            much = min(1e6, max(0.0, float(worth))) if isinstance(worth, (int, float)) else 0.0
            found[sha256] = Copy(sha256, size, file, much, name[:200] if isinstance(name, str) else "")
    return found


class Mirroring:
    """The origins of this machine, their copies, and who may have one. Shared by the settings' reloads; safe between
    threads."""

    def __init__(self, state_dir: Path, cache: GameCache) -> None:
        self.path, self.cache = state_dir / FILE, cache
        self._lock = threading.RLock()
        #: origin -> its uid and the key of its grants, of those whose files may be given
        self._keys: Mapping[str, tuple[str, bytes]] = {}
        self._origins: dict[str, Origin] = {}
        self._document: dict[str, Any] = {}
        #: Why the file cannot be used (then nothing is mirrored), or None.
        self.locked: str | None = None
        #: Set by the application while the mirrors are off: what is held is kept, and nothing is exchanged or given.
        self.off = False
        self.active = 0  # answers going on
        self.served = 0  # files given whole, or their end, since the start
        self._refused = Limiter(*REFUSALS)
        #: A file of the library that is on this machine already, by its hash; the application sets it.
        self.local: Callable[[str], FileRef | None] = lambda _sha256: None
        #: Whether the library itself has this file from a far source: it then stays when the origin wants it no more.
        self.own: Callable[[str], bool] = lambda _sha256: False
        #: Told when what is to be read, or what is held, changed.
        self.changed: Callable[[], object] = lambda: None
        #: Bytes sent since the start by the whole machine, and what its line can send in a second (0: unknown).
        self.sent: Callable[[], int] = lambda: 0
        self.line: Callable[[], int] = lambda: 0
        self.holdings = Holdings(state_dir, self._ask)
        self._settled = self._run = False  # whether the settings said whose mirror this is; whether they are followed
        self._rate = (time.monotonic(), 0, 0.0)  # when it was last looked at, the bytes then, the bytes a second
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
        rows = document.get("origins") if isinstance(document, dict) else None
        if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1 or not isinstance(rows, list):
            self._lock_out("it is not a file of mirrored servers")
            return
        if schema > SCHEMA:
            self._lock_out(f"it has schema {schema}, this version reads up to {SCHEMA}")
            return
        self._document = {k: v for k, v in document.items() if k not in ("schema", "origins")}
        known = ("source", "uid", "key", "state", "edition", "copies")
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("source"), str):
                continue
            uid, key, state, edition = (str(row.get(k) or "") for k in ("uid", "key", "state", "edition"))
            self._origins[row["source"]] = Origin(
                row["source"],
                uid=uid,
                key=key,
                state=state if state in STATES else "waiting",
                edition=edition,
                copies=read_copies(row.get("copies")),
                extra={k: v for k, v in row.items() if k not in known},
            )
        self._learn()

    def _lock_out(self, why: str) -> None:
        self.locked = why
        log.error("%s is left as it is: %s; no server is mirrored", self.path.name, why)

    def _save(self) -> None:
        """Writes down what is known (`_lock` is held). What cannot be written is only lost at the next restart."""
        self._learn()
        if self.locked is not None:
            return
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                rows = [self._origins[source].row() for source in sorted(self._origins)]
                json.dump({**self._document, "schema": SCHEMA, "origins": rows}, handle, ensure_ascii=False)
            tmp.replace(self.path)
        except OSError as error:
            log.error("%s cannot be written: %s", self.path.name, error.strerror or error)
        finally:
            tmp.unlink(missing_ok=True)

    def _learn(self) -> None:
        self._keys = {
            o.source: (o.uid, key)
            for o in self._origins.values()
            if o.state in ("on", "paused") and (key := grant_key(o.key)) is not None
        }
        posts: dict[str, Post] = {}
        for o in self._origins.values():
            role, (_, key) = o.role, self._keys.get(o.source, ("", b""))
            # one that is paused goes on for who was sent here already, and takes nobody else
            if o.state == "on" and key and role and in_safety(role.url) and in_safety(role.shop.url):
                posts[o.source] = Post(o.uid, key, base_of(role.url), role.spki)
        if self._settled:
            self.holdings.follow(posts, run=self._run)

    def _ask(self, source: str) -> Asked:
        """What an origin withdrew, asked with the access this machine has there."""
        origin = self.origin(source)
        if origin is None or origin.role is None:
            return None, None, None
        try:
            return origin.role.shop.api().ask_withdrawn()
        except Unlinked:  # it has no access there any more
            return 401, None, None

    # -- who may have a file -----------------------------------------------------------------------------------------

    def right(self, sha256: str, request: ServerRequest) -> Right:
        """Whether whoever asks this may have that file from here: the one place where that is decided. Either a grant
        the origin signed for this very file, not over yet; or a pass it signed for the device that signs this request,
        with the proof that the file is in its list, and nothing of it withdrawn. Raises `NonceCacheFull`."""
        if grant := request.header("Lantern-Grant"):
            for source, (uid, key) in self._keys.items():
                found = read_grant(grant, {uid: key})
                if found is not None and found.sha256 == sha256:
                    return Right(True, size=found.size, source=source)
        if request.header(HEADERS[0]) is None:
            return Right(False, why="grant")
        source, why = self.holdings.why_not(request, sha256, BASE)
        return Right(not why, source=source, why=why)

    # -- what is given ---------------------------------------------------------------------------------------------

    def file(self, sha256: str, source: str = "") -> FileRef | None:
        """A copy, when it is whole here; else None. `source`: only what this origin wants here."""
        if source and ((origin := self.origin(source)) is None or sha256 not in origin.copies):
            return None
        if (mine := self.local(sha256)) is not None:
            return mine
        remote = self._remote(sha256)
        if remote is None or not self.cache.whole(sha256):
            return None
        return FileRef("", remote.size, sha256, read=remote)

    def _remote(self, sha256: str) -> Remote | None:
        with self._lock:
            for origin in self._origins.values():
                if (copy := origin.copies.get(sha256)) is not None and origin.state in ("on", "paused"):
                    return self._read_there(origin, copy)
        return None

    def _read_there(self, origin: Origin, copy: Copy) -> Remote:
        def shop() -> LanternShop:
            if origin.role is None:
                raise UpstreamError("this server is not mirrored any more")
            return origin.role.shop

        def read(first: int, length: int) -> Iterator[bytes]:
            there = shop()
            try:
                url = there.on_origin(copy.file)
            except (LanternError, ValueError) as error:
                raise UpstreamError(f"the address of a file is not one ({type(error).__name__})") from error
            return there.bytes_of(url, copy.sha256, copy.size, first, length, copy=True)

        def told() -> bytes | None:
            return shop().pieces_of(copy.sha256, copy.size)

        def changed() -> None:
            origin.edition = ""  # the list is asked for again

        return Remote(copy.sha256, copy.size, origin.source, read, changed, READS, told)

    def answer(self, request: ServerRequest) -> ServerResponse:
        """The answer to a console the origin sent here. When it sends a file, `done` is to be called at its end."""
        try:
            response = self._answer(request)
        except ProblemError as error:
            response = problem_response(request, error)
        if request.path.startswith(BLOBS):
            response.headers.pop("Vary", None)
        if request.header(HEADERS[0]) is not None and (now := self.holdings.now()) is not None:
            response.headers["Date"] = formatdate(now, usegmt=True)
        return response

    def _answer(self, request: ServerRequest) -> ServerResponse:
        if self.off:
            raise ProblemError(503, "unavailable", "This mirror gives nothing now.")
        if request.method not in ("GET", "HEAD"):
            raise ProblemError(405, "bad_request", "A mirror serves GET and HEAD.", headers={"Allow": "GET, HEAD"})
        index = request.path.startswith(CHUNKS)
        sha256 = request.path[len(CHUNKS) :] if index else request.path.removeprefix(BLOBS)
        if not SHA256.fullmatch(sha256):
            raise not_found("A mirror serves files by their SHA-256 alone.")
        try:
            found = self.right(sha256, request)
        except NonceCacheFull:
            later = {"Retry-After": "60"}
            raise ProblemError(429, "slow_down", "Too many requests on this pass.", headers=later) from None
        if not found.given:
            log.debug("a request for a file is refused: %s", found.why)
            # a pass that is good, signed by a clock that is wrong: the console tries again with the time of the answer
            if found.why != "signature" and (wait := self._refused.hit(request.remote)):
                later = {"Retry-After": str(ceil(wait))}
                raise ProblemError(429, "slow_down", "Too many requests without a grant.", headers=later)
            raise ProblemError(
                403, "forbidden", "A grant or a permit of the server this one mirrors is needed for this file."
            )
        held = self.file(sha256, found.source)
        if held is None or found.size not in (None, held.size):
            raise not_found("This mirror does not hold that file.")
        if index:
            if (raw := self.cache.chunk_index(sha256)) is None:
                raise not_found("This file has no chunk index here: read it whole.")
            response = json_bytes_response(request, raw)
            response.headers["Cache-Control"] = "private, max-age=31536000, immutable"
            return response
        with self._lock:
            if self.active >= SLOTS:
                raise ProblemError(429, "slow_down", "This mirror is busy.", headers={"Retry-After": "5"})
            self.active += 1
        try:
            response = file_response(request, held)
        except BaseException:
            self.done()
            raise
        response.headers["Cache-Control"] = "private, max-age=31536000, immutable"
        if response.body is None or isinstance(response.body, bytes):
            self.done()
        return response

    def done(self) -> None:
        with self._lock:
            self.active -= 1

    # -- the settings -------------------------------------------------------------------------------------------------

    def configure(self, roles: Sequence[Role], *, run: bool = False) -> None:
        """Whose mirror this machine is from now on. `run`: speak with them, each in a thread of its own."""
        if self.locked is not None:
            return
        run = run and not self.off
        wanted = {role.source: role for role in roles}
        with self._lock:
            self._settled, self._run = True, run
            gone = [s for o in self._origins.values() if o.source not in wanted for s in o.copies]
            for origin in self._origins.values():
                origin.stop.set()
            before = set(self._origins)
            self._origins = {s: o for s, o in self._origins.items() if s in wanted}
            for source, role in wanted.items():
                origin = self._origins.setdefault(source, Origin(source))
                origin.role, origin.told, origin.stop = role, "", threading.Event()
                if run:
                    threading.Thread(
                        target=self._follow,
                        args=(origin, origin.stop),
                        name=f"lantern-bridge-mirror-{source}",
                        daemon=True,
                    ).start()
            if before != set(self._origins):
                self._save()
            else:
                self._learn()
        self._let_go(gone)

    def _let_go(self, copies: Iterable[str]) -> None:
        """These copies are of no use any more: they are deleted, unless the library itself has them."""
        still = self.copies()
        gone = [s for s in copies if s not in still and not self.own(s)]
        if gone:
            self.cache.forget(gone)
            log.info("%d copies are not kept any more", len(gone))

    def copies(self) -> set[str]:
        """The files wanted here."""
        with self._lock:
            return {s for o in self._origins.values() if o.state in ("on", "paused") for s in o.copies}

    def orders(self) -> list[Order]:
        """What the cache is to read, the most wanted first. What the library has on this machine is not copied."""
        with self._lock:
            wanted = [
                (copy, self._read_there(o, copy))
                for o in self._origins.values()
                if o.state == "on" and o.role is not None
                for copy in o.copies.values()
            ]
        wanted.sort(key=lambda one: -one[0].worth)
        return [
            Order(remote, (1 + copy.worth) * MODEST, always=True)
            for copy, remote in wanted
            if self.local(copy.sha256) is None
        ]

    def name(self, sha256: str) -> str | None:
        """What the origin calls a copy; None for what is not one."""
        with self._lock:
            return next((o.copies[sha256].name for o in self._origins.values() if sha256 in o.copies), None)

    def origins(self) -> list[Origin]:
        with self._lock:
            return list(self._origins.values())

    def origin(self, source: str) -> Origin | None:
        with self._lock:
            return self._origins.get(source)

    def held(self, origin: Origin) -> list[Copy]:
        """What is whole here of what this origin wants."""
        with self._lock:
            copies = list(origin.copies.values())
        return [c for c in copies if self.cache.whole(c.sha256) or self.local(c.sha256) is not None]

    # -- speaking with the origin -------------------------------------------------------------------------------

    def load(self) -> str:
        """How busy this machine is: by what its line can send when that is known, else by who takes something now."""
        now, sent = time.monotonic(), self.sent()
        at, before, rate = self._rate
        if now - at >= 5:
            rate = (sent - before) / (now - at)
            self._rate = now, sent, rate
        if line := self.line():
            return "low" if rate < line * 0.5 else "medium" if rate < line * 0.85 else "high"
        return "low" if self.active < 8 else "medium" if self.active < 32 else "high"

    def _follow(self, origin: Origin, stop: threading.Event) -> None:
        after = said = time.monotonic()
        while not stop.wait(min(5.0, max(0.05, after - time.monotonic()))):
            now = time.monotonic()
            if now < after and (
                now - said < SOON
                or origin.error
                or (origin.busy == self.load() and origin.told == mark(c.sha256 for c in self.held(origin)))
            ):
                continue
            try:
                wait = self.turn(origin)
            except Exception:
                log.exception("source %s: the server could not be told of this mirror", origin.source)
                wait = EVERY
            said = time.monotonic()
            after = said + wait

    def turn(self, origin: Origin) -> float:
        """One exchange; the seconds until the next."""
        role = origin.role
        if role is None:
            return EVERY
        held = self.held(origin)
        now = mark(c.sha256 for c in held)
        standing = self.cache.standing()
        origin.busy = self.load()
        document: JSONObject = {
            "schema": TALK,
            "version": __version__,
            "url": base_of(role.url),
            "load": origin.busy,
            "rate": int(self._rate[2]),
            "room": standing.room,
            "size": sum(c.size for c in held),
            "sending": self.active,
            "edition": origin.edition,
            "mark": now,
        }
        if line := self.line():
            document["capacity"] = line
        if standing.trouble:
            document["trouble"] = standing.trouble
        if role.spki is not None:
            document["spki"] = role.spki
        if origin.told != now:
            document["held"] = list[JSONValue](c.sha256 for c in held)
        try:
            said = role.shop.tell(document)
        except (Unlinked, NotThere) as error:  # nobody was cut off: a person has to do something
            self._failed(origin, str(error))
            return 2.0 if str(error) == NOT_LINKED else EVERY  # without a link, nothing is asked: it is only looked at
        except Withdrawn as error:
            self._over(origin, str(error))
            return EVERY
        except UpstreamError as error:
            self._failed(origin, str(error))
            return max(SOON, error.seconds) if isinstance(error, Later) else SOON
        if origin.role is not role:
            return EVERY
        return 1.0 if self._heard(origin, said, now) else origin.every

    def _failed(self, origin: Origin, why: str) -> None:
        if origin.error != why:
            log.warning("source %s: the server could not be told of this mirror: %s", origin.source, why)
        origin.error, origin.told = why, ""

    def _over(self, origin: Origin, why: str, state: str = "waiting") -> None:
        """This machine is not a mirror there (any more): what it had for that goes at once."""
        with self._lock:
            gone = list(origin.copies)
            origin.copies, origin.edition, origin.state, origin.told = {}, "", state, ""
            origin.error = why
            self._save()
        if gone:
            log.warning("source %s: no longer a mirror there: its copies are deleted", origin.source)
        self._let_go(gone)
        self.changed()

    def _heard(self, origin: Origin, said: object, now: str) -> bool:
        """What the origin answered; whether it is to be told more at once."""
        if not isinstance(said, dict) or not isinstance(said.get("schema"), int) or said["schema"] > TALK:
            self._failed(origin, SAID_NEWER)
            return False
        state, uid, key = said.get("state"), said.get("uid"), said.get("key")
        if state not in STATES or not isinstance(uid, str) or not isinstance(key, str) or grant_key(key) is None:
            self._failed(origin, SAID_NEWER)
            return False
        back = bool(origin.error)
        clock, every = said.get("time"), said.get("every")
        drift = isinstance(clock, (int, float)) and abs(clock - time.time()) > DRIFT
        origin.error, origin.heard = SAID_CLOCK if drift else "", time.time()
        origin.every = min(600.0, max(5.0, float(every))) if isinstance(every, (int, float)) else EVERY
        if back:
            self.cache.rested(origin.source)
        if state in ("waiting", "refused"):
            changed = (origin.state, origin.uid, origin.key) != (state, uid, key)
            with self._lock:
                origin.uid, origin.key = uid, key
            if changed or origin.copies:
                log.info("source %s: this mirror is %s there", origin.source, state)
                self._over(origin, origin.error, state)
            return False
        copies = read_copies(said["wanted"]) if isinstance(said.get("wanted"), list) else None
        with self._lock:
            changed = (origin.state, origin.uid, origin.key) != (state, uid, key)
            gone: list[str] = []
            origin.state, origin.uid, origin.key = state, uid, key
            if copies is not None:
                gone = [s for s in origin.copies if s not in copies]
                origin.copies, origin.edition = copies, str(said.get("edition") or "")
            origin.told = "" if said.get("again") is True else now
            if changed or copies is not None:
                self._save()
        if changed:
            log.info("source %s: this mirror is %s there", origin.source, state)
        if changed or copies is not None:
            self._let_go(gone)
            self.cache.rested(origin.source)
            self.changed()
        # the origin does not know what is held yet, or what it now wants is here already
        return said.get("again") is True or (copies is not None and mark(c.sha256 for c in self.held(origin)) != now)

    def close(self) -> None:
        with self._lock:
            for origin in self._origins.values():
                origin.stop.set()
        self.holdings.close()
