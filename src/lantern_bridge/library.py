# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The library the server shows: the hashed files of the index, as Lantern apps.

The SDK's ``MemoryLibrary`` holds and serves the catalogue (and its journal);
this module only keeps it equal to the index. A file appears once it is hashed,
disappears when it is gone or changed, and is never hashed again here.
"""

from __future__ import annotations

import logging
import os
import re
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import cast

from lantern._generated.models import (
    App,
    AppIncludes,
    Image,
    MinSystem,
    Players,
    Rating,
    RatingCap,
    Title,
    TitleAlsoOn,
    TitleCredits,
    TitlePopularity,
    TitleScores,
)
from lantern.server.events import LibraryChange
from lantern.server.file_index import Row, SqliteIndex
from lantern.server.files import FileRef
from lantern.server.library import MemoryLibrary

from lantern_bridge import reaging, sheet_edits, sheet_images
from lantern_bridge.ages import Ages
from lantern_bridge.atlas import Atlas, Entry, Summary, genres_of
from lantern_bridge.atlas_images import AtlasImages
from lantern_bridge.game_cache import READS, Remote
from lantern_bridge.identify import Identity, edition_title
from lantern_bridge.nlib import Nlib
from lantern_bridge.nup import is_first_part, part_files, read_parts
from lantern_bridge.rows import identify_row
from lantern_bridge.shop_images import TYPES, ShopImages
from lantern_bridge.sources.lantern import LanternShop
from lantern_bridge.sources.sheets import Picture, Sheet, SheetShop
from lantern_bridge.sources.tinfoil import Changed, Shop, UpstreamError
from lantern_bridge.split import is_head, parts_of, read_range

log = logging.getLogger("lantern_bridge.library")

_DOTTED = re.compile(r"[0-9]{1,5}(\.[0-9]{1,5}){1,3}", re.ASCII)
#: How much of a file of a slow folder is read at once.
_READ = 1 << 20
#: Seconds before an image that cannot be read is tried again.
PICTURE_RETRY = 900.0
#: Images refused in a row after which a shop is left alone until the next pass.
PICTURE_FAILURES = 3
#: What left the library is remembered that long, to tell those who saw it and nobody else (the toolkit's journal holds
#: as many changes).
LEFT = 10_000
#: The fields of a sheet a source may credit someone for: the credit follows the field, from the source that gave it.
CREDITED = ("summary", "description", "screenshots", "icon", "banner")


def _names(names: Sequence[str]) -> str | None:
    """Names as one string, cut to what a sheet allows (512 bytes)."""
    return ", ".join(names).encode()[:500].decode(errors="ignore") or None


def _tags(labels: Sequence[str]) -> list[str]:
    return [label[:64] for label in labels[:32]]


def _players(known: Entry | None) -> Players | None:
    """The players Atlas's modes say (SPEC.md § 7.1); nothing when they say none."""
    found = known.players if known is not None else None
    if found is None:
        return None
    fewest, most, online = found
    return Players(min=fewest, max=most, online=online)


def _scores(known: Entry | None) -> list[TitleScores]:
    """What people thought of the game, one entry per source, the press first (SPEC.md § 7.1). Each keeps its own
    scale: nothing is averaged."""
    if known is None:
        return []
    scores = []
    if known.critics is not None and known.critics_source:
        scores.append(
            TitleScores(
                source=known.critics_source[:32], by="critics", score=known.critics, count=known.critics_count or None
            )
        )
    if known.igdb_rating is not None:
        scores.append(TitleScores(source="IGDB", by="players", score=known.igdb_rating, count=known.igdb_votes or None))
    if (steam := known.rating) is not None:
        scores.append(TitleScores(source="Steam", by="players", score=steam, count=known.positive + known.negative))
    return scores


@lru_cache(maxsize=256)
def _credit(about: str, source: str, url: str | None = None, license: str | None = None) -> TitleCredits:
    """One credit; the same few are on thousands of sheets, which share them (nothing writes in one)."""
    return TitleCredits(about=about, source=source, url=url, license=license)


def _credits(
    scores: Sequence[TitleScores], origin: Mapping[str, str], sheets: Mapping[str, Sheet], wiki: Summary | None = None
) -> list[TitleCredits]:
    """Whom the parts of a sheet come from (SPEC.md § 7.1, L-7.1-7): what the source of a text or of the pictures
    said of them, so that a summary never leaves the credit it came with behind, then Wikipedia's page and licence
    when the summary is its first lines, then the image Atlas names, then each score. Once per field and source, 16
    at most."""
    credits = [
        _credit(about, name, url, license)
        for field in CREDITED
        if (sheet := sheets.get(origin.get(field, ""))) is not None
        for about, name, url, license in sheet.credits
        if about == field
    ]
    if wiki is not None and origin.get("summary") == "wikipedia":
        credits.append(_credit("summary", "Wikipedia", wiki.url, wiki.license))
    credits += [_credit(field, "IGDB") for field in ("icon", "banner") if origin.get(field) == "atlas"]
    credits += [_credit("scores", score.source) for score in scores]
    once = {(c.about, c.source): c for c in reversed(credits)}  # the first of each wins
    return list(reversed(once.values()))[:16]


def _only_ages(known: Mapping[str, tuple[tuple[str, str], ...]]) -> dict[str, Sheet]:
    """Sheets that say an age and nothing else."""
    return {title_id: Sheet(title_id, ratings=ratings) for title_id, ratings in known.items() if ratings}


def _min_system(identity: Identity) -> MinSystem | None:
    """The oldest system the package asks of the console (SPEC.md § 6.1), `exact` only when the package states it
    (L-6.1-7); nothing when the package was not read or says none, nor for a value that is not a dotted version (a
    damaged `packages.sqlite3`): the game is listed without it, never refused for it."""
    if not isinstance(identity.system, str) or _DOTTED.fullmatch(identity.system) is None:
        return None
    return MinSystem(version=identity.system, exact=identity.system_exact)


@dataclass(frozen=True, slots=True)
class Place:
    """Where an app of the library comes from: what says who may see it (`sight`)."""

    title_id: str
    kind: str  # `base`, `update` or `dlc`
    source: str  # the one it is served from
    holders: frozenset[str]  # all those that have it


