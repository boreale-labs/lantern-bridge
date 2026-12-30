# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The feeds on the operators' side: one's own, of what needs attention (`/admin/me/feed`), and the list of everybody's
in the settings, with the way to end one. No address is ever in the list: it is shown once, to who makes it."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Request
from fastapi.responses import Response

from lantern_bridge.account.errors import PeopleSchemaError
from lantern_bridge.admin.listing import Column, arrange
from lantern_bridge.feeds import routes
from lantern_bridge.feeds.store import LIBRARY, MAINTENANCE, REQUESTS, WATCH, Feed, FeedError, FeedsOff
from lantern_bridge.notices import OPERATOR, Reader

if TYPE_CHECKING:
    from lantern_bridge.account.pages import Space
    from lantern_bridge.admin import Admin
    from lantern_bridge.admin.auth import Session

    Authed = Callable[[Request], Awaitable[tuple[Session | None, dict[str, str], Response | None]]]

log = logging.getLogger("lantern_bridge.feeds")

PATH, OWN = "/admin/config/feeds", "/admin/me/feed"
KINDS = {WATCH: "Needs attention", LIBRARY: "New in the library", REQUESTS: "Game requests", MAINTENANCE: "Maintenance"}
_UNREADABLE = "The feeds cannot be read or written for now."


@dataclass(frozen=True, slots=True)
class Row:
    feed: Feed
    closed: bool  # it answers nothing now: its account is frozen, or whoever it belongs to lost the right to it

    @property
    def operator(self) -> bool:
        return self.feed.kind == WATCH

    @property
    def used(self) -> str | None:
        """The day it was last read, for the filter `date`."""
        return datetime.fromtimestamp(self.feed.used, UTC).date().isoformat() if self.feed.used is not None else None


def _space(admin: Admin) -> Space:
    if admin.space is None:
        raise RuntimeError("the feeds are kept with the accounts, which are not there")
    return admin.space


def _opens(admin: Admin, feed: Feed) -> bool:
    if feed.kind == WATCH:
        try:
            return admin.events.role(Reader(OPERATOR, feed.account, feed.account_created)) is not None
        except PeopleSchemaError:
            return False
    space = _space(admin)
    user = space.accounts.user(feed.account)
    return user is not None and user.created == feed.account_created and feed.kind in routes.available(space, user)


def _of(kind: str, feed: Feed) -> bool:
    return feed.kind == kind


def everyone(admin: Admin, request: Request) -> dict[str, Any]:
    """What the settings show under the switch: every feed, a page at a time."""
    t = admin.tr(request)
    try:
        held = _space(admin).accounts.feeds.everyone()
    except (FeedsOff, sqlite3.Error):
        return {"list": None}
    shown = arrange(
        sorted(held, key=lambda f: f.account.casefold()),
        request.query_params,
        PATH,
        {
            "name": Column(t("Person"), lambda f: f.account.casefold()),
            "made": Column(t("Address made"), lambda f: f.renewed, down=True),
            "used": Column(t("Last read"), lambda f: f.used, down=True),
        },
        default="name",
        text=lambda f: f.account,
        kinds=[(kind, t(name), partial(_of, kind)) for kind, name in KINDS.items()],
        anchor="feeds",
    )
    return {"list": shown, "rows": [Row(f, not _opens(admin, f)) for f in shown.rows], "kinds": KINDS}


def mount(
    router: APIRouter, admin: Admin, *, authed: Authed, redirect: Callable[..., Response], done: dict[str, str]
) -> None:
    def own_page(
        request: Request,
        session: Session,
        status: int = 200,
        error: str | None = None,
        made: tuple[str, Feed] | None = None,
    ) -> Response:
        """`made`: the feed that was just given an address, which this answer alone shows."""
        space, t = _space(admin), admin.tr(request)
        try:
            mine = next(iter(space.accounts.feeds.of(admin.events.operator(session))), None)
        except (FeedsOff, sqlite3.Error):
            mine, error = None, error or t(_UNREADABLE)
        said = done.get(request.query_params.get("m", ""))
        return admin.page(
            request,
            "watch_feed.html",
            session,
            status=status,
            active="",
            on=admin.config.feeds.enabled,
            safe=space.safe(request),
            lan_only=admin.config.admin_lan_only,
            feed=mine,
            read=Row(mine, False).used if mine is not None else None,
            address=f"{space.here(request)}/feeds/{made[0]}.atom" if made is not None else "",
            error=error,
            message=t(said) if said else None,
        )

    async def change(request: Request, renews: bool) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        if not admin.config.feeds.enabled or not _space(admin).safe(request):
            return redirect("/me/feed", request)
        feeds, who, lang = _space(admin).accounts.feeds, admin.events.operator(session), admin.lang(request)
        try:
            if renews:
                mine = next(iter(feeds.of(who)), None)
                made = feeds.renew(who, mine.id, lang=lang) if mine is not None else None
            else:
                made = feeds.watch(who, lang=lang)
        except FeedError as error:
            return own_page(request, session, 400, admin.tr(request)(str(error)))
        except (FeedsOff, sqlite3.Error):
            return own_page(request, session, 503, admin.tr(request)(_UNREADABLE))
        if made is None:
            return redirect("/me/feed", request)
        if not renews:
            admin.runtime.history.event("feed_created", session.name, actor=session.name)
        return own_page(request, session, made=made)

    @router.get("/me/feed")
    async def own_feed(request: Request) -> Response:
        session, _, refused = await authed(request)
        return refused or redirect("/login", request) if session is None else own_page(request, session)

    @router.post("/me/feed")
    async def make_own(request: Request) -> Response:
        return await change(request, False)

    @router.post("/me/feed/renew")
    async def renew_own(request: Request) -> Response:
        return await change(request, True)

    @router.post("/me/feed/delete")
    async def delete_own(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        feeds, who = _space(admin).accounts.feeds, admin.events.operator(session)
        try:
            gone = [feeds.delete(who, feed.id) for feed in feeds.of(who)]
        except (FeedsOff, sqlite3.Error):
            return own_page(request, session, 503, admin.tr(request)(_UNREADABLE))
        if any(gone):
            admin.runtime.history.event("feed_deleted", session.name, actor=session.name)
        return redirect("/me/feed?m=feed_deleted", request)

    @router.post("/config/feeds/delete")
    async def delete_any(request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        try:
            gone = _space(admin).accounts.feeds.remove(fields.get("id", ""))
        except (FeedsOff, sqlite3.Error):
            return redirect("/config/feeds", request)  # which says that they cannot be read
        if gone is not None:
            log.info("a feed was deleted from the settings")
            admin.runtime.history.event("feed_deleted", gone.account, actor=session.name)
        return redirect("/config/feeds?m=feed_deleted", request)
