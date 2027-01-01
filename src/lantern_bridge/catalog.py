# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The library as a person browses it: titles with their versions and files, from the index.

The index knows every file (hashed or still waiting); the projection knows which of them the server
offers. This module groups them by title id for the administration pages, and keeps no state of its own
but a few seconds of cache.
"""

from __future__ import annotations

import csv
import hashlib
import io
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from lantern.server.file_index import SqliteIndex

from lantern_bridge.atlas import Latest
from lantern_bridge.finding import plain, words
from lantern_bridge.identify import SWITCH_1, SWITCH_2, Identity, console_of
from lantern_bridge.library import Projection
from lantern_bridge.rows import identify_row
from lantern_bridge.split import logical

TYPES = ("base", "update", "dlc")
#: The consoles the library can be narrowed to (see `identify.console_of`).
CONSOLES = (SWITCH_1, SWITCH_2)
#: What else the library can be narrowed to: the titles that have cheats (they come from an AeroFoil).
CHEATS = "cheats"
#: What Atlas's figures narrow to: the press's score at least, and how much a game is looked up.
PRESS = (70, 80, 90)
BUZZ = ("known", "rising")
KNOWN = 50  # renown, 1 to 100: from here a game is well known
TRENDING = 25  # read at least this much more than usual this week, in percent


def file_id(source: str, path: str) -> str:
    """What the API calls a file of the index: the same while it stays in its place, and nothing of that place."""
    return "f_" + hashlib.sha256(f"{source}\0{path}".encode()).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class FileInfo:
    source: str
    path: str
    name: str
    size: int
    sha256: str | None
    type: str
    version: int
    app_id: str
    format: str
    served: bool  # this file is the one the server offers for its bytes
    #: What the package says against its name (empty when they agree or the package was not read).
    problem: str = ""
    #: The oldest system version the package asks for; `system_exact` when it states it, else a floor (`Identity`).
    system: str | None = None
    system_exact: bool = False
    by_hand: bool = False  # a person said which game it is (`associations`)
    #: The version as the game writes it (3.0.0), when its package says it: `version` is only the code it carries.
    version_name: str | None = None
    #: The newest version of the game inside the file: `version`, or that of an update merged into it (a NUP).
    held: int = 0
    refused: bool = False  # the library would not list it: no copy serves it either

    @property
    def newest(self) -> int:
        return max(self.version, self.held)


@dataclass(slots=True)
class TitleInfo:
    title_id: str
    name: str
    files: list[FileInfo] = field(default_factory=list)
    genres: list[str] = field(default_factory=list)
    #: The newest version titledb knows of the game (Atlas's ``versions.json``), when it lists any.
    known: Latest | None = None
    #: What Atlas says of the game, to sort and narrow by; None, or empty, when it says nothing.
    themes: tuple[str, ...] = ()
    critics: int | None = None  #: the press's average, 0 to 100
    renown: int | None = None  #: how well known it is, 1 to 100
    trend: int | None = None  #: how much more it was read this week, in percent

    @property
    def update_exists(self) -> bool:
        """Atlas knows a version newer than any the library holds (a game with no base or update here is
        not asked: its files are a different matter)."""
        return (
            self.known is not None
            and (self.count("base") + self.count("update")) > 0
            and self.known.version > self.latest
        )

    @property
    def consoles(self) -> tuple[str, ...]:
        """The consoles its game files are for: both when the library holds a game and its Switch 2 Edition, which
        share a title id (SPEC.md Annex A.1)."""
        held = {console_of(f.app_id) for f in self.files if f.type == "base"} or {console_of(self.title_id)}
        return tuple(c for c in CONSOLES if c in held)

    @property
    def console(self) -> str | None:
        """One console for it, where one value is said: Switch 2 when a file of the game is for it."""
        return SWITCH_2 if SWITCH_2 in self.consoles else console_of(self.title_id)

    @property
    def types(self) -> set[str]:
        return {f.type for f in self.files}

    @property
    def sources(self) -> list[str]:
        return sorted({f.source for f in self.files})

    @property
    def size(self) -> int:
        """What the server offers of the title: each distinct content once."""
        seen: dict[str, int] = {}
        for f in self.files:
            seen.setdefault(f.sha256 or f"{f.source}/{f.path}", f.size)
        return sum(seen.values())

    @property
    def pending(self) -> int:
        return sum(1 for f in self.files if f.sha256 is None)

    @property
    def hashed(self) -> int:
        return len(self.files) - self.pending

    @property
    def latest(self) -> int:
        return max((f.newest for f in self.files if f.type in ("base", "update")), default=0)

    @property
    def latest_name(self) -> str | None:
        """The version `latest` is, as the game writes it, when one of its files says it."""
        mine = (f for f in self.files if f.type in ("base", "update") and f.newest == self.latest)
        return next((f.version_name for f in mine if f.version_name), None)

    def count(self, kind: str) -> int:
        return sum(1 for f in self.files if f.type == kind)

    @property
    def initials(self) -> str:
        words = [w for w in self.name.replace("-", " ").split() if w[:1].isalnum()]
        return "".join(w[0] for w in words[:2]).upper() or "?"

    @property
    def tone(self) -> int:
        """One of twelve colours of the aurora's range, the same for a title every time (its id decides)."""
        return int(self.title_id[-8:-3] or "0", 16) % 12


