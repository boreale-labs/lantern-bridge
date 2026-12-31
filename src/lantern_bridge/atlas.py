# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Atlas: the open data on the games of each platform (https://atlas.boreale.dev), for the sheets of the titles.

One public file, ``platforms/switch/games.json`` of the ``data`` branch (CC0): per title id the name, the
release date, the developers, publishers, genres, series and modes Wikidata gives, IGDB's themes, keywords,
perspectives and rating, and Steam's rating when the game is on Steam. The bridge reads it once a day (from
jsDelivr, Atlas's documented address, else from GitHub), keeps it in its state directory and works from that
copy; without the network, or with the setting off, nothing changes but the sheets stay as their sources make
them.

The copy is read lazily: the document stays in memory as the plain dictionaries the JSON gave, and the typed
:class:`Entry` of a game is built the first time its sheet is asked for (a library rarely asks for all of them).

Three small files beside it say more: ``names.json`` (the name titledb gives each title, for a file whose name
is poor), ``versions.json`` (the versions each game has had, with the day each came out, its languages and its
number of players: what says "an update exists" even when the library holds none) and ``editions.json`` (ids
that are the same game as another id, so a regional edition gets the sheet of the game). Three more serve the
pages of a game: ``similar.json`` (the games most like it), ``popular.json`` (how well known it is and how
that moves), ``also.json`` (the other stores it is sold on) and ``summaries.json`` (the first lines of its
Wikipedia page, in English and French, CC BY-SA 4.0: shown with the page and the licence, never without); only
what the pages show of them is kept in memory, and ``dates.json`` says when the games out lately or
still to come are out in each eShop (``wish_releases.py``). Each is kept in its
own copy, fetched with the same care and optional: without one, nothing else changes.

An administrator can ask for a reading at once (:meth:`Atlas.ask`): every file is then taken whole, whatever the
copy's ETag says, and the default address is tried after GitHub's, since jsDelivr may hold a branch for twelve
hours. A copy is only replaced by a file that was read: a reading that fails keeps what there was.

The file has a ``schema``: a newer one is treated as absent (nothing is read from it, nothing is written
back), as every format of the house.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger("lantern_bridge.atlas")

DEFAULT_URL = "https://cdn.jsdelivr.net/gh/boreale-labs/Atlas@data/platforms/switch/games.json"
#: Where the file is fetched when the default address does not answer (never used for an address the operator set).
FALLBACK_URL = "https://raw.githubusercontent.com/boreale-labs/Atlas/data/platforms/switch/games.json"
_QID = re.compile(r"Q[1-9][0-9]{0,15}")
_IMAGE = re.compile(r"[a-z0-9]{3,40}")
_ID = re.compile(r"[0-9A-Fa-f]{16}")
_LANG = re.compile(r"[a-z]{2,3}(-[A-Za-z0-9]{2,8})*")
SCHEMA = 1  # the games file's schema this version reads
CACHE_SCHEMA = 1
#: The licence of Wikipedia's texts (SPDX), and the longest summary read (the file's are 420 characters at most).
SUMMARY_LICENSE, SUMMARY_MOST = "CC-BY-SA-4.0", 1000
_WIKIPEDIA = re.compile(r"https://[a-z]{2,3}(-[a-z0-9]{2,8})*\.wikipedia\.org/wiki/[^\s\"<>]+")
SIMILAR = 12  # the games like another one kept for each game (the file has 12 at most today)
#: The other stores ``also.json`` knows, by its key, in the order they are named.
STORES = (("steam", "Steam"), ("ps", "PlayStation"), ("xbox", "Xbox"), ("gog", "GOG"), ("epic", "Epic Games Store"))
#: The page of a game on each of them, from the id ``also.json`` gives (Wikidata's own address for that id).
STORE_PAGES = {
    "steam": "https://store.steampowered.com/app/{}",
    "ps": "https://store.playstation.com/concept/{}",
    "xbox": "https://www.xbox.com/games/store/_/{}",
    "gog": "https://www.gog.com/game/{}",
    "epic": "https://store.epicgames.com/p/{}",
}
_STORE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}")
MAX_BYTES = 16 << 20
REFRESH = 24 * 3600.0
RETRY = 3600.0


@dataclass(frozen=True, slots=True)
class Latest:
    """The newest version titledb knows of a game (``version`` is the code a package carries)."""

    version: int
    day: str | None  #: ``AAAA-MM-JJ``
    count: int  #: how many versions the game has had


