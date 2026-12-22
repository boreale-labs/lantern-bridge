# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A RomM as a source: its REST API lists the Switch files, and the bridge relays them.

RomM keeps libraries of every console; only its ``switch`` and ``switch-2`` platforms are read. It is reached with
a client API token that needs two rights, ``roms.read`` and ``platforms.read``, never with a user's password.

RomM numbers its files, and a scan or a rebuilt database numbers them again. The index therefore knows a file by
its path in RomM's library, and the numbers are only kept in memory: a new number never makes a file hashed again,
and a number that no longer stands for the right file is noticed before a byte is relayed.

RomM is not trusted any more than a Tinfoil shop: the same origin rule, the same caps on what is read.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import quote, unquote, urlencode, urlsplit

import httpx
from lantern.server.file_index import Entry

from lantern_bridge.identify import identify
from lantern_bridge.sources.certificates import Door
from lantern_bridge.sources.tinfoil import (
    MAX_DEPTH,
    MAX_FILES,
    LeftOut,
    Listed,
    Shop,
    UpstreamError,
    depth,
    safe_name,
)
from lantern_bridge.split import logical

log = logging.getLogger("lantern_bridge.romm")

#: RomM's names for the consoles whose packages Lantern calls `switch`.
PLATFORMS = frozenset({"switch", "switch-2"})
#: The oldest version the bridge is meant for. An older one is read all the same, with a warning.
OLDEST = (5, 0, 0)
#: Games asked for at once (RomM allows 1000; a game comes with its sheet, so a page is heavy).
PAGE = 250
#: The most bytes read from one answer of the API.
MAX_ANSWER = 16 << 20
MAX_PATH = 1024
#: How many times the list is read again when RomM changes it meanwhile.
ATTEMPTS = 3
#: The shortest time (seconds) between two reads of the list made only to find a file's number again.
RELIST_EVERY = 30.0
#: The most files left out that are named, with the reason (as many as for a folder).
LEFT_OUT_LIMIT = 500

_PACKAGES = frozenset({".nsp", ".nsz", ".xci", ".xcz"})
_ARCHIVES = frozenset({".zip", ".7z", ".rar"})
_VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+_-]{0,39}", re.ASCII)
_NUMBERS = re.compile(r"v?(\d{1,6})\.(\d{1,6})(?:\.(\d{1,6}))?", re.ASCII)
_FILENAME = re.compile(r"filename\*=UTF-8''([^;\s]+)", re.IGNORECASE)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class Moved(UpstreamError):
    """RomM's number for a file is no longer that file's."""


class Unsettled(UpstreamError):
    """The list changed while it was being read."""


@dataclass(frozen=True, slots=True)
class File:
    """A file of RomM's library that the bridge may list."""

    number: int
    path: str
    name: str
    size: int
    mtime_ns: int


