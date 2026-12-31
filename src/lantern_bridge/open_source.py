# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A homebrew source in the open format Bivouac publishes, and anybody can: what its files say, and how they are read.

A source is a folder of JSON files on any host that serves `https`. `source.json` says who publishes it and names the
rest: a list for each console, a sheet for each homebrew, the translations, and where the pictures are: a folder of its
own, or the `https` address of another host that keeps them. The format is described in Bivouac's
`docs/source.md`; this module reads its version 1. Nothing here keeps or serves anything (`homebrew_sources.py` does).

What comes from a source is a stranger's: each field is taken when it is of its own type, form and length, and left out
otherwise. What this version does not know (a field, a console, a kind of risk) is skipped; a file of a newer `schema`
is `NewerSchema`, and the caller keeps what it had.

The addresses a source names are read by `Fetcher`: `https` only, redirects included, and never an address of the house
unless it belongs to the very host the operator typed (`addresses.py` says which are).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import urllib.request
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from lantern_bridge import addresses

SCHEMA = 1
MAX_SOURCE = 64 << 10
MAX_LIST = 4 << 20
MAX_SHEET = 256 << 10
MAX_TEXTS = 4 << 20
MAX_PICTURE = 4 << 20
#: The most homebrew read of one list.
MAX_ROWS = 10_000
REDIRECTS = 5

#: The consoles whose homebrew this server gives, as a source calls them and as Lantern does.
CONSOLES = {"switch": "switch1", "switch2": "switch2"}
#: The kinds of risk, the gravest first; one this version does not know is shown, and weighs like a crash.
RISKS = ("brick", "security", "crash")
#: The kinds that take a homebrew off the offer when they become known after it was chosen.
GRAVE = ("brick", "security")
LEVELS = ("valley", "trail", "ridge", "summit")
CATEGORIES = (
    "system", "launchers", "files", "saves", "media", "network", "streaming", "emulators", "games", "mods", "themes",
    "overlays", "controllers", "stores",
)  # fmt: skip

_SOURCE_ID = re.compile(r"[a-z][a-z0-9-]*(?:\.[a-z0-9][a-z0-9-]*)+")
_APP_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_WORD = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
_CONSOLE = re.compile(r"[a-z0-9]{2,20}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_REV = re.compile(r"[0-9a-f]{16}")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_FIRMWARE = re.compile(r"[0-9]{1,4}(?:\.[0-9]{1,4}){0,3}")
_LANGUAGE = re.compile(r"[a-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,2}")
_BAD_PATH = re.compile(r'[\\:*?"<>|\x00-\x1f\x7f]')
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u202a-\u202e\u2066-\u2069]")

#: The sentences of this module that say the same thing every time: the pages translate them.
FIXED = frozenset(
    {
        "Give the https address of a source, the one of its source.json.",
        "This address leads to a machine of your own network: only the host you typed may do that.",
        "The source sends to an address that is not https: it is not followed.",
        "The source sends from one address to another too many times.",
        "This address leads nowhere the bridge may go.",
        "The host of this address was not found.",
        "The source does not answer.",
        "The source took too long to answer.",
        "There is no source at this address (404).",
        "The answer is bigger than the bridge takes.",
        "This is not a homebrew source: its source.json is not of the expected form.",
        "This source is written for a newer version of the bridge.",
        "The source changed while it was read: it is read again later.",
        "The list of the source is not of the expected form.",
        "The sheet of this homebrew is not of the expected form.",
        "The bridge is stopping.",
        "The file is not the one the source describes: it is not served. The source is read again later.",
    }
)


class SourceError(Exception):
    """A source, or a file it names, cannot be read; said in a sentence for the page."""


class NewerSchema(SourceError):
    """The file is of a schema this version does not read: it counts as absent, and what was kept stays."""

    def __init__(self) -> None:
        super().__init__("This source is written for a newer version of the bridge.")


# -- the small shapes ---------------------------------------------------------------------------------------------


def line(value: object, longest: int = 200) -> str | None:
    """A text on one line, cut when it is too long; None when it is not one."""
    if not isinstance(value, str):
        return None
    text = " ".join(_CONTROL.sub("", value).split())
    return (text if len(text) <= longest else text[: longest - 1].rstrip() + "…") or None


