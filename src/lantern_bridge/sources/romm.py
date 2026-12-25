# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A RomM as a source: its REST API lists the Switch files, which the bridge relays, and gives their sheets.

RomM keeps libraries of every console; only its ``switch`` and ``switch-2`` platforms are read. It is reached with
a client API token that needs two rights, ``roms.read`` and ``platforms.read``, never with a user's password.

RomM numbers its files, and a scan or a rebuilt database numbers them again. The index therefore knows a file by
its path in RomM's library, and the numbers are only kept in memory: a new number never makes a file hashed again,
and a number that no longer stands for the right file is noticed before a byte is relayed.

RomM does not say which title a game is: its sheet goes to the title its files are, by their name or their header. The
covers and the screenshots are the ones RomM keeps itself; the addresses it notes elsewhere (``url_cover``) are never
followed.

RomM is not trusted any more than a Tinfoil shop: the same origin rule, the same caps on what is read.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import quote, unquote, urlencode, urlsplit

import httpx
from lantern import ratings
from lantern.server.file_index import Entry

from lantern_bridge.atlas import genres_of
from lantern_bridge.identify import Identity, identify
from lantern_bridge.nup import whole_of
from lantern_bridge.sources.certificates import Door
from lantern_bridge.sources.sheets import MAX_SCREENSHOTS, Picture, Sheet, SheetShop
from lantern_bridge.sources.tinfoil import (
    MAX_DEPTH,
    MAX_FILES,
    LeftOut,
    Listed,
    Outdated,
    UpstreamError,
    depth,
    safe_name,
)
from lantern_bridge.split import logical

log = logging.getLogger("lantern_bridge.romm")

#: RomM's names for the consoles whose packages Lantern calls `switch`.
PLATFORMS = frozenset({"switch", "switch-2"})
#: The oldest version the bridge reads: before it, RomM's planned scan does not see a file replaced under the same
#: name, and the bridge would go on giving its old hash (`tests/test_real_romm.py`). An older one is refused.
OLDEST = (5, 3, 0)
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
#: Games whose age ratings are asked for at once (they come with everything RomM's providers said of the game).
RATINGS_PAGE = 50
#: The most bytes of a name, and of a text, that a sheet may hold (SPEC.md § 13).
MAX_LABEL, MAX_TEXT = 512, 4096
#: The most characters of a text that is a summary; a longer one is a description.
SHORT = 500

_PACKAGES = frozenset({".nsp", ".nsz", ".xci", ".xcz", ".nup"})
_ARCHIVES = frozenset({".zip", ".7z", ".rar"})
_VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+_-]{0,39}", re.ASCII)
_NUMBERS = re.compile(r"v?(\d{1,6})\.(\d{1,6})(?:\.(\d{1,6}))?", re.ASCII)
_FILENAME = re.compile(r"filename\*=UTF-8''([^;\s]+)", re.IGNORECASE)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_PLAYERS = re.compile(r"(\d{1,3})(?:\s*-\s*(\d{1,3}))?\+?", re.ASCII)
#: Other names RomM's providers give an organisation Lantern knows.
_BOARDS = {"CLASS_IND": "CLASSIND", "DJCTQ": "CLASSIND", "OFLC": "ACB"}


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
    """Whether this RomM is older than the bridge reads; a version that is not numbers is not judged."""
    found = _NUMBERS.match(version or "")
    return found is not None and tuple(int(n or 0) for n in found.groups()) < OLDEST


def _text(value: object, limit: int) -> str | None:
    """A text without control characters, cut to `limit` bytes; None when nothing is left."""
    if not isinstance(value, str):
        return None
    clean = _CONTROL.sub("", value.replace("\r\n", "\n")).strip()
    return clean.encode(errors="ignore")[:limit].decode(errors="ignore").strip() or None


def _labels(value: object) -> tuple[str, ...]:
    """The texts of a list, each once."""
    items = value[:64] if isinstance(value, list) else []
    return tuple(dict.fromkeys(label for item in items if (label := _text(item, 80))))


def released(value: object) -> str | None:
    """The day of a date in milliseconds since 1970; None when there is none."""
    number = _count(value)
    if not number:
        return None
    try:
        return (_EPOCH + timedelta(milliseconds=number)).date().isoformat()
    except OverflowError:
        return None


