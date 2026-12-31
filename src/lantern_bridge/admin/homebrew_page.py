# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The pages of the homebrew sources (`lantern_bridge.homebrew_sources`): what each source is and how it stands, its
homebrew, and the page of one, where an administrator reads its risks and then offers it to the consoles or not.

A source is added in two steps: its address is typed, then the page says its name, its host and that nobody but its
publisher answers for it, and only that page adds it."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Request
from starlette.responses import Response

from lantern_bridge import actions, homebrew_packages, homebrew_sources, open_source
from lantern_bridge.admin.listing import Column, arrange
from lantern_bridge.config import BIVOUAC, HOMEBREW_MODES, Config, ConfigError, HomebrewSource
from lantern_bridge.homebrew_sources import COMING, HELD, OFFERED, App, HomebrewSources, Shelf
from lantern_bridge.open_source import CATEGORIES, LEVELS, Link, SourceError

if TYPE_CHECKING:
    from lantern_bridge.admin import Admin
    from lantern_bridge.admin.auth import Session

log = logging.getLogger("lantern_bridge.admin")

PATH = "/admin/homebrew"
PER_PAGE = 24
#: Seconds the answer to "offer it" waits for the file: most are here by then, and the page can say so.
PATIENCE = 4.0

#: The sentences of the homebrew that say the same thing every time: the pages translate them.
FIXED = open_source.FIXED | homebrew_packages.FIXED | homebrew_sources.FIXED

LEVEL_NAMES = {"valley": "Valley", "trail": "Trail", "ridge": "Ridge", "summit": "Summit"}
LEVEL_TEXTS = {
    "valley": "A rule of the Trail is not followed, or not known yet. It says nothing of what the homebrew is worth.",
    "trail": "The basics are there: a licence, a finished version, a place to report a problem.",
    "ridge": "It is looked after: its file can be checked, its versions are explained, and its project is "
    "not left alone.",
    "summit": "All that, and more: a file made in the open, reports that get an answer, no open door on your network.",
}
RISK_NAMES = {"brick": "Brick risk", "security": "Security risk", "crash": "Crash risk"}
RISK_TEXTS = {
    "brick": "The console may no longer start, or its storage may be damaged.",
    "security": "Someone else could reach your files or your console.",
    "crash": "The console or the homebrew may freeze or stop.",
}
CATEGORY_NAMES = {
    "system": "System",
    "launchers": "Launchers",
    "files": "Files",
    "saves": "Saves",
    "media": "Music and video",
    "network": "Network",
    "streaming": "Streaming",
    "emulators": "Emulators",
    "games": "Games",
    "mods": "Mods",
    "themes": "Themes",
    "overlays": "Overlays",
    "controllers": "Controllers",
    "stores": "Stores",
}

Authed = Callable[[Request], Awaitable[tuple["Session | None", dict[str, str], Response | None]]]


@dataclass(frozen=True, slots=True)
class Names:
    """What the pages call the levels, the risks and the categories of a source."""

    tr: Callable[..., str]

    def level(self, key: str | None) -> str:
        return self.tr(LEVEL_NAMES[key]) if key in LEVEL_NAMES else ""

    def level_text(self, key: str | None) -> str:
        return self.tr(LEVEL_TEXTS[key]) if key in LEVEL_TEXTS else ""

    def risk(self, key: str) -> str:
        return self.tr(RISK_NAMES.get(key, "Known risk"))

    def danger(self, key: str) -> str:
        """What such a risk means, in general."""
        return self.tr(RISK_TEXTS[key]) if key in RISK_TEXTS else ""

    def category(self, key: str | None) -> str:
        return self.tr(CATEGORY_NAMES[key]) if key in CATEGORY_NAMES else (key or "")

    def why(self, text: str) -> str:
        """Why something is not served, translated when it is one of the bridge's own sentences."""
        return self.tr(text) if text in FIXED else text


def tone(ident: str) -> int:
    """One of the twelve colours of a cover."""
    return sum(ident.encode()) % 12


def initials(name: str) -> str:
    words = [word for word in name.replace("-", " ").split() if word[0].isalnum()]
    return "".join(word[0] for word in words[:2]).upper() or name[:1].upper()


@dataclass(frozen=True, slots=True)
class Standing:
    """A source as the page of the homebrew shows it."""

    key: str
    config: HomebrewSource
    name: str
    host: str
    about: str
    home: str | None
    total: int
    offered: int
    failed: int
    held: int
    checked: float
    read: float
    error: str
    moved: str | None
    own: bool  # Bivouac: it is turned off, never removed