class Projection:
    """Keeps a ``MemoryLibrary`` equal to the hashed rows of an ``SqliteIndex``.

    The same bytes (the same SHA-256) under several paths or sources are one app, served by the best source:
    a folder before a slow one, a slow one before a shop, a shop before a friend's bridge, then the order of the
    configuration, then the path. A file of a shop, or of a slow folder, is relayed.
    """

    #: Whether the server has no library (*Games* off): the index is left alone and nothing is listed.
    off = False

    def __init__(
        self,
        library: MemoryLibrary,
        index: SqliteIndex,
        roots: dict[str, Path],
        shops: dict[str, Shop] | None = None,
        order: Sequence[str] = (),
        *,
        friends: Collection[str] = (),
        ages: Ages | None = None,
    ) -> None:
        self.library = library
        self.index = index
        self.roots = roots
        self.shops = shops if shops is not None else {}
        self.order = {source: n for n, source in enumerate(order)}
        self.linked = {source for source, shop in self.shops.items() if isinstance(shop, LanternShop)}
        self.friends = frozenset(friends)  # the bridges of other people: who sees their games is chosen (`sight`)
        self.places: dict[str, Place] = {}  # app id -> where it comes from
        self.of_title: dict[str, frozenset[Place]] = {}
        self.left_places: OrderedDict[str, Place] = OrderedDict()  # those of what is not here any more
        self.left_titles: OrderedDict[str, frozenset[Place]] = OrderedDict()
        #: Told that a game is not where it was, so that who sees it is not the same: whether that is so for anybody, or
        #: only for the bridges this one gives to.
        self.moved: Callable[[bool], object] = lambda _all: None
        self._linked_files: set[str] = set()  # the library's ids of the files served from one of them
        self.slow: set[str] = set()  # the folders that are far: their files are served as those of a shop
        self.far: dict[str, tuple[Identity, Remote]] = {}  # hash -> what is served from a shop, or a slow folder
        self._hashes: dict[str, str] = {}  # the name of each file the library gives -> its SHA-256
        self._shown: dict[str, tuple[Row, Identity]] = {}  # app id -> the row that serves it
        self._upgrades: dict[str, str] = {}  # title id -> the app id of its Switch 2 Edition, when one is served
        self._upgraded: set[str] = set()  # those of them with no other game file than the edition
        self._refused: dict[str, tuple[Row, Identity]] = {}  # what the library refused, so that it is said once
        self._titles: dict[str, Title] = {}
        self.edition = 0  # one more each time what the library offers, or says of a title, changes
        self.provenance: dict[str, dict[str, str]] = {}  # title id -> field -> where the value comes from
        #: Told of the versions just listed, and of those among them that are no news: they come from a source of
        #: `silent`, which holds the friends' bridges read for the first time.
        self.arrived: Callable[[list[tuple[str, int]], set[tuple[str, int]]], object] = lambda _, __: None
        self.silent: set[str] = set()
        #: Told of a shop's file that is not the one that was hashed any more (source, path).
        self.replaced: Callable[[str, str], object] = lambda _source, _path: None
        #: What is read at the shops goes through it: it keeps to a limit (pacing.Valve).
        self.slowed: Callable[[Iterator[bytes]], Iterator[bytes]] = lambda pieces: pieces
        #: Told that the age of games already listed changed, whoever said it.
        self.reaged: Callable[[], object] = lambda: None
        self.edits: sheet_edits.Store | None = None  # what an administrator wrote in place of the sources
        self.own_images: sheet_images.Folder | None = None  # where the images an administrator put are
        self._titling = threading.RLock()  # the pass and a change by hand do not make sheets at once
        self.atlas: Atlas | None = None  # what Atlas says of a game, when the setting is on
        self.sheets: dict[str, dict[str, Sheet]] = {}  # source -> title id -> what the source says of the game
        self._ages = ages
        self._rating = [s for s, shop in self.shops.items() if isinstance(shop, SheetShop) and shop.rates]
        self._asked: set[str] = set()  # the sources whose sheets were read, not only remembered
        self._answered: dict[str, bool] = {}  # source -> whether the last read of its sheets worked
        self._unrated: dict[str, frozenset[str]] = {}  # source -> the games whose age it could not give then
        self._settled: dict[str, set[str]] = {}  # source -> the games it was asked the age of
        self._unaged: frozenset[str] = frozenset()  # the games whose age is not known yet
        for source in self._rating if ages is not None else ():
            known = ages.of(source) if ages is not None else {}
            self._settled[source] = set(known)
            self.sheets[source] = _only_ages(known)
        self._pictures: dict[tuple[str, str], Image] = {}  # (source, address) -> the image as the library serves it
        self._picture_versions: dict[tuple[str, str], str] = {}  # the version of each image held
        self._picture_retry: dict[tuple[str, str], float] = {}
        self.shop_images: ShopImages | None = None  # where their bytes are kept; None: in memory
        self._leaving: list[Image] = []  # no longer named; their bytes go at the next pass, after the sheets
        self._swept = False  # what an earlier run left there is gone
        self.atlas_images: AtlasImages | None = None  # the covers and artworks Atlas names, when the setting is on
        self._atlas_pictures: dict[tuple[str, str], Image] = {}  # (kind, IGDB id) -> the image as the library serves it
        self.nlib: Nlib | None = None  # the eShop's description and screenshots, read at Nlib when the setting is on
        self._nlib_pictures: dict[tuple[str, int], Image] = {}  # (title id, number) -> the screenshot as it is served

        self.shelf: tuple[tuple[object, ...], object] | None = None  # what telemetry.py keeps of it, and its mark
        self._change: object = object()  # another one after each change of the library
        library.subscribe(self._changed)
        journal = library.journal()
        self.history = reaging.History(self._mark, lambda: journal.oldest() if journal is not None else 0)

    def _changed(self, _: LibraryChange) -> None:
        self._change = object()

    def mark(self) -> tuple[object, ...]:
        """Of the versions and the names the library and Atlas give now: the same objects until one of them changes."""
        sides = self.atlas.sides.values() if self.atlas is not None else ()
        return (self._change, *(side.data for side in sides))

    def served(self) -> tuple[int, int]:
        """How many apps and how many titles the library offers now."""
        return len(self._shown), len({identity.title_id for _, identity in self._shown.values()})

    def serving(self, row: Row) -> bool:
        """Is this very file the one that serves its app (not a copy of it in another source)?"""
        if row.sha256 is None:
            return False
        shown = self._shown.get("a_" + row.sha256[:12])
        return shown is not None and shown[0] == row

    def refused(self, row: Row) -> bool:
        """Whether the protocol's checks turned down what this file holds, so that no file serves it."""
        return row.sha256 is not None and "a_" + row.sha256[:12] in self._refused

    def relayed(self) -> set[str]:
        """The hashes of the files served from a shop, or from a slow folder."""
        return set(self.far)

    def here(self, sha256: str) -> FileRef | None:
        """A file of the library that a folder of this machine holds, and gives at once; None for any other."""
        shown = self._shown.get("a_" + sha256[:12])
        if shown is None or shown[0].sha256 != sha256 or shown[0].source not in self.roots:
            return None
        return self._plain(shown[0], sha256) if shown[0].source not in self.slow else None

    def title_behind(self, sha256: str) -> str | None:
        """The id of the title a file of the library is part of, by the file's SHA-256."""
        shown = self._shown.get("a_" + sha256[:12])
        return shown[1].title_id if shown is not None and shown[0].sha256 == sha256 else None

    def hash_of(self, file_id: str) -> str | None:
        """The SHA-256 of a file of the library, by the name its address ends with."""
        return self._hashes.get(file_id)

    def place_of(self, file_id: str) -> Place | None:
        """Where a file of the library comes from, by the name its address ends with."""
        sha256 = self._hashes.get(file_id)
        return self.places.get("a_" + sha256[:12]) if sha256 is not None else None

    def own_rating(self, title_id: str) -> Rating | None:
        """The rating an administrator wrote for a game, or None."""
        written = self.edits.get(title_id).get("ratings") if self.edits is not None else None
        if not isinstance(written, str):
            return None
        system, _, rating = written.partition(":")
        return Rating(system=system, rating=rating)

    def rated(self, title_id: str) -> bool:
        """Whether the age of a game is known."""
        if self.own_rating(title_id) is not None:
            return True
        sheet = self._titles.get(title_id)
        return sheet is not None and bool(sheet.ratings)

    def borrowed(self, title_id: str) -> bool:
        """Whether only friends' bridges have this game: it is told to nobody outside of this one."""
        places = self.of_title.get(title_id)
        return bool(places) and bool(self.friends) and all(p.holders <= self.friends for p in places or ())

    def lent(self, app_id: str) -> str | None:
        """The friend's bridge that serves an app nothing else here has; None for any other."""
        place = self.places.get(app_id)
        return place.source if place is not None and place.holders <= self.friends else None

    def passes_on(self, file_id: str) -> bool:
        """Whether a file of the library is served from another Lantern server."""
        return file_id in self._linked_files

    def passed_on(self) -> dict[str, str]:
        """The apps served from another Lantern server, with their title: no other bridge takes them from here."""
        return {
            app: identity.title_id for app, (row, identity) in list(self._shown.items()) if row.source in self.linked
        }

    def sheet_id(self, title_id: str) -> str:
        """The id Atlas is asked about for this title: its Switch 2 Edition's when the library holds no other game
        file of it and Atlas has a sheet for the edition itself, else the title's own."""
        edition = self._upgrades.get(title_id) if title_id in self._upgraded else None
        return edition if edition is not None and self.atlas is not None and self.atlas.has_own(edition) else title_id

    def beside(self, title_id: str) -> tuple[str, str | None] | None:
        """The name and day of the Switch 2 Edition held beside the game, when Atlas has a sheet for it."""
        edition = None if title_id in self._upgraded else self._upgrades.get(title_id)
        if edition is None or self.atlas is None or not self.atlas.has_own(edition):
            return None
        entry = self.atlas.get(edition)
        return (entry.name, entry.release) if entry is not None else None

    def _editions(self) -> None:
        upgrades: dict[str, str] = {}
        games: set[str] = set()
        for _, identity in self._shown.values():
            if identity.type != "base":
                continue
            if edition_title(identity.app_id) is None:
                games.add(identity.title_id)
            else:
                upgrades[identity.title_id] = identity.app_id
        self._upgrades, self._upgraded = upgrades, upgrades.keys() - games

    def title(self, title_id: str) -> Title | None:
        """The sheet the library gives a title now."""
        return self._titles.get(title_id)

    def age_of(self, title_id: str) -> reaging.Age:
        """The ratings an age limit reads for a game; None when nobody can say its age yet."""
        if (mine := self.own_rating(title_id)) is not None:  # whatever the sources say, or have not said yet
            return (mine,)
        if title_id in self._unaged:
            return None
        sheet = self._titles.get(title_id)
        return tuple(sheet.ratings or ()) if sheet is not None else ()

    def hides(self, title_id: str, cap: RatingCap | None) -> bool:
        """Whether an age limit hides a game. One whose age is not known yet is hidden from every account that has a
        limit, also from one that is shown the games with no rating: nobody can say yet that it has none."""
        return cap is not None and reaging.hidden(self.age_of(title_id), cap)

    def _mark(self) -> int:
        """A line of the journal the consoles follow, that says nothing by itself: tokens given before it are older."""
        journal = self.library._journal
        if journal is None:
            return 0
        with self.library._lock:
            journal.record("reaged", "", "switch")
            return int(journal.seq)

    def _reage(self) -> None:
        """Keeps the age of what is listed now, for those who ask what changed (`reaging.py`)."""
        ages: dict[tuple[str, str], reaging.Age] = {
            ("app", app.id): self.age_of(app.title_id) for app in self.library.apps()
        }
        ages |= {("title", title_id): self.age_of(title_id) for title_id in list(self._titles)}
        if moved := self.history.aged(ages):
            log.info("the age of %d games and files changed: the consoles with an age limit are told", moved)
            self.reaged()

    def told(self, source: str, sheets: dict[str, Sheet] | None, unrated: Collection[str] = ()) -> None:
        """The sheets a source gave just now; None when they could not be read: those it gave before still hold.
        `unrated`: the games whose age it could not give. The one known before still holds too."""
        if sheets is None:
            self._answered[source] = False
            return
        before = self.sheets.get(source, {})
        for title_id in unrated:
            if title_id in sheets and title_id in before and not sheets[title_id].ratings:
                sheets[title_id] = replace(sheets[title_id], ratings=before[title_id].ratings)
        self._unrated[source] = frozenset(unrated)
        self.sheets[source] = sheets
        self._asked.add(source)
        self._answered[source] = True  # last: who reads it finds the sheets

    def left(self, source: str) -> None:
        """A source took its access back: its sheets go. The ages stay, for the games another source has too."""
        said = self.sheets.pop(source, {})
        if kept := {title_id: sheet.ratings for title_id, sheet in said.items() if sheet.ratings}:
            self.sheets[source] = _only_ages(kept)

    def _settle(self, answered: Mapping[str, bool], offered: Mapping[str, set[str]]) -> None:
        """Which games still have an age nobody could tell. `answered`: what was read of the sources before the sheets
        were made; `offered`: the sources that have a file of each game."""
        for source in self._rating:
            if answered.get(source):
                self._settled[source] = set(self._titles)
            self._settled.setdefault(source, set())
        missing = {
            title_id
            for title_id, title in self._titles.items()
            if not title.ratings and self._unheard(title_id, offered.get(title_id, ()))
        }
        self._unaged = frozenset(missing)
        if self._ages is not None:
            self._ages.keep({source: self._known_ages(source) for source in self._rating})

    def _unheard(self, title_id: str, holders: Collection[str]) -> bool:
        """Whether a source that rates its games has yet to say the age of this one. `holders`: the sources that have a
        file of it."""
        return any(
            (title_id not in self._settled.get(source, ()) or title_id in self._unrated.get(source, ()))
            # another server speaks of its own games only
            and (source not in self.linked or source in holders)
            for source in self._rating
        )

    def _known_ages(self, source: str) -> dict[str, tuple[tuple[str, str], ...]]:
        """What a source said of the age of the games it was asked about."""
        sheets, unrated = self.sheets.get(source, {}), self._unrated.get(source, frozenset())
        said = {t: sheets[t].ratings if t in sheets else () for t in self._settled.get(source, ())}
        return {t: ratings for t, ratings in said.items() if ratings or t not in unrated}

    def _named(self, identity: Identity) -> Identity:
        """A Switch 2 Edition's program goes by the edition's own name when Atlas has its sheet: its file is often
        named as the Switch game is."""
        app_id = identity.app_id
        if edition_title(app_id) is None or self.atlas is None or not self.atlas.has_own(app_id):
            return identity
        entry = self.atlas.get(app_id)
        return replace(identity, name=entry.name) if entry is not None else identity

    def _rank(self, row: Row) -> tuple[int, int, str]:
        far = 3 if row.source in self.friends else 2 if row.source not in self.roots else int(row.source in self.slow)
        return (far, self.order.get(row.source, len(self.order)), row.path)

    def _file(self, row: Row, sha256: str) -> FileRef | None:
        """How the bytes of a row are served: from its folder, or relayed from its shop or its slow folder."""
        ref = self._plain(row, sha256)
        if ref is None or row.source not in self.slow:
            return ref
        file, inside, source, path = Path(ref.path), ref.read, row.source, row.path

        def read(first: int, length: int) -> Iterator[bytes]:
            try:
                if inside is not None:
                    yield from inside(first, length)
                    return
                with file.open("rb") as handle:
                    if os.fstat(handle.fileno()).st_size != row.size:
                        raise UpstreamError("the file changed since it was hashed")
                    handle.seek(first)
                    while length and (data := handle.read(min(_READ, length))):
                        length -= len(data)
                        yield data
            except OSError as error:
                raise UpstreamError(f"the folder cannot be read ({error.strerror or type(error).__name__})") from error

        remote = Remote(sha256, row.size, source, read, lambda: self.replaced(source, path))
        return FileRef("", row.size, sha256, read=remote)

    def read(self, row: Row, first: int, length: int) -> Iterator[bytes]:
        """Bytes of a file of a folder, in one go; its file is closed at the end. Raises `OSError`."""
        ref = self._plain(row, row.sha256 or "")
        if ref is None:
            raise FileNotFoundError(row.path)
        if ref.read is not None:
            yield from ref.read(first, length)
            return
        with Path(ref.path).open("rb") as handle:
            handle.seek(first)
            while length:
                if not (data := handle.read(min(_READ, length))):
                    raise OSError(f"{row.path} is shorter than it was")
                length -= len(data)
                yield data

    def _plain(self, row: Row, sha256: str) -> FileRef | None:
        if (root := self.roots.get(row.source)) is not None:
            file = root / row.path
            if is_head(row.path):  # a package cut in parts: one file, read across them
                cut = parts_of(root, row.path)
                if cut is None or sum(p.size for p in cut) != row.size:
                    return None  # a part is missing or changed since the scan: the next one says

                def across(first: int, length: int) -> Iterator[bytes]:
                    return read_range(root, cut, first, length)

                return FileRef("", row.size, sha256, read=across)
            if is_first_part(row.path):
                # A split NUP is served as one file, its parts end to end (read on demand, not cut into chunks).
                parts = part_files(file)

                def read_split(first: int, length: int) -> Iterator[bytes]:
                    return read_parts(parts, first, length)

                return FileRef("", row.size, sha256, read=read_split)
            return FileRef(str(file), row.size, sha256)
        if (shop := self.shops.get(row.source)) is not None:
            path, source = row.path, row.source
            of_shop = shop.reader(path, row.size, row.mtime_ns)

            def changed() -> None:
                self.replaced(source, path)

            def read(first: int, length: int) -> Iterator[bytes]:
                try:
                    yield from self.slowed(of_shop(first, length))
                except Changed:
                    changed()
                    raise

            remote = Remote(sha256, row.size, source, read, changed, shop.most or READS, lambda: shop.told(path))
            return FileRef("", row.size, sha256, read=remote)
        return None

    def refresh(self) -> tuple[int, int]:
        """Add what became listable, remove what is gone or served better elsewhere; returns (added, removed)."""
        answered = dict(self._answered)
        groups: dict[str, list[tuple[Row, Identity, FileRef]]] = {}
        offered: dict[str, set[str]] = {}
        for row in () if self.off else self.index.hashed():
            identity = identify_row(self.roots.get(row.source), row.path, row.size, row.mtime_ns, shop=row.source)
            if identity is not None:
                identity = self._named(identity)
            ref = self._file(row, row.sha256) if row.sha256 is not None else None
            if row.sha256 is not None and identity is not None and ref is not None:
                groups.setdefault(row.sha256, []).append((row, identity, ref))
                offered.setdefault(identity.title_id, set()).add(row.source)
        wanted: dict[str, tuple[Row, Identity, FileRef]] = {}
        for sha256, candidates in groups.items():
            wanted["a_" + sha256[:12]] = min(candidates, key=lambda c: self._rank(c[0]))
        was, places = (
            self.places,
            {
                app_id: Place(
                    identity.title_id,
                    identity.type,
                    row.source,
                    frozenset(held.source for held, _, _ in groups[row.sha256 or ""]),
                )
                for app_id, (row, identity, _) in wanted.items()
            },
        )
        # Before anything changes in the library: whoever reads it meanwhile is shown nothing that is not theirs
        self._place({**was, **places})
        removed = 0
        for app_id, (row, identity) in list(self._shown.items()):
            if app_id not in wanted or wanted[app_id][:2] != (row, identity):  # or another game than it was said to be
                self.library.remove_app(app_id)
                del self._shown[app_id]
                removed += 1
        # An app is listed before its sheet is made: until then nobody knows its age.
        self._unaged |= {identity.title_id for _, identity, _ in wanted.values()} - self._titles.keys()
        added = 0
        listed: list[tuple[str, int]] = []
        quiet: set[tuple[str, int]] = set()
        for app_id, (row, identity, ref) in wanted.items():
            if app_id in self._shown or self._refused.get(app_id) == (row, identity):
                continue
            app = App(
                id=app_id,
                platform="switch",
                title_id=identity.title_id,
                app_id=identity.app_id,
                type=identity.type,
                version_code=identity.version_code,
                name=identity.name,
                size=row.size,
                format=identity.format,
                version_name=identity.version_name,
                installed_size=identity.installed_size if identity.installed_exact else None,
                requires=list(identity.requires) or None,
                includes=[AppIncludes(app_id=a, version_code=v) for a, v in identity.includes] or None,
                min_system=_min_system(identity),
                sha256=ref.sha256,
                file="",
            )
            try:
                self.library.add_app(app, ref)
            except ValueError as error:
                log.warning("not listed: %s/%s (%s)", row.source, row.path, error)
                self._refused[app_id] = (row, identity)
                continue
            self._refused.pop(app_id, None)
            self._shown[app_id] = (row, identity)
            listed.extend(identity.versions)
            if row.source in self.silent:
                quiet.update(identity.versions)
            added += 1
        self.far = {
            ref.sha256: (identity, ref.read)
            for app_id, (_, identity, ref) in wanted.items()
            if app_id in self._shown and isinstance(ref.read, Remote)
        }
        if added or removed:
            self._hashes = {a.file.rpartition("/")[2]: a.sha256 for a in self.library.apps()}
        if self.linked and (added or removed):
            linked = self.passed_on()
            self._linked_files = {a.file.rpartition("/")[2] for a in self.library.apps() if a.id in linked}
        if listed:
            self.arrived(listed, quiet)
        self._leave(was, places)
        with self._titling:
            self._reage()  # the new ones first, while their age is not known
        changed, unaged = self._refresh_titles(), self._unaged
        with self._titling:  # not while a sheet changed by hand is made again
            if not self.off:  # with nothing listed, no age is settled or forgotten
                self._settle(answered, offered)
            self._reage()
        if changed or added or removed or self._unaged != unaged:
            self.edition += 1
            self._change = object()
        return added, removed

    def _place(self, places: dict[str, Place]) -> None:
        found: dict[str, set[Place]] = {}
        for place in places.values():
            found.setdefault(place.title_id, set()).add(place)
        self.places, self.of_title = places, {title_id: frozenset(held) for title_id, held in found.items()}

    def _leave(self, was: Mapping[str, Place], now: dict[str, Place]) -> None:
        """What is gone is remembered; what is still here, but not where it was, may be shown to others now."""
        titles = self.of_title
        self._place(now)
        for app_id in was.keys() - now.keys():
            self.left_places[app_id] = was[app_id]
        for title_id in titles.keys() - self.of_title.keys():
            self.left_titles[title_id] = titles[title_id]
        for kept in (self.left_places, self.left_titles):
            while len(kept) > LEFT:
                kept.popitem(last=False)
        moved = [(was[a], now[a]) for a in was.keys() & now.keys() if was[a] != now[a]]
        if moved:
            self.moved(any((a.holders | b.holders) & self.friends for a, b in moved))

    def take_over(self, before: Projection, same: Collection[str]) -> None:
        """Start from what another library said of the games: the sheets of its sources, and the images of those that
        are the `same` still. Without them, the games would lose their pictures and their age ratings until each
        source is read again."""
        self.sheets |= {source: sheets for source, sheets in list(before.sheets.items()) if source in self.shops}
        self._asked = before._asked & self.shops.keys()
        for source in self._rating:
            if source in same:
                self._settled[source] = set(before._settled.get(source, ()))
                self._unrated[source] = before._unrated.get(source, frozenset())
        for key, image in list(before._pictures.items()):
            if key[0] in same and self._hold(before, image):
                self._pictures[key] = image
                self._picture_versions[key] = before._picture_versions[key]
        if self.atlas_images is not None:
            for key, image in list(before._atlas_pictures.items()):
                if self._hold(before, image):
                    self._atlas_pictures[key] = image
        if self.nlib is not None:
            for shot, image in list(before._nlib_pictures.items()):
                if self._hold(before, image):
                    self._nlib_pictures[shot] = image

    def _hold(self, before: Projection, image: Image) -> bool:
        """Serve an image another library serves, at the same address."""
        name = image.url.rsplit("/", 1)[-1]
        ref = before.library.media(name)
        if ref is None:
            return False
        self.library.add_media(ref, name.rsplit(".", 1)[-1])
        if self.shop_images is not None:
            self.shop_images.hold(name, ref)
        return True

    def dates(self) -> dict[tuple[str, int], float]:
        """The date of the file of each version listed (application id, version code): the oldest, if it has several."""
        out: dict[tuple[str, int], float] = {}
        for row, identity in list(self._shown.values()):
            for version in identity.versions if row.mtime_ns > 0 else ():
                out[version] = min(out.get(version, float("inf")), row.mtime_ns / 1e9)
        return out

    def _sheets_of(self, title_id: str) -> list[tuple[str, Sheet]]:
        """The sheets the sources give for a game, each with its source: in the order of the configuration, those of
        other Lantern servers after all the others, since a person here chose nothing of them. A friend's bridge says
        nothing of a game this one has too: its words are for who sees its games."""
        ours = self.friends if self.friends and not self.borrowed(title_id) else ()
        found = [
            (source, sheets[title_id])
            for source, sheets in list(self.sheets.items())
            if title_id in sheets and source not in ours
        ]
        return sorted(found, key=lambda f: (f[0] in self.linked, self.order.get(f[0], len(self.order))))

    def _image(self, source: str, picture: Picture | None) -> Image | None:
        if picture is None:
            return None
        return self._pictures.get((source, picture.address))

    def _own(self, kept: sheet_edits.Kept) -> Image | None:
        """An image an administrator put, as the library serves it; None when its file is not there."""
        ref = self.own_images.ref(kept.file) if self.own_images is not None else None
        if ref is None:
            return None
        if self.library.media(kept.file) is None:  # the same bytes a source gave serve as well
            self.library.add_media(ref, kept.file.rpartition(".")[2])
        url = f"{self.library.base}/v1/media/{kept.file}"
        return Image(url=url, width=kept.width, height=kept.height, sha256=ref.sha256)

    def forget_own(self, names: Collection[str]) -> None:
        """Stop serving the files of these images put by hand: nothing shows them any more."""
        folder = self.own_images
        if folder is None:
            return
        with self.library._lock:  # the SDK has no call to stop serving an image: its table is edited under its lock
            for name in names:
                held = self.library._media.get(name)
                if held is not None and held.path == str(folder.folder / name):
                    del self.library._media[name]

    def _title(self, title_id: str, name: str, own: bool = True) -> tuple[Title, dict[str, str]]:
        """The sheet of a title, field by field, and where each field comes from.

        What an administrator wrote (`sheet_edits`) goes before everything, unless `own` is False.

        The order of a text of the game (SPEC.md § 7.1): the sources that have a sheet, as the configuration
        orders them, then Atlas, then the name the files give. A field empty at one level comes from the next, so a
        publisher missing from the sheet of a source is Atlas's even when the summary is the source's. What only Atlas
        knows (players, Qid) is added. The eShop's words and screenshots, read at Nlib when the operator turned
        that on, come last: they fill what no source says. The provenance (``source:<id>``, ``atlas``, ``nlib``,
        ``filename``) stays here, in
        the state of the bridge: the sheet Lantern serves does not carry it."""
        found = [(f"source:{source}", source, sheet) for source, sheet in self._sheets_of(title_id)]
        asked = self.sheet_id(title_id)
        known = self.atlas.get(asked) if self.atlas is not None else None
        origin: dict[str, str] = {}
        custom: Mapping[str, sheet_edits.Value] = self.edits.get(title_id) if own and self.edits is not None else {}

        put = self.edits.images(title_id) if own and self.edits is not None else {}
        mine_shown = {field: [image for k in kept if (image := self._own(k))] for field, kept in put.items()}

        def pick[T](field: str, *levels: tuple[str, T | None]) -> T | None:
            if held := mine_shown.get(field):
                origin[field] = "upload"
                return cast("T", held if field == "screenshots" else held[0])
            if (written := custom.get(field)) is not None and field not in ("players", "ratings"):
                origin[field] = "custom"
                return cast("T", list(written) if isinstance(written, tuple) else written)
            for label, value in levels:
                if value:
                    origin[field] = label
                    return value
            return None

        title_name = pick(
            "name",
            *((label, sheet.name) for label, _, sheet in found),
            ("atlas", known.name if known else None),
            ("titledb", self.atlas.title_name(asked) if self.atlas is not None else None),
            ("filename", name),
        )
        genres = pick(
            "genres",
            *((label, list(sheet.genres)) for label, _, sheet in found),
            ("atlas", genres_of(known.genres) if known else None),
        )
        tags = pick(
            "tags",
            *((label, list(sheet.tags)) for label, _, sheet in found),
            ("atlas", _tags(known.tags) if known else None),
        )
        players = _players(known)
        most = self.atlas.player_count(asked) or self.atlas.player_count(title_id) if self.atlas is not None else None
        if most is not None and players is None:
            players = Players(min=1, max=most, online=None)  # titledb knows how many play at once, not how
        elif most is not None and most > 1 and players is not None and players.max is None:
            players = Players(min=players.min, max=most, online=players.online)  # the modes say "several"
        if players is not None:
            origin["players"] = "atlas"
        if (count := pick("players", *((label, sheet.players) for label, _, sheet in found))) is not None:
            players = Players(min=count[0], max=count[1], online=players.online if players is not None else None)
        if (mine := custom.get("players")) is not None:
            fewest, most = cast("tuple[int, int]", mine)
            players = Players(min=fewest, max=most, online=players.online if players is not None else None)
            origin["players"] = "custom"
        if known is not None and known.qid:
            origin["atlas"] = "atlas"
        icon = pick("icon", *((label, self._image(source, sheet.icon)) for label, source, sheet in found))
        banner = pick("banner", *((label, self._image(source, sheet.banner)) for label, source, sheet in found))
        shots = pick(
            "screenshots",
            *(
                (label, [image for p in sheet.screenshots if (image := self._image(source, p)) is not None])
                for label, source, sheet in found
            ),
        )
        said = self.nlib.words(title_id) if self.nlib is not None else None
        # Wikipedia's first lines, in English: a sheet has one summary for every console, whatever its language.
        wiki = self.atlas.summary(title_id) if self.atlas is not None else None
        if shots is None and (held := sorted(k for k in self._nlib_pictures if k[0] == title_id)):
            shots, origin["screenshots"] = [self._nlib_pictures[k] for k in held], "nlib"
        ratings = pick("ratings", *((label, sheet.ratings) for label, _, sheet in found))
        if own and (by_hand := self.own_rating(title_id)) is not None:
            ratings, origin["ratings"] = ((by_hand.system, by_hand.rating),), "custom"
        # An image a source gives wins; Atlas's cover and artwork (taken by the bridge, never linked) fill the gaps.
        if known is not None:
            if icon is None and known.cover and (cover := self._atlas_pictures.get(("cover", known.cover))):
                icon, origin["icon"] = cover, "atlas"
            if banner is None and known.art and (art := self._atlas_pictures.get(("art", known.art))):
                banner, origin["banner"] = art, "atlas"
        languages = pick(
            "languages",
            *((label, list(sheet.languages)) for label, _, sheet in found),
            (
                "atlas",
                list(self.atlas.languages(asked) or self.atlas.languages(title_id)) if self.atlas is not None else None,
            ),
        )
        scores = _scores(known)
        popular = self.atlas.popularity(title_id) if self.atlas is not None else None
        # The ids are the same few thousand strings in every list: one copy of each.
        similar = [sys.intern(i) for i in self.atlas.similar(title_id)] if self.atlas is not None else []
        also_on = [
            TitleAlsoOn(store=store, name=store_name, url=url)
            for store, store_name, url in (self.atlas.sold_on(title_id) if self.atlas is not None else ())
        ]
        title = Title(
            platform="switch",
            title_id=title_id,
            name=title_name or name,
            summary=pick(
                "summary",
                *((label, sheet.summary) for label, _, sheet in found),
                ("wikipedia", wiki.text if wiki else None),  # a few plain sentences, before the eShop's catchphrase
                ("nlib", said.intro if said else None),
            ),
            description=pick(
                "description",
                *((label, sheet.description) for label, _, sheet in found),
                ("nlib", said.description if said else None),
            ),
            developer=pick(
                "developer",
                *((label, sheet.developer) for label, _, sheet in found),
                ("atlas", _names(known.developers) if known else None),
            ),
            publisher=pick(
                "publisher",
                *((label, sheet.publisher) for label, _, sheet in found),
                ("atlas", _names(known.publishers) if known else None),
            ),
            release=pick(
                "release",
                *((label, sheet.release) for label, _, sheet in found),
                ("atlas", known.release if known else None),
            ),
            genres=genres or None,
            tags=tags or None,
            players=players,
            ratings=[Rating(system=board, rating=value) for board, value in ratings] if ratings else None,
            atlas=known.qid if known else None,
            languages=languages or None,
            icon=icon,
            banner=banner,
            screenshots=shots or None,
            scores=scores or None,
            popularity=TitlePopularity(score=popular[0], trend=popular[1]) if popular is not None else None,
            similar=similar or None,  # the toolkit keeps of them what it serves to the caller (L-7.1-6)
            also_on=also_on or None,
            credits=_credits(scores, origin, {label: sheet for label, _, sheet in found}, wiki) or None,
        )
        return title, origin

    def _wanted_pictures(self) -> list[tuple[str, Picture]]:
        """The images to read now: named by the sheet of a title the bridge has a file of, and not held in their
        current version. The covers come before the screenshots, so that a library is soon presentable."""
        now = time.monotonic()
        due = [
            (rank > 0, source, title_id, picture)
            for source, sheets in list(self.sheets.items())
            if isinstance(self.shops.get(source), SheetShop)
            for title_id, sheet in sheets.items()
            for rank, picture in enumerate(sheet.pictures())
            if self._picture_versions.get((source, picture.address)) != picture.version
            and self._picture_retry.get((source, picture.address), 0) <= now
        ]
        if not due:
            return []
        mine = {
            identity.title_id
            for row in self.index.hashed()
            if (identity := identify_row(self.roots.get(row.source), row.path, row.size, row.mtime_ns, shop=row.source))
            is not None
        }
        return [
            (source, picture) for _, source, title_id, picture in sorted(due, key=lambda d: d[0]) if title_id in mine
        ]

    def fetch_pictures(self, limit: int = 50) -> int:
        """Read the images the sheets name and the library does not hold yet (at most `limit` at a time);
        returns how many it took. An image that cannot be read is tried again in a quarter of an hour; the one held
        at its address until then is still served."""
        self._forget_pictures()
        taken, failed = 0, dict.fromkeys(self.shops, 0)
        for source, picture in self._wanted_pictures():
            if taken >= limit:
                return taken
            shop = self.shops[source]
            if not isinstance(shop, SheetShop) or failed[source] >= PICTURE_FAILURES:
                continue  # a shop that stopped answering does not hold the pass back
            key = (source, picture.address)
            try:
                data, extension = shop.image(picture)
                if self.shop_images is not None:
                    ref = self.shop_images.keep(data, extension)
                else:
                    ref = FileRef.of_bytes(data, TYPES[extension])
                name = self.library.add_media(ref, extension)
            except (UpstreamError, ValueError, OSError) as error:
                why = error.strerror if isinstance(error, OSError) else error  # an OS error names the file
                log.warning("source %s: an image cannot be taken (%s)", source, why)
                self._picture_retry[key] = time.monotonic() + PICTURE_RETRY
                failed[source] += 1
                continue
            failed[source] = 0
            before = self._pictures.get(key)
            self._pictures[key] = Image(
                url=f"{self.library.base}/v1/media/{name}",
                width=picture.width,
                height=picture.height,
                sha256=ref.sha256,
            )
            self._picture_versions[key] = picture.version
            self._picture_retry.pop(key, None)
            if before is not None:
                self._leaving.append(before)
            taken += 1
        return taken

    def _forget_pictures(self) -> None:
        """Stop serving the images no sheet names any more. A sheet served until the end of this pass may still name
        one: its bytes only go at the next."""
        leaving, self._leaving = self._leaving, []
        for image in leaving:
            self._release(image)
        named = {
            (source, picture.address)
            for source, sheets in list(self.sheets.items())
            for sheet in sheets.values()
            for picture in sheet.pictures()
        }
        for key in [k for k in self._pictures if k not in named]:
            image = self._pictures.pop(key)
            self._picture_versions.pop(key, None)
            self._leaving.append(image)
        for key in [k for k in self._picture_retry if k not in named]:
            del self._picture_retry[key]
        shops = {source for source, shop in self.shops.items() if isinstance(shop, SheetShop)}
        if self.shop_images is not None and not self._swept and shops <= self._asked:
            self._swept = True
            self.shop_images.sweep(())

    def _release(self, image: Image) -> None:
        """Drop the bytes of an image, unless another one is the same."""
        held = (*self._pictures.values(), *self._atlas_pictures.values(), *self._nlib_pictures.values())
        if any(i.sha256 == image.sha256 for i in held):
            return
        name = image.url.rsplit("/", 1)[-1]
        if self.edits is not None and self.own_images is not None and name in self.edits.image_names():
            if (mine := self.own_images.ref(name)) is not None:  # the same bytes were put by hand: theirs serve on
                self.library.add_media(mine, name.rpartition(".")[2])
            if self.shop_images is not None:
                self.shop_images.drop(name)
            return
        with self.library._lock:  # the SDK has no call to stop serving an image: its table is edited under its lock
            self.library._media.pop(name, None)
        if self.shop_images is not None:
            self.shop_images.drop(name)

    def fetch_atlas_images(self, limit: int = 10) -> int:
        """Serve the covers and artworks Atlas names for the titles that are served and have no image from
        their source: the ones the folder holds at once, the others taken from IGDB (at most `limit` a pass, one
        request at a time); returns how many were taken from the network."""
        images, taken = self.atlas_images, 0
        if images is None or self.atlas is None:
            return 0
        wanted = {identity.title_id for _, identity in self._shown.values()}
        for title_id in sorted(wanted):
            known = self.atlas.get(self.sheet_id(title_id))
            if known is None:
                continue
            sheets = self._sheets_of(title_id)
            for kind, image_id, given in (
                ("cover", known.cover, any(self._awaited(source, sheet.icon) for source, sheet in sheets)),
                ("art", known.art, any(self._awaited(source, sheet.banner) for source, sheet in sheets)),
            ):
                key = (kind, image_id or "")
                if not image_id or given or (key in self._atlas_pictures and not images.due(kind, image_id)):
                    continue
                stored = images.get(kind, image_id)
                # not held, or to be taken again
                if taken < limit and images.due(kind, image_id) and (fresh := images.fetch(kind, image_id)) is not None:
                    stored, taken = fresh, taken + 1
                if stored is not None and kind == "cover" and stored.width > stored.height:
                    # A cover stands upright. A wide one of an edition is another picture: the game's takes its place.
                    other = self._game_cover(title_id, image_id)
                    if other is not None:
                        stored = images.get(kind, other)
                        if images.due(kind, other) and (fresh := images.fetch(kind, other)) is not None:
                            stored, taken = fresh, taken + 1
                if stored is None:
                    continue
                ref = FileRef(str(stored.path), stored.size, stored.sha256, TYPES[stored.extension])
                try:
                    name = self.library.add_media(ref, stored.extension)
                except ValueError as error:
                    log.warning("Atlas image %s/%s is refused (%s)", kind, image_id, error)
                    continue
                self._atlas_pictures[key] = Image(
                    url=f"{self.library.base}/v1/media/{name}",
                    width=stored.width,
                    height=stored.height,
                    sha256=stored.sha256,
                )
        self._forget_evicted(images)
        images.save()
        return taken

    def fetch_nlib(self, limit: int = 4) -> int:
        """Complete the games that are served and that no source describes or shows with what the eShop says of
        them, read at Nlib: what the folder holds at once, the rest asked game by game (at most `limit` requests
        a pass, one at a time and seconds apart); returns how many requests were made."""
        nlib, asked = self.nlib, 0
        if nlib is None:
            return 0
        served = {identity.title_id for _, identity in self._shown.values()}
        nlib.keep(served)
        for title_id in sorted(served):
            sheets = self._sheets_of(title_id)
            shown = any(sheet.screenshots for _, sheet in sheets)
            if shown and any(sheet.description for _, sheet in sheets):
                continue  # its sources say it all: Nlib is not told of this game
            if asked < limit and nlib.due(title_id):
                nlib.read(title_id)
                asked += 1
            if shown:
                continue
            for number in nlib.wanted(title_id):
                if asked >= limit:
                    break
                nlib.fetch(title_id, number)
                asked += 1
            for number, stored in nlib.shots(title_id):
                if (title_id, number) in self._nlib_pictures:
                    continue
                ref = FileRef(str(stored.path), stored.size, stored.sha256, TYPES[stored.extension])
                try:
                    name = self.library.add_media(ref, stored.extension)
                except ValueError as error:
                    log.warning("Nlib's screenshot %s/%d is refused (%s)", title_id, number, error)
                    continue
                self._nlib_pictures[(title_id, number)] = Image(
                    url=f"{self.library.base}/v1/media/{name}",
                    width=stored.width,
                    height=stored.height,
                    sha256=stored.sha256,
                )
        if gone := set(nlib.evicted()):
            for shot, image in list(self._nlib_pictures.items()):
                if f"{image.sha256}.{image.url.rsplit('.', 1)[-1]}" in gone:
                    del self._nlib_pictures[shot]
            kept = {i.url.rsplit("/", 1)[-1] for i in (*self._pictures.values(), *self._atlas_pictures.values())}
            with self.library._lock:  # the SDK has no call to stop serving an image: its table is edited under its lock
                for name in gone - kept:
                    self.library._media.pop(name, None)
        nlib.save()
        return asked

    def _awaited(self, source: str, picture: Picture | None) -> bool:
        """Whether a source has this image, held or still to be read; one it failed to give leaves its place."""
        key = (source, picture.address) if picture is not None else None
        return key is not None and (key in self._pictures or key not in self._picture_retry)

    def _game_cover(self, title_id: str, image_id: str) -> str | None:
        """The cover of the game an edition belongs to, when Atlas names one that is not `image_id`."""
        if self.atlas is None:
            return None
        for game in (self.atlas.canonical(self.sheet_id(title_id)), title_id):
            entry = self.atlas.get(game) if game is not None else None
            if entry is not None and entry.cover and entry.cover != image_id:
                return entry.cover
        return None

    def _forget_evicted(self, images: AtlasImages) -> None:
        """Stop serving the images the folder had to drop (its size limit), so no sheet links a file that is gone."""
        gone = images.evicted()
        if not gone:
            return
        names = set(gone)
        for key, image in list(self._atlas_pictures.items()):
            if f"{image.sha256}.{image.url.rsplit('.', 1)[-1]}" in names:
                del self._atlas_pictures[key]
        with self.library._lock:  # the SDK has no call to stop serving an image: its table is edited under its lock
            for name in names:
                self.library._media.pop(name, None)

    def _file_name(self, title_id: str) -> str | None:
        """The name the files of a served title give it: the base game's when it is here."""
        here = [identity for _, identity in list(self._shown.values()) if identity.title_id == title_id]
        return min(here, key=lambda identity: identity.priority).name if here else None

    def unedited(self, title_id: str) -> tuple[Title, dict[str, str]] | None:
        """The sheet a served title would have with nothing written by an administrator, and where each field comes
        from."""
        name = self._file_name(title_id)
        return self._title(title_id, name, own=False) if name is not None else None

    def retitle(self, title_id: str) -> None:
        """Makes one sheet again, at once: what was written for it changed."""
        with self._titling:
            name = self._file_name(title_id)
            held = self._titles.get(title_id)
            if name is None or held is None:
                return
            ratings = self._title(title_id, name)[0].ratings
            # Before the sheet changes: a game that goes back to sources that have not said its age stays hidden.
            if not ratings:
                holders = {source for place in self.of_title.get(title_id, ()) for source in place.holders}
                if self._unheard(title_id, holders):
                    self._unaged |= {title_id}
            if self._set_title(title_id, name):
                self.edition += 1
                self._change = object()
            if ratings:
                self._unaged -= {title_id}
            self._reage()

    def _set_title(self, title_id: str, name: str) -> bool:
        """Gives the library the sheet of a title; whether it changed."""
        title, origin = self._title(title_id, name)
        self.provenance[title_id] = origin
        held = self._titles.get(title_id)
        if held is not None and held != title and replace(held, popularity=title.popularity) == title:
            # A figure that moves every day is not a change of the sheet (SPEC.md § 7.1): the sheet says the new
            # one from now on, and no console is told to read the whole library again (§ 7.3).
            held.popularity = title.popularity
            return False
        if held == title:
            return False
        try:
            self.library.add_title(title)
        except ValueError as error:
            log.warning("the sheet of %s is refused (%s); it keeps to the name", title_id, error)
            title = Title(platform="switch", title_id=title_id, name=name)
            self.provenance[title_id] = {"name": "filename"}
            try:
                self.library.add_title(title)
            except ValueError:
                return False
        self._titles[title_id] = title
        return True

    def _refresh_titles(self) -> bool:
        with self._titling:
            return self._make_titles()

    def _make_titles(self) -> bool:
        """One title sheet for each title id an app belongs to (SPEC.md § 7.1): the base game names it. Whether a sheet
        changed."""
        changed = False
        self._editions()
        wanted: dict[str, str] = {}
        for _, identity in sorted(self._shown.values(), key=lambda v: v[1].priority, reverse=True):
            wanted[identity.title_id] = identity.name  # the base comes last, and wins
        for title_id in set(self._titles) - set(wanted):
            self.library.remove_title("switch", title_id)
            del self._titles[title_id]
            self.provenance.pop(title_id, None)
            changed = True
        for title_id, name in wanted.items():
            changed = self._set_title(title_id, name) or changed
        return changed
