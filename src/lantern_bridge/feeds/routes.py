# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""``/feeds/<secret>.atom``: who reads a feed, and how little a reader that comes back costs.

The address is all a reader has. What it opens is looked at again each time: the account as it is now (its state, its
rights, its age limit) or the operator (their role, and where the administration answers from), and the settings. A
wrong address, a feed that was given a new one, an account that is frozen or gone, and feeds that are off all answer the
same 404.

The address never leaves here: not in a log (``logs.hide_feeds``), not in the traffic of the pages, not in the document.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, Response
from lantern.server.accounts import User
from lantern.server.pairing import Limiter

from lantern_bridge.account.errors import PeopleSchemaError
from lantern_bridge.admin.i18n import HTML_LANG, LANGUAGES, translator
from lantern_bridge.admin.permissions import may
from lantern_bridge.feeds import atom
from lantern_bridge.feeds.content import Contents
from lantern_bridge.feeds.store import LIBRARY, MAINTENANCE, REQUESTS, SCOPES, WATCH, Feed, FeedsOff
from lantern_bridge.notices import OPERATOR, Reader
from lantern_bridge.problems import ProblemsOff

if TYPE_CHECKING:
    from lantern_bridge.account.pages import Space

Making = Callable[[], list[atom.Entry]]

log = logging.getLogger("lantern_bridge.feeds")

#: Readings of one feed. A reader comes back every quarter of an hour at most; an online one may try harder.
RATE = (60, 600.0)
#: Wrong addresses from one client.
WRONG = (20, 300.0)
FRESH = 900  # seconds a reader may keep what it has without asking
#: Where a feed leads, by its kind.
PAGES = {LIBRARY: "/account", REQUESTS: "/account/requests", MAINTENANCE: "/account/notifications", WATCH: "/admin"}
_HEADERS = {
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
}


def offered(space: Space) -> bool:
    """Whether people may have feeds: the settings allow it, and so do the pages where they are made."""
    return space.config.feeds.enabled and space.config.account_pages.enabled


def available(space: Space, user: User) -> list[str]:
    """The kinds of feeds this account may have now."""
    if not offered(space) or user.frozen:
        return []
    return [
        kind
        for kind, scope in SCOPES.items()
        if scope in user.scopes
        and (kind != REQUESTS or space.runtime.asks is not None)
        and (kind != LIBRARY or space.runtime.games_on)
    ]


def title(name: str, feed: Feed) -> str:
    """The name a reader gives the feed."""
    t = translator(feed.lang)
    if feed.kind == WATCH:
        return t("Needs attention on {server}", server=name)
    if feed.kind == MAINTENANCE:
        return t("Maintenance of {server}", server=name)
    return t("New on {server}", server=name) if feed.kind == LIBRARY else t("My requests on {server}", server=name)


def _known(request: Request, tag: str) -> bool:
    """Whether the reader already has the document of this ETag."""
    said = ",".join(request.headers.getlist("if-none-match"))
    return any(one.strip().removeprefix("W/") in (tag, "*") for one in said.split(","))


def mount(app: FastAPI, space: Space) -> None:
    contents = Contents(space.runtime, space.accounts)
    rate, wrong = Limiter(*RATE), Limiter(*WRONG)

    def refuse(status: int, text: str, wait: float = 0.0) -> Response:
        headers = {**_HEADERS, "Cache-Control": "no-store"}
        if wait:
            headers["Retry-After"] = str(int(wait) + 1)
        return PlainTextResponse(text, status, headers=headers)

    def followed(feed: Feed) -> Making | None:
        """The feed of an account; None when it may not have it now."""
        user = space.accounts.user(feed.account)
        if user is None or user.created != feed.account_created or feed.kind not in available(space, user):
            return None
        return partial(contents.entries, feed, user)

    def watched(feed: Feed, request: Request) -> Making | None:
        """The feed of an operator, for as long as they may open the home page, and from where they may."""
        if space.runtime.problems.locked is not None:
            raise ProblemsOff(space.runtime.problems.locked)
        role = space.admin.events.role(Reader(OPERATOR, feed.account, feed.account_created))
        if role is None or not may(role, "GET", "/admin") or not space.admin.allowed(request):
            return None
        return partial(contents.watched, role, feed.lang)

    @app.api_route("/feeds/{name}", methods=["GET", "HEAD"], include_in_schema=False)
    def read(name: str, request: Request) -> Response:
        """In a thread: it reads the disk."""
        missing = "There is no feed at this address."
        if not space.config.feeds.enabled or not space.safe(request):  # the secret never crosses a network in clear
            return refuse(404, missing)
        try:
            feed = space.accounts.feeds.find(name.removesuffix(".atom")) if name.endswith(".atom") else None
        except (FeedsOff, sqlite3.Error):
            return refuse(503, "The feeds cannot be read.")
        if feed is None:
            wait = wrong.hit(space.key(request))
            return refuse(429, "Too many wrong addresses.", wait) if wait else refuse(404, missing)
        try:
            made = watched(feed, request) if feed.kind == WATCH else followed(feed)
        except (PeopleSchemaError, ProblemsOff, sqlite3.Error):
            return refuse(503, "The feeds cannot be read.")
        if made is None:
            return refuse(404, missing)
        if wait := rate.hit(feed.id):
            return refuse(429, "This feed is read too often.", wait)
        space.accounts.feeds.note(feed)
        lang = feed.lang if feed.lang in LANGUAGES else "en"
        body = atom.document(
            made(),
            server=space.config.uid,
            ident=feed.id,
            title=title(space.config.name, feed),
            author=space.config.name,
            lang=HTML_LANG[lang],
            base=space.here(request),
            page=PAGES[feed.kind],
            since=feed.created,
        ).encode()
        tag = f'"{hashlib.sha256(body).hexdigest()[:32]}"'
        headers = {**_HEADERS, "Cache-Control": f"private, max-age={FRESH}", "ETag": tag}
        if _known(request, tag):
            return Response(status_code=304, headers=headers)
        return Response(body, headers={**headers, "Content-Type": atom.TYPE})