def standings(service: HomebrewSources | None, configs: list[HomebrewSource]) -> list[Standing]:
    """Every source of the settings, one that is not in effect yet included."""
    out = []
    for config in configs:
        key = open_source.folder_name(config.url)
        shelf = service.shelves.get(key) if service is not None else None
        reading = service.readings[key] if service is not None and shelf is not None else None
        counts = service.counts(key) if service is not None and shelf is not None else {}
        said = shelf.source if shelf is not None else None
        host = httpx.URL(config.url).host
        out.append(
            Standing(
                key,
                config,
                said.name if said is not None else ("Bivouac" if config.url == BIVOUAC else host),
                host,
                said.about if said is not None else "",
                said.home if said is not None else None,
                len(shelf.rows) if shelf is not None else 0,
                counts.get("offered", 0),
                counts.get("failed", 0),
                counts.get("held", 0),
                reading.checked if reading is not None else 0.0,
                reading.read if reading is not None else 0.0,
                reading.error if reading is not None and config.enabled else "",
                said.moved if said is not None and config.url not in (said.moved, BIVOUAC) else None,
                config.url == BIVOUAC,
            )
        )
    return out


def context(admin: Admin, configs: list[HomebrewSource], t: Callable[..., str]) -> dict[str, Any]:
    """What the page of the homebrew says of the sources."""
    service = admin.runtime.homebrew_sources
    return {
        "sources": standings(service, configs),
        "held": service.held() if service is not None else [],
        "waiting": service.waiting() if service is not None else [],
        "names": Names(t),
        "levels": LEVELS,
        "tone": tone,
        "initials": initials,
    }


def _settings(old: HomebrewSource, fields: dict[str, str]) -> HomebrewSource | str:
    """The source as its form says it, or what is wrong."""
    mode, level = fields.get("mode", old.mode), fields.get("level", old.level)
    if mode not in HOMEBREW_MODES or level not in ("", *LEVELS):
        return "Choose one of the list."
    asked = {"switch": ("switch",), "switch2": ("switch2",)}.get(fields.get("consoles", ""), ())
    return dataclasses.replace(old, mode=mode, level=level, risky="risky" in fields, consoles=asked)


def _at(config: Config, key: str) -> int | None:
    return next((n for n, x in enumerate(config.homebrew_sources) if open_source.folder_name(x.url) == key), None)