def secure(value: object) -> str | None:
    """An `https` address without a login, or None."""
    if not isinstance(value, str) or len(value) > 2000 or re.search(r"[\s\x00-\x1f\\<>\"]", value):
        return None
    try:
        url = httpx.URL(value)
    except (httpx.InvalidURL, ValueError):
        return None
    return value if url.scheme == "https" and url.host and not url.userinfo else None


def inner(value: object, *, folder: bool = False) -> str | None:
    """A path that stays under the folder it starts from: relative, without `..`, a drive or a backslash."""
    if not isinstance(value, str) or not value or len(value) > 500 or value.startswith("/") or _BAD_PATH.search(value):
        return None
    parts = value.removesuffix("/" if folder else "").split("/")
    return value if all(part not in ("", ".", "..") for part in parts) else None


def _match(pattern: re.Pattern[str], value: object, longest: int = 100) -> str | None:
    return value if isinstance(value, str) and len(value) <= longest and pattern.fullmatch(value) else None


def _count(value: object, most: int = 1 << 40) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= most else None


def _objects(value: object, most: int) -> list[dict[str, Any]]:
    return [one for one in value[:most] if isinstance(one, dict)] if isinstance(value, list) else []


def _object(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _lines(value: object, most: int, longest: int = 300) -> tuple[str, ...]:
    given = value if isinstance(value, list) else [value]
    return tuple(text for one in given[:most] if (text := line(one, longest)) is not None)


def _firmware(value: object) -> tuple[str | None, str | None]:
    given = _object(value)
    return _match(_FIRMWARE, given.get("min")), _match(_FIRMWARE, given.get("max"))


def read(raw: bytes, what: str) -> dict[str, Any]:
    """A file of a source as an object of this schema. `what`: the sentence for one that is not."""
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        raise SourceError(what) from None
    schema = value.get("schema") if isinstance(value, dict) else None
    if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1:
        raise SourceError(what)
    if schema > SCHEMA:
        raise NewerSchema
    return dict(value)


# -- source.json --------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ListRef:
    console: str
    file: str
    sha256: str | None
    count: int


@dataclass(frozen=True, slots=True)
class Source:
    """What a `source.json` says."""

    id: str
    name: str
    about: str
    home: str | None
    rules: str | None
    contact: str | None
    updated: str | None
    lists: tuple[ListRef, ...]
    sheets: str
    languages: tuple[str, ...]
    texts: str | None
    sheet_texts: str | None  # the texts of every homebrew of a console in one file, when the source groups them
    pictures: str  # where the pictures' paths start: a folder from `source.json`, or an `https` address
    moved: str | None  # where its publisher says it went: offered to the operator, never followed alone

    def sheet(self, app: str) -> str:
        return self.sheets.replace("{id}", app)

    @property
    def elsewhere(self) -> bool:
        """Whether its pictures are on a host of their own, named by a whole address."""
        return self.pictures.startswith("https://")

    def translated(self, language: str, file: str) -> str | None:
        """The path of a file's translations, None when the source has none in this language."""
        if self.texts is None or language not in self.languages:
            return None
        return self.texts.replace("{language}", language).replace("{file}", file)

    def sheets_translated(self, language: str, console: str) -> str | None:
        """The path of the texts of all the homebrew of a console, None when the source has none in this language or
        does not group them: their path is then `translated()` of each homebrew's own file."""
        if self.sheet_texts is None or language not in self.languages:
            return None
        return self.sheet_texts.replace("{language}", language).replace("{console}", console)

    def count(self) -> int:
        """How many homebrew it has for the consoles this server serves."""
        return sum(one.count for one in self.lists if one.console in CONSOLES)


def _pictures(value: object) -> str:
    """Where the paths of the pictures start: a folder counted from `source.json`, its own when nothing is said, or the
    `https` address of a folder when the source keeps its pictures on another host."""
    if not isinstance(value, str):
        return ""
    if re.fullmatch(r"(?:\.\./){0,8}(?:[\w.-]+/)*", value):
        return value
    elsewhere = len(value) <= 200 and value.endswith("/") and "?" not in value and "#" not in value
    return value if elsewhere and secure(value) is not None else ""


def source(raw: bytes) -> Source:
    wrong = "This is not a homebrew source: its source.json is not of the expected form."
    said = read(raw, wrong)
    ident, name = _match(_SOURCE_ID, said.get("id")), line(said.get("name"), 40)
    sheets = said.get("sheets")
    if ident is None or name is None or not isinstance(sheets, str) or "{id}" not in sheets:
        raise SourceError(wrong)
    if inner(sheets.replace("{id}", "x")) is None or not isinstance(said.get("lists"), list):
        raise SourceError(wrong)
    lists: dict[str, ListRef] = {}
    for one in _objects(said["lists"], 32):
        console, file = _match(_CONSOLE, one.get("console")), inner(one.get("file"))
        if console is not None and file is not None:
            count = _count(one.get("count"), MAX_ROWS) or 0
            lists.setdefault(console, ListRef(console, file, _match(_SHA256, one.get("sha256")), count))
    texts = said.get("texts")
    if (
        not isinstance(texts, str)
        or "{file}" not in texts
        or "{language}" not in texts
        or inner(texts.replace("{language}", "en").replace("{file}", "x")) is None
    ):
        texts = None
    sheet_texts = said.get("sheet_texts")
    if (
        not isinstance(sheet_texts, str)
        or "{console}" not in sheet_texts
        or "{language}" not in sheet_texts
        or inner(sheet_texts.replace("{language}", "en").replace("{console}", "x")) is None
    ):
        sheet_texts = None
    spoken = said.get("languages")
    languages = [one for one in spoken[:100] if _match(_LANGUAGE, one)] if isinstance(spoken, list) else []
    return Source(
        id=ident,
        name=name,
        about=line(said.get("about"), 200) or "",
        home=secure(said.get("home")),
        rules=secure(said.get("rules")),
        contact=secure(said.get("contact")),
        updated=_match(_DAY, said.get("updated")),
        lists=tuple(lists.values()),
        sheets=sheets,
        languages=tuple(languages),
        texts=texts,
        sheet_texts=sheet_texts,
        pictures=_pictures(said.get("pictures")),
        moved=secure(said.get("moved")),
    )


# -- a list -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Row:
    """A homebrew as the list of a console says it."""

    id: str
    console: str
    rev: str
    name: str
    summary: str
    version: str
    installs: bool
    category: str | None = None
    author: str | None = None
    icon: str | None = None
    level: str | None = None
    risk: str | None = None  # the gravest kind; the sheet has the rest
    upkeep: str | None = None
    replaced_by: str | None = None
    date: str | None = None
    status: str | None = None
    firmware: tuple[str | None, str | None] = (None, None)
    size: int | None = None
    sha256: str | None = None

    @property
    def quality(self) -> int:
        """Its place on the scale, 0 when the source says none."""
        return LEVELS.index(self.level) + 1 if self.level in LEVELS else 0


def rows(raw: bytes, console: str) -> list[Row]:
    wrong = "The list of the source is not of the expected form."
    said = read(raw, wrong)
    if said.get("console") != console or not isinstance(said.get("apps"), list):
        raise SourceError(wrong)
    out: dict[str, Row] = {}
    for one in _objects(said["apps"], MAX_ROWS):
        ident, rev, name = _match(_APP_ID, one.get("id")), _match(_REV, one.get("rev")), line(one.get("name"), 100)
        summary, version = line(one.get("summary"), 200), line(one.get("version"), 60)
        if ident is None or rev is None or name is None or summary is None or version is None or ident in out:
            continue
        out[ident] = Row(
            id=ident,
            console=console,
            rev=rev,
            name=name,
            summary=summary,
            version=version,
            installs=one.get("installs") is True,
            category=_match(_WORD, one.get("category")),
            author=line(one.get("author"), 100),
            icon=inner(one.get("icon")),
            level=_match(_WORD, one.get("level")),
            risk=_match(_WORD, one.get("risk")),
            upkeep=_match(_WORD, one.get("upkeep")),
            replaced_by=_match(_APP_ID, one.get("replaced_by")),
            date=_match(_DAY, one.get("date")),
            status=_match(_WORD, one.get("status")),
            firmware=_firmware(one.get("firmware")),
            size=_count(one.get("size")),
            sha256=_match(_SHA256, one.get("sha256")),
        )
    return list(out.values())


# -- a homebrew ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Risk:
    kind: str
    what: str
    protect: str | None = None
    quote: str | None = None
    source: str | None = None


@dataclass(frozen=True, slots=True)
class Install:
    """Where a file goes on the SD card. `how`: `file`, put at `to`; `archive`, what is under `start` goes under `to`,
    and of it only what `take` names, when it names something."""

    how: str
    to: str = ""
    start: str = ""
    take: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class File:
    console: str
    version: str
    page: str | None = None
    name: str | None = None
    url: str | None = None
    size: int | None = None
    sha256: str | None = None
    date: str | None = None
    status: str | None = None
    firmware: tuple[str | None, str | None] = (None, None)
    install: Install | None = None

    @property
    def there(self) -> bool:
        """Whether the file itself is named, with what it takes to check it."""
        return None not in (self.name, self.url, self.size, self.sha256)


@dataclass(frozen=True, slots=True)
class Link:
    """Another homebrew: of the same source by its `id`, or only a `name` and maybe an address. `any`: one of these is
    enough."""

    id: str | None = None
    name: str | None = None
    url: str | None = None
    any: tuple[Link, ...] = ()


@dataclass(frozen=True, slots=True)
class Shot:
    file: str
    small: str
    width: int | None = None
    height: int | None = None


@dataclass(frozen=True, slots=True)
class Sheet:
    """All that a source says of a homebrew, and that this server uses."""

    id: str
    name: str
    summary: str
    files: tuple[File, ...]
    risks: tuple[Risk, ...] | None  # None: nobody looked; empty: somebody did, and found none
    category: str | None = None
    owner: str | None = None
    level: str | None = None
    upkeep: str | None = None
    closed: bool = False
    license: str | None = None
    repository: str | None = None  # its address
    repository_id: int | None = None  # GitHub's number for it, when it is there
    docs: str | None = None
    needs: tuple[str, ...] = ()
    know: tuple[str, ...] = ()
    features: tuple[str, ...] = ()
    icon: str | None = None
    shots: tuple[Shot, ...] = ()
    links: Mapping[str, tuple[Link, ...]] = field(default_factory=dict)

    @property
    def kinds(self) -> frozenset[str]:
        return frozenset(risk.kind for risk in self.risks or ())

    @property
    def grave(self) -> frozenset[str]:
        """The risks that take it off the offer when they appear."""
        return self.kinds & frozenset(GRAVE)

    def file(self, console: str) -> File | None:
        return next((one for one in self.files if one.console == console), None)


def weight(kind: str) -> int:
    """The order of the risks: the gravest first."""
    return RISKS.index(kind) if kind in RISKS else len(RISKS)


def _install(value: object) -> Install | None:
    """Where the file goes, or None for what is absent, wrong, or done in a way this version does not know."""
    said = _object(value)
    if said.get("how") == "file":
        to = inner(said.get("to"))
        return Install("file", to) if to is not None else None
    if said.get("how") != "archive":
        return None
    start, to, take = said.get("from") or "", said.get("to") or "", said.get("take")
    for folder in (start, to):
        if folder and (inner(folder, folder=True) is None or not folder.endswith("/")):
            return None
    if take is not None and (
        not isinstance(take, list) or not take or not all(inner(one, folder=True) for one in take[:500])
    ):
        return None
    return Install("archive", to, start, tuple(take[:500]) if take else ())


def _file(one: Mapping[str, Any]) -> File | None:
    console, version = _match(_CONSOLE, one.get("console")), line(one.get("version"), 60)
    if console is None or version is None:
        return None
    name = one.get("name")
    named = isinstance(name, str) and inner(name) == name and "/" not in name and len(name) <= 200
    return File(
        console=console,
        version=version,
        page=secure(one.get("page")),
        name=name if named else None,
        url=secure(one.get("url")),
        size=_count(one.get("size")),
        sha256=_match(_SHA256, one.get("sha256")),
        date=_match(_DAY, one.get("date")),
        status=_match(_WORD, one.get("status")),
        firmware=_firmware(one.get("firmware")),
        install=_install(one.get("install")),
    )


def _link(value: object, deep: bool = True) -> Link | None:
    said = _object(value)
    if deep and isinstance(said.get("any"), list):
        several = tuple(one for each in said["any"][:20] if (one := _link(each, False)) is not None)
        return Link(any=several) if several else None
    ident, name = _match(_APP_ID, said.get("id")), line(said.get("name"), 100)
    return Link(ident, name, secure(said.get("url"))) if ident or name else None


def _links(said: Mapping[str, Any]) -> dict[str, tuple[Link, ...]]:
    out: dict[str, tuple[Link, ...]] = {}
    for kind, given in list(_object(said.get("links")).items())[:40]:
        if _match(_WORD, kind) and isinstance(given, list):
            found = tuple(one for each in given[:50] if (one := _link(each)) is not None)
            if found:
                out[kind] = found
    # What Bivouac's own index calls these, when `links` does not say it.
    if "works_with" not in out and isinstance(said.get("goes_with"), list):
        beside = tuple(Link(id=one) for one in said["goes_with"][:50] if _match(_APP_ID, one))
        if beside:
            out["works_with"] = beside
    if "replacements" not in out and (after := _link(said.get("replaced_by"), False)) is not None:
        out["replacements"] = (after,)
    return out


def _risks(value: object) -> tuple[Risk, ...] | None:
    """The risks, the gravest first. A list with something in it that cannot be read is not said to be empty."""
    if not isinstance(value, list):
        return None
    found = []
    for one in _objects(value, 30):
        kind, what = _match(_WORD, one.get("kind")), line(one.get("what"), 400)
        if kind is not None and what is not None:
            quote, proof = line(one.get("quote"), 400), secure(one.get("source"))
            found.append(Risk(kind, what, line(one.get("protect"), 400), quote, proof))
    if value and not found:
        return None
    return tuple(sorted(found, key=lambda risk: weight(risk.kind)))


def sheet(raw: bytes, ident: str) -> Sheet:
    wrong = "The sheet of this homebrew is not of the expected form."
    said = read(raw, wrong)
    name, summary = line(said.get("name"), 100), line(said.get("summary"), 200)
    if said.get("id") != ident or name is None or summary is None:
        raise SourceError(wrong)
    files: dict[str, File] = {}
    for one in _objects(said.get("files"), 32):
        if (file := _file(one)) is not None:
            files.setdefault(file.console, file)
    repository, pictures = _object(said.get("repository")), _object(said.get("pictures"))
    shots = []
    for one in _objects(pictures.get("shots"), 12):
        if (big := inner(one.get("file"))) is not None:
            width, height = _count(one.get("width"), 20_000), _count(one.get("height"), 20_000)
            shots.append(Shot(big, inner(one.get("small")) or big, width or None, height or None))
    return Sheet(
        id=ident,
        name=name,
        summary=summary,
        files=tuple(files.values()),
        risks=_risks(said.get("risks")),
        category=_match(_WORD, said.get("category")),
        owner=line(_object(said.get("owner")).get("login"), 100),
        level=_match(_WORD, _object(said.get("quality")).get("level")),
        upkeep=_match(_WORD, _object(said.get("upkeep")).get("state")),
        closed=said.get("closed") is True,
        license=line(repository.get("license"), 60),
        repository=secure(repository.get("url")),
        repository_id=_count(repository.get("id")) if repository.get("host") in (None, "github.com") else None,
        docs=secure(said.get("docs")),
        needs=_lines(said.get("needs"), 10),
        know=_lines(said.get("know"), 20),
        features=_lines(said.get("features"), 30),
        icon=inner(_object(pictures.get("icon")).get("file")),
        shots=tuple(shots),
        links=_links(said),
    )


def translations(raw: bytes, what: str) -> dict[str, str]:
    """The `summaries` of a list's translations, or the `texts` of a sheet's; {} for what cannot be read."""
    try:
        said = read(raw, "")
    except SourceError:
        return {}
    given = _object(said.get(what))
    return {key: text for key, value in given.items() if (text := line(value, 400)) is not None}


# -- reading over the network -------------------------------------------------------------------------------------


def typed(address: str) -> str:
    """The address of a source as an operator types it: its `source.json`, added when only the folder is given."""
    text = address.strip()
    if "://" not in text and text:
        text = "https://" + text
    if secure(text) is None or "?" in text or "#" in text:
        raise SourceError("Give the https address of a source, the one of its source.json.")
    url = httpx.URL(text)
    if not url.path.endswith(".json"):
        url = url.copy_with(path=url.path.rstrip("/") + "/source.json")
    return str(url)


def folder_name(url: str) -> str:
    """What a source is called on the disk and in the addresses of the pages: it is known by its address."""
    return hashlib.sha256(url.encode()).hexdigest()[:16]


def _resolve(host: str, port: int) -> Sequence[str]:
    return [str(info[4][0]) for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]


def _goes_through_a_proxy() -> bool:
    """Whether this machine reaches the internet through a proxy: names are then found by it, not here."""
    return bool(urllib.request.getproxies().get("https"))


@dataclass(frozen=True, slots=True)
class Answer:
    data: bytes
    etag: str
    unchanged: bool = False


class Fetcher:
    """Reads what a source names. The name of an address is judged by where it leads each time, redirects included, and
    the call goes to the address that was judged; behind a proxy, which finds the names itself, only the names and the
    addresses written in a link can be judged.

    `resolve` and `transport` are for the tests."""

    def __init__(
        self,
        *,
        stopped: Callable[[], bool] = lambda: False,
        resolve: Callable[[str, int], Sequence[str]] | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.stopped = stopped
        self._resolve = resolve or _resolve
        self.proxied = transport is None and _goes_through_a_proxy()
        self.http = httpx.Client(
            timeout=30.0,
            follow_redirects=False,
            trust_env=self.proxied,
            transport=transport,
            headers={"User-Agent": "lantern-bridge", "Accept-Encoding": "identity"},
            # The certificate is checked for the name of the call: one connection never serves two of them.
            limits=httpx.Limits(max_keepalive_connections=0),
        )

    def close(self) -> None:
        self.http.close()

    def _places(self, url: httpx.URL, own: str | None) -> Sequence[str]:
        """The addresses to call for a link. `own`: the host the operator typed, the only one of the house allowed."""
        host, port = url.host, url.port or 443
        if self.proxied:
            literal = _literal(host)
            if literal is not None or "." not in host or host.lower().endswith((".localhost", ".local", ".internal")):
                if host == own and literal != addresses.NEVER:
                    return [host]
                if literal != addresses.PUBLIC:
                    raise OnThisNetwork
            return [host]
        try:
            found = list(self._resolve(host, port))
        except (OSError, UnicodeError):
            raise SourceError("The host of this address was not found.") from None
        agreed: Collection[str] = found if host == own else ()
        verdict = addresses.judge(
            found, port, https=True, agreed=[str(addresses.parse(a)) for a in agreed], own_port=None
        )
        if verdict.why == addresses.NOT_AGREED:
            raise OnThisNetwork
        if verdict.why is not None:
            raise SourceError("This address leads nowhere the bridge may go.")
        return verdict.usable

    @contextmanager
    def _open(self, address: str, own: str | None, headers: Mapping[str, str]) -> Iterator[httpx.Response]:
        """The answer at the end of the redirects."""
        for _ in range(REDIRECTS + 1):
            if secure(address) is None:
                raise SourceError("The source sends to an address that is not https: it is not followed.")
            url = httpx.URL(address)
            reply = self._call(url, self._places(url, own), headers)
            try:
                if not reply.has_redirect_location:
                    yield reply
                    return
                address = str(url.join(reply.headers.get("location", "")))
            finally:
                reply.close()
        raise SourceError("The source sends from one address to another too many times.")

    def _call(self, url: httpx.URL, places: Sequence[str], headers: Mapping[str, str]) -> httpx.Response:
        for place in places:
            request = self.http.build_request(
                "GET",
                url.copy_with(host=place),
                headers={**headers, "Host": url.netloc.decode("ascii")},
                extensions={"sni_hostname": url.raw_host.decode("ascii")},
            )
            try:
                return self.http.send(request, stream=True)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                continue  # nothing was sent: the next address of the name
            except httpx.TimeoutException:
                raise SourceError("The source took too long to answer.") from None
            except httpx.HTTPError:
                break
        raise SourceError("The source does not answer.")

    def _pieces(self, reply: httpx.Response, most: int) -> Iterator[bytes]:
        size = 0
        if reply.headers.get("content-encoding", "identity").lower() != "identity":
            raise SourceError("The answer is bigger than the bridge takes.")  # its true size cannot be known: not asked
        try:
            for piece in reply.iter_bytes(1 << 16):
                size += len(piece)
                if size > most:
                    raise SourceError("The answer is bigger than the bridge takes.")
                if self.stopped():
                    raise SourceError("The bridge is stopping.")
                yield piece
        except httpx.TimeoutException:
            raise SourceError("The source took too long to answer.") from None
        except httpx.HTTPError:
            raise SourceError("The source does not answer.") from None

    @staticmethod
    def _good(reply: httpx.Response) -> None:
        if reply.status_code == 404:
            raise SourceError("There is no source at this address (404).")
        if reply.status_code != 200:
            raise SourceError(f"The source answered {reply.status_code}.")

    def get(self, address: str, most: int, *, own: str | None = None, etag: str = "") -> Answer:
        """A small file, whole. With the `etag` of the last reading, `unchanged` when it still holds."""
        with self._open(address, own, {"If-None-Match": etag} if etag else {}) as reply:
            if etag and reply.status_code == 304:
                return Answer(b"", etag, True)
            self._good(reply)
            data = b"".join(self._pieces(reply, most))
            said = reply.headers.get("etag", "")
            return Answer(data, said if len(said) <= 200 else "")

    def save(self, address: str, target: Path, *, size: int, sha256: str, own: str | None = None) -> None:
        """A homebrew's file into `target`, which exists only when its size and its SHA-256 are those the source gave:
        `Different` otherwise."""
        digest, got = hashlib.sha256(), 0
        tmp = target.with_name(f".{target.name}.tmp")
        try:
            with self._open(address, own, {}) as reply:
                if reply.status_code != 200:
                    raise SourceError(f"The author's host answered {reply.status_code} for the file.")
                target.parent.mkdir(parents=True, exist_ok=True)
                with tmp.open("wb") as handle:
                    for piece in self._pieces(reply, 1 << 40):
                        digest.update(piece)
                        got += len(piece)
                        if got > size:  # more than announced is enough to know that it is another file
                            raise Different
                        handle.write(piece)
            if got != size or digest.hexdigest() != sha256:
                raise Different
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)


class OnThisNetwork(SourceError):
    """The address leads to a machine of the house that the operator did not agree to."""

    def __init__(self) -> None:
        super().__init__("This address leads to a machine of your own network: only the host you typed may do that.")


class Different(SourceError):
    """The file at the author's is not the one the source describes: maybe a newer version, never served."""

    def __init__(self) -> None:
        super().__init__(
            "The file is not the one the source describes: it is not served. The source is read again later."
        )


def _literal(host: str) -> str | None:
    """`PUBLIC`, `LOCAL` or `NEVER` for a host written as an address, None for a name."""
    try:
        return addresses.kind(addresses.parse(host.strip("[]")))
    except ValueError:
        return None


def pick_languages(wanted: str, there: Iterable[str]) -> list[str]:
    """The languages of a source to read for somebody who reads `wanted`: that one, then its plain form."""
    known = set(there)
    return [one for one in dict.fromkeys((wanted, wanted.split("-", maxsplit=1)[0])) if one in known]
