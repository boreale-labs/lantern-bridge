# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The page of the linked bridges: what this one gives to each, what it gets from each, and who sees it here.

A bridge that is given games comes in with an account made for it (`lantern_bridge.shares`); one that gives some is a
source (`lantern_bridge.sources.lantern`). The two are one link on these pages once somebody said they are the same
bridge, or made the second from the page of the first. Nothing is given, and no friend's game is shown, before somebody
chose it here. Games and people are picked one by one from a search: a library has thousands of the first, a bridge may
have a thousand of the second.
"""

from __future__ import annotations

import asyncio
import dataclasses
import heapq
import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import Response
from lantern.server.accounts import parse_time

from lantern_bridge import finding, people, qr, shares
from lantern_bridge.actions import Refused
from lantern_bridge.admin import neighbour, presets
from lantern_bridge.catalog import named
from lantern_bridge.config import Config, ConfigError, LanternSource
from lantern_bridge.copied import ONE_ALREADY
from lantern_bridge.game_requests import OPEN
from lantern_bridge.shares import (
    EVERYTHING,
    GAMES,
    MOST,
    MOST_GIB,
    MOST_TITLES,
    NOTHING,
    SOURCES,
    Readers,
    Share,
    Volume,
)
from lantern_bridge.sight import Limit, Sight
from lantern_bridge.sources.lantern import LanternShop

if TYPE_CHECKING:
    from lantern.server.accounts import Device, User

    from lantern_bridge.accounts import BridgeAccounts
    from lantern_bridge.admin import Admin
    from lantern_bridge.admin.auth import Session
    from lantern_bridge.catalog import TitleInfo
    from lantern_bridge.copied import Main
    from lantern_bridge.runtime import Runtime, SourceState

log = logging.getLogger("lantern_bridge.admin")

NONE_YET = Volume()

NO_LINK = "This bridge is not linked any more."
NO_NAME = "Give this bridge a name, so that you know it here."
NOT_WRITTEN = "This could not be saved: the disk of the server does not take it."
TOO_MANY = "This bridge gives its games to 8 others already: cut one of the links first."
TOO_MANY_GAMES = "5000 games are chosen already: share the sources they are in instead."
NOT_A_LIMIT = "The volume of a month is a whole number of GiB, up to 1000000; leave it empty for no limit."
LOCKED = "What this page knows cannot be read: it is left as it is, and nothing moves. The logs say why."

DONE = {
    "bridge_given": "Ready. Choose what this bridge gives, then send the invitation.",
    "bridge_choice": "Saved: the other bridge sees it at its next look.",
    "bridge_volume": "Saved: it counts from now on.",
    "bridge_readers": "Saved.",
    "bridge_whose": "Saved.",
    "bridge_tied": "Saved: both directions are on this page.",
    "bridge_invited": "A new invitation is ready.",
    "bridge_cut": "The link is cut.",
    "bridge_home": "Saved. The other bridge now asks somebody there to accept.",
    "bridge_home_off": "Saved: the accounts are copied there no more.",
    "copied_accept": "Accepted: the accounts come within a minute.",
    "copied_refuse": "Refused: nothing is copied.",
    "copied_stop": "Nothing is copied any more. The accounts that came stay, and are changed here.",
    "copied_forget": "Forgotten: that bridge may ask again.",
    "copied_same": "Saved: this account now follows the main bridge.",
}

#: Days an invitation for a bridge is good for, and how many a search shows and a list has on a page.
DAYS, FOUND, ROWS = 7, 12, 24


@dataclass(slots=True)
class Linked:
    """Another bridge: what it is given (`share`), what is read from it (`source`), or both."""

    name: str
    friend: bool
    share: Share | None = None
    source: LanternSource | None = None
    seen: SourceState | None = None
    standing: neighbour.Standing | None = None
    devices: list[Device] = field(default_factory=list)  # as it is let in here: one, unless the invitation went round
    heard: float | None = None  # when it last came to read, as the bridge it is given to
    silent: bool = False
    given: int = 0  # the games it sees here
    received: int = 0  # the games it has
    alone: int = 0  # of these, those nobody else has
    asks: int = 0  # the games it asks for
    asked: int = 0  # those asked of it, that it did not answer
    volume: Volume = NONE_YET  # what it took here
    volume_until: float | None = None  # when it may go on, once it took all it may in a month
    spent_until: float | None = None  # the same of this one, over there

    @property
    def path(self) -> str:
        if self.share is not None:
            return f"/bridges/to/{quote(self.share.account)}"
        return f"/bridges/from/{quote(self.source.id)}" if self.source is not None else "/bridges"

    @property
    def state(self) -> str:
        """`on`, `down` (it does not answer), `silent` (for so long that its games are set aside), `off` (it did not
        let this one in, or no longer does), `reading` (for the first time) or `waiting` (for somebody to use the
        invitation, or to approve a code)."""
        if self.source is not None:
            if self.silent:
                return "silent"
            if self.standing is not None and self.standing.state != "on":
                return "off" if self.standing.state == "off" else "waiting"
            if self.seen is None or self.seen.reachable is None:
                return "reading"
            return "on" if self.seen.reachable else "down"
        return "on" if self.devices else "waiting"

    @property
    def level(self) -> str:
        """How its line is marked. A friend's bridge that is off is no trouble of ours."""
        return {"on": "ok", "off": "bad", "down": "wait" if self.friend else "bad"}.get(self.state, "wait")