def mount(
    router: APIRouter,
    admin: Admin,
    *,
    authed: Authed,
    redirect: Callable[..., Response],
    home: Callable[..., Response],
    done: dict[str, str],
    headers: dict[str, str],
) -> None:
    """`home` draws the page of the homebrew, with what was wrong when something was."""

    def shelf_of(key: str) -> tuple[HomebrewSources, Shelf] | None:
        service = admin.runtime.homebrew_sources
        shelf = service.shelves.get(key) if service is not None else None
        return (service, shelf) if service is not None and shelf is not None and shelf.config.enabled else None

    def told(request: Request) -> str | None:
        said = done.get(request.query_params.get("m", ""))
        return admin.tr(request)(said) if said else None

    def why(request: Request, error: Exception) -> str:
        return Names(admin.tr(request)).why(str(error))

    async def signed(request: Request) -> tuple[Session | None, dict[str, str], Response]:
        """The session of a request; without one, the answer to give instead."""
        session, fields, refused = await authed(request)
        return (None if refused is not None else session), fields, refused or redirect("/login", request)

    # -- the sources --

    @router.post("/homebrew/sources/read")
    async def read_source(request: Request) -> Response:
        """The first step: who publishes at this address. Nothing is added."""
        session, fields, refused = await signed(request)
        if session is None:
            return refused
        t, service, local = admin.tr(request), admin.runtime.homebrew_sources, "local" in fields
        ask = False  # whether to ask if it is a machine of the house
        said: open_source.Source | None = None
        url = ""
        try:
            url = open_source.typed(fields.get("url", ""))
            if any(one.url == url for one in admin.file().homebrew_sources):
                raise SourceError("This source is already there.")
            if service is None:
                raise SourceError("The source does not answer.")
            own = httpx.URL(url).host if local else None
            answer = await asyncio.to_thread(service.fetcher.get, url, open_source.MAX_SOURCE, own=own)
            said = open_source.source(answer.data)
        except open_source.OnThisNetwork as error:
            ask, problem = not local, str(error)
        except (SourceError, ConfigError) as error:
            problem = str(error)
        else:
            problem = ""
        status = 200 if said is not None else 400
        return admin.page(
            request,
            "homebrew_source_add.html",
            session,
            status=status,
            active="homebrew",
            url=url or fields.get("url", "")[:300],
            host=httpx.URL(url).host if url else "",
            source=said,
            local=local,
            ask=ask,
            error=t(problem) if problem else None,
        )

    async def edit(request: Request, change: Callable[[Config, dict[str, str]], str | None], said: str) -> Response:
        """Changes the settings of the sources, and comes back to their page. A change that touches the choices too
        writes them first: the bridge that takes over right after reads both."""
        session, fields, refused = await signed(request)
        if session is None:
            return refused
        try:
            await admin.change(lambda config: change(config, fields), session, said)
        except (ConfigError, OSError) as error:
            text = f"{error.strerror or error}" if isinstance(error, OSError) else admin.tr(request)(str(error))
            return home(request, session, 500 if isinstance(error, OSError) else 400, error=text)
        return redirect(f"/homebrew?m={said}", request)

    @router.post("/homebrew/sources/add")
    async def add_source(request: Request) -> Response:
        def change(config: Config, fields: dict[str, str]) -> str | None:
            try:
                url = open_source.typed(fields.get("url", ""))
            except SourceError as error:
                return str(error)
            if any(one.url == url for one in config.homebrew_sources):
                return "This source is already there."
            config.homebrew_sources.append(HomebrewSource(url, local="local" in fields))
            return None

        return await edit(request, change, "homebrew_source_added")

    @router.post("/homebrew/sources/{key}/settings")
    async def set_source(key: str, request: Request) -> Response:
        def change(config: Config, fields: dict[str, str]) -> str | None:
            if (at := _at(config, key)) is None:
                return "This source is no longer there."
            made = _settings(config.homebrew_sources[at], fields)
            if isinstance(made, str):
                return made
            config.homebrew_sources[at] = made
            return None

        return await edit(request, change, "homebrew_source_set")

    @router.post("/homebrew/sources/{key}/switch")
    async def switch_source(key: str, request: Request) -> Response:
        """Turns a source on or off."""

        def change(config: Config, fields: dict[str, str]) -> str | None:
            if (at := _at(config, key)) is None:
                return "This source is no longer there."
            on = fields.get("on") == "1"
            config.homebrew_sources[at] = dataclasses.replace(config.homebrew_sources[at], enabled=on)
            return None

        return await edit(request, change, "homebrew_source_set")

    @router.post("/homebrew/sources/{key}/remove")
    async def remove_source(key: str, request: Request) -> Response:
        def change(config: Config, fields: dict[str, str]) -> str | None:
            at = _at(config, key)
            if at is None or config.homebrew_sources[at].url == BIVOUAC:
                return "This source is no longer there."
            choices(config.homebrew_sources.pop(at).url, None)
            return None

        return await edit(request, change, "homebrew_source_removed")

    @router.post("/homebrew/sources/{key}/move")
    async def move_source(key: str, request: Request) -> Response:
        """Follows a source to the address its publisher gives, with what was chosen of it."""

        def change(config: Config, fields: dict[str, str]) -> str | None:
            at, found = _at(config, key), shelf_of(key)
            to = found[1].source.moved if found is not None and found[1].source is not None else None
            if at is None or to is None or to != fields.get("to") or to == BIVOUAC:
                return "This source is no longer there."
            try:
                url = open_source.typed(to)
            except SourceError as error:
                return str(error)
            if any(one.url == url for one in config.homebrew_sources):
                return "This source is already there."
            old = config.homebrew_sources[at]
            config.homebrew_sources[at] = dataclasses.replace(old, url=url, local=False)
            choices(old.url, url)
            return None

        return await edit(request, change, "homebrew_source_set")

    def choices(url: str, to: str | None) -> None:
        if (service := admin.runtime.homebrew_sources) is not None:
            service.choices.move(url, to)

    @router.post("/homebrew/sources/{key}/check")
    async def check_source(key: str, request: Request) -> Response:
        session, _, refused = await signed(request)
        if session is None:
            return refused
        actions.check_homebrew_source(admin.runtime, key, actor=session.name)
        return redirect("/homebrew?m=homebrew_source_checking", request)

    # -- its homebrew --

    @router.get("/homebrew/source/{key}")
    async def catalogue(key: str, request: Request) -> Response:
        session, _, refused = await signed(request)
        if session is None:
            return refused
        if (found := shelf_of(key)) is None:
            return redirect("/homebrew", request)
        service, shelf = found
        t, lang = admin.tr(request), admin.lang(request)
        names = Names(t)
        apps = await asyncio.to_thread(service.apps, shelf, lang)
        kinds: list[tuple[str, str, Callable[[App], bool]]] = [
            ("offered", t("Offered here"), lambda app: app.state in (OFFERED, COMING)),
            ("held", t("To decide"), lambda app: app.state == HELD),
            ("risk", t("With a known risk"), lambda app: app.row.risk is not None),
            *((one, names.category(one), lambda app, one=one: app.row.category == one) for one in CATEGORIES),
        ]
        shown = arrange(
            apps,
            request.query_params,
            f"{PATH}/source/{key}",
            {
                "best": Column(t("Highest level"), lambda app: homebrew_sources.best_first(app.row)),
                "name": Column(t("Name"), lambda app: app.row.name),
                "date": Column(t("Last release"), lambda app: app.row.date, down=True),
            },
            default="best",
            text=lambda app: f"{app.row.name} {app.summary} {app.row.summary} {app.row.author or ''} {app.row.id}",
            kinds=kinds,
            per_page=PER_PAGE,
        )
        return admin.page(
            request,
            "homebrew_catalogue.html",
            session,
            active="homebrew",
            shelf=shelf,
            standing=standings(service, [shelf.config])[0],
            list=shown,
            names=names,
            tone=tone,
            initials=initials,
            message=told(request),
        )

    def one_page(
        request: Request, session: Session, service: HomebrewSources, shelf: Shelf, ident: str, *, error: str = ""
    ) -> Response:
        t, lang = admin.tr(request), admin.lang(request)
        summaries: dict[str, str] = {}
        for console in shelf.consoles:
            summaries |= service.texts(shelf, f"list-{console}", lang)
        app = service.app(shelf, ident, summaries)
        if app is None:
            return redirect(f"/homebrew/source/{shelf.key}", request)
        sheet, problem, status = None, "", 400 if error else 200
        try:
            sheet = service.sheet(shelf, ident)
        except (SourceError, OSError) as failure:
            problem, status = Names(t).why(str(failure)) if isinstance(failure, SourceError) else str(failure), 502
        texts = service.texts(shelf, ident, lang) if sheet is not None else {}
        links = sheet.links if sheet is not None else {}

        def linked(kind: str) -> list[tuple[Link, App | None, list[tuple[Link, App | None]]]]:
            given = service.linked(shelf, links.get(kind, ()), lang)
            return [(link, one, service.linked(shelf, link.any, lang)) for link, one in given]

        served = service.served[shelf.key].get(ident)
        return admin.page(
            request,
            "homebrew_app.html",
            session,
            status=status,
            active="homebrew",
            shelf=shelf,
            app=app,
            sheet=sheet,
            served=served,
            previous=homebrew_sources.token(served.previous.get("packages", [])) if served is not None else "",
            pending=homebrew_sources.token(served.waiting.get("packages", [])) if served is not None else "",
            problem=problem,
            said=lambda text: texts.get(text, text),
            needs=linked("needs"),
            beside=linked("works_with"),
            clashes=linked("conflicts"),
            after=linked("replacements"),
            similar=service.similar(shelf, sheet, lang) if sheet is not None else [],
            accepted=service.choices.chosen(shelf.config.url).get(ident, frozenset()),
            names=Names(t),
            tone=tone,
            initials=initials,
            consoles={"switch": "Switch 1", "switch2": "Switch 2"},
            quote=lambda text: quote(text, safe=""),
            message=told(request),
            error=error or None,
        )

    @router.get("/homebrew/source/{key}/{ident}")
    async def one(key: str, ident: str, request: Request) -> Response:
        session, _, refused = await signed(request)
        if session is None:
            return refused
        if (found := shelf_of(key)) is None:
            return redirect("/homebrew", request)
        return await asyncio.to_thread(one_page, request, session, *found, ident)

    @router.post("/homebrew/source/{key}/{ident}")
    async def decide(key: str, ident: str, request: Request) -> Response:
        """Offers a homebrew to the consoles, or no longer. One with a grave risk asks that it was read."""
        session, fields, refused = await signed(request)
        if session is None:
            return refused
        if (found := shelf_of(key)) is None:
            return redirect("/homebrew", request)
        service, shelf = found
        back = f"/homebrew/source/{key}/{ident}"
        try:
            if fields.get("offer") == "0":
                await asyncio.to_thread(actions.leave_homebrew_out, admin.runtime, key, ident, actor=session.name)
                return redirect(f"{back}?m=homebrew_left_out", request)
            sheet = await asyncio.to_thread(service.sheet, shelf, ident)
            if sheet.grave - set(fields.get("read", "").split()):  # what the page showed, and no other risk
                text = admin.tr(request)("Read its risks, then tick the box to offer it all the same.")
                return await asyncio.to_thread(one_page, request, session, service, shelf, ident, error=text)
            await asyncio.to_thread(actions.choose_homebrew, admin.runtime, key, ident, actor=session.name)
        except SourceError as error:
            return await asyncio.to_thread(one_page, request, session, service, shelf, ident, error=why(request, error))
        except OSError as error:
            log.warning("a homebrew could not be chosen: %s", error)
            text = admin.tr(request)("The bridge could not write it on its disk.")
            return await asyncio.to_thread(one_page, request, session, service, shelf, ident, error=text)
        for _ in range(int(PATIENCE / 0.2)):
            app = service.app(shelf, ident)
            if app is None or app.state not in (COMING, HELD):
                break
            await asyncio.sleep(0.2)
        return redirect(back, request)

    async def move(key: str, ident: str, request: Request, go: str) -> Response:
        """Goes back to the version before, or follows the new ones again."""
        session, fields, refused = await signed(request)
        if session is None:
            return refused
        if (found := shelf_of(key)) is None:
            return redirect("/homebrew", request)
        service, shelf = found
        try:
            if go == "approve":
                done_ = await asyncio.to_thread(service.approve, key, ident, fields.get("version", ""))
            elif go == "back":
                done_ = await asyncio.to_thread(service.go_back, key, ident, fields.get("version", ""))
            else:
                done_ = await asyncio.to_thread(service.follow, key, ident)
        except SourceError as error:
            return await asyncio.to_thread(one_page, request, session, service, shelf, ident, error=why(request, error))
        if not done_:
            text = admin.tr(request)("That changed: read it again.")
            return await asyncio.to_thread(one_page, request, session, service, shelf, ident, error=text)
        admin.runtime.history.event("settings_saved", "homebrew", service.identity(shelf, ident), actor=session.name)
        return redirect(f"/homebrew/source/{key}/{ident}?m=homebrew_{go}", request)

    @router.post("/homebrew/source/{key}/{ident}/back")
    async def go_back(key: str, ident: str, request: Request) -> Response:
        return await move(key, ident, request, "back")

    @router.post("/homebrew/source/{key}/{ident}/approve")
    async def approve(key: str, ident: str, request: Request) -> Response:
        return await move(key, ident, request, "approve")

    @router.post("/homebrew/source/{key}/{ident}/ask")
    async def ask(key: str, ident: str, request: Request) -> Response:
        """Whether a new version waits for a person."""
        session, fields, refused = await signed(request)
        if session is None:
            return refused
        if (found := shelf_of(key)) is None:
            return redirect("/homebrew", request)
        service, shelf = found
        try:
            await asyncio.to_thread(service.set_asks, key, ident, fields.get("on") == "1")
        except OSError as error:
            log.warning("a choice about a homebrew could not be written: %s", error)
            text = admin.tr(request)("The bridge could not write it on its disk.")
            return await asyncio.to_thread(one_page, request, session, service, shelf, ident, error=text)
        admin.runtime.history.event("settings_saved", "homebrew", service.identity(shelf, ident), actor=session.name)
        return redirect(f"/homebrew/source/{key}/{ident}?m=homebrew_asks_set", request)

    @router.post("/homebrew/source/{key}/{ident}/follow")
    async def follow(key: str, ident: str, request: Request) -> Response:
        return await move(key, ident, request, "follow")

    # -- the pictures: a page loads nothing from another host --

    def picture(
        service: HomebrewSources, shelf: Shelf, ident: str, shot: int | None = None, *, small: bool = False
    ) -> Response:
        try:
            ref = service.shown(shelf, ident, shot, small=small)
            data = Path(ref.path).read_bytes() if ref is not None else None
        except (SourceError, OSError):
            ref = data = None
        if ref is None or data is None:
            return Response("No such image.", 404, headers=headers)
        return Response(
            data,
            media_type=ref.content_type,
            headers={**headers, "Cache-Control": "private, max-age=86400"},
        )

    @router.get("/homebrew/source/{key}/{ident}/icon")
    async def icon(key: str, ident: str, request: Request) -> Response:
        session, _, refused = await signed(request)
        found = shelf_of(key)
        if session is None or found is None:
            return refused
        return await asyncio.to_thread(picture, *found, ident)

    @router.get("/homebrew/source/{key}/{ident}/shot/{number}")
    async def shot(key: str, ident: str, number: int, request: Request) -> Response:
        session, _, refused = await signed(request)
        found = shelf_of(key)
        if session is None or found is None:
            return refused
        return await asyncio.to_thread(picture, *found, ident, number, small="small" in request.query_params)
