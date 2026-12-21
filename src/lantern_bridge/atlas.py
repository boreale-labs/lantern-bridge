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
SCHEMA = 1  # the games file's schema this version reads
CACHE_SCHEMA = 1
MAX_BYTES = 16 << 20
REFRESH = 24 * 3600.0
RETRY = 3600.0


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


def _entry(raw: object) -> Entry | None:
    """The typed entry of one game of the file (everything it does not know is skipped, nothing raises)."""
    if not isinstance(raw, dict) or not isinstance(raw.get("name"), str) or not raw["name"]:
        return None
    steam = raw.get("steam")
    steam = steam if isinstance(steam, dict) else {}
    app = steam.get("app")
    qid = raw.get("qid")
    score, votes = _igdb(raw.get("igdb_rating"))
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
    )


def parse(document: object) -> dict[str, dict[str, Any]] | None:
    """The games of a downloaded file, still as the dictionaries the JSON gave and without building their
    :class:`Entry` (see :meth:`Atlas.get`); None when it is not a file this version reads (another shape or a
    newer schema). A game without a name, or under a key that is not a title id, is left out."""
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
        if isinstance(title_id, str)
        and len(title_id) == 16
        and isinstance(raw, dict)
        and isinstance(raw.get("name"), str)
        and raw["name"]
    }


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
        self._load()

    def __len__(self) -> int:
        return len(self._state[0])

    def get(self, title_id: str) -> Entry | None:
        """What Atlas says of a game; its typed entry is built on the first ask and kept."""
        games, built = self._state
        key = title_id.upper()
        if key in built:
            return built[key]
        raw = games.get(key)
        if raw is None:
            return None
        entry = built[key] = _entry(raw)
        return entry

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

    def _get(self, url: str) -> tuple[dict[str, Any], dict[str, dict[str, Any]], str | None] | None:
        """One conditional request: (the document, its games, its ETag), or None for a 304. Raises on anything else."""
        have = bool(self._etag and self._etag_url == url and self._state[0])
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

    def refresh(self) -> bool:
        """Fetch the file again (a conditional request); True when the games changed. Never raises.

        The address is tried first; when it fails and has a fallback, the fallback is tried, and the copy says
        which of the two it came from."""
        fetched: tuple[dict[str, Any], dict[str, dict[str, Any]], str | None] | None = None
        used = self.url
        errors: list[str] = []
        for url in (self.url, self.fallback):
            if url is None:
                continue
            try:
                fetched = self._get(url)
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
        with self._lock:
            self._state = (games, {})
            self._etag, self._etag_url, self.source = etag, used, used
            self.fetched, self.error = time.time(), None
        try:
            self._save(document)
        except OSError as error:
            log.warning("Atlas's copy cannot be written (%s)", error)
        log.info("Atlas: %d games (%s)", len(games), httpx.URL(used).host)
        return True

    def run(self, stop: threading.Event, changed: Any = None) -> None:
        """The background loop: fetch when the copy is old, try again in an hour after a failure."""
        while not stop.is_set():
            wait = RETRY
            if self.due():
                if self.refresh() and changed is not None:
                    changed()
                wait = RETRY if self.error else REFRESH
            else:
                wait = max(60.0, REFRESH - (time.time() - (self.fetched or 0)))
            stop.wait(wait)

    def close(self) -> None:
        self._client.close()
