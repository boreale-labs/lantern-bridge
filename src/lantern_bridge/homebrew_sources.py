# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The homebrew sources of the settings (Bivouac, and those an administrator added): read, then served as chosen.

**Reading a source offers nothing.** It is read once a day (its `source.json` with the last `ETag`, then the lists that
moved; the sheet of a homebrew when somebody opens it, and again when it moved), and what was read is kept, so that a
source that does not answer changes nothing here. What the consoles see is what an administrator chose, or with the
mode `all` whatever passes its level and has no known risk.

**A file is taken once from its author**, checked against the size and the SHA-256 the source gives, kept under its
hash and served from here like a game: a thousand consoles cost the author one download. It leaves when nothing names
it any more. Another file than the one described is never served.

**A risk that appears takes a homebrew off the offer**: when its sheet starts to say that it can brick a console or
open it to others, it is held back until an administrator, who is told, puts it back with that risk accepted.

What is on the disk, under `homebrew/sources/`: `state.json` (`schema` 1; what is served, where each source stands), a
folder of copies for each source, `files/` and `pictures/`, named by hash. All of it is read again when it is gone. The
choices are elsewhere, in `homebrew-choices.json`: they are the operator's, and are in the backups.

**The version before is kept**, only one, so that an operator can go back to it; the homebrew is then held there until
it is followed again. A version a grave risk took off the offer is never kept to be gone back to.

**A homebrew can wait for an approval**, chosen for each one: a new version is taken and checked, then kept beside the
one served, which stays, until an administrator accepts it. The first version, when nothing is served, does not wait.
"""

from __future__ import annotations

import contextlib
import glob
import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import httpx
from lantern.homebrew import packages_of
from lantern.models import Homebrew, Package
from lantern.server.files import FileRef

from lantern_bridge import homebrew_packages, open_source
from lantern_bridge.config import BIVOUAC, HomebrewSource
from lantern_bridge.homebrew_packages import Unservable
from lantern_bridge.open_source import CONSOLES, Link, NewerSchema, Risk, Row, Sheet, Source, SourceError
from lantern_bridge.shop_images import TYPES
from lantern_bridge.sources.sheets import image_kind

if TYPE_CHECKING:
    from lantern_bridge.upstream import BridgeLibrary

log = logging.getLogger("lantern_bridge.homebrew_sources")

SCHEMA = 1
CHOICES = "homebrew-choices.json"
EVERY = 24 * 3600.0  # how often a source is read
RETRY = 3600.0  # after a failure, of a source or of a file
PAUSE = 600.0  # a picture or a translation that could not be read is not asked for again before this
PICTURES_FOR = 30 * 24 * 3600.0  # a picture is read again after this, when it is shown
MAX_PICTURES = 256 << 20
UNTIL_IT_MOVES = 30 * 24 * 3600.0  # what cannot be served is not downloaded each day to say so again
LASTING = 24 * 3600.0  # a homebrew that could not be fetched for this long is said to the operators
PLATFORM = "switch"
SHOTS = 6

#: The sentences of this module that say the same thing every time: the pages translate them.
FIXED = frozenset(
    {
        "This homebrew is no longer in the list of its source.",
        "The library of this server refuses this homebrew.",
        "The bridge could not write it on its disk.",
        "This source is not in the settings, or it is turned off.",
    }
)

#: The state of a homebrew, as its page and the API say it.
OFFERED, COMING, FAILED, HELD, FOLLOWED, NONE = "offered", "coming", "failed", "held", "followed", "none"

_KINDS = {"games": "game", "emulators": "emulator", "themes": "theme", "overlays": "overlay"}
_TOOLS = ("system", "files", "saves", "network", "controllers")
#: What a served homebrew says of its gravest risk before anything else: its entry has no field for it.
_WARNINGS = {
    "brick": "Can brick the console.",
    "security": "Security risk.",
    "crash": "Can crash.",
}


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write(path: Path, document: object, *, indent: int | None = None) -> None:
    """A JSON file, whole or not at all, for its owner only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(document, handle, indent=indent)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


# -- what the administrators chose --------------------------------------------------------------------------------


class Choices:
    """``homebrew-choices.json``: for each source, by its address, the homebrew chosen, with the grave risks accepted
    for it, and those refused, which the mode `all` leaves out. Safe to share between threads."""

    def __init__(self, path: Path) -> None:
        self.path = path
        #: Why the file cannot be used (then nothing is chosen, and nothing is written), or None.
        self.locked: str | None = None
        self._sources: dict[str, dict[str, Any]] = {}
        self._document: dict[str, Any] = {}
        self._lock = threading.Lock()
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as error:
            self._lock_out(f"it cannot be read ({type(error).__name__})")
            return
        schema = document.get("schema") if isinstance(document, dict) else None
        sources = document.get("sources") if isinstance(document, dict) else None
        if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1 or not isinstance(sources, dict):
            self._lock_out("it is not a file of chosen homebrew")
        elif schema > SCHEMA:
            self._lock_out(f"it has schema {schema}, this version reads up to {SCHEMA}")
        else:
            self._document = {k: v for k, v in document.items() if k not in ("schema", "sources")}
            self._sources = {url: one for url, one in sources.items() if isinstance(one, dict)}

    def _lock_out(self, why: str) -> None:
        self.locked = why
        log.warning("%s is left as it is: %s; no homebrew is chosen", self.path.name, why)

    def chosen(self, url: str) -> dict[str, frozenset[str]]:
        """The homebrew chosen of a source, each with the grave risks accepted for it."""
        with self._lock:
            given = self._sources.get(url, {}).get("chosen")
            found = given if isinstance(given, dict) else {}
            return {
                ident: frozenset(r for r in one["risks"] if isinstance(r, str))
                if isinstance(one, dict) and isinstance(one.get("risks"), list)
                else frozenset()
                for ident, one in found.items()
            }

    def refused(self, url: str) -> frozenset[str]:
        with self._lock:
            given = self._sources.get(url, {}).get("refused")
            return frozenset(one for one in given if isinstance(one, str)) if isinstance(given, list) else frozenset()

    def asks(self, url: str, ident: str) -> bool:
        """Whether a new version of this homebrew waits for a person. Yes when the file cannot be used: what a person
        wanted to look at first is not taken on the quiet."""
        with self._lock:
            if self.locked is not None:
                return True
            given = self._sources.get(url, {}).get("approve")
            return isinstance(given, list) and ident in given

    def set_asks(self, url: str, ident: str, on: bool) -> None:
        """Raises `OSError` when it cannot be written."""
        with self._lock:
            one = dict(self._sources.get(url, {}))
            kept = [a for a in one["approve"] if a != ident] if isinstance(one.get("approve"), list) else []
            self._put({**self._sources, url: {**one, "approve": [*kept, ident] if on else kept}})

    def set(self, url: str, ident: str, risks: Iterable[str] | None) -> None:
        """Chooses a homebrew, with the risks accepted, or with None leaves it out. Raises `OSError` when it cannot be
        written: nothing is changed then."""
        with self._lock:
            one = dict(self._sources.get(url, {}))
            chosen = dict(one["chosen"]) if isinstance(one.get("chosen"), dict) else {}
            refused = [r for r in one["refused"] if r != ident] if isinstance(one.get("refused"), list) else []
            if risks is None:
                chosen.pop(ident, None)
                refused.append(ident)
            else:
                before = chosen.get(ident)
                kept = before if isinstance(before, dict) else {"since": _now()}
                chosen[ident] = {**kept, "risks": sorted(risks)}
            self._put({**self._sources, url: {**one, "chosen": chosen, "refused": refused}})

    def move(self, url: str, to: str | None) -> None:
        """Forgets the choices of a source, or hands them to its new address."""
        with self._lock:
            if url not in self._sources:
                return
            after = {k: v for k, v in self._sources.items() if k != url}
            if to is not None:
                after[to] = self._sources[url]
            self._put(after)

    def _put(self, sources: dict[str, dict[str, Any]]) -> None:
        if self.locked is not None:
            raise OSError(f"{self.path.name} cannot be used: {self.locked}")
        _write(self.path, {**self._document, "schema": SCHEMA, "sources": sources}, indent=2)
        self._sources = sources


