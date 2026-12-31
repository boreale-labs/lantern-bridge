# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What an operator does with a request when another bridge is part of it: ask a friend's bridge for the game, take that
back, or share the game a linked bridge asks for (`lantern_bridge.asking`)."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Request
from fastapi.responses import Response

from lantern_bridge import people
from lantern_bridge.admin import bridges, wishes
from lantern_bridge.game_requests import DONE as ADDED
from lantern_bridge.game_requests import OPEN
from lantern_bridge.shares import GAMES, MOST_TITLES
from lantern_bridge.sources.lantern import PLATFORM, LanternShop

if TYPE_CHECKING:
    from lantern.server.title_requests import StoredRequest

    from lantern_bridge.admin import Admin
    from lantern_bridge.admin.auth import Session

log = logging.getLogger("lantern_bridge.admin")

DONE = {
    "bridge_asked": "Noted: the other bridge is asked at the next contact, within a minute if it answers.",
    "bridge_unasked": "Taken back: the other bridge is told at the next contact.",
    "bridge_lent": "Shared: the other bridge sees this game now.",
    "bridge_not_asked": "This bridge cannot be asked now, or 50 games were asked of it already.",
    "bridge_not_lent": "This game could not be shared from here: see what this bridge sees, on its page.",
}


def routes(
    router: APIRouter,
    admin: Admin,
    *,
    authed: Callable[[Request], Awaitable[tuple[Session | None, dict[str, str], Response | None]]],
    redirect: Callable[[str, Request], Response],
) -> None:
    def request_of(ident: str) -> StoredRequest | None:
        store = admin.runtime.asks
        found = next((r for r in store.requests() if r.id == ident), None) if store is not None else None
        return found if found is not None and found.status == OPEN and found.platform == PLATFORM else None

    def ask(found: StoredRequest, fields: dict[str, str], session: Session) -> str:
        """Asks one friend's bridge for a game somebody here wants. What a bridge asks for goes no further."""
        runtime, source, title_id = admin.runtime, fields.get("source", ""), found.title_id.upper()
        shop = runtime.shops.get(source)
        if (
            source not in runtime.friends
            or not runtime.bridges_on
            or not isinstance(shop, LanternShop)
            or not shop.neighbour.asks
            or runtime.shares.of(found.user) is not None
        ):
            return "bridge_not_asked"
        if title_id in runtime.shares.asked(source):
            return "bridge_asked"
        if not runtime.shares.ask(source, title_id, runtime.game_name(title_id) or found.name or ""):
            return "bridge_not_asked"
        runtime.history.event("bridge_asked", "", source, actor=session.name)  # which game stays on this page
        runtime.source_changed(source)
        return "bridge_asked"

    def unask(found: StoredRequest, fields: dict[str, str], _session: Session) -> str:
        runtime, source = admin.runtime, fields.get("source", "")
        if source not in runtime.friends:
            return "bridge_not_asked"
        runtime.shares.keep_asked(source, runtime.shares.asked(source).keys() - {found.title_id.upper()})
        runtime.source_changed(source)
        return "bridge_unasked"

    def share(found: StoredRequest, _fields: dict[str, str], session: Session) -> str:
        """Adds the game a linked bridge asks for to those it sees, which answers it."""
        runtime, title_id = admin.runtime, found.title_id.upper()
        given, library = runtime.shares.of(found.user), runtime.projection
        ours = any(place.source not in library.linked for place in library.of_title.get(title_id, ()))
        if given is None or not ours or not wishes.lendable(given) or len(given.titles) >= MOST_TITLES:
            return "bridge_not_lent"
        after = dataclasses.replace(given, what=GAMES, titles=given.titles | {title_id})
        bridges.keep(admin, given, after, session)
        accounts = admin.lantern.accounts
        user = accounts.user(found.user) if accounts is not None else None
        if library.hides(title_id, user.rating_cap if user is not None else None):
            return "bridge_not_lent"  # its age limit still does
        people.answer_requests(admin.lantern, runtime, [found.id], ADDED, actor=session.name)
        return "bridge_lent"

    async def do(request: Request, deed: Callable[[StoredRequest, dict[str, str], Session], str]) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        found = await asyncio.to_thread(request_of, fields.get("ids", "").partition(",")[0])
        if found is None:
            said = "request_gone"
        else:
            try:
                said = await asyncio.to_thread(deed, found, fields, session)
            except OSError as error:
                log.error("what is asked between bridges could not be written: %s", error)
                said = "bridge_not_asked" if deed is not share else "bridge_not_lent"
        near = fields.get("near", "") if said == "bridge_lent" else found.id if found is not None else ""
        at = f"#ask-{quote(near)}" if near else "#content"
        if person := fields.get("user", ""):
            return redirect(f"/accounts/{quote(person)}/requests?m={said}{at}", request)
        kept = {k: v for k in ("q", "sort", "page") if (v := fields.get(k, ""))}
        return redirect("/requests?" + urlencode({**kept, "m": said}) + at, request)

    @router.post("/requests/ask")
    async def requests_ask(request: Request) -> Response:
        return await do(request, ask)

    @router.post("/requests/unask")
    async def requests_unask(request: Request) -> Response:
        return await do(request, unask)

    @router.post("/requests/share")
    async def requests_share(request: Request) -> Response:
        return await do(request, share)