@dataclass(frozen=True, slots=True)
class Tower:
    """A bridge of the drawing."""

    name: str
    lit: bool
    state: str


@dataclass(frozen=True, slots=True)
class Guests:
    """The accounts of the main bridge here (`lantern_bridge.copied`), and the bridges that would be it."""

    main: Main | None
    silent: bool
    asking: list[Main]
    refused: list[Main]
    here: int  # the accounts in step with it
    clashes: list[tuple[str, bool]]  # those in the way, and whether they may be said to be the same person
    gone: list[str]  # those deleted over there, and frozen here

    def __bool__(self) -> bool:
        return self.main is not None or bool(self.asking) or bool(self.refused)


def guests(runtime: Runtime, accounts: BridgeAccounts) -> Guests | None:
    kept = runtime.copied
    if kept is None:
        return None
    main = kept.main
    frozen = {user.name for user in accounts.users() if user.state != "active"} if main is not None else set[str]()
    return Guests(
        main,
        kept.silent,
        kept.waiting(),
        kept.refused(),
        sum(1 for name in list(main.accounts) if kept.holds(name)) if main is not None else 0,
        [(name, kept.mergeable(name)) for name in main.clashes] if main is not None else [],
        [name for name in main.gone if name in frozen] if main is not None else [],
    )


@dataclass(frozen=True, slots=True)
class Picked:
    """A list somebody picks from: what is chosen, a page at a time, and what a search found beside."""

    rows: list[Any]
    total: int
    page: int
    pages: int
    q: str
    found: list[Any]
    more: int  # that the search found and does not show


def _count(runtime: Runtime, links: Sequence[Linked], users: dict[str, User]) -> int:
    """Counts the games of each link, in one reading of the library; how many this bridge could give."""
    library, ours = runtime.projection, 0
    limits = [
        (link, Limit(library, user.rating_cap if (user := users.get(link.share.account)) else None, sight))
        for link in links
        if link.share is not None and (sight := Sight(library, link.share))
    ]
    readers = {link.source.id: link for link in links if link.source is not None}
    for title_id, places in list(library.of_title.items()):
        if any(place.source not in library.linked for place in places):
            ours += 1
            for link, limit in limits:
                link.given += not limit.hides(title_id)
        holders = {holder for place in places for holder in place.holders}
        for source in holders & readers.keys():
            readers[source].received += 1
            readers[source].alone += holders == {source}
    return ours


def name_of(runtime: Runtime, source: str) -> str:
    """What the pages call a bridge that is read."""
    share = next((s for s in runtime.shares.given() if s.source == source), None)
    link = runtime.links.get(source)
    return share.name if share is not None else link.name if link is not None and link.name else source