# -- what is known, and served ------------------------------------------------------------------------------------


@dataclass(slots=True)
class Reading:
    """Where a source stands. Kept in the state file."""

    url: str
    etag: str = ""
    checked: float = 0.0  # the last attempt
    read: float = 0.0  # the last one that went well
    next: float = 0.0
    error: str = ""


@dataclass(slots=True)
class Served:
    """A homebrew of a source this server gives or is about to. Kept in the state file."""

    ident: str  # its Lantern id
    rev: str = ""  # of the sheet it was made from
    build: int = 0
    hashes: dict[str, str] = field(default_factory=dict)  # console -> the SHA-256 of the author's file
    packages: list[dict[str, Any]] = field(default_factory=list)  # {"console", "file", "package"}
    #: console -> SHA-256 of every file the sheet listed when the packages were made, whatever the settings serve:
    #: their `consoles` come from it. Absent (a state written before it): they are made again.
    listed: dict[str, str] = field(default_factory=dict)
    held: list[str] = field(default_factory=list)  # the grave risks that take it off the offer
    error: str = ""
    path: str = ""  # the file in the way, when it is one
    next: float = 0.0
    since: float = 0.0  # since when it cannot be fetched; 0: it can
    told: bool = False  # whether that was said
    said: dict[str, Any] = field(default_factory=dict)  # of the version served: "version", "date", "firmware"
    previous: dict[str, Any] = field(default_factory=dict)  # the other version kept (the `_VERSION` fields)
    frozen: bool = False  # an operator went back: nothing new is taken, and `previous` is the newer version
    waiting: dict[str, Any] = field(default_factory=dict)  # a new version (`_VERSION`) a person has not accepted
    pulled: bool = False  # a grave risk nobody accepted took the version served off the offer

    @property
    def blocked(self) -> bool:
        """Whether nothing is offered: a risk holds it, or the version held onto was taken off by one."""
        return bool(self.held) or (self.frozen and self.pulled)


#: What makes one version of a homebrew: what changes place when an operator goes back.
_VERSION = ("said", "hashes", "listed", "packages")


def token(packages: Iterable[Mapping[str, Any]]) -> str:
    """What names a version on a page: the files of its packages."""
    return " ".join(sorted(str(p.get("file")) for p in packages))


def _said(files: Iterable[open_source.File]) -> dict[str, Any]:
    """What a sheet says of the version its files are, kept with them: the sheet moves on."""
    found = list(files)
    if not found:
        return {}
    return {
        "version": found[0].version or "",
        "date": found[0].date or "",
        "firmware": max((f.firmware[0] for f in found if f.firmware[0]), key=_dotted, default=""),
    }


@dataclass(frozen=True, slots=True)
class Known:
    """What a source says of the risks of a project of GitHub."""

    risks: tuple[Risk, ...]
    accepted: frozenset[str]  # the grave ones somebody accepted by choosing it in this source


@dataclass(frozen=True, slots=True)
class App:
    """A homebrew of a source as the pages and the API show it."""

    key: str  # the source
    row: Row  # as the list of its first console says it
    consoles: tuple[str, ...]  # Lantern's names
    state: str
    chosen: bool  # an administrator ticked it, or the mode takes it
    installs: bool  # the source says how to install it
    why: str  # why it is not served although chosen, or cannot be
    summary: str  # in the reader's language
    held: tuple[str, ...] = ()
    asks: bool = False  # a new version waits for a person
    waiting: str = ""  # the version that does


class Shelf:
    """What was read of one source, in memory."""

    def __init__(self, config: HomebrewSource, folder: Path) -> None:
        self.config = config
        self.key = open_source.folder_name(config.url)
        self.folder = folder / self.key
        self.source: Source | None = None
        self.rows: dict[str, dict[str, Row]] = {}  # id -> console -> row
        self.pictures: dict[str, list[Any]] = {}  # path -> [file name, when]

    @property
    def host(self) -> str:
        return httpx.URL(self.config.url).host

    @property
    def own(self) -> str | None:
        """The host that may be a machine of this network."""
        return self.host if self.config.local else None

    @property
    def name(self) -> str:
        return self.source.name if self.source is not None else self.host

    @property
    def consoles(self) -> tuple[str, ...]:
        return self.config.consoles or tuple(CONSOLES)

    def row(self, ident: str) -> Row | None:
        """The homebrew as its first console says it."""
        found = self.rows.get(ident, {})
        return next((found[console] for console in CONSOLES if console in found), None)

    def address(self, path: str) -> str:
        return str(httpx.URL(self.config.url).join(quote(path, safe="/~")))

    def picture_address(self, path: str) -> str:
        """Where a picture is: under the folder the source names, or on the host it keeps its pictures on."""
        if self.source is None:
            return self.address(path)
        if self.source.elsewhere:
            return str(httpx.URL(self.source.pictures).join(quote(path, safe="/~")))
        return self.address(self.source.pictures + path)

    def load(self) -> None:
        """What an earlier reading left. A list that does not agree with `source.json` is left out: it is read again."""
        try:
            said = open_source.source((self.folder / "source.json").read_bytes())
        except (OSError, SourceError):
            return
        lists = {}
        for one in said.lists:
            if one.console in self.consoles:
                try:
                    lists[one.console] = open_source.rows(
                        (self.folder / f"list-{one.console}.json").read_bytes(), one.console
                    )
                except (OSError, SourceError):
                    return
        self.take(said, lists)

    def take(self, said: Source, lists: Mapping[str, list[Row]]) -> None:
        found: dict[str, dict[str, Row]] = {}
        for console, rows in lists.items():
            for row in rows:
                found.setdefault(row.id, {})[console] = row
        self.source, self.rows = said, found

    def keep(self, name: str, data: bytes) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / name
        tmp = path.with_name(f".{name}.{threading.get_ident()}.tmp")
        try:
            tmp.write_bytes(data)
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def _weight(folder: Path) -> int:
    """The bytes of the files of a folder; a page reads many pictures at once, and some move meanwhile."""
    total = 0
    for one in folder.glob("*"):
        with contextlib.suppress(FileNotFoundError):
            total += one.stat().st_size
    return total