@dataclass(frozen=True, slots=True)
class Entry:
    """What Atlas says of a game."""

    name: str
    developers: tuple[str, ...] = ()
    publishers: tuple[str, ...] = ()
    genres: tuple[str, ...] = ()
    series: tuple[str, ...] = ()
    modes: tuple[str, ...] = ()
    steam_app: int | None = None
    positive: int = 0
    negative: int = 0
    qid: str | None = None
    release: str | None = None  #: ``AAAA-MM-JJ``
    themes: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    perspectives: tuple[str, ...] = ()
    igdb_rating: int | None = None  #: IGDB's score, 0 to 100, when it has any
    igdb_votes: int = 0
    cover: str | None = None  #: IGDB's id of the cover
    art: str | None = None  #: IGDB's id of an artwork (wide)
    critics: int | None = None  #: the press's average, 0 to 100, when it has any
    critics_count: int = 0
    critics_source: str | None = None  #: who averaged it (``OpenCritic``)

    @property
    def players(self) -> tuple[int, int | None, bool | None] | None:
        """(fewest players, most players or None when unknown, online or None when unknown), from the modes."""
        words = [mode.lower() for mode in self.modes]
        single = any("single" in w for w in words)
        multi = any(k in w for w in words for k in ("multi", "co-op", "coop", "cooperative", "versus", "split"))
        if not single and not multi:
            return None
        online = True if any("online" in w for w in words) else None
        return 1, 1 if single and not multi else None, online

    @property
    def tags(self) -> list[str]:
        """Lantern's free words: genres, themes, perspectives, series, keywords (once each, in that order)."""
        seen: set[str] = set()
        out: list[str] = []
        for label in (*self.genres, *self.themes, *self.perspectives, *self.series, *self.keywords):
            if label.casefold() not in seen:
                seen.add(label.casefold())
                out.append(label)
        return out

    @property
    def kinds(self) -> list[str]:
        """Its genres among Lantern's, or Wikidata's own words when they say none of these."""
        return genres_of(self.genres) or list(self.genres)

    @property
    def rating(self) -> int | None:
        """Steam's share of positive reviews, in percent, when there are enough to say."""
        total = self.positive + self.negative
        return round(100 * self.positive / total) if total >= 10 else None


#: Lantern's fixed list of genres (SPEC.md § 7.1), and the words of Wikidata's labels that say each one.
_GENRES = (
    ("platformer", ("platform",)),
    ("rpg", ("role-playing", "rpg", "jrpg")),
    ("shooter", ("shooter", "shoot 'em up", "shmup")),
    ("fighting", ("fighting", "beat 'em up")),
    ("racing", ("racing", "driving")),
    ("sports", ("sport", "football", "soccer", "golf", "basketball", "tennis", "baseball")),
    ("strategy", ("strategy", "tactic", "tower defense", "4x")),
    ("simulation", ("simulation", "simulator", "life", "farming", "management", "city-building")),
    ("puzzle", ("puzzle",)),
    ("music", ("music", "rhythm")),
    ("party", ("party",)),
    ("education", ("educational", "edutainment")),
    ("adventure", ("adventure", "visual novel", "point-and-click")),
    ("action", ("action", "hack and slash", "roguelike", "metroidvania", "stealth", "survival")),
)


def genres_of(labels: tuple[str, ...]) -> list[str]:
    """Lantern's genres for Wikidata's labels (a label that says none of them says nothing)."""
    found: list[str] = []
    for genre, words in _GENRES:
        if genre not in found and any(word in label.lower() for label in labels for word in words):
            found.append(genre)
    return found