def keep(admin: Admin, before: Share, after: Share, session: Session) -> None:
    """Changes what a bridge is given; it is told to look again. Raises `OSError`."""
    if after == before:
        return
    admin.runtime.shares.keep(after)
    admin.lantern.view_changed([after.account])
    text = {
        NOTHING: "nothing",
        EVERYTHING: "the whole library",
        SOURCES: ", ".join(sorted(after.sources)) or "nothing",
        GAMES: f"{len(after.titles)} game(s)",
    }[after.what]
    admin.runtime.history.event("bridge_shared", after.account, text[:200], actor=session.name)


def linked(runtime: Runtime, accounts: BridgeAccounts) -> list[Linked]:
    """The bridges this one is linked with: one's own first, then by name."""
    kept, found, asks = runtime.shares, list[Linked](), runtime.asks
    waiting = Counter(r.user for r in asks.requests() if r.status == OPEN) if asks is not None else Counter[str]()
    sources = {s.id: s for s in runtime.config.sources if isinstance(s, LanternSource)}
    left = dict(sources)
    for share in kept.given():
        source = left.pop(share.source, None)
        found.append(Linked(share.name, source.friend if source is not None else share.friend, share, source))
    for source in left.values():
        found.append(Linked(name_of(runtime, source.id), source.friend, None, source))
    for one in found:
        if one.source is not None:
            one.seen = runtime.stats.sources.get(one.source.id)
            one.standing = neighbour.standing(runtime, one.source)
            one.silent = one.source.friend and kept.silent(one.source.id)
            one.asked = sum(a.status in ("", OPEN) for a in kept.asked(one.source.id).values())
            if isinstance(shop := runtime.shops.get(one.source.id), LanternShop):
                one.spent_until = shop.spent_until
        if one.share is not None:
            one.devices = accounts.devices(one.share.account)
            one.asks = waiting[one.share.account]
            times = [at.timestamp() for d in one.devices if d.last_used and (at := parse_time(d.last_used))]
            one.heard = max(times, default=None)
            one.volume, one.volume_until = kept.volume(one.share.account), kept.spent(one.share.account)
    return sorted(found, key=lambda x: (x.friend, finding.plain(x.name), x.path))


def scene(links: Sequence[Linked], guests: Guests | None = None) -> tuple[Tower | None, Tower | None]:
    """The two bridges of the drawing: the first ones, one on each shore, whatever their number."""
    shown = [Tower(one.name, one.state == "on", one.state) for one in links[:2]]
    if not shown and guests is not None and guests.main is not None:
        shown = [Tower(guests.main.name, not guests.silent, "down" if guests.silent else "on")]
    return (shown[0] if shown else None, shown[1] if len(shown) > 1 else None)