@dataclass(frozen=True, slots=True)
class Issue:
    """Something worth a look in the library: `kind` is one of KINDS, `detail` says which files."""

    kind: str
    title_id: str
    name: str
    detail: str
    #: For a duplicate: which of the files the library serves (the others are not offered), as in `detail`.
    served: str = ""


#: same_content: the same bytes twice; same_version: two different files for one version; no_base: an
#: update or DLC whose game is not in the library.
KINDS = ("name_conflict", "same_content", "same_version", "no_base")


@dataclass(slots=True)
class Catalog:
    titles: dict[str, TitleInfo]

    def export(self, generated: str, titles: Iterable[TitleInfo] | None = None) -> dict[str, object]:
        """The library, or the titles given, as a document (`schema` 1): the titles, and for each its files."""
        return {
            "schema": EXPORT_SCHEMA,
            "generated": generated,
            "titles": [
                {
                    "title_id": t.title_id,
                    "name": t.name,
                    "console": t.console,
                    "genres": t.genres,
                    "files": [
                        {
                            "type": f.type,
                            "app_id": f.app_id,
                            "version": f.version,
                            "format": f.format,
                            "size": f.size,
                            "sha256": f.sha256,
                            "source": f.source,
                            "path": f.path.rsplit("#", 1)[-1],
                        }
                        for f in t.files
                    ],
                }
                for t in sorted(self.titles.values() if titles is None else titles, key=_by_name)
            ],
        }

    def export_csv(self, titles: Iterable[TitleInfo] | None = None) -> str:
        """One line a file, for a spreadsheet: the whole library, or the titles given."""
        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(_CSV_COLUMNS)
        for t in sorted(self.titles.values() if titles is None else titles, key=_by_name):
            for f in t.files:
                row = (t.title_id, t.name, f.type, f.app_id, f.version, f.format, f.size, f.sha256, f.source)
                writer.writerow([*(cell(v) for v in row), cell(f.path.rsplit("#", 1)[-1]), t.console or ""])
        return out.getvalue()

    def flagged(self) -> dict[str, list[Issue]]:
        """The things to check, by title."""
        by_title: dict[str, list[Issue]] = {}
        for issue in self.issues():
            by_title.setdefault(issue.title_id, []).append(issue)
        return by_title

    def issues(self) -> list[Issue]:
        """Duplicates and orphans, found by comparing what the index lists (nothing is read from disk)."""
        found: list[Issue] = []
        for title in self.titles.values():
            if title.count("base") == 0:
                found.append(
                    Issue("no_base", title.title_id, title.name, ", ".join(sorted({f.name for f in title.files})))
                )
            for f in title.files:
                if f.problem:
                    found.append(
                        Issue(
                            "name_conflict",
                            title.title_id,
                            title.name,
                            f"{f.source}: {f.path.rsplit('#', 1)[-1]}: {f.problem}",
                        )
                    )
            groups: dict[tuple[str, str, int], list[FileInfo]] = {}
            for f in title.files:
                groups.setdefault((f.type, f.app_id, f.version), []).append(f)
            for same in groups.values():
                if len(same) < 2:
                    continue
                hashes = {f.sha256 for f in same}
                kind = "same_content" if len(hashes) == 1 and None not in hashes else "same_version"

                def label(f: FileInfo) -> str:
                    return f"{f.source}: {f.path.rsplit('#', 1)[-1]}"

                found.append(
                    Issue(
                        kind,
                        title.title_id,
                        title.name,
                        ", ".join(label(f) for f in same),
                        ", ".join(label(f) for f in same if f.served),
                    )
                )
        return sorted(found, key=lambda i: (KINDS.index(i.kind), i.name.lower()))

    def consoles(self) -> dict[str, int]:
        """How many titles each console has."""
        return {c: sum(1 for t in self.titles.values() if c in t.consoles) for c in CONSOLES}

    def genres(self) -> list[str]:
        """Every genre a title of the library has, in alphabetical order."""
        return sorted({g for t in self.titles.values() for g in t.genres})

    def themes(self) -> list[str]:
        """Every theme a title of the library has, in alphabetical order."""
        return themes_of(self.titles.values())

    def counts(self) -> dict[str, int]:
        out = {"all": len(self.titles), **dict.fromkeys(TYPES, 0)}
        for title in self.titles.values():
            for kind in title.types:
                out[kind] += 1
        return out