class HomebrewSources:
    """Reads the sources and serves what was chosen of them (one thread, started by the runtime; what a page opens is
    read by the page)."""

    def __init__(
        self,
        state_dir: Path,
        library: BridgeLibrary,
        sources: Iterable[HomebrewSource],
        *,
        followed: Callable[[], Iterable[str]] = lambda: (),
        event: Callable[..., None] = lambda *a, **k: None,
        fetcher: open_source.Fetcher | None = None,
        clock: Callable[[], float] = time.time,
        settled: Callable[[], None] = lambda: None,
    ) -> None:
        self.folder = state_dir / "homebrew" / "sources"
        self.library = library
        self.followed = followed  # the repositories of GitHub served by themselves (releases.py): those win
        self.event = event
        self.settled = settled  # something was read or chosen: what is served beside may have to follow
        self.clock = clock
        self.choices = Choices(state_dir / CHOICES)
        self._stop = threading.Event()
        self._bridge: threading.Event | None = None  # the bridge's own, once the thread runs
        self.fetcher = fetcher or open_source.Fetcher(stopped=self._halted)
        self.shelves: dict[str, Shelf] = {}
        for config in sources:
            shelf = Shelf(config, self.folder)
            self.shelves[shelf.key] = shelf
        self.readings: dict[str, Reading] = {}
        self.served: dict[str, dict[str, Served]] = {}  # source -> homebrew -> what is served of it
        self._failed: dict[str, float] = {}  # addresses that did not answer, until when
        #: The texts of a console's homebrew, read once: (source, language, console) -> (mark of its list, texts).
        self._spoken: dict[tuple[str, str, str], tuple[str, dict[str, str]]] = {}
        self._lock = threading.RLock()
        self._small = threading.Lock()  # one small file is read at a time
        self._wake = threading.Event()
        self._stirred = True  # somebody chose something, or nothing was looked at yet
        self._came: list[tuple[str, str]] = []  # the new versions of this turn, said together at its end
        self._new_waiting: list[tuple[str, str]] = []  # those that wait for a person, said likewise
        self._locked = False  # the state file is a newer version's
        self._extra: dict[str, Any] = {}
        self._load()

    def _halted(self) -> bool:
        return self._stop.is_set() or (self._bridge is not None and self._bridge.is_set())

    # -- the state file --

    def _load(self) -> None:
        try:
            data = json.loads((self.folder / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        schema = data.get("schema") if isinstance(data, dict) else None
        if isinstance(schema, int) and schema > SCHEMA:
            self._locked, data = True, {}
        elif not isinstance(schema, int):
            data = {}
        self._extra = {k: v for k, v in data.items() if k not in ("schema", "sources")}
        said = data.get("sources")
        kept = said if isinstance(said, dict) else {}
        for key, shelf in self.shelves.items():
            one = kept.get(key)
            one = one if isinstance(one, dict) else {}
            self.readings[key] = _made(Reading, one.get("reading"), url=shelf.config.url)
            apps, pictures = one.get("apps"), one.get("pictures")
            self.served[key] = {
                ident: _made(Served, row, ident=str(row.get("ident", "")))
                for ident, row in (apps.items() if isinstance(apps, dict) else ())
                if isinstance(row, dict) and row.get("ident")
            }
            shelf.pictures = (
                {k: v for k, v in pictures.items() if isinstance(v, list) and len(v) == 2}
                if isinstance(pictures, dict)
                else {}
            )
            shelf.load()
            if shelf.source is None:  # nothing was kept: all of it is asked for again
                self.readings[key].etag, self.readings[key].next = "", 0.0
            if shelf.config.enabled:
                self._settle(shelf, fetch=False)

    def _save(self) -> None:
        if self._locked:
            return
        with self._lock:
            sources = {
                key: {
                    "reading": asdict(self.readings[key]),
                    "apps": {ident: asdict(one) for ident, one in self.served[key].items()},
                    "pictures": dict(shelf.pictures),
                }
                for key, shelf in self.shelves.items()
            }
        try:
            _write(self.folder / "state.json", {**self._extra, "schema": SCHEMA, "sources": sources})
        except OSError as error:
            log.warning("the state of the homebrew sources could not be written: %s", error.strerror or error)

    # -- reading a source --

    def read(self, shelf: Shelf) -> None:
        """Reads a source now; what goes wrong is in its `Reading`, and what was known stays."""
        reading, now = self.readings[shelf.key], self.clock()
        reading.checked = now
        try:
            etag = reading.etag if shelf.source is not None else ""
            answer = self.fetcher.get(shelf.config.url, open_source.MAX_SOURCE, own=shelf.own, etag=etag)
            if not answer.unchanged:
                self._lists(shelf, answer.data)
                reading.etag = answer.etag
            reading.read, reading.next, reading.error = now, now + EVERY, ""
            log.info("homebrew source %s read: %d homebrew", shelf.name, len(shelf.rows))
        except SourceError as error:
            reading.error, reading.next = str(error), now + (EVERY if isinstance(error, NewerSchema) else RETRY)
        except OSError as error:
            log.warning("the homebrew source %s could not be kept: %s", shelf.host, error.strerror or error)
            reading.error, reading.next = "The bridge could not write it on its disk.", now + RETRY
        if reading.error:
            log.warning("homebrew source %s: %s", shelf.host, reading.error)

    def _lists(self, shelf: Shelf, data: bytes) -> None:
        """The lists `source.json` names, those that did not move taken from the disk; then all of it is kept."""
        said = open_source.source(data)
        fresh: dict[str, bytes] = {}
        lists = {}
        for one in said.lists:
            if one.console not in shelf.consoles:
                continue
            name = f"list-{one.console}.json"
            raw = b""
            with contextlib.suppress(OSError):
                raw = (shelf.folder / name).read_bytes()
            if one.sha256 is None or not raw or hashlib.sha256(raw).hexdigest() != one.sha256:
                raw = self.fetcher.get(shelf.address(one.file), open_source.MAX_LIST, own=shelf.own).data
                if one.sha256 is not None and hashlib.sha256(raw).hexdigest() != one.sha256:
                    raise SourceError("The source changed while it was read: it is read again later.")
                fresh[name] = raw
            lists[one.console] = open_source.rows(raw, one.console)
        for name, raw in fresh.items():
            shelf.keep(name, raw)
        shelf.keep("source.json", data)
        with self._lock:
            shelf.take(said, lists)
        if said.sheet_texts is not None:
            self._ungroup(shelf, said)

    @staticmethod
    def _ungroup(shelf: Shelf, said: Source) -> None:
        """A source that groups the texts of its homebrew leaves no file for each of them here: only the summaries
        of its lists keep that name."""
        lists = {f"text-{spoken}-list-{one.console}-" for spoken in said.languages for one in said.lists}
        with contextlib.suppress(OSError):
            for old in shelf.folder.glob("text-*.json"):
                if old.name[:-21] not in lists or not _MARKED.fullmatch(old.name[-21:]):
                    old.unlink(missing_ok=True)

    def sheet(self, shelf: Shelf, ident: str, *, fetch: bool = True) -> Sheet:
        """The sheet of a homebrew: the copy kept when its `rev` still holds, else read now."""
        row = shelf.row(ident)
        if row is None or shelf.source is None:
            raise SourceError("This homebrew is no longer in the list of its source.")
        name = f"app-{ident}.json"

        def kept() -> bytes | None:
            with contextlib.suppress(OSError):
                raw = (shelf.folder / name).read_bytes()
                return raw if _rev(raw) == row.rev else None
            return None

        raw = kept()
        if raw is None:
            if not fetch:
                raise SourceError("The source does not answer.")
            with self._small:
                raw = kept()
                if raw is None:
                    address = shelf.address(shelf.source.sheet(ident))
                    raw = self.fetcher.get(address, open_source.MAX_SHEET, own=shelf.own).data
                    if _rev(raw) != row.rev:
                        self._again(shelf)
                        raise SourceError("The source changed while it was read: it is read again later.")
                    shelf.keep(name, raw)
        return open_source.sheet(raw, ident)

    def _again(self, shelf: Shelf) -> None:
        """What it says does not agree with what it gives: it is read again soon, and not at once if it just was."""
        reading = self.readings[shelf.key]
        reading.next = min(reading.next, max(self.clock(), reading.read + RETRY))

    def texts(self, shelf: Shelf, what: str, language: str) -> dict[str, str]:
        """The translations of a list (`list-<console>`) or of a sheet (its id) for who reads `language`; {} for the
        English, which is also what stands for a translation that is not there. A source that does not answer leaves
        the last ones it gave."""
        if shelf.source is None:
            return {}
        out: dict[str, str] = {}
        for spoken in reversed(open_source.pick_languages(language, shelf.source.languages)):
            if what.startswith("list-"):
                ref = next((one for one in shelf.source.lists if f"list-{one.console}" == what), None)
                file, mark, part = (ref.file, (ref.sha256 or "")[:16], "summaries") if ref is not None else ("", "", "")
            elif shelf.source.sheet_texts is not None:
                out |= self._sheet_texts(shelf, what, spoken)
                continue
            else:  # a source that has a file for each homebrew
                row = shelf.row(what)
                file, mark, part = shelf.source.sheet(what), row.rev if row is not None else "", "texts"
            path = shelf.source.translated(spoken, file) if file and mark else None
            if path is not None:
                out |= open_source.translations(self._text(shelf, f"text-{spoken}-{what}-", mark, path)[0], part)
        return out

    def _sheet_texts(self, shelf: Shelf, ident: str, spoken: str) -> dict[str, str]:
        """The texts of a homebrew at a source that groups them: the file of its first console, read once and kept
        as long as the `sha256` of that console's list does not move. Never the file of the homebrew alone."""
        source, found = shelf.source, shelf.rows.get(ident, {})
        if source is None:
            return {}
        for console in CONSOLES:
            ref = next((one for one in source.lists if one.console == console), None) if console in found else None
            path = source.sheets_translated(spoken, console) if ref is not None and ref.sha256 else None
            if ref is None or ref.sha256 is None or path is None:
                continue
            key, mark = (shelf.key, spoken, console), ref.sha256[:16]
            kept = self._spoken.get(key)
            if kept is not None and kept[0] == mark:
                return kept[1]
            raw, asked = self._text(shelf, f"texts-{spoken}-{console}-", mark, path)
            said = open_source.translations(raw, "texts")
            if asked:
                self._spoken[key] = (mark, said)
            return said
        return {}

    def _text(self, shelf: Shelf, start: str, mark: str, path: str) -> tuple[bytes, bool]:
        """A file of translations, kept under its mark, and whether it is the one of that mark: when the source does
        not give it, the one kept before stands for it."""
        name = f"{start}{mark}.json"
        with contextlib.suppress(OSError):
            return (shelf.folder / name).read_bytes(), True
        address = shelf.address(path)
        if self._failed.get(address, 0) > self.clock():
            return self._last(shelf, start), False
        with self._small:
            with contextlib.suppress(OSError):
                return (shelf.folder / name).read_bytes(), True
            try:
                data = self.fetcher.get(address, open_source.MAX_TEXTS, own=shelf.own).data
            except (SourceError, OSError):
                self._failed[address] = self.clock() + PAUSE
                return self._last(shelf, start), False
            try:
                for old in self._marked(shelf, start):
                    old.unlink(missing_ok=True)
                shelf.keep(name, data)
            except OSError:  # it could not be kept: not asked for again at every page
                self._failed[address] = self.clock() + PAUSE
        return data, True

    @staticmethod
    def _marked(shelf: Shelf, start: str) -> list[Path]:
        """The files kept under that start, whatever their mark, oldest first."""
        found = []
        with contextlib.suppress(OSError):
            for one in shelf.folder.glob(f"{glob.escape(start)}*.json"):
                if one.name.startswith(start) and _MARKED.fullmatch(one.name[len(start) :]):
                    found.append((one.stat().st_mtime_ns, one))
        return [one for _, one in sorted(found)]

    def _last(self, shelf: Shelf, start: str) -> bytes:
        for one in reversed(self._marked(shelf, start)):
            with contextlib.suppress(OSError):
                return one.read_bytes()
        return b""

    # -- the pictures --

    def picture(self, shelf: Shelf, path: str, *, fetch: bool = True) -> FileRef | None:
        """An icon or a capture the source names, read once and kept; None when there is none."""
        folder, kept = self.folder / "pictures", shelf.pictures.get(path)
        there = folder / str(kept[0]) if kept is not None and _PICTURE.fullmatch(str(kept[0])) else None
        if there is not None and not there.is_file():
            there = None
        fresh = there is not None and kept is not None and self.clock() - float(kept[1]) < PICTURES_FOR
        address = shelf.picture_address(path)
        if fetch and not fresh and self._failed.get(address, 0) <= self.clock():
            try:
                data = self.fetcher.get(address, open_source.MAX_PICTURE, own=shelf.own).data
                kind = image_kind(data)
                if kind is None:
                    raise SourceError("not a picture")
                name = f"{hashlib.sha256(data).hexdigest()}.{kind}"
                if not (folder / name).is_file():
                    if _weight(folder) + len(data) > MAX_PICTURES:
                        raise SourceError("the pictures take all the room they may")
                    folder.mkdir(parents=True, exist_ok=True)
                    tmp = folder / f".{name}.{threading.get_ident()}.tmp"
                    tmp.write_bytes(data)
                    tmp.replace(folder / name)
                there = folder / name
                shelf.pictures[path] = [name, self.clock()]
            except (SourceError, OSError) as error:
                log.debug("a picture of %s could not be read: %s", shelf.host, error)
                self._failed[address] = self.clock() + PAUSE
        if there is None:
            return None
        extension = there.suffix[1:]
        return FileRef(str(there), there.stat().st_size, there.stem, TYPES[extension])

    def shown(self, shelf: Shelf, ident: str, shot: int | None = None, *, small: bool = False) -> FileRef | None:
        """The icon of a homebrew, or one of its captures, for a page."""
        if shot is None:
            row = shelf.row(ident)
            return self.picture(shelf, row.icon) if row is not None and row.icon is not None else None
        shots = self.sheet(shelf, ident, fetch=False).shots
        if not 0 <= shot < len(shots):
            return None
        return self.picture(shelf, shots[shot].small if small else shots[shot].file)

    # -- what is offered --

    def _taken(self, shelf: Shelf, ident: str) -> bool:
        """Whether a homebrew is to be served, as far as its line in the list tells."""
        row, config = shelf.row(ident), shelf.config
        if row is None or ident in self.choices.refused(config.url):
            return False
        if ident in self.choices.chosen(config.url):
            return True
        if config.mode != "all" or not row.installs:
            return False
        enough = not config.level or row.quality >= open_source.LEVELS.index(config.level) + 1
        # One that was served and now has a risk is looked at: it is held back, and said to be.
        return enough and (config.risky or row.risk is None or ident in self.served[shelf.key])

    def _held(self, shelf: Shelf, sheet: Sheet) -> list[str]:
        """The grave risks nobody accepted: of a homebrew chosen by hand, those it had not then."""
        chosen = self.choices.chosen(shelf.config.url).get(sheet.id)
        if chosen is None and shelf.config.mode == "all" and shelf.config.risky:
            return []
        return sorted(sheet.grave - (chosen or frozenset()), key=open_source.weight)

    def identity(self, shelf: Shelf, ident: str) -> str:
        """The Lantern id of a homebrew. A second source that calls itself like a first one gets a name of its own:
        what one offers never passes for an update of the other's."""
        said = shelf.source.id if shelf.source is not None else ""
        free = shelf.config.url == BIVOUAC or not said.startswith("dev.boreale.")
        for one in self.shelves.values():
            if one is shelf:
                break
            free = free and (one.source is None or one.source.id != said)
        return f"{said}.{ident}" if free else f"local.s{shelf.key[:8]}.{ident}"

    def _own_repository(self, sheet: Sheet) -> bool:
        """Whether the settings already follow the project on GitHub, which wins."""
        return _github(sheet.repository) in {repo.lower() for repo in self.followed()}

    # -- the projects followed on GitHub --

    def risks_of(self, names: set[str], number: int) -> tuple[dict[str, Known], set[str]]:
        """What the sources say of the risks of one project of GitHub, known by GitHub's number for it or by its
        `owner/name` (in lower case), by source; and the sources that could not say all of it, whose last word
        stands. Only the sheets of the homebrew their lists mark with a risk are read, and kept like any other."""
        found: dict[str, Known] = {}
        unknown: set[str] = set()
        for key, shelf in list(self.shelves.items()):
            if not shelf.config.enabled:
                continue
            if shelf.source is None:
                unknown.add(key)
                continue
            risks: dict[tuple[str, str], Risk] = {}
            graves: set[str] = set()
            accepted: set[str] = set()
            answers = True
            for ident, by_console in list(shelf.rows.items()):
                if all(row.risk is None for row in by_console.values()):
                    continue
                if self._halted():
                    unknown.add(key)
                    break
                sheet, fresh = self._marked_sheet(shelf, ident, fetch=answers)
                if not fresh:  # nothing more is asked of a source that does not answer
                    answers = False
                    unknown.add(key)
                if sheet is None:
                    continue
                repository = _github(sheet.repository)
                if not (number and sheet.repository_id == number) and repository not in names:
                    continue
                risks |= {(risk.kind, risk.what): risk for risk in sheet.risks or ()}
                graves |= sheet.grave
                if self._taken(shelf, ident):
                    accepted |= sheet.grave - set(self._held(shelf, sheet))
            if risks:
                ordered = tuple(sorted(risks.values(), key=lambda risk: open_source.weight(risk.kind)))
                found[key] = Known(ordered, frozenset(accepted & graves))
        return found, unknown

    def _marked_sheet(self, shelf: Shelf, ident: str, *, fetch: bool) -> tuple[Sheet | None, bool]:
        """The sheet of a homebrew with a risk, read when its `rev` moved, and whether it is that of its list; else
        the copy kept, if there is one."""
        address = shelf.address(shelf.source.sheet(ident)) if shelf.source is not None else ""
        fetch = fetch and self._failed.get(address, 0) <= self.clock()
        try:
            return self.sheet(shelf, ident, fetch=fetch), True
        except (SourceError, OSError):
            if fetch:
                self._failed[address] = self.clock() + PAUSE
        try:
            return open_source.sheet((shelf.folder / f"app-{ident}.json").read_bytes(), ident), False
        except (SourceError, OSError):
            return None, False

    def _settle(self, shelf: Shelf, *, fetch: bool) -> None:
        """Brings what is served in line with what was read and chosen. Without `fetch`, from the disk alone."""
        served, now = self.served[shelf.key], self.clock()
        if shelf.source is None:
            return
        for ident in [*served]:
            if not self._taken(shelf, ident):
                self._drop(shelf, ident)
        wanted = [ident for ident in shelf.rows if self._taken(shelf, ident)]
        for ident in wanted:
            if self._halted():
                return
            name = self.identity(shelf, ident)
            one = served.get(ident)
            if one is not None and one.ident != name:
                self._drop(shelf, ident)
                one = None
            if one is None:
                one = Served(name)
            row = shelf.row(ident)
            if row is None or (fetch and one.next > now and one.error and one.rev == row.rev):
                continue
            try:
                sheet = self.sheet(shelf, ident, fetch=fetch)
            except (SourceError, OSError) as error:
                if fetch:
                    one.error, one.next = str(error), now + RETRY
                    served[ident] = one
                continue
            self._offer(shelf, sheet, one, fetch=fetch)
        self._publish(shelf, fetch=fetch)

    def _offer(self, shelf: Shelf, sheet: Sheet, one: Served, *, fetch: bool) -> None:
        """Gets the files of a homebrew that is wanted; `_publish` then says it to the library."""
        served, row = self.served[shelf.key], shelf.row(sheet.id)
        held = self._held(shelf, sheet)
        by_hand = sheet.id in self.choices.chosen(shelf.config.url)
        if self._own_repository(sheet) or row is None:
            self._drop(shelf, sheet.id)
            return
        if not by_hand and not shelf.config.risky and sheet.risks and not (held and (one.packages or one.held)):
            self._drop(shelf, sheet.id)  # the mode `all` leaves it out without a word: nobody chose it
            return
        served[sheet.id] = one
        if held:
            if one.held != held:
                log.warning("homebrew %s is no longer offered: %s", one.ident, ", ".join(held))
                self.event("homebrew_held", one.ident, ", ".join(held))
            one.held, one.error, one.path, one.rev = held, "", "", row.rev
            one.pulled = True
            if not one.frozen:  # no older version is left to be gone back to
                one.previous = {}
            return
        one.held = []
        files = {f.console: f for f in sheet.files if f.console in shelf.consoles}
        hashes = {console: f.sha256 or "" for console, f in files.items()}
        listed = {f.console: f.sha256 or "" for f in sheet.files if f.console in CONSOLES}
        there = one.packages and self._there(one.packages)
        asks = self.choices.asks(shelf.config.url, sheet.id)
        if one.frozen:
            if there:
                one.rev = row.rev
                return
            one.frozen, one.previous = False, {}  # nothing left to hold on to
        if there and hashes == one.hashes and listed == one.listed and not one.error:
            one.rev, one.pulled, one.waiting = row.rev, False, {}
            one.said = _said(f for c, f in files.items() if c in {p["console"] for p in one.packages})
            return
        # A file the consoles were never offered: not one of those served, nor one the sheet already listed.
        unseen = set(hashes.values()) - set(one.hashes.values()) - set(one.listed.values())
        wait = asks and there and bool(unseen)
        waited = one.waiting
        if wait and waited.get("hashes") == hashes and self._there(waited.get("packages", [])):
            one.rev, one.pulled, one.error, one.path = row.rev, False, "", ""
            return  # taken already: it waits
        if not fetch:
            return
        try:
            packages = self._packages(shelf, one.ident, sheet, files)
        except Unservable as error:
            one.error, one.path, one.next = str(error), error.path, self.clock() + UNTIL_IT_MOVES
        except SourceError as error:
            one.error, one.path, one.next = str(error), "", self.clock() + RETRY
            if isinstance(error, open_source.Different):
                self._again(shelf)
        except OSError as error:
            log.warning("homebrew %s could not be kept: %s", one.ident, error.strerror or error)
            one.error, one.path = "The bridge could not write it on its disk.", ""
            one.next = self.clock() + RETRY
        else:
            with self._lock:
                if one.frozen:
                    return  # somebody went back while the file was coming
                if wait:
                    self._keep_waiting(one, row.version, files=files, hashes=hashes, listed=listed, packages=packages)
                    one.rev, one.pulled = row.rev, False
                    return
                one.waiting = {}
                moved = any(one.hashes[c] != hashes[c] for c in hashes.keys() & one.hashes.keys())
                if moved:  # not the first file taken: another one than before
                    self._came.append((one.ident, row.version))
                    before = {key: getattr(one, key) for key in _VERSION}
                    one.previous = {} if one.pulled else before
                # The same content with other `consoles` is not a new version: its build stays.
                if not (hashes == one.hashes and _content(packages) == _content(one.packages)):
                    published = max((_stamp(f.date) for f in files.values()), default=0)
                    one.build = max(published, one.build + 1)
                    log.info("homebrew %s: version %s is here", one.ident, row.version)
                one.hashes, one.listed, one.packages = hashes, listed, packages
                one.error, one.path, one.next = "", "", 0.0
                one.said = _said(f for c, f in files.items() if c in {p["console"] for p in packages})
                one.pulled = False
        one.rev = row.rev

    def _keep_waiting(
        self,
        one: Served,
        version: str,
        *,
        files: Mapping[str, open_source.File],
        hashes: dict[str, str],
        listed: dict[str, str],
        packages: list[dict[str, Any]],
    ) -> None:
        """Keeps a new version aside until a person accepts it: what is served does not move."""
        if not one.said:  # a state written before this was kept: the entry served says which version it is
            served = next((h for h in self.library.homebrew(()) if h.id == one.ident), None)
            one.said = {"version": served.version} if served is not None else {}
        new = hashes != one.waiting.get("hashes")
        consoles = {p["console"] for p in packages}
        said = _said(f for c, f in files.items() if c in consoles)
        one.waiting = {"said": said, "hashes": hashes, "listed": listed, "packages": packages}
        one.error, one.path, one.next = "", "", 0.0
        if new:
            log.info("homebrew %s: version %s waits for an approval", one.ident, version)
            self._new_waiting.append((one.ident, version))

    def approve(self, key: str, ident: str, shown: str) -> bool:
        """Serves the version that waits, as the page showed it: False when that can no longer be done. SourceError
        when its sheet cannot be read."""
        shelf = self.shelf(key)
        self.sheet(shelf, ident)  # what is served is written from it
        with self._lock:
            one = self.served[key].get(ident)
            if one is None or one.frozen or one.held or not one.waiting:
                return False
            packages = one.waiting.get("packages", [])
            if not packages or token(packages) != shown or not self._there(packages):
                return False
            current = {name: getattr(one, name) for name in _VERSION}
            one.previous = {} if one.pulled else current
            for name in _VERSION:
                setattr(one, name, type(current[name])(one.waiting.get(name, ())))
            one.waiting, one.pulled = {}, False
            one.build = max(_stamp(one.said.get("date")), one.build + 1)
        self._publish(shelf, fetch=False)
        self._save()
        return True

    def set_asks(self, key: str, ident: str, on: bool) -> None:
        """Whether a new version of a homebrew waits for a person. Turned off, the one waiting is served at once."""
        shelf = self.shelf(key)
        self.choices.set_asks(shelf.config.url, ident, on)
        one = self.served[key].get(ident)
        if not on and one is not None and one.waiting:
            with contextlib.suppress(SourceError, OSError):
                self.approve(key, ident, token(one.waiting.get("packages", [])))
        self.wake()

    def waiting(self) -> list[tuple[Shelf, App]]:
        """The homebrew with a new version that waits for a person."""
        return [
            (shelf, app)
            for shelf in self.shelves.values()
            if shelf.config.enabled
            for ident, one in [*self.served[shelf.key].items()]
            if one.waiting and not one.frozen and not one.held and (app := self.app(shelf, ident)) is not None
        ]

    def _there(self, packages: Iterable[Mapping[str, Any]]) -> bool:
        return all((self.folder / "files" / str(p.get("file"))).is_file() for p in packages)

    def _packages(
        self, shelf: Shelf, ident: str, sheet: Sheet, files: Mapping[str, open_source.File]
    ) -> list[dict[str, Any]]:
        """The packages of the consoles that can have one: at least one of them, or `Unservable` says why not."""
        out: list[dict[str, Any]] = []
        refused: Unservable | None = None
        for console in CONSOLES:
            if (file := files.get(console)) is None:
                continue
            try:
                if (why := homebrew_packages.refusal(file)) is not None:
                    raise Unservable(why)
                made = homebrew_packages.pack(self._author(shelf, file).read_bytes(), file, ident)
            except Unservable as error:
                refused = refused or error
                continue
            package = made.package
            if homebrew_packages.states_no_console(made) and (published := _listed_for(sheet, file)):
                package = replace(package, consoles=published)
            twin = next((o for o in out if o["package"]["manifest_sha256"] == package.manifest_sha256), None)
            if twin is not None:  # the same thing for both consoles
                said = twin["package"].get("consoles")
                if said and package.consoles:
                    twin["package"]["consoles"] = sorted({*said, *package.consoles})
                continue
            said = {c for one in out for c in one["package"].get("consoles") or ()}
            if out and (not package.consoles or said & set(package.consoles)):
                continue  # two packages must say which console each is for
            target = self.folder / "files" / package.sha256
            if not target.is_file():
                tmp = target.with_name(f".{target.name}.tmp")
                tmp.write_bytes(made.data)
                tmp.replace(target)
            out.append({"console": console, "file": package.sha256, "package": package.to_json()})
        if not out:
            raise refused or Unservable("The source gives no file to download: only its author's page.")
        return out

    def _author(self, shelf: Shelf, file: open_source.File) -> Path:
        """The author's file, downloaded unless it is here."""
        if file.url is None or file.size is None or file.sha256 is None:
            raise Unservable("The source gives no file to download: only its author's page.")
        target = self.folder / "files" / file.sha256
        if not target.is_file() or target.stat().st_size != file.size:
            self.fetcher.save(file.url, target, size=file.size, sha256=file.sha256, own=shelf.own)
        return target

    def _drop(self, shelf: Shelf, ident: str) -> None:
        one = self.served[shelf.key].pop(ident, None)
        if one is not None:
            self.library.remove_homebrew(PLATFORM, one.ident)

    def _publish(self, shelf: Shelf, *, fetch: bool) -> None:
        """Says to the library what is served of a source, and nothing when nothing moved."""
        there = {entry.id: entry for entry in self.library.homebrew(())}
        served = self.served[shelf.key]
        for ident, one in [*served.items()]:
            if not self._taken(shelf, ident):  # left out while its file was coming
                self._drop(shelf, ident)
                continue
            if one.blocked or not one.packages:
                if one.ident in there:
                    self.library.remove_homebrew(PLATFORM, one.ident)
                continue
            try:
                sheet = self.sheet(shelf, ident, fetch=False)
                entry, files = self._entry(shelf, sheet, one, fetch=fetch)
                if (old := there.get(one.ident)) is not None and _same(old, entry):
                    continue
                self.library.add_homebrew(entry, files)
            except SourceError:
                continue  # its sheet moved and could not be read: what is served stays
            except (ValueError, KeyError, TypeError, OSError) as error:
                log.warning("homebrew %s cannot be served: %s", one.ident, error)
                one.error, one.packages, one.next = (
                    "The library of this server refuses this homebrew.",
                    [],
                    self.clock() + EVERY,
                )
                self.library.remove_homebrew(PLATFORM, one.ident)

    def _entry(self, shelf: Shelf, sheet: Sheet, one: Served, *, fetch: bool) -> tuple[Homebrew, dict[str, FileRef]]:
        """A homebrew as Lantern says it: its risks first, in its texts, since the entry has no field for them."""
        made = [Package.from_json({k: v for k, v in p["package"].items() if k != "chunks"}) for p in one.packages]
        files = {}
        for package in made:
            path = self.folder / "files" / package.sha256
            files[package.file] = FileRef(str(path), package.size, package.sha256)
        used = [f for f in sheet.files if f.console in {p["console"] for p in one.packages}]
        said = one.said or _said(used)  # a state written before this was kept: the sheet is that of its version
        if not said:
            raise ValueError("its sheet lists no file for these consoles")
        firmware = str(said.get("firmware") or "") or None
        needs = [
            {"id": found.ident, "min_build": 1}
            for link in sheet.links.get("needs", ())
            if link.id is not None
            and (found := self.served[shelf.key].get(link.id))
            and found.packages
            and not found.blocked
        ]
        images = []
        for image in [sheet.icon, *(shot.file for shot in sheet.shots[:SHOTS])]:
            ref = self.picture(shelf, image, fetch=fetch) if image is not None else None
            images.append(
                {
                    "url": f"{self.library.base}/v1/media/{self.library.add_media(ref, Path(ref.path).suffix[1:])}",
                    "sha256": ref.sha256,
                }
                if ref is not None
                else None
            )
        sysmodule = any(
            entry.path.startswith("/atmosphere/contents/") for package in made for entry in package.manifest or ()
        )
        kind = _KINDS.get(sheet.category or "", "tool" if sheet.category in _TOOLS else "app")
        warning = warning_of(sheet.risks)
        raw: dict[str, Any] = {
            "id": one.ident,
            "platform": PLATFORM,
            "kind": "sysmodule" if sysmodule else kind,
            "name": sheet.name,
            "author": sheet.owner,
            "version": str(said.get("version", "")),
            "build": one.build,
            "license": sheet.license if sheet.license and re.fullmatch(r"[A-Za-z0-9.+ ()-]+", sheet.license) else None,
            "source": sheet.repository,
            "language": "en",
            "summary": warning + sheet.summary,
            "description": describe(sheet, shelf),
            "tags": [sheet.category] if sheet.category else None,
            "updated": f"{said['date']}T00:00:00Z" if said.get("date") else None,
            "icon": images[0],
            "screenshots": [image for image in images[1:] if image is not None],
            "package": made[0].to_json(),
            "console_packages": [package.to_json() for package in made[1:]],
        }
        if firmware or needs:
            text = " ".join(sheet.needs) or (f"Firmware {firmware} or later" if firmware else "Another homebrew")
            raw["requires"] = {
                "text": text,
                **({"min": {"firmware": firmware}} if firmware else {}),
                **({"homebrew": needs[:32]} if needs else {}),
            }
        return Homebrew.from_json({k: v for k, v in raw.items() if v not in (None, "", [])}), files

    # -- the disk --

    def tidy(self) -> int:
        """Removes the files nothing names any more; how many. One still being read by a console stays until the next
        time (Windows does not let go of it)."""
        with self._lock:
            files = {
                str(p.get("file"))
                for apps in self.served.values()
                for one in apps.values()
                for p in [*one.packages, *one.previous.get("packages", []), *one.waiting.get("packages", [])]
            }
            pictures = {str(kept[0]) for shelf in self.shelves.values() for kept in shelf.pictures.values()}
        gone = 0
        for folder, named in ((self.folder / "files", files), (self.folder / "pictures", pictures)):
            with contextlib.suppress(OSError):
                for path in list(folder.iterdir()):
                    if path.name not in named and not path.name.startswith("."):
                        with contextlib.suppress(OSError):
                            path.unlink()
                            gone += 1
        with contextlib.suppress(OSError):
            for path in list(self.folder.iterdir()):
                if path.is_dir() and re.fullmatch(r"[0-9a-f]{16}", path.name) and path.name not in self.shelves:
                    shutil.rmtree(path, ignore_errors=True)
        for shelf in self.shelves.values():
            with contextlib.suppress(OSError):
                for path in list(shelf.folder.glob("app-*.json")):
                    if shelf.rows and path.name[4:-5] not in shelf.rows:
                        path.unlink()
        return gone

    # -- the thread --

    def run(self, stop: threading.Event) -> None:
        self._bridge = stop
        while not stop.is_set():
            self.pass_()
            self._wake.wait(60)
            self._wake.clear()

    def pass_(self) -> None:
        """One turn: reads the sources whose time has come, then brings what is served in line. A turn with nothing new
        reads nothing, not even the disk."""
        stirred, self._stirred = self._stirred, False
        worked = False
        for shelf in self.shelves.values():
            if not shelf.config.enabled or self._halted():
                continue
            due = self.readings[shelf.key].next <= self.clock()
            if due:
                self.read(shelf)
            again = any(one.error and one.next <= self.clock() for one in [*self.served[shelf.key].values()])
            if due or stirred or again:
                self._settle(shelf, fetch=True)
                worked = True
        if worked and not self._halted():
            self.tidy()
            self._save()
            self.settled()
        self.announce()

    def announce(self) -> None:
        """Says the new versions taken since the last time, together so that they make one notice, and each homebrew
        that could not be fetched for `LASTING`, once for as long as it lasts."""
        came, self._came = self._came, []
        for ident, version in came:
            self.event("homebrew_version", ident, version)
        waiting, self._new_waiting = self._new_waiting, []
        for ident, version in waiting:
            self.event("homebrew_waiting", ident, version)
        now, moved = self.clock(), False
        for key, shelf in self.shelves.items():
            if not shelf.config.enabled:
                continue
            for one in [*self.served[key].values()]:
                # A file that was never here and is refused for good is said on its page: nothing is waiting for it.
                failing = bool(one.error) and not one.held and (bool(one.packages) or one.next - now <= RETRY)
                since = (one.since or now) if failing else 0.0
                told = one.told and failing
                if failing and not told and now - since >= LASTING:
                    self.event("homebrew_failing", one.ident)
                    told = True
                if (since, told) != (one.since, one.told):
                    one.since, one.told, moved = since, told, True
        if moved:
            self._save()

    def lasting(self) -> int:
        """How many homebrew of the sources could not be fetched for `LASTING`."""
        return sum(
            one.told
            for key, shelf in self.shelves.items()
            if shelf.config.enabled
            for one in [*self.served[key].values()]
        )

    def wake(self) -> None:
        self._stirred = True
        self._wake.set()

    def recheck(self, key: str | None = None) -> None:
        """Reads a source again now, or all of them, and tries again what failed."""
        for one, reading in self.readings.items():
            if key in (None, one):
                reading.next = 0.0
                for served in self.served[one].values():
                    served.next = 0.0
        self._failed.clear()
        self._spoken.clear()
        self.wake()

    def close(self) -> None:
        self._stop.set()
        self.fetcher.close()

    # -- choosing --

    def shelf(self, key: str) -> Shelf:
        shelf = self.shelves.get(key)
        if shelf is None or not shelf.config.enabled:
            raise SourceError("This source is not in the settings, or it is turned off.")
        return shelf

    def choose(self, key: str, ident: str) -> Sheet:
        """Offers a homebrew, with the risks its sheet has now; it is fetched in a moment."""
        shelf = self.shelf(key)
        sheet = self.sheet(shelf, ident)
        self.choices.set(shelf.config.url, ident, sheet.grave)
        if (one := self.served[key].get(ident)) is not None:
            if one.frozen and one.held:  # the risk is accepted for the version held onto
                one.pulled = False
            elif one.frozen and one.pulled:  # what a risk took off does not come back this way
                self.follow(key, ident)
            one.next = 0.0
        self.wake()
        return sheet

    def leave_out(self, key: str, ident: str) -> None:
        """Offers it no longer: it leaves the library at once, and its file with it."""
        shelf = self.shelf(key)
        self.choices.set(shelf.config.url, ident, None)
        with self._lock:
            self._drop(shelf, ident)
        self.wake()

    # -- going back --

    def go_back(self, key: str, ident: str, shown: str) -> bool:
        """Serves the version kept from before, as the page showed it, and holds the homebrew there: False when that
        can no longer be done. SourceError when its sheet cannot be read."""
        shelf = self.shelf(key)
        self.sheet(shelf, ident)  # what is served is written from it
        with self._lock:
            one = self.served[key].get(ident)
            if one is None or one.frozen or one.held or not one.previous:
                return False
            packages = one.previous.get("packages", [])
            if not packages or token(packages) != shown or not self._there(packages):
                return False
            self._swap(one)
            one.frozen = True
        self._publish(shelf, fetch=False)
        self._save()
        return True

    def follow(self, key: str, ident: str) -> bool:
        """Follows the versions of a homebrew again: the newer one is served at once."""
        shelf = self.shelf(key)
        with self._lock:
            one = self.served[key].get(ident)
            if one is None or not one.frozen:
                return False
            one.frozen = False
            if one.previous and self._there(one.previous.get("packages", [])):
                gone = one.pulled
                self._swap(one)
                one.pulled = bool(one.held)
                if gone or one.held:  # what a risk took off is not kept
                    one.previous = {}
        self._publish(shelf, fetch=False)
        self._save()
        self.wake()
        return True

    @staticmethod
    def _swap(one: Served) -> None:
        """The version served and the one kept change places; the one now served gets a later build."""
        current = {key: getattr(one, key) for key in _VERSION}
        for key in _VERSION:
            setattr(one, key, type(current[key])(one.previous.get(key, ())))
        one.previous = current
        one.build += 1
        one.error, one.path, one.next = "", "", 0.0

    # -- what the pages and the API say --

    def app(self, shelf: Shelf, ident: str, summaries: Mapping[str, str] | None = None) -> App | None:
        row = shelf.row(ident)
        if row is None:
            return None
        one, found = self.served[shelf.key].get(ident), shelf.rows[ident]
        taken = self._taken(shelf, ident)
        installs = any(each.installs for each in found.values())
        why = one.error if one is not None else ""
        if one is not None and one.blocked:
            state = HELD
        elif one is not None and one.packages:
            state = OFFERED
        elif why:
            state = FAILED
        elif not taken:
            state = NONE
        else:
            state = COMING
            with contextlib.suppress(SourceError):
                if self._own_repository(self.sheet(shelf, ident, fetch=False)):
                    state = FOLLOWED
        if not why and not installs:
            why = "The source does not say where it goes on the SD card: it is installed by hand."
        return App(
            shelf.key,
            row,
            tuple(CONSOLES[console] for console in CONSOLES if console in found),
            state,
            taken,
            installs,
            why,
            (summaries or {}).get(ident, row.summary),
            tuple(one.held) if one is not None else (),
            self.choices.asks(shelf.config.url, ident),
            str(one.waiting.get("said", {}).get("version", ""))
            if one is not None and not one.frozen and not one.held
            else "",
        )

    def apps(self, shelf: Shelf, language: str = "en") -> list[App]:
        """Every homebrew of a source, its summary in the reader's language when the source has it."""
        summaries: dict[str, str] = {}
        for console in reversed(shelf.consoles):
            summaries |= self.texts(shelf, f"list-{console}", language)
        return [app for ident in shelf.rows if (app := self.app(shelf, ident, summaries)) is not None]

    def linked(self, shelf: Shelf, links: Iterable[Link], language: str = "en") -> list[tuple[Link, App | None]]:
        """The homebrew of links, each with what the source says of it; the best rated first."""
        summaries = {k: v for c in shelf.consoles for k, v in self.texts(shelf, f"list-{c}", language).items()}
        found = [(link, self.app(shelf, link.id, summaries) if link.id else None) for link in links]
        return sorted(found, key=lambda one: best_first(one[1].row) if one[1] is not None else (9, 9, ""))

    def similar(self, shelf: Shelf, sheet: Sheet, language: str = "en", most: int = 6) -> list[App]:
        """Those that do the same, the best rated first: what the source says or, when it says nothing, its category."""
        given = [link for link in sheet.links.get("similar", ()) if link.id in shelf.rows]
        if not given and sheet.category:
            others = [ident for ident in shelf.rows if ident != sheet.id]
            given = [Link(id=o) for o in others if (row := shelf.row(o)) is not None and row.category == sheet.category]
        return [app for _, app in self.linked(shelf, given, language) if app is not None][:most]

    def held(self) -> list[tuple[Shelf, App]]:
        """The homebrew taken off the offer by a risk, which waits for somebody to decide."""
        return [
            (shelf, app)
            for shelf in self.shelves.values()
            if shelf.config.enabled
            for ident, one in [*self.served[shelf.key].items()]
            if one.blocked and (app := self.app(shelf, ident)) is not None
        ]

    def failing(self) -> list[tuple[Shelf, str]]:
        """The sources that cannot be read although something is offered from them."""
        return [
            (shelf, self.readings[key].error)
            for key, shelf in self.shelves.items()
            if shelf.config.enabled and self.readings[key].error and self.served[key]
        ]

    def counts(self, key: str) -> dict[str, int]:
        """How many homebrew of a source are in each state that says something."""
        found = [*self.served[key].values()]
        return {
            OFFERED: sum(bool(one.packages) and not one.blocked for one in found),
            HELD: sum(one.blocked for one in found),
            FAILED: sum(bool(one.error) and not one.packages and not one.blocked for one in found),
        }


_PICTURE = re.compile(r"[0-9a-f]{64}\.(?:png|jpg|gif|webp)")
_MARKED = re.compile(r"[0-9a-f]{16}\.json")  # the end of the name of a file of translations: its mark


def _made[T](kind: type[T], row: object, **fixed: Any) -> T:
    """A dataclass from what the state file says of it: a field of another type than its own is left out."""
    blank = kind(**fixed)
    said = row if isinstance(row, dict) else {}
    fields = kind.__dataclass_fields__  # type: ignore[attr-defined]
    good = {k: v for k, v in said.items() if k in fields and k not in fixed and _alike(v, getattr(blank, k))}
    return replace(blank, **good)  # type: ignore[type-var]


def _alike(value: object, like: object) -> bool:
    if isinstance(like, float):
        return isinstance(value, int | float) and not isinstance(value, bool)
    return isinstance(value, type(like)) and isinstance(value, bool) == isinstance(like, bool)


def _rev(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()[:16]


def _listed_for(sheet: Sheet, file: open_source.File) -> list[str] | None:
    """The consoles the publisher lists this same file for (L-8.2-14), by Lantern's names. None when it lists it to be
    installed in another way for one of them: each way is a package of its own, and neither could name them all."""
    same = [one for one in sheet.files if one.console in CONSOLES and one.sha256 == file.sha256]
    if any(one.install is not None and one.install != file.install for one in same):
        return None
    return sorted(CONSOLES[one.console] for one in same) or None


def _content(packages: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """What the packages hold, whatever they say of it."""
    return sorted((str(p.get("file")), str(p.get("package", {}).get("manifest_sha256"))) for p in packages)


def _stamp(day: str | None) -> int:
    try:
        return int(datetime.fromisoformat(f"{day}T00:00:00+00:00").timestamp())
    except ValueError:
        return 1


def _dotted(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _same(old: Homebrew, new: Homebrew) -> bool:
    """Whether two entries say the same, but for the addresses the library gave to the files."""

    def said(entry: Homebrew) -> dict[str, Any]:
        out = entry.to_json()
        out.pop("schema", None)
        packages = [entry.package, *(entry.console_packages or [])]
        out["package"], out["console_packages"] = None, None
        return {**out, "": [replace(p, file="", chunks=None).to_json() for p in packages]}

    return said(old) == said(new) and len(packages_of(old)) == len(packages_of(new))


def best_first(row: Row) -> tuple[int, int, str]:
    """The order of what is proposed: the best level first, then those without a known risk."""
    return (-row.quality, 0 if row.risk is None else 3 - min(open_source.weight(row.risk), 2), row.name.casefold())


def warning_of(risks: tuple[Risk, ...] | None) -> str:
    """What a summary says first: the gravest risk, the risks being given gravest first."""
    return _WARNINGS.get(risks[0].kind, "Known risk.") + " " if risks else ""


def risks_text(risks: Iterable[Risk]) -> str:
    """The block a description starts with."""
    lines = [
        f"{_WARNINGS.get(risk.kind, 'Known risk.')} {risk.what}" + (f" — {risk.protect}" if risk.protect else "")
        for risk in risks
    ]
    return "KNOWN RISKS\n" + "\n".join(f"- {one}" for one in lines)


def _github(address: str | None) -> str:
    """`owner/name` in lower case of the address of a repository of GitHub, or ""."""
    found = re.fullmatch(r"https://github\.com/([^/]+/[^/]+?)(?:\.git)?/?", address or "", re.IGNORECASE)
    return found[1].lower() if found else ""


def describe(sheet: Sheet, shelf: Shelf) -> str:
    """The description the consoles show, in English: the risks, then what it does, then where it comes from."""
    parts = []
    if sheet.risks:
        parts.append(risks_text(sheet.risks))
    elif sheet.risks is None:
        parts.append("Nobody has looked for its risks.")
    if sheet.upkeep in ("unmaintained", "archived") or sheet.links.get("replacements"):
        after = [
            link.name or (row.name if (row := shelf.row(link.id or "")) else "")
            for link in sheet.links.get("replacements", ())
        ]
        named = ", ".join(one for one in after if one)
        parts.append("Its author no longer maintains it." if sheet.upkeep in ("unmaintained", "archived") else "")
        parts[-1] = (parts[-1] + (f" To use instead: {named}." if named else "")).strip()
    parts.append(sheet.summary)
    if sheet.features:
        parts.append("\n".join(f"- {one}" for one in sheet.features))
    parts += [" ".join(sheet.know)] if sheet.know else []
    parts += [f"It also needs: {'; '.join(sheet.needs)}"] if sheet.needs else []
    parts.append(f"From the homebrew source {shelf.name} ({shelf.host}).")
    text = "\n\n".join(part for part in parts if part)
    while len(text.encode()) > 4000:  # SPEC.md § 13
        text = text[: len(text) - 200].rstrip() + "…"
    return text