def _page(rows: list[Any], asked: str) -> tuple[list[Any], int, int]:
    pages = max(1, -(-len(rows) // ROWS))
    page = min(max(int(asked) if asked.isascii() and asked.isdigit() and len(asked) < 9 else 1, 1), pages)
    return rows[(page - 1) * ROWS : page * ROWS], page, pages


def _found(names: Iterable[tuple[str, Any]], match: Callable[[Any], bool]) -> tuple[list[Any], int]:
    kept = [(finding.plain(name), n, one) for n, (name, one) in enumerate(names) if match(one)]
    return [one for _, _, one in heapq.nsmallest(FOUND, kept)], max(0, len(kept) - FOUND)


def games(runtime: Runtime, share: Share, q: str, page: str) -> Picked:
    """The games chosen for a bridge, and those a search finds among the others this bridge has itself."""
    catalog, library = runtime.browser.catalog().titles, runtime.projection
    chosen = [catalog.get(t) or t for t in share.titles]  # one that left the library is still chosen: it may come back
    chosen.sort(key=lambda t: (1, t) if isinstance(t, str) else (0, finding.plain(t.name)))
    rows, at, pages = _page(chosen, page)
    asked = finding.words(q)

    def ours(title: TitleInfo) -> bool:
        return (
            title.title_id not in share.titles
            and named(title, asked)
            and any(place.source not in library.linked for place in library.of_title.get(title.title_id, ()))
        )

    found, more = _found(((t.name, t) for t in list(catalog.values())), ours) if asked else ([], 0)
    return Picked(rows, len(chosen), at, pages, q, found, more)


def persons(accounts: BridgeAccounts, readers: Readers, bridges: set[str], q: str, page: str) -> Picked:
    """The accounts that see the games of a friend, and those a search finds among the others."""
    names = [user.name for user in accounts.users() if user.name not in bridges]
    chosen = sorted((name for name in names if name in readers.accounts), key=finding.plain)
    rows, at, pages = _page(chosen, page)
    asked = finding.words(q)

    def other(name: str) -> bool:
        return name not in readers.accounts and all(word in finding.plain(name) for word in asked)

    found, more = _found(((name, name) for name in names), other) if asked else ([], 0)
    return Picked(rows, len(chosen), at, pages, q, found, more)


def tie(runtime: Runtime, account: str, source: str) -> bool:
    """Says that the bridge given games as `account` is the one read as `source`."""
    share = runtime.shares.of(account)
    if share is None or any(one.source == source for one in runtime.shares.given()):
        return False
    try:
        runtime.shares.keep(dataclasses.replace(share, source=source))
    except OSError as error:
        log.error("%s could not be written: %s", runtime.shares.path.name, error)
        return False
    return True


def routes(
    router: APIRouter,
    admin: Admin,
    *,
    authed: Callable[[Request], Awaitable[tuple[Session | None, dict[str, str], Response | None]]],
    redirect: Callable[[str, Request], Response],
    done: dict[str, str],
    current: Callable[[], Runtime],
) -> Callable[..., Response]:
    """The routes of these pages; what it returns draws the page that links a bridge, for the form of a source."""

    def people_here() -> BridgeAccounts:
        accounts: Any = admin.lantern.accounts
        return accounts  # type: ignore[no-any-return]

    def message(request: Request) -> str | None:
        said = done.get(request.query_params.get("m", ""))
        return admin.tr(request)(said) if said else None

    def index(request: Request, session: Session | None, status: int = 200, error: str = "") -> Response:
        t, runtime, accounts = admin.tr(request), admin.runtime, people_here()
        links = linked(runtime, accounts)
        _count(runtime, links, {user.name: user for user in accounts.users()} if links else {})
        locked, held = runtime.shares.locked is not None, guests(runtime, accounts)
        return admin.page(
            request,
            "_bridges.html" if request.query_params.get("fragment") else "bridges.html",
            session,
            status=status,
            active="bridges",
            links=links,
            towers=scene(links, held),
            guests=held,
            message=message(request),
            error=t(error or LOCKED) if error or locked else None,
        )

    def linking(
        request: Request,
        session: Session | None,
        status: int = 200,
        *,
        error: str | None = None,
        typed: dict[str, str] | None = None,
    ) -> Response:
        """The page that links a bridge. `error` is in the reader's language already."""
        typed = typed or {}
        links = linked(admin.runtime, people_here())
        account = typed.get("account") or request.query_params.get("to", "")
        source = typed.get("source") or request.query_params.get("from", "")
        # From the page of a link that goes one way, only the other way is offered
        back = next((x for x in links if x.share is not None and x.share.account == account and not x.source), None)
        out = next((x for x in links if x.source is not None and x.source.id == source and not x.share), None)
        return admin.page(
            request,
            "bridge_new.html",
            session,
            status=status,
            active="bridges",
            typed=typed,
            back_of=back,
            out_of=out,
            error=error,
        )

    def one(request: Request, session: Session | None, link: Linked, status: int = 200, error: str = "") -> Response:
        t, runtime, accounts, asked = admin.tr(request), admin.runtime, people_here(), request.query_params
        users = {user.name: user for user in accounts.users()}
        ours = _count(runtime, [link], users)
        share, source = link.share, link.source
        others = linked(runtime, accounts) if share is not None and source is None else []
        readers = runtime.shares.readers(source.id) if source is not None else Readers()
        given = {x.account for x in runtime.shares.given()}
        invitation = next((i for i in accounts.invitations() if share and i.user == share.account), None)
        base = admin.address(request)
        way = f"{base}/pair?{admin.asked_of(invitation)}" if base and invitation is not None else ""
        until = parse_time(invitation.expires) if invitation is not None else None
        fragment = asked.get("fragment") == "state"
        return admin.page(
            request,
            "_bridge_state.html" if fragment else "bridge.html",
            session,
            status=status,
            active="bridges",
            one=link,
            share=share,
            source=source,
            s=source,
            link=link.standing,
            user=users.get(share.account) if share is not None else None,
            ours=ours,
            offered=[x.id for x in runtime.config.sources if not isinstance(x, LanternSource)],
            going=runtime.companions.places.get(source.id) if source is not None and runtime.companions else None,
            untied=[x for x in others if x.source is not None and x.share is None],
            invitation=invitation,
            until=until.timestamp() if until is not None else None,
            address=base,
            way=way,
            code=qr.draw(way) if way and not fragment else None,
            readers=readers,
            others=sum(1 for name in users if name not in given),
            seen_by=sum(1 for name in readers.accounts if name in users),
            most_gib=MOST_GIB,
            line_known=bool(runtime.pacer.line) if runtime.pacer is not None else True,
            last=runtime.shares.last_heard(source.id) if source is not None else 0,
            now=time.time(),
            games=games(runtime, share, asked.get("game", "")[:100], asked.get("games", "")) if share else None,
            persons=persons(accounts, readers, given, asked.get("person", "")[:100], asked.get("persons", "")),
            message=message(request),
            error=t(error) if error else None,
        )

    def find(way: str, key: str) -> Linked | None:
        for link in linked(admin.runtime, people_here()):
            if way == "to" and link.share is not None and link.share.account == key:
                return link
            if way == "from" and link.source is not None and link.source.id == key:
                return link
        return None

    def shown(
        request: Request, session: Session | None, at: tuple[str, str], status: int = 200, error: str = ""
    ) -> Response:
        link = find(*at)
        if link is None:
            return index(request, session, 404, NO_LINK)
        return one(request, session, link, status, error)

    def told(link: Linked, done: str, request: Request, extra: str = "") -> Response:
        return redirect(f"{link.path}?m={done}{extra}", request)

    @router.get("/bridges")
    async def bridges_page(request: Request) -> Response:
        """The bridges this one gives games to, and gets some from."""
        session, _, refused = await authed(request)
        return refused if refused is not None else await asyncio.to_thread(index, request, session)

    @router.get("/bridges/new")
    async def bridge_new(request: Request) -> Response:
        """Links a bridge: gives it games, or gets some from it."""
        session, _, refused = await authed(request)
        return refused if refused is not None else await asyncio.to_thread(linking, request, session)

    def give(fields: dict[str, str], session: Session) -> str:
        """Makes the account of a bridge, with nothing to see yet, and its invitation; the name of the account."""
        runtime, accounts = admin.runtime, people_here()
        name = " ".join(fields.get("name", "").split())[:64]
        if not name or not name.isprintable():
            raise Refused("name", NO_NAME)
        cap, wrong = presets.cap_from("custom", fields.get("age", ""), fields.get("hide_unrated") == "on")
        if wrong is not None:
            raise Refused("age", wrong)
        given = runtime.shares.given()
        if len(given) >= MOST:
            raise Refused("full", TOO_MANY)
        source = fields.get("source", "")
        known = any(s.id == source for s in runtime.config.sources if isinstance(s, LanternSource))
        tied = source if known and all(x.source != source for x in given) else ""
        account = shares.named(name, (user.name for user in accounts.users()))
        # The share comes first: at no moment is there an account of a bridge that sees the library as a person does
        mine = fields.get("whose") == "mine"
        runtime.shares.keep(Share(account, name, source=tied, made=time.time(), friend=not mine))
        try:
            user = people.add_account(
                accounts, runtime, account, presets.PRESETS["guest"], cap, role=session.role, actor=session.name
            )
        except Refused:
            runtime.shares.forget(account)
            raise
        people.invite(accounts, runtime, user, devices=1, days=DAYS, note="", role=session.role, actor=session.name)
        runtime.history.event("bridge_invited", account, name, actor=session.name)
        return account

    @router.post("/bridges/give")
    async def bridge_give(request: Request) -> Response:
        """Lets a bridge in, with an invitation; what it sees is chosen next."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        try:
            account = await asyncio.to_thread(give, fields, session)
        except (Refused, OSError) as error:
            text, status = (error.text, 400) if isinstance(error, Refused) else (NOT_WRITTEN, 500)
            wrong = admin.tr(request)(text)
            return await asyncio.to_thread(linking, request, session, status, error=wrong, typed=fields)
        return redirect(f"/bridges/to/{quote(account)}?m=bridge_given", request)

    @router.get("/bridges/{way}/{key}")
    async def bridge_page(way: str, key: str, request: Request) -> Response:
        """One link: what goes each way, who sees it, and how to cut it."""
        session, _, refused = await authed(request)
        return refused if refused is not None else await asyncio.to_thread(shown, request, session, (way, key))

    def choose(link: Linked, fields: dict[str, str], session: Session) -> None:
        """What a bridge is given, and its age limit."""
        runtime, accounts, share = admin.runtime, people_here(), link.share
        user = accounts.user(share.account) if share is not None else None
        if share is None or user is None:
            raise Refused("gone", NO_LINK)
        cap, wrong = presets.cap_from("custom", fields.get("age", ""), fields.get("hide_unrated") == "on")
        if wrong is not None:
            raise Refused("age", wrong)
        if cap != user.rating_cap:
            people.change_account(accounts, runtime, user, rating_cap=cap, role=session.role, actor=session.name)
        offered = {x.id: x for x in runtime.config.sources if not isinstance(x, LanternSource)}
        ticked = [key.removeprefix("source-") for key in fields if key.startswith("source-")]
        what = fields.get("what", NOTHING)
        keep(admin, share, shares.chosen(share, what, ticked, offered), session)

    def measure(link: Linked, fields: dict[str, str], session: Session) -> None:
        """How much a bridge may take in a month."""
        runtime, share, asked = admin.runtime, link.share, fields.get("gib", "").strip()
        if share is None:
            raise Refused("gone", NO_LINK)
        if asked and not (asked.isascii() and asked.isdigit() and len(asked) < 9 and int(asked) <= MOST_GIB):
            raise Refused("gib", NOT_A_LIMIT)
        gib = int(asked or 0)
        if gib == share.monthly_gib:
            return
        runtime.shares.keep(dataclasses.replace(share, monthly_gib=gib))
        admin.lantern.view_changed([share.account])  # it looks again, and goes on when it may
        text = f"{gib} GiB a month" if gib else "no limit"
        runtime.history.event("bridge_volume", share.account, text, actor=session.name)

    def pick(link: Linked, fields: dict[str, str], session: Session) -> None:
        """Adds a game to those chosen one by one, or takes one out."""
        share, title = link.share, fields.get("title", "")
        if share is None:
            raise Refused("gone", NO_LINK)
        if fields.get("deed") == "drop":
            titles = share.titles - {title}
        elif title not in admin.runtime.projection.of_title:
            raise Refused("gone", "No such game.")
        elif len(share.titles) >= MOST_TITLES:
            raise Refused("full", TOO_MANY_GAMES)
        else:
            titles = share.titles | {title}
        keep(admin, share, dataclasses.replace(share, titles=titles), session)

    def again(link: Linked, _fields: dict[str, str], session: Session) -> None:
        """Another invitation, in the place of the one there is."""
        runtime, accounts, share = admin.runtime, people_here(), link.share
        user = accounts.user(share.account) if share is not None else None
        if user is None:
            raise Refused("gone", NO_LINK)
        for old in [i for i in accounts.invitations() if i.user == user.name]:
            people.uninvite(accounts, runtime, old, actor=session.name)
        people.invite(accounts, runtime, user, devices=1, days=DAYS, note="", role=session.role, actor=session.name)

    def bind(link: Linked, fields: dict[str, str], _session: Session) -> None:
        source = fields.get("source", "")
        known = any(s.id == source for s in admin.runtime.config.sources if isinstance(s, LanternSource))
        if link.share is None or not known or not tie(admin.runtime, link.share.account, source):
            raise Refused("gone", NO_LINK)

    def show(link: Linked, fields: dict[str, str], session: Session) -> None:
        """Who sees the games of a friend: nobody, everybody, or some accounts, added and taken out one by one."""
        runtime, source = admin.runtime, link.source
        if source is None or not source.friend:
            raise Refused("gone", NO_LINK)
        before, name = runtime.shares.readers(source.id), fields.get("person", "")
        if fields.get("deed") == "add":
            if people_here().user(name) is None or runtime.shares.of(name) is not None:
                raise Refused("gone", "No such account.")
            after = Readers(False, before.accounts | {name})
        elif fields.get("deed") == "drop":
            after = Readers(before.everyone, before.accounts - {name})
        else:
            who = fields.get("who", "")
            after = Readers(who == "everyone", before.accounts if who in ("everyone", "some") else frozenset())
        if after == before:
            return
        runtime.shares.show(source.id, after)
        admin.lantern.view_changed(None)
        text = "everyone" if after.everyone else f"{len(after.accounts)} account(s)"
        runtime.history.event("bridge_readers", "", f"{source.id}: {text}", actor=session.name)

    #: What each form of a link does: the way it is about, and what the page says then.
    deeds: dict[str, tuple[str, Callable[[Linked, dict[str, str], Session], None], str, str]] = {
        "choice": ("to", choose, "bridge_choice", "#games"),
        "games": ("to", pick, "bridge_choice", "#games"),
        "volume": ("to", measure, "bridge_volume", "#volume"),
        "invite": ("to", again, "bridge_invited", ""),
        "tie": ("to", bind, "bridge_tied", ""),
        "readers": ("from", show, "bridge_readers", "#persons"),
    }

    @router.post("/bridges/from/{key}/companion")
    async def bridge_companion(key: str, request: Request) -> Response:
        """Says whether the consoles of this bridge may go on with another one: its accounts are then copied there."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        on = fields.get("on") == "yes"

        def edit(config: Config) -> str | None:
            if on and admin.runtime.copied is not None and admin.runtime.copied.main is not None:
                return ONE_ALREADY
            for n, source in enumerate(config.sources):
                if source.id == key and isinstance(source, LanternSource) and not source.friend:
                    config.sources[n] = dataclasses.replace(source, companion=on)
                    return None
            return NO_LINK

        try:
            await admin.change(edit, session, "whether the consoles may go on with a bridge")
        except (ConfigError, OSError) as error:
            text = str(error) if isinstance(error, ConfigError) else NOT_WRITTEN
            return await asyncio.to_thread(shown, request, session, ("from", key), 400, text)
        word = "bridge_home" if on else "bridge_home_off"
        return redirect(f"/bridges/from/{quote(key)}?m={word}#going-on", request)

    @router.post("/bridges/copied/{device}/{deed}")
    async def copied_deed(device: str, deed: str, request: Request) -> Response:
        """Accepts a bridge that would have its accounts copied here, refuses it, forgets it, or says that an account
        in the way is the same person."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)

        def act() -> str | None:
            runtime = admin.runtime
            kept, name = runtime.copied, fields.get("account", "")
            if kept is None:
                return None
            if deed == "same":
                if kept.main is None or kept.main.device != device or not kept.same(name):
                    return None
                runtime.history.event("accounts_joined", name, kept.main.name, actor=session.name)
                return "copied_same"
            stopped = deed == "refuse" and kept.main is not None and kept.main.device == device
            found = {"accept": kept.accept, "refuse": kept.refuse, "forget": kept.forget}[deed](device)
            if found is None:
                return None
            word = "stop" if stopped else deed
            kind = {"accept": "accounts_accepted", "refuse": "accounts_refused", "stop": "accounts_stopped"}.get(word)
            if kind is not None:
                runtime.history.event(kind, found.account, found.name, actor=session.name)
            return f"copied_{word}"

        if deed not in ("accept", "refuse", "forget", "same"):
            return await asyncio.to_thread(index, request, session, 404, NO_LINK)
        try:
            word = await asyncio.to_thread(act)
        except Refused as error:
            return await asyncio.to_thread(index, request, session, 409, error.text)
        except OSError as error:
            log.error("the copied accounts could not be written: %s", error)
            return await asyncio.to_thread(index, request, session, 500, NOT_WRITTEN)
        if word is None:
            return await asyncio.to_thread(index, request, session, 404, NO_LINK)
        return redirect(f"/bridges?m={word}", request)

    @router.post("/bridges/from/{key}/whose")
    async def bridge_whose(key: str, request: Request) -> Response:
        """Says whether a bridge is somebody else's: its games are then shown to whoever is chosen."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        link, friend = find("from", key), fields.get("whose") != "mine"

        def edit(config: Config) -> str | None:
            for n, source in enumerate(config.sources):
                if source.id == key and isinstance(source, LanternSource):
                    config.sources[n] = dataclasses.replace(
                        source, friend=friend, companion=source.companion and not friend
                    )
                    return None
            return NO_LINK

        try:
            await admin.change(edit, session, "whose bridge a source is")
        except (ConfigError, OSError) as error:
            text = str(error) if isinstance(error, ConfigError) else NOT_WRITTEN
            return await asyncio.to_thread(shown, request, session, ("from", key), 400, text)
        return told(link, "bridge_whose", request) if link is not None else redirect("/bridges", request)

    @router.post("/bridges/{way}/{key}/cut")
    async def bridge_cut(way: str, key: str, request: Request) -> Response:
        """Cuts a link, both ways: the bridge is let in no more, and its games leave this one."""
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        link = await asyncio.to_thread(find, way, key)
        if link is None:
            return await asyncio.to_thread(index, request, session, 404, NO_LINK)
        share, source = link.share, link.source

        def edit(config: Config) -> str | None:
            config.sources[:] = [s for s in config.sources if source is None or s.id != source.id]
            return None

        try:
            user = people_here().user(share.account) if share is not None else None
            if user is not None:  # off the loop: it waits for the requests under way
                await asyncio.to_thread(
                    people.delete_account, admin.lantern, admin.runtime, user, role=session.role, actor=session.name
                )
            if source is not None:
                await admin.change(edit, session, "link with a bridge cut")
                await asyncio.to_thread(neighbour.let_go, current(), source)
        except (Refused, ConfigError, OSError) as error:
            text = NOT_WRITTEN if isinstance(error, OSError) else str(error)
            return await asyncio.to_thread(shown, request, session, (way, key), 409, text)
        current().history.event("bridge_cut", share.account if share else "", link.name, actor=session.name)
        return redirect("/bridges?m=bridge_cut", request)

    @router.post("/bridges/{way}/{key}/{deed}")
    async def bridge_deed(way: str, key: str, deed: str, request: Request) -> Response:
        """Changes one side of a link: what is given, or who sees what comes."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        link = await asyncio.to_thread(find, way, key)
        about, do, word, at = deeds.get(deed, ("", None, "", ""))
        if link is None or do is None or about != way:
            return await asyncio.to_thread(index, request, session, 404, NO_LINK)
        try:
            await asyncio.to_thread(do, link, fields, session)
        except Refused as error:
            return await asyncio.to_thread(shown, request, session, (way, key), 400, error.text)
        except OSError as error:
            log.error("the shares could not be written: %s", error)
            return await asyncio.to_thread(shown, request, session, (way, key), 500, NOT_WRITTEN)
        return told(link, word, request, at)

    return linking