def players(value: object) -> tuple[int, int] | None:
    """The fewest and the most players of a count such as `1-4`. A lone `1` is not taken: RomM also writes it when
    its provider says nothing."""
    found = _PLAYERS.fullmatch(value.strip()) if isinstance(value, str) else None
    if found is None:
        return None
    fewest, most = (int(found[1]), int(found[2])) if found[2] else (1, int(found[1]))
    return (fewest, most) if 1 <= fewest <= most and most > 1 else None


def rating(board: object, value: object) -> tuple[str, str] | None:
    """An age rating as Lantern writes it. None without the name of a known organisation, or for a rating that is
    not one of its own: the same `12` is not the same thing everywhere, so nothing is guessed."""
    if not isinstance(board, str) or not isinstance(value, str) or len(board) > 40 or len(value) > 40:
        return None
    name = board.split("(")[0].strip().upper().replace(" ", "_")
    name = _BOARDS.get(name, name)

    def bare(text: str) -> str:
        return re.sub(r"[\s+_-]", "", text.upper())

    wanted = bare(value).removeprefix(name)
    known = next((own for own in ratings.AGES.get(name, {}) if bare(own) == wanted), None)
    return (name, known) if known is not None else None


def _strictest(found: list[tuple[str, str] | None]) -> tuple[tuple[str, str], ...]:
    """One rating an organisation, the highest when it gave several."""
    kept: dict[str, str] = {}
    for item in found:
        if item is None:
            continue
        board, value = item
        ages = ratings.AGES[board]
        if board not in kept or ages[value] > ages[kept[board]]:
            kept[board] = value
    return tuple(sorted(kept.items()))


def set_by_hand(game: dict[str, Any]) -> tuple[tuple[str, str], ...] | None:
    """The age ratings someone typed in RomM (`PEGI:7`), which replace its providers'; None when nobody did."""
    manual = game.get("manual_metadata")
    typed = manual.get("age_ratings") if isinstance(manual, dict) else None
    if not isinstance(typed, list):
        return None
    pairs = [item.partition(":") for item in typed[:64] if isinstance(item, str)]
    return _strictest([rating(board, value) for board, _, value in pairs])