def _labels(value: object) -> tuple[str, ...]:
    """The labels of Atlas's ``[[qid, label], …]`` lists."""
    out: list[str] = []
    for item in value if isinstance(value, list) else []:
        if isinstance(item, list) and len(item) == 2 and isinstance(item[1], str) and item[1]:
            out.append(item[1])
    return tuple(out)


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _day(value: object) -> str | None:
    """Atlas's ``AAAAMMJJ`` as the ``AAAA-MM-JJ`` of Lantern; None for anything that is not a real day."""
    if not isinstance(value, int) or isinstance(value, bool):
        return None
    try:
        return date(value // 10000, value // 100 % 100, value % 100).isoformat()
    except ValueError:
        return None


def _image(value: object) -> str | None:
    """An IGDB image id, as it is written in a URL (letters and digits only; anything else is not one)."""
    return value if isinstance(value, str) and _IMAGE.fullmatch(value) else None


def _igdb(value: object) -> tuple[int | None, int]:
    if isinstance(value, list) and len(value) == 2 and all(_count(v) == v and isinstance(v, int) for v in value):
        score, votes = value
        return (score if score <= 100 and votes > 0 else None), votes
    return None, 0


def _critics(value: object) -> tuple[int | None, int, str | None]:
    """Atlas's ``[score, how many, source]``."""
    if isinstance(value, list) and len(value) == 3:
        score, count, source = value
        if isinstance(score, int) and isinstance(count, int) and 0 < _count(score) <= 100 and _count(count):
            return score, count, source[:40] if isinstance(source, str) and source else None
    return None, 0, None


def _entry(raw: object) -> Entry | None:
    """The typed entry of one game of the file (everything it does not know is skipped, nothing raises)."""
    if not isinstance(raw, dict) or not isinstance(raw.get("name"), str) or not raw["name"]:
        return None
    steam = raw.get("steam")
    steam = steam if isinstance(steam, dict) else {}
    app = steam.get("app")
    qid = raw.get("qid")
    score, votes = _igdb(raw.get("igdb_rating"))
    critics, reviews, source = _critics(raw.get("critics"))
    return Entry(
        name=raw["name"],
        developers=_labels(raw.get("developers")),
        publishers=_labels(raw.get("publishers")),
        genres=_labels(raw.get("genres")),
        series=_labels(raw.get("series")),
        modes=_labels(raw.get("modes")),
        steam_app=app if isinstance(app, int) and not isinstance(app, bool) else None,
        positive=_count(steam.get("positive")),
        negative=_count(steam.get("negative")),
        qid=qid if isinstance(qid, str) and _QID.fullmatch(qid) else None,
        release=_day(raw.get("release")),
        themes=_labels(raw.get("themes")),
        keywords=_labels(raw.get("keywords")),
        perspectives=_labels(raw.get("perspectives")),
        igdb_rating=score,
        igdb_votes=votes,
        cover=_image(raw.get("igdb_cover")),
        art=_image(raw.get("igdb_art")),
        critics=critics,
        critics_count=reviews,
        critics_source=source,
    )


def _games_of(document: object, keep: Any) -> dict[str, Any] | None:
    """The ``games`` object of one of Atlas's files, keyed by upper-case title id, keeping the values `keep`
    accepts; None when the document is not a file this version reads (another shape or a newer schema)."""
    if not isinstance(document, dict):
        return None
    schema = document.get("schema")
    if not isinstance(schema, int) or isinstance(schema, bool) or schema > SCHEMA or schema < 1:
        return None
    games = document.get("games")
    if not isinstance(games, dict):
        return None
    return {
        title_id.upper(): raw
        for title_id, raw in games.items()
        if isinstance(title_id, str) and _ID.fullmatch(title_id) and keep(raw)
    }


def parse(document: object) -> dict[str, dict[str, Any]] | None:
    """The games of a downloaded file, still as the dictionaries the JSON gave and without building their
    :class:`Entry` (see :meth:`Atlas.get`); None when it is not a file this version reads (another shape or a
    newer schema). A game without a name, or under a key that is not a title id, is left out."""
    return _games_of(document, lambda raw: isinstance(raw, dict) and isinstance(raw.get("name"), str) and raw["name"])


def parse_names(document: object) -> dict[str, str] | None:
    """``names.json``: title id → the name titledb gives (kept to 200 characters)."""
    found = _games_of(document, lambda raw: isinstance(raw, str) and bool(raw.strip()))
    return None if found is None else {k: v.strip()[:200] for k, v in found.items()}


def parse_editions(document: object) -> dict[str, str] | None:
    """``editions.json``: title id → the id of the same game that Atlas knows it by."""
    found = _games_of(document, lambda raw: isinstance(raw, str) and _ID.fullmatch(raw) is not None)
    return None if found is None else {k: v.upper() for k, v in found.items()}


def parse_versions(document: object) -> dict[str, dict[str, Any]] | None:
    """``versions.json``: title id → ``{versions, langs, players}`` (read defensively where it is used)."""
    return _games_of(
        document, lambda raw: isinstance(raw, dict) and any(k in raw for k in ("versions", "langs", "players"))
    )


def parse_dates(document: object) -> dict[str, dict[str, Any]] | None:
    """``dates.json``: title id → ``{name, eshop, expected}``. A game of the Switch 2 with no title id yet is keyed by
    its Wikidata item: it is left out, as nothing here can be wished under it."""
    return _games_of(document, lambda raw: isinstance(raw, dict) and isinstance(raw.get("name"), str) and raw["name"])


def parse_similar(document: object) -> dict[str, bytes] | None:
    """``similar.json``: title id → the games most like it, the closest first, nine bytes each: the id, then how
    much alike out of 100, 0 when not said (the file lists some 15 000 games: as text they would weigh several times
    more in memory)."""
    found = _games_of(document, lambda raw: isinstance(raw, list))
    if found is None:
        return None
    out: dict[str, bytes] = {}
    for title_id, listed in found.items():
        ids = [
            bytes.fromhex(item[0]) + bytes([_likeness(item)])
            for item in listed
            if isinstance(item, list) and item and isinstance(item[0], str) and _ID.fullmatch(item[0])
        ]
        if ids:
            out[title_id] = b"".join(ids[:SIMILAR])
    return out


def _likeness(item: list[object]) -> int:
    score = item[1] if len(item) > 1 else 0
    return max(0, min(100, score)) if isinstance(score, int) and not isinstance(score, bool) else 0


def parse_popular(document: object) -> dict[str, tuple[int, int]] | None:
    """``popular.json``: title id → (renown, 1 to 100; how much more it was read this week, in percent)."""
    found = _games_of(
        document,
        lambda raw: (
            isinstance(raw, list)
            and len(raw) >= 2
            and all(isinstance(v, int) and not isinstance(v, bool) for v in raw[:2])
        ),
    )
    if found is None:
        return None
    return {k: (v[0], max(-100, min(999, v[1]))) for k, v in found.items() if 1 <= v[0] <= 100}


def _store_id(value: object) -> str:
    """The first id a store's entry gives that can be written in an address, or nothing."""
    for item in value if isinstance(value, list) else ():
        if isinstance(item, str) and _STORE_ID.fullmatch(item):
            return item
    return ""


def parse_also(document: object) -> dict[str, tuple[tuple[str, str], ...]] | None:
    """``also.json``: title id → the other stores that sell the game, each with the game's id there (empty when
    the file gives none that can be written in an address)."""
    found = _games_of(document, lambda raw: isinstance(raw, dict))
    if found is None:
        return None
    out = {k: tuple((key, _store_id(v[key])) for key, _ in STORES if v.get(key)) for k, v in found.items()}
    return {k: v for k, v in out.items() if v}


@dataclass(frozen=True, slots=True)
class Summary:
    """The first lines of a game's Wikipedia page, with what whoever shows them must say: the page and the licence."""

    text: str
    url: str
    lang: str
    license: str = SUMMARY_LICENSE


def parse_summaries(document: object) -> dict[str, dict[str, tuple[str, str]]] | None:
    """``summaries.json``: title id → language → (the text, the address of the Wikipedia page it comes from). A
    text without its page is dropped: it could not be credited."""
    found = _games_of(document, lambda raw: isinstance(raw, dict))
    if found is None:
        return None
    out: dict[str, dict[str, tuple[str, str]]] = {}
    for title_id, said in found.items():
        kept: dict[str, tuple[str, str]] = {}
        for lang, raw in said.items():
            if not (isinstance(lang, str) and _LANG.fullmatch(lang) and isinstance(raw, dict)):
                continue
            text, url = raw.get("text"), raw.get("url")
            if (
                isinstance(text, str)
                and isinstance(url, str)
                and 0 < len(text.strip()) <= SUMMARY_MOST
                and len(url) <= 500
                and _WIKIPEDIA.fullmatch(url)
            ):
                kept[lang] = (text.strip(), url)
        if kept:
            out[title_id] = kept
    return out


class _Side:
    """One of Atlas's small files: its copy on disk, its ETag and its refresh, with the care of the games file
    (a size limit, a ``schema`` check, a copy of another version left alone, a failure that keeps the copy)."""

    def __init__(self, kind: str, cache: Path, read: Any) -> None:
        self.kind, self.cache, self._read = kind, cache, read
        self.data: dict[str, Any] = {}
        self.etag: str | None = None
        self.etag_url: str | None = None
        self.fetched: float | None = None
        self.error: str | None = None
        try:
            body = json.loads(cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(body, dict) or body.get("schema") != CACHE_SCHEMA:
            return
        data = read(body.get("atlas"))
        if data is None:
            return
        self.data = data
        self.etag = body.get("etag") if isinstance(body.get("etag"), str) else None
        self.etag_url = body.get("etag_url") if isinstance(body.get("etag_url"), str) else None
        fetched = body.get("fetched")
        self.fetched = float(fetched) if isinstance(fetched, (int, float)) else None

    def refresh(self, client: httpx.Client, urls: list[str], *, anew: bool = False) -> bool:
        """Fetch the file again (a conditional request unless `anew`, the first address that answers); True when it
        changed."""
        errors: list[str] = []
        absent = 0
        for url in urls:
            have = bool(not anew and self.etag and self.etag_url == url and self.data)
            headers = {"If-None-Match": self.etag} if have and self.etag else {}
            try:
                with client.stream("GET", url, headers=headers) as reply:
                    if reply.status_code == 304 and have:
                        self.fetched, self.error = time.time(), None
                        return False
                    if reply.status_code != 200:
                        absent += reply.status_code == 404
                        raise ValueError(f"answered {reply.status_code}")
                    received = bytearray()
                    for chunk in reply.iter_bytes():
                        received += chunk
                        if len(received) > MAX_BYTES:
                            raise ValueError("the file is larger than 16 MiB")
                    etag = reply.headers.get("etag")
                document = json.loads(received)
                data = self._read(document)
                if data is None:
                    raise ValueError("a file this version does not read (another shape, or a newer schema)")
            except (httpx.HTTPError, ValueError, OSError) as error:
                errors.append(f"{type(error).__name__}: {error}"[:200])
                log.debug("Atlas %s cannot be fetched from %s (%s)", self.kind, httpx.URL(url).host, errors[-1])
                continue
            changed = bool(data != self.data)
            self.data, self.etag, self.etag_url = data, etag, url
            self.fetched, self.error = time.time(), None
            try:
                tmp = self.cache.with_suffix(".tmp")
                body = {
                    "schema": CACHE_SCHEMA,
                    "fetched": self.fetched,
                    "etag": etag,
                    "etag_url": url,
                    "atlas": document,
                }
                tmp.write_text(json.dumps(body, separators=(",", ":")), encoding="utf-8")
                os.replace(tmp, self.cache)
            except OSError as error:
                log.warning("Atlas's %s copy cannot be written (%s)", self.kind, error)
            log.info("Atlas %s: %d entries (%s)", self.kind, len(data), httpx.URL(url).host)
            return changed
        if self.kind in NOT_YET and not self.data and urls and absent == len(urls):
            self.fetched, self.error = time.time(), None  # not published yet: nothing is wrong, nothing is said
            log.debug("Atlas %s is not published yet", self.kind)
            return False
        self.error = errors[0] if errors else "no address"
        log.info("Atlas %s cannot be fetched; the copy kept is used (%s)", self.kind, self.error)
        return False


#: The small files beside ``games.json``: kind → how each is read.
SIDES = {
    "names": parse_names,
    "versions": parse_versions,
    "editions": parse_editions,
    "similar": parse_similar,
    "popular": parse_popular,
    "also": parse_also,
    "summaries": parse_summaries,
    "dates": parse_dates,
}


#: The files Atlas may not publish yet (``summaries.json`` and ``dates.json`` come with its build of 2027-01-04):
#: while every address answers 404 and no copy is held, that is no failure. A copy held that cannot be read again is
#: one.
NOT_YET = frozenset({"summaries", "dates"})


def _beside(url: str | None, kind: str) -> str | None:
    """The address of a small file: the games file's, with its name replaced (None for an address that is
    not one of a games file)."""
    return url[: -len("games.json")] + f"{kind}.json" if url is not None and url.endswith("/games.json") else None


def _versions_of(raw: object) -> list[tuple[int, str | None]]:
    """The ``[[code, AAAAMMJJ], …]`` of a game, oldest first, anything else skipped."""
    out: list[tuple[int, str | None]] = []
    for item in raw if isinstance(raw, list) else []:
        if (
            isinstance(item, list)
            and len(item) == 2
            and isinstance(item[0], int)
            and not isinstance(item[0], bool)
            and 0 <= item[0] < 1 << 32
        ):
            out.append((item[0], _day(item[1])))
    return sorted(out, key=lambda v: v[0])


class Atlas:
    """The copy of Atlas's games the bridge works from, and the way it keeps it fresh."""

    def __init__(
        self,
        cache: Path,
        url: str = DEFAULT_URL,
        *,
        client: httpx.Client | None = None,
        fallback: str | None = None,
    ) -> None:
        self.cache, self.url = cache, url
        #: Tried when `url` does not answer; only the default address has one.
        self.fallback = fallback if fallback is not None else (FALLBACK_URL if url == DEFAULT_URL else None)
        self._client = client or httpx.Client(
            timeout=30.0, follow_redirects=True, headers={"User-Agent": "lantern-bridge"}
        )
        #: The raw games of the file, and the entries built from them so far (None: the game has none to build);
        #: replaced together, so a reader never mixes the two generations.
        self._state: tuple[dict[str, dict[str, Any]], dict[str, Entry | None]] = ({}, {})
        self.source: str | None = None  #: the address the copy came from
        self.fetched: float | None = None
        self.error: str | None = None
        self._etag: str | None = None
        self._etag_url: str | None = None
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._wanted = self._done = 0  # readings asked for by hand, and how many of them were answered
        self.answered: float | None = None  #: when the last reading asked for ended
        self.brought = False  #: whether it changed anything
        self._load()
        #: The small files beside the games file (names, versions, editions), each with its own copy.
        self.sides = {
            kind: _Side(kind, cache.with_name(f"{cache.stem}-{kind}{cache.suffix}"), read)
            for kind, read in SIDES.items()
        }

    def __len__(self) -> int:
        return len(self._state[0])

    def get(self, title_id: str) -> Entry | None:
        """What Atlas says of a game; its typed entry is built on the first ask and kept."""
        games, built = self._state
        key = title_id.upper()
        if key in built:
            return built[key]
        raw = self._raw(games, key)
        if raw is None:
            return None
        entry = built[key] = _entry(raw)
        return entry

    def canonical(self, title_id: str) -> str | None:
        """The game this id is an edition of, when ``editions.json`` says so."""
        return self.sides["editions"].data.get(title_id.upper())

    def has_own(self, title_id: str) -> bool:
        """Whether the file has an entry under this very id, not one borrowed from the game it is an edition of."""
        return title_id.upper() in self._state[0]

    def _raw(self, games: dict[str, dict[str, Any]], key: str) -> dict[str, Any] | None:
        """What the file says of a game; a regional edition has the sheet of the game it is an edition of."""
        raw = games.get(key)
        if raw is None and (canonical := self.sides["editions"].data.get(key)):
            raw = games.get(canonical)
        return raw

    def series(self, title_id: str) -> list[tuple[str, str]]:
        """The series a game belongs to, each with its Wikidata id and its name."""
        raw = self._raw(self._state[0], title_id.upper())
        listed = raw.get("series") if raw is not None else None
        return [
            (item[0], name)
            for item in (listed if isinstance(listed, list) else [])
            for name in _labels([item])
            if isinstance(item[0], str) and _QID.fullmatch(item[0])
        ]

    def edition_of(self, title_id: str) -> str | None:
        """The id of the game Atlas knows this title by, when it is an edition of another id."""
        found = self.sides["editions"].data.get(title_id.upper())
        return found if isinstance(found, str) and found != title_id.upper() else None

    def title_name(self, title_id: str) -> str | None:
        """The name titledb gives the title (``names.json``), for a file whose own name is poor."""
        key = title_id.upper()
        found = self.sides["names"].data.get(key)
        if found is None and (canonical := self.edition_of(key)) is not None:
            found = self.sides["names"].data.get(canonical)
        return found if isinstance(found, str) else None

    def names(self) -> Iterator[tuple[str, str]]:
        """Every game known by a name, as (title id, name): titledb's, then Atlas's own; an id may come twice."""
        yield from self.sides["names"].data.items()
        for title_id, raw in self._state[0].items():
            yield title_id, raw["name"]

    def _side(self, kind: str, title_id: str) -> Any:
        """What a small file says of a title; an edition has what is said of its game."""
        data = self.sides[kind].data
        found = data.get(title_id.upper())
        if found is None and (canonical := self.edition_of(title_id)) is not None:
            found = data.get(canonical)
        return found

    def alike(self, title_id: str) -> list[tuple[str, int]]:
        """The games most like this one, the closest first, each with how much alike out of 100."""
        packed = self._side("similar", title_id) or b""
        return [(packed[i : i + 8].hex().upper(), packed[i + 8]) for i in range(0, len(packed), 9)]

    def similar(self, title_id: str) -> list[str]:
        """The ids of the games most like this one, the closest first."""
        return [one for one, _ in self.alike(title_id)]

    def popularity(self, title_id: str) -> tuple[int, int] | None:
        """(renown from 1 to 100, how much more it was read this week in percent)."""
        found: tuple[int, int] | None = self._side("popular", title_id)
        return found

    def stores(self, title_id: str) -> tuple[str, ...]:
        """The other stores that sell the game, by name."""
        names = dict(STORES)
        return tuple(names[key] for key, _ in self._side("also", title_id) or ())

    def sold_on(self, title_id: str) -> list[tuple[str, str, str | None]]:
        """The other stores that sell the game: (the store's word, its name, the game's page there when the id is
        known)."""
        names = dict(STORES)
        return [
            (key, names[key], STORE_PAGES[key].format(store_id) if store_id else None)
            for key, store_id in self._side("also", title_id) or ()
        ]

    def summary(self, title_id: str, *langs: str) -> Summary | None:
        """The first lines of the game's Wikipedia page, in the first of `langs` it has (a regional variant reads
        its language: ``fr-CA`` reads ``fr``), else in English. Whoever shows it shows its page and its licence."""
        found: dict[str, tuple[str, str]] | None = self._side("summaries", title_id)
        if not found:
            return None
        for lang in (*(part for asked in langs for part in (asked, asked.split("-")[0])), "en"):
            if (said := found.get(lang)) is not None:
                return Summary(said[0], said[1], lang)
        return None

    def _facts(self, title_id: str) -> dict[str, Any]:
        found = self._side("versions", title_id)
        return found if isinstance(found, dict) else {}

    def dates(self, title_id: str) -> dict[str, Any] | None:
        """What ``dates.json`` says of a game."""
        found: dict[str, Any] | None = self._side("dates", title_id)
        return found

    def announced(self) -> Mapping[str, dict[str, Any]]:
        """Every game ``dates.json`` gives a date to, by title id; empty while the file is not published."""
        found: Mapping[str, dict[str, Any]] = self.sides["dates"].data
        return found

    def latest(self, title_id: str) -> Latest | None:
        """The newest version titledb knows of the game, when ``versions.json`` lists any."""
        listed = _versions_of(self._facts(title_id).get("versions"))
        return Latest(listed[-1][0], listed[-1][1], len(listed)) if listed else None

    def languages(self, title_id: str) -> tuple[str, ...]:
        """The languages titledb lists (BCP 47 tags, each once)."""
        raw = self._facts(title_id).get("langs")
        seen: dict[str, None] = {}
        for tag in raw if isinstance(raw, list) else []:
            if isinstance(tag, str) and _LANG.fullmatch(tag):
                seen.setdefault(tag)
        return tuple(seen)

    def player_count(self, title_id: str) -> int | None:
        """The most players titledb says the game takes at once (1 to 99)."""
        count = self._facts(title_id).get("players")
        return count if isinstance(count, int) and not isinstance(count, bool) and 1 <= count <= 99 else None

    # -- the copy on disk ----------------------------------------------------------------------

    def _load(self) -> None:
        try:
            data = json.loads(self.cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict) or data.get("schema") != CACHE_SCHEMA:
            return  # another version's file: not read, and replaced only by a successful fetch of our own
        games = parse(data.get("atlas"))
        if games is None:
            return
        fetched = data.get("fetched")
        self._state = (games, {})
        self._etag = data.get("etag") if isinstance(data.get("etag"), str) else None
        self._etag_url = data.get("etag_url") if isinstance(data.get("etag_url"), str) else None
        self.source = self._etag_url
        self.fetched = float(fetched) if isinstance(fetched, (int, float)) else None

    def _save(self, document: dict[str, Any]) -> None:
        body = {
            "schema": CACHE_SCHEMA,
            "fetched": self.fetched,
            "etag": self._etag,
            "etag_url": self._etag_url,
            "atlas": document,
        }
        tmp = self.cache.with_suffix(".tmp")
        tmp.write_text(json.dumps(body, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, self.cache)

    # -- the network ---------------------------------------------------------------------------

    def due(self) -> bool:
        return self.fetched is None or time.time() - self.fetched > REFRESH

    def _get(self, url: str, anew: bool = False) -> tuple[dict[str, Any], dict[str, dict[str, Any]], str | None] | None:
        """One conditional request: (the document, its games, its ETag), or None for a 304. Raises on anything else."""
        have = bool(not anew and self._etag and self._etag_url == url and self._state[0])
        headers = {"If-None-Match": self._etag} if have and self._etag else {}
        with self._client.stream("GET", url, headers=headers) as reply:
            if reply.status_code == 304 and have:
                return None
            if reply.status_code != 200:
                raise ValueError(f"answered {reply.status_code}")
            received = bytearray()
            for chunk in reply.iter_bytes():
                received += chunk
                if len(received) > MAX_BYTES:
                    raise ValueError("the file is larger than 16 MiB")
            etag = reply.headers.get("etag")
        document = json.loads(received)
        games = parse(document)
        if games is None:
            raise ValueError("a file this version does not read (another shape, or a newer schema)")
        return document, games, etag

    def refresh(self, *, anew: bool = False) -> bool:
        """Fetch the games file and the small files beside it again (conditional requests, unless `anew`); True when
        anything changed. Never raises. The small files are optional: one that cannot be fetched keeps its copy."""
        addresses = [self.url, self.fallback]
        if anew:
            addresses.reverse()  # GitHub first: jsDelivr may hold a branch for twelve hours
        changed = self._refresh_games([u for u in addresses if u is not None], anew)
        for kind, side in self.sides.items():
            urls = [u for u in (_beside(a, kind) for a in addresses) if u is not None]
            if urls and side.refresh(self._client, urls, anew=anew):
                changed = True
        return changed

    def _refresh_games(self, addresses: list[str], anew: bool) -> bool:
        """Fetch the games file again; True when the games changed.

        The addresses are tried in turn until one answers, and the copy says which it came from."""
        fetched: tuple[dict[str, Any], dict[str, dict[str, Any]], str | None] | None = None
        used = self.url
        errors: list[str] = []
        for url in addresses:
            try:
                fetched = self._get(url, anew)
            except (httpx.HTTPError, ValueError, OSError) as error:
                errors.append(f"{type(error).__name__}: {error}"[:200])
                log.warning("Atlas cannot be fetched from %s (%s)", httpx.URL(url).host, errors[-1])
                continue
            used = url
            break
        else:
            self.error = errors[0]
            log.warning("Atlas cannot be fetched; the copy kept is used")
            return False
        if fetched is None:  # 304: nothing changed
            self.fetched, self.error = time.time(), None
            return False
        document, games, etag = fetched
        changed = not anew or games != self._state[0]
        with self._lock:
            self._state = (games, {})
            self._etag, self._etag_url, self.source = etag, used, used
            self.fetched, self.error = time.time(), None
        try:
            self._save(document)
        except OSError as error:
            log.warning("Atlas's copy cannot be written (%s)", error)
        log.info("Atlas: %d games (%s)", len(games), httpx.URL(used).host)
        return changed

    @property
    def reading(self) -> bool:
        """Whether a reading that was asked for is still to end."""
        return self._wanted > self._done

    @property
    def errors(self) -> list[tuple[str, str]]:
        """What the last attempt at each file could not do, as (file, why)."""
        found = [("games", self.error)] + [(kind, side.error) for kind, side in self.sides.items()]
        return [(kind, why) for kind, why in found if why]

    def ask(self) -> None:
        """Read every file again now, on the background loop."""
        self._wanted += 1
        self._wake.set()

    def wake(self) -> None:
        """End the wait of the background loop."""
        self._wake.set()

    def run(self, stop: threading.Event, changed: Any = None) -> None:
        """The background loop: fetch when asked to or when the copy is old, try again in an hour after a failure."""
        while not stop.is_set():
            self._wake.clear()
            wanted, anew = self._wanted, self.reading
            new = False
            if anew or self.due():
                new = self.refresh(anew=anew)
                wait = RETRY if self.error else REFRESH
            else:
                wait = max(60.0, REFRESH - (time.time() - (self.fetched or 0)))
            if anew:
                self._done, self.answered, self.brought = wanted, time.time(), new
            if new and changed is not None:
                changed()
            if not stop.is_set():
                self._wake.wait(wait)

    def close(self) -> None:
        self._client.close()