#: The version of the exported document (see Catalog.export).
EXPORT_SCHEMA = 1
_CSV_COLUMNS = (
    "title_id",
    "title",
    "type",
    "app_id",
    "version",
    "format",
    "size",
    "sha256",
    "source",
    "path",
    "console",
)


def cell(value: object) -> str:
    """A spreadsheet reads a cell that starts with = + - @ as a formula: a quote in front makes it text."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _held(identity: Identity) -> int:
    """The newest version of the game the file holds: its own, or that of an update merged into it."""
    game = int(identity.title_id, 16)
    merged = (v for app_id, v in identity.includes if int(app_id, 16) & ~0x800 == game)
    return max((identity.version_code, *merged))


def build(index: SqliteIndex, projection: Projection) -> Catalog:
    titles: dict[str, TitleInfo] = {}
    bases: dict[str, str] = {}
    for row in () if projection.off else index.rows():  # no library: nothing of it is shown
        identity = identify_row(projection.roots.get(row.source), row.path, row.size, row.mtime_ns, shop=row.source)
        if identity is None:  # the scan keeps only what the names identify; a leftover row is ignored
            continue
        title = titles.setdefault(identity.title_id, TitleInfo(identity.title_id, identity.name))
        if identity.type == "base":
            bases[identity.title_id] = identity.name
        title.files.append(
            FileInfo(
                source=row.source,
                path=row.path,
                name=logical(row.path).rsplit("#", 1)[-1].rsplit("/", 1)[-1],
                size=row.size,
                sha256=row.sha256,
                type=identity.type,
                version=identity.version_code,
                app_id=identity.app_id,
                format=identity.format,
                served=projection.serving(row),
                problem=identity.problem,
                system=identity.system,
                system_exact=identity.system_exact,
                by_hand=identity.confidence == "hand",
                version_name=identity.version_name,
                held=_held(identity),
                refused=projection.refused(row),
            )
        )
    for title_id, title in titles.items():
        sheet = projection.title(title_id)
        title.name = (sheet.name if sheet is not None and sheet.name else None) or bases.get(title_id) or title.name
        title.genres = list(sheet.genres or []) if sheet is not None else []
        if (atlas := projection.atlas) is not None:
            own = projection.sheet_id(title_id)
            title.known = atlas.latest(own)
            if (entry := atlas.get(own)) is not None:
                title.themes, title.critics = entry.themes, entry.critics
            if (popular := atlas.popularity(title_id)) is not None:
                title.renown, title.trend = popular
        title.files.sort(key=lambda f: (TYPES.index(f.type), f.version, f.source, f.path))
    return Catalog(titles)


class Browser:
    """A short-lived cache of the catalogue: the pages ask for it often, the files change slowly."""

    def __init__(self, index: SqliteIndex, projection: Projection, ttl: float = 3.0) -> None:
        self.index, self.projection, self.ttl = index, projection, ttl
        self._lock = threading.Lock()
        self._built = 0.0
        self._catalog: Catalog | None = None
        self.forgotten = 0  # how many times it was: who keeps something made of it looks here

    def catalog(self) -> Catalog:
        """The catalogue, at most a few seconds old."""
        with self._lock:
            now = time.monotonic()
            if self._catalog is None or now - self._built > self.ttl:
                self._catalog = build(self.index, self.projection)
                self._built = now
            return self._catalog

    def forget(self) -> None:
        with self._lock:
            self._catalog = None
            self.forgotten += 1


#: The sorts by a figure Atlas may not have: a game without it comes last, by name.
FIGURES: dict[str, Callable[[TitleInfo], int | None]] = {
    "press": lambda t: t.critics,
    "popular": lambda t: t.renown,
    "trend": lambda t: t.trend,
}
SORTS = ("name", "size", "version", *FIGURES)
PAGE = 48


@dataclass(frozen=True, slots=True)
class Page:
    titles: list[TitleInfo]
    total: int
    page: int
    pages: int


def _by_name(title: TitleInfo) -> tuple[str, str]:
    return (title.name.lower(), title.title_id)


def named(title: TitleInfo, asked: list[str]) -> bool:
    """Whether the name has all these words (`finding.words`), in any order, or the id this one."""
    name = plain(title.name)
    return all(w in name for w in asked) or (len(asked) == 1 and asked[0] in title.title_id.lower())


#: The way each sort goes when the pages do not say: names from A, the biggest, newest and highest first.
FIRST_DOWN = {"name": False, **dict.fromkeys(SORTS[1:], True)}


def themes_of(titles: Iterable[TitleInfo]) -> list[str]:
    return sorted({theme for t in titles for theme in t.themes})


def figured(titles: Iterable[TitleInfo]) -> tuple[bool, bool]:
    """Whether any of these titles has a press score, and whether any has a figure of popularity: a filter nothing
    could answer is not offered."""
    press = popular = False
    for t in titles:
        press = press or t.critics is not None
        popular = popular or t.renown is not None
        if press and popular:
            break
    return press, popular


def fits(title: TitleInfo, theme: str = "", press: str = "", buzz: str = "") -> bool:
    """Whether what Atlas says of a title answers these filters; an unknown value of one is no filter, and a title
    Atlas says nothing of answers none."""
    if theme and theme not in title.themes:
        return False
    if press in map(str, PRESS) and (title.critics is None or title.critics < int(press)):
        return False
    if buzz == "known":
        return title.renown is not None and title.renown >= KNOWN
    return buzz != "rising" or (title.trend is not None and title.trend >= TRENDING)


def by_figure(titles: Iterable[TitleInfo], sort: str, down: bool = True) -> list[TitleInfo]:
    """By a figure of FIGURES, the highest first unless not `down`; those without it at the end either way, and a tie
    by name, from A."""
    value, sign = FIGURES[sort], -1 if down else 1

    def key(title: TitleInfo) -> tuple[bool, int, str, str]:
        figure = value(title)
        return (figure is None, sign * (figure or 0), *_by_name(title))

    return sorted(titles, key=key)


def chooser(
    *,
    q: str = "",
    kind: str = "",
    source: str = "",
    state: str = "",
    genre: str = "",
    console: str = "",
    theme: str = "",
    press: str = "",
    buzz: str = "",
    flagged: Iterable[str] = (),
    with_cheats: Iterable[str] = (),
    alone: Iterable[str] = (),
    among: Iterable[str] | None = None,
) -> Callable[[TitleInfo], bool]:
    """Whether a title is one of those asked for, for the pages and the API alike."""
    asked = words(q)
    to_check = frozenset(flagged)
    lonely = frozenset(alone)
    cheated = frozenset(with_cheats)
    only = None if among is None else frozenset(among)  # what the filter of the sheets keeps (`sheet_edits`)

    def keep(title: TitleInfo) -> bool:
        if only is not None and title.title_id not in only:
            return False
        if asked and not named(title, asked):
            return False
        if kind in TYPES and kind not in title.types:
            return False
        if kind == CHEATS and title.title_id not in cheated:
            return False
        if source and source not in title.sources:
            return False
        if genre and genre not in title.genres:
            return False
        if console in CONSOLES and console not in title.consoles:
            return False
        if not fits(title, theme, press, buzz):
            return False
        if state == "pending" and not title.pending:
            return False
        if state == "check" and title.title_id not in to_check:
            return False
        if state == "unmirrored" and title.title_id not in lonely:
            return False
        return not (state == "hashed" and title.pending)

    return keep


def search(
    catalog: Catalog,
    *,
    q: str = "",
    kind: str = "",
    source: str = "",
    state: str = "",
    genre: str = "",
    console: str = "",
    theme: str = "",
    press: str = "",
    buzz: str = "",
    sort: str = "name",
    descending: bool | None = None,
    page: int = 1,
    per_page: int = PAGE,
    flagged: Iterable[str] = (),
    with_cheats: Iterable[str] = (),
    alone: Iterable[str] = (),
    among: Iterable[str] | None = None,
) -> Page:
    """Filter, sort and cut the titles; an unknown value of a filter is no filter."""
    keep = chooser(
        q=q,
        kind=kind,
        source=source,
        state=state,
        genre=genre,
        console=console,
        theme=theme,
        press=press,
        buzz=buzz,
        flagged=flagged,
        with_cheats=with_cheats,
        alone=alone,
        among=among,
    )

    found: Iterable[TitleInfo] = (t for t in catalog.titles.values() if keep(t))
    sort = sort if sort in SORTS else "name"
    down = FIRST_DOWN[sort] if descending is None else descending
    if sort == "name":
        ordered = sorted(found, key=_by_name, reverse=down)
    elif sort in FIGURES:
        ordered = by_figure(found, sort, down)
    else:  # a tie goes by name, from A, whichever way the figures go
        sign = -1 if down else 1
        ordered = sorted(found, key=lambda t: (sign * (t.size if sort == "size" else t.latest), *_by_name(t)))
    return cut(ordered, page, per_page)


def cut(ordered: list[TitleInfo], page: int, per_page: int = PAGE) -> Page:
    """One page of these titles: the nearest there is to the one asked for."""
    pages = max(1, -(-len(ordered) // per_page))
    page = min(max(1, page), pages)
    return Page(ordered[(page - 1) * per_page : page * per_page], len(ordered), page, pages)