def _count(value: object) -> int | None:
    """A whole number that is not negative, or None (a boolean is not a number)."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def safe_path(value: object) -> str | None:
    """A path that stays inside the library: relative, with no dot segment and no control character."""
    if not isinstance(value, str) or not value or len(value) > MAX_PATH:
        return None
    return value if all(safe_name(part) is not None for part in value.split("/")) else None


def modified(value: object) -> int:
    """An ISO 8601 date in nanoseconds since 1970, 0 when there is none that can be read."""
    if not isinstance(value, str) or len(value) > 64:
        return 0
    try:
        when = datetime.fromisoformat(value)
        when = when if when.tzinfo is not None else when.replace(tzinfo=UTC)
        return max(0, (when - _EPOCH) // timedelta(microseconds=1) * 1000)
    except (ValueError, OverflowError):
        return 0


def too_old(version: str | None) -> bool:
    """Whether this RomM is older than the bridge is meant for; a version that is not numbers is not judged."""
    found = _NUMBERS.match(version or "")
    return found is not None and tuple(int(n or 0) for n in found.groups()) < OLDEST


def why_left_out(path: str) -> str | None:
    """Why a file of the library is not offered: `parts`, `archive`, `homebrew` or `id`. None when it is, or when it
    is nothing a console would install (a manual, an image…), which goes without saying."""
    if logical(path) != path:
        return "parts"
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in _PACKAGES:
        return "id" if identify(path) is None else None
    return "archive" if suffix in _ARCHIVES else "homebrew" if suffix == ".nro" else None


class Romm(Shop):
    """One RomM: a `Shop` whose list of files comes from its REST API."""

    oldest = ".".join(map(str, OLDEST))

    def __init__(
        self,
        url: str,
        *,
        token: str | None = None,
        client: httpx.Client | None = None,
        door: Door | None = None,
    ) -> None:
        super().__init__(url, client=client, door=door)
        parts = urlsplit(url)
        self._base = f"{parts.scheme}://{parts.netloc.rsplit('@', 1)[-1]}{parts.path.rstrip('/')}"
        self._token = token
        self._named = False  # true once the server said it is a RomM: the token is not shown before
        self._files: dict[str, File] = {}  # path -> what RomM said of the file, replaced whole at each read
        self._listed: float | None = None
        self._lock = threading.Lock()

    # The API.

    def headers(self, **extra: str) -> dict[str, str]:
        out = {"User-Agent": "lantern-bridge", **extra}
        if self._token is not None and self._named:
            out["Authorization"] = f"Bearer {self._token}"
        return out

    def refused(self, status: int) -> UpstreamError:
        if not self._named and status < 500:
            return UpstreamError(f"this address does not answer as a RomM ({status})")
        if status == 401:
            return UpstreamError(
                "RomM asks for a token: name the variable that holds it in `token_env`"
                if self._token is None
                else "RomM refused the token: it is wrong, expired or revoked"
            )
        if status == 403:
            return UpstreamError("RomM's token lacks a right: it needs roms.read and platforms.read")
        if status == 404:
            return Moved("RomM does not know that address (404)")
        return UpstreamError(f"RomM answered {status}")

    def _ask(self, path: str, **query: str | int | list[int]) -> Any:
        """The JSON at `path` of the API; UpstreamError, which repeats nothing of the answer, when it is not."""
        address = f"{self._base}/api/{path}" + (f"?{urlencode(query, doseq=True)}" if query else "")
        reply = self.get(address, limit=MAX_ANSWER)
        try:
            document = json.loads(reply)
        except (ValueError, RecursionError) as error:
            raise UpstreamError("RomM's answer is not valid JSON") from error
        if depth(document) > MAX_DEPTH:
            raise UpstreamError(f"RomM's answer nests deeper than {MAX_DEPTH} levels")
        return document

    def greet(self) -> None:
        """Ask the server what it is, without the token; anything but a RomM is an error, and never sees it."""
        document = self._ask("heartbeat")
        system = document.get("SYSTEM") if isinstance(document, dict) else None
        version = system.get("VERSION") if isinstance(system, dict) else None
        if not isinstance(version, str):
            raise UpstreamError("this address does not answer as a RomM")
        shown = version if _VERSION.fullmatch(version) else "?"
        if shown != self.version:
            log.info("%s: RomM %s", self._base, shown)
            if too_old(shown):
                log.warning("%s: RomM %s is older than %s and may not be read right", self._base, shown, self.oldest)
        self.version, self.outdated, self._named = shown, too_old(shown), True

    def _platforms(self) -> list[int]:
        """RomM's numbers for the platforms the bridge reads."""
        document = self._ask("platforms")
        if not isinstance(document, list):
            raise UpstreamError("RomM's list of platforms is not a list")
        return sorted(
            number
            for item in document
            if isinstance(item, dict)
            and item.get("slug") in PLATFORMS
            and (number := _count(item.get("id"))) is not None
        )

    def _games(self, platforms: list[int]) -> list[dict[str, Any]]:
        """Every game of these platforms with its files, page after page. The list must be whole: a file missing
        from it would lose its hash, so a list that moves while it is read raises `Unsettled`."""
        games: dict[int, dict[str, Any]] = {}
        total, offset = None, 0
        while total is None or offset < total:
            document = self._ask(
                "roms",
                platform_ids=platforms,
                with_files="true",
                with_char_index="false",
                with_rom_id_index="false",
                with_provider_metadata="false",
                order_by="id",
                limit=PAGE,
                offset=offset,
            )
            items = document.get("items") if isinstance(document, dict) else None
            found = _count(document.get("total")) if isinstance(document, dict) else None
            if not isinstance(items, list) or found is None:
                raise UpstreamError("RomM's list of games is not one")
            if found > MAX_FILES:
                raise UpstreamError(f"RomM lists more than {MAX_FILES} games")
            if total is not None and found != total:
                raise Unsettled("RomM's list kept changing while it was read")
            total = found
            before = len(games)
            for item in items:
                number = _count(item.get("id")) if isinstance(item, dict) else None
                if number is not None:
                    games[number] = item
            if len(games) - before != len(items) or (not items and offset < total):
                raise Unsettled("RomM's list of games is not whole")
            offset += len(items)
        return [game for game in games.values() if _count(game.get("platform_id")) in platforms]

    # Files.

    def _sort(self, games: list[dict[str, Any]]) -> tuple[dict[str, File], list[LeftOut]]:
        """The files the bridge can offer, by path, and those it leaves out, with the reason."""
        files: dict[str, File] = {}
        out: dict[str, LeftOut] = {}
        for game in games:
            raw = game.get("files")
            gone = game.get("missing_from_fs") is True  # said of the game, not of its files
            for item in raw if isinstance(raw, list) else ():
                if not isinstance(item, dict):
                    continue
                number, size = _count(item.get("id")), _count(item.get("file_size_bytes"))
                path = safe_path(item.get("full_path"))
                if number is None or size is None or path is None:
                    continue
                why = why_left_out(path)
                if why is None and identify(path) is None:
                    continue
                if why is None and (gone or item.get("missing_from_fs") is True):
                    why = "missing"
                if why is None:
                    if len(files) >= MAX_FILES:
                        raise UpstreamError(f"RomM lists more than {MAX_FILES} files")
                    name = path.rsplit("/", 1)[-1]
                    files[path] = File(number, path, name, size, modified(item.get("last_modified")))
                    continue
                whole = logical(path)  # the parts of a cut package are one line
                if whole in out:
                    size += out[whole].size
                elif len(out) >= LEFT_OUT_LIMIT:
                    continue
                out[whole] = LeftOut(whole, size, why)
        return files, sorted(out.values(), key=lambda x: x.path)

    def _read(self) -> dict[str, File]:
        """Read the whole list, and keep the number of each file."""
        self.greet()
        platforms = self._platforms()
        games: list[dict[str, Any]] = []
        for attempt in range(1, ATTEMPTS + 1):
            try:
                games = self._games(platforms) if platforms else []
                break
            except Unsettled:
                if attempt == ATTEMPTS:
                    raise
                log.debug("%s: the list changed while it was read, reading it again", self._base)
        if games and not any("files" in game for game in games):
            raise UpstreamError(f"RomM {self.version} does not list the files of its games: update it")
        files, self.left_out = self._sort(games)
        self._files, self._listed = files, time.monotonic()
        log.debug("%s: %d games, %d files, %d left out", self._base, len(games), len(files), len(self.left_out))
        return files

    def listing(self) -> Iterator[Listed]:
        with self._lock:
            files = self._read()
        for file in files.values():
            yield Listed(self._content(file), file.name, file.size)

    def scan(self) -> Iterator[Entry]:
        """The files as index entries, by their path in the library and with their date, so that a file replaced by
        one of the same size is hashed again."""
        with self._lock:
            files = self._read()
        for file in files.values():
            identity = identify(file.path)
            if identity is not None:
                yield Entry(file.path, file.size, file.mtime_ns, identity.priority)

    def _content(self, file: File) -> str:
        return f"{self._base}/api/roms/{file.number}/files/content/{quote(file.name, safe='')}"

    def _known(self, path: str, stale: File | None = None) -> File:
        """What RomM said of a file. The list is read again when it is not known (the bridge just started) or when
        its number is the `stale` one, unless that was just done."""
        file = self._files.get(path)
        if file is not None and file != stale:  # no lock: a download never waits for a list being read
            return file
        with self._lock:
            file = self._files.get(path)
            if (file is None or file == stale) and (
                self._listed is None or time.monotonic() - self._listed >= RELIST_EVERY
            ):
                file = self._read().get(path)
        if file is None or file == stale:
            raise Moved("RomM no longer lists this file")
        return file

    def address(self, path: str) -> str:
        return self._content(self._known(path))

    def check(self, path: str, reply: httpx.Response) -> None:
        """Is this answer about the right file? RomM does not look at the name in the address, only at the number:
        it says which file it sends, and how large it is."""
        file = self._files.get(path)
        if file is None:
            return
        named = _FILENAME.search(reply.headers.get("content-disposition", ""))
        if named is not None and unquote(named.group(1)) != file.name:
            raise Moved("RomM answered with another file")
        size = (
            reply.headers.get("content-range", "").rpartition("/")[2]
            if reply.status_code == 206
            else ("" if "content-encoding" in reply.headers else reply.headers.get("content-length", ""))
        )
        if size.isascii() and size.isdigit() and int(size) != file.size:
            raise Moved("RomM's file is not the size it said")

    def stream(self, path: str, first: int = 0, length: int | None = None) -> Iterator[bytes]:
        """The bytes of a file. When its number changed since the list was read, the list is read again, once, and
        nothing of another file is ever passed on."""
        file = self._known(path)
        try:
            yield from super().stream(path, first, length)
        except Moved:  # only said before the first byte
            log.info("%s: a file changed number, reading the list again", self._base)
            self._known(path, stale=file)
            yield from super().stream(path, first, length)