def from_providers(game: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    """The age ratings RomM's providers gave."""
    found: list[tuple[str, str] | None] = []
    for provider in ("igdb_metadata", "ss_metadata"):
        said = game.get(provider)
        rows = said.get("age_ratings") if isinstance(said, dict) else None
        for row in rows[:64] if isinstance(rows, list) else ():
            if isinstance(row, dict):
                found.append(rating(row.get("category"), row.get("rating")))
    return _strictest(found)


def _whole(path: str) -> str:
    """The path of a package as if it were one file: `path` itself unless it is a part of one."""
    return whole_of(logical(path))


def why_left_out(path: str) -> str | None:
    """Why a file of the library is not offered: `parts`, `archive` or `homebrew`. None when it may be, or when it
    is nothing a console would install (a manual, an image…), which goes without saying."""
    if _whole(path) != path:
        return "parts"
    suffix = PurePosixPath(path).suffix.lower()
    return "archive" if suffix in _ARCHIVES else "homebrew" if suffix == ".nro" else None


class Romm(SheetShop):
    """One RomM: a `Shop` whose list of files, sheets and images come from its REST API. With `files` off it only
    gives the sheets: the files are read from another source."""

    oldest = ".".join(map(str, OLDEST))
    rates = True

    def __init__(
        self,
        url: str,
        *,
        token: str | None = None,
        files: bool = True,
        client: httpx.Client | None = None,
        door: Door | None = None,
    ) -> None:
        super().__init__(url, client=client, door=door)
        parts = urlsplit(url)
        self._base = f"{parts.scheme}://{parts.netloc.rsplit('@', 1)[-1]}{parts.path.rstrip('/')}"
        self._token = token
        self.gives_files = files
        self._named = False  # true once the server said it is a RomM: the token is not shown before
        self._files: dict[str, File] = {}  # path -> what RomM said of the file, replaced whole at each read
        self._sheets: dict[str, Sheet] = {}
        self._unrated: dict[str, tuple[int, str]] = {}  # title id -> the game whose providers know its age, its date
        self._ratings: dict[str, tuple[tuple[int, str], tuple[tuple[str, str], ...]]] = {}  # the same, and the answer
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
        """Ask the server what it is, without the token; anything but a RomM recent enough is an error, and never
        sees it."""
        document = self._ask("heartbeat")
        system = document.get("SYSTEM") if isinstance(document, dict) else None
        version = system.get("VERSION") if isinstance(system, dict) else None
        if not isinstance(version, str):
            raise UpstreamError("this address does not answer as a RomM")
        shown = version if _VERSION.fullmatch(version) else "?"
        if shown != self.version:
            log.info("%s: RomM %s", self._base, shown)
        self.version, self.outdated = shown, too_old(shown)
        self._named = not self.outdated
        if self.outdated:
            raise Outdated(f"this is RomM {shown}, and the bridge needs {self.oldest} or later: update RomM")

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
                if why is None and PurePosixPath(path).suffix.lower() not in _PACKAGES:
                    continue
                if why is None and (gone or item.get("missing_from_fs") is True):
                    why = "missing"
                if why is None:
                    if len(files) >= MAX_FILES:
                        raise UpstreamError(f"RomM lists more than {MAX_FILES} files")
                    name = path.rsplit("/", 1)[-1]
                    files[path] = File(number, path, name, size, modified(item.get("last_modified")))
                    continue
                whole = _whole(path)  # the parts of a cut package are one line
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
        files: dict[str, File] = {}
        if self.gives_files:
            files, self.left_out = self._sort(games)
        self._sheets, self._unrated = self._describe(games)
        self._files, self._listed = files, time.monotonic()
        log.debug(
            "%s: %d games, %d files, %d left out, %d sheets",
            self._base,
            len(games),
            len(files),
            len(self.left_out),
            len(self._sheets),
        )
        return files

    def listing(self) -> Iterator[Listed]:
        with self._lock:
            files = self._read()
        for file in files.values():
            if self.known(file.path, file.size, file.mtime_ns) is not None:
                yield Listed(self._content(file), file.name, file.size)

    def scan(self) -> Iterator[Entry]:
        """The files as index entries, by their path in the library and with their date, so that a file replaced by
        one of the same size is hashed again."""
        with self._lock:
            files = self._read()
        unnamed: list[Entry] = []
        for file in files.values():
            identity = self.known(file.path, file.size, file.mtime_ns)
            if identity is not None:
                yield Entry(file.path, file.size, file.mtime_ns, identity.priority)
            else:
                unnamed.append(Entry(file.path, file.size, file.mtime_ns))
        self.unnamed = unnamed

    # Sheets and images.

    def _picture(self, value: object, version: str) -> Picture | None:
        """An image RomM keeps itself, by the path it gives; anything else is not followed."""
        path = safe_path(value.partition("?")[0].removeprefix("/")) if isinstance(value, str) else None
        if path is None or not path.startswith("assets/"):
            return None
        return Picture(f"{self._base}/{quote(path)}", version=version)

    def _sheet(self, game: dict[str, Any], title_id: str) -> Sheet:
        """What RomM says of a game. The name it only took from the file is not one: the bridge reads it better."""
        said = game.get("metadatum")
        facts = said if isinstance(said, dict) else {}
        name = _text(game.get("name"), MAX_LABEL)
        if game.get("is_identified") is not True and name == _text(game.get("fs_name_no_tags"), MAX_LABEL):
            name = None
        text = _text(game.get("summary"), MAX_TEXT)
        short = text is not None and len(text) <= SHORT
        version = str(_text(game.get("updated_at"), 64))
        labels = _labels(facts.get("genres"))
        shots = game.get("merged_screenshots")
        found = (self._picture(s, version) for s in (shots[:MAX_SCREENSHOTS] if isinstance(shots, list) else ()))
        return Sheet(
            title_id=title_id,
            name=name,
            summary=text if short else None,
            description=None if short else text,
            developer=_text(", ".join(_labels(facts.get("developers"))), MAX_LABEL),
            publisher=_text(", ".join(_labels(facts.get("publishers"))), MAX_LABEL),
            release=released(facts.get("first_release_date")),
            genres=tuple(genres_of(labels)),
            tags=tuple(label[:64] for label in labels if not genres_of((label,)))[:32],
            players=players(facts.get("player_count")),
            ratings=set_by_hand(game) or (),
            # the small cover is the size of a list's icon; the large one can weigh megabytes
            icon=self._picture(game.get("path_cover_small"), version)
            or self._picture(game.get("path_cover_large"), version),
            screenshots=tuple(p for p in found if p is not None),
        )

    def _identity(self, path: str, item: dict[str, Any]) -> Identity | None:
        """What a file of a game is, by its name (the whole one's for a part of a cut package) or its header."""
        whole = _whole(path)
        if whole != path:
            return identify(whole)
        return self.known(path, _count(item.get("file_size_bytes")) or 0, modified(item.get("last_modified")))

    def _describe(self, games: list[dict[str, Any]]) -> tuple[dict[str, Sheet], dict[str, tuple[int, str]]]:
        """The sheets by title id, and the games whose age ratings are still to be asked for.

        A game is the title its files are; one whose files are of several is none of them. When several games are the
        same title, the one RomM still finds, then the one it identified, then the one with the base game is taken."""
        best: dict[str, tuple[tuple[bool, bool, bool, int], Sheet]] = {}
        unrated: dict[str, tuple[int, str]] = {}
        for game in games:
            files = game.get("files")
            known = [
                found
                for f in (files if isinstance(files, list) else ())
                if isinstance(f, dict)
                and (path := safe_path(f.get("full_path"))) is not None
                and (found := self._identity(path, f)) is not None
            ]
            titles = {identity.title_id for identity in known}
            if len(titles) != 1:
                continue
            title_id, number = titles.pop(), int(game["id"])
            rank = (
                game.get("missing_from_fs") is True,
                game.get("is_identified") is not True,
                all(identity.type != "base" for identity in known),
                number,
            )
            if title_id in best and best[title_id][0] < rank:
                continue
            sheet = self._sheet(game, title_id)
            facts = game.get("metadatum")
            ages = facts.get("age_ratings") if isinstance(facts, dict) else None
            asks = isinstance(ages, list) and bool(ages) and set_by_hand(game) is None
            if sheet == Sheet(title_id) and not asks:
                continue  # nothing is said of it: another game of the same title may say more
            best[title_id] = rank, sheet
            unrated.pop(title_id, None)
            if asks:
                unrated[title_id] = number, str(_text(game.get("updated_at"), 64))
        return {title_id: sheet for title_id, (_, sheet) in best.items()}, unrated

    def _rate(self, unrated: dict[str, tuple[int, str]]) -> None:
        """Ask for the age ratings that are not known yet. RomM's list gives them without the organisation, which
        only its providers' own answers name; those are heavy, so a game is asked for once each time it changes."""
        asked = [(t, game) for t, game in unrated.items() if t not in self._ratings or self._ratings[t][0] != game]
        self._ratings = {t: known for t, known in self._ratings.items() if t in unrated}
        for start in range(0, len(asked), RATINGS_PAGE):
            batch = asked[start : start + RATINGS_PAGE]
            document = self._ask(
                "roms",
                rom_ids=[number for _, (number, _) in batch],
                with_files="false",
                with_char_index="false",
                with_rom_id_index="false",
                with_provider_metadata="true",
                limit=len(batch),
                offset=0,
            )
            items = document.get("items") if isinstance(document, dict) else None
            if not isinstance(items, list):
                raise UpstreamError("RomM's list of games is not one")
            said = {number: g for g in items if isinstance(g, dict) and (number := _count(g.get("id"))) is not None}
            for title_id, game in batch:
                if game[0] in said:
                    self._ratings[title_id] = game, from_providers(said[game[0]])

    def sheets(self) -> dict[str, Sheet]:
        """The sheets of the last list read."""
        if self._listed is None:
            with self._lock:
                self._read()
        sheets, unrated = self._sheets, self._unrated
        try:
            self._rate(unrated)
        except UpstreamError as error:  # the sheets are good without them, and the ratings known before still hold
            log.warning("%s: the age ratings cannot be read: %s", self._base, error)
        return {
            title_id: replace(sheet, ratings=self._ratings[title_id][1])
            if title_id in unrated and title_id in self._ratings
            else sheet
            for title_id, sheet in sheets.items()
        }

    def unrated(self) -> frozenset[str]:
        """The games whose providers know an age that RomM did not give when it was asked."""
        return frozenset(self._unrated.keys() - self._ratings.keys())

    # Bytes.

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
