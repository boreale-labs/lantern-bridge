# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""An operator who is also a player: their own account, tied to them, and the way from one set of pages to the other.

The tie is kept on the operator (``admin.json``, ``account``). It is made in one of two ways, both by the person at
the keyboard: they create the account for themselves (a manager or above, who may create any), or they sign in to an
account that exists, the whole way (password, second factor, passkey or single sign-on), after asking for the tie.

It only leads one way by itself: from the administration to the account. From the account, the administration asks
for its operator as it always does. The tie goes with the operator, with the account, with "Untie" on either side,
and when somebody else makes that account a new first-access link.

Only operators of the bridge's own: a proxy or a single sign-on names an operator without anything that stays.
"""

from __future__ import annotations

import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from lantern.server.accounts import User

from lantern_bridge import actions, people
from lantern_bridge.admin import presets
from lantern_bridge.admin.auth import Session, short
from lantern_bridge.admin.permissions import may

if TYPE_CHECKING:
    from lantern_bridge.admin import Admin

log = logging.getLogger("lantern_bridge.admin")

#: The cookie that carries a tie asked in the administration to the account's pages, in the same browser only.
COOKIE = "lb_account_tie"
ASK_SECONDS = 600


@dataclass(frozen=True, slots=True)
class Asked:
    operator: str
    at: float  # by the monotonic clock


class Ties:
    """The ties asked for and not confirmed yet. In memory: a restart drops them, and the operator asks again."""

    def __init__(self) -> None:
        self._asked: dict[str, Asked] = {}

    def ask(self, operator: str) -> str:
        now = time.monotonic()
        self._asked = {t: a for t, a in self._asked.items() if now - a.at < ASK_SECONDS and a.operator != operator}
        token = secrets.token_urlsafe(32)
        self._asked[token] = Asked(operator, now)
        return token

    def get(self, token: str | None) -> Asked | None:
        found = self._asked.get(token or "")
        return found if found is not None and time.monotonic() - found.at < ASK_SECONDS else None

    def drop(self, token: str | None) -> None:
        self._asked.pop(token or "", None)


def account_of(admin: Admin, operator: str) -> User | None:
    """The player account this operator is tied to, as it is now (deleted, or made again: none)."""
    accounts = admin.lantern.accounts
    tied = admin.store.tied(operator)
    if tied is None or accounts is None:
        return None
    user = accounts.user(tied[0])
    return user if user is not None and user.created == tied[1] else None


def reachable(admin: Admin, request: Request) -> bool:
    """Whether the account's pages answer this browser: on, readable, and over an address a session may use."""
    space = admin.space
    return (
        space is not None and admin.config.account_pages.enabled and space.people.locked is None and space.safe(request)
    )


def shown(admin: Admin, request: Request, session: Session) -> dict[str, Any]:
    """What "My account" of the administration says of the operator's own player account."""
    local = session.source == "local"
    return {
        "local": local,
        "on": reachable(admin, request),
        "account": account_of(admin, session.name) if local else None,
        "create": local and may(session.role, "POST", "/admin/accounts"),
    }


def routes(
    router: APIRouter,
    admin: Admin,
    *,
    authed: Callable[[Request], Awaitable[tuple[Session | None, dict[str, str], Response | None]]],
    redirect: Callable[[str, Request], Response],
    view: Callable[..., Response],
) -> None:
    """The gestures of the administration, on a router whose prefix is `/admin`."""

    async def acting(request: Request) -> tuple[Session | None, dict[str, str], Response | None]:
        session, fields, refused = await authed(request)
        if refused is None and session is not None and (session.source != "local" or not reachable(admin, request)):
            return None, {}, redirect("/me", request)
        return session, fields, refused

    @router.post("/me/player/create")
    async def create(request: Request) -> Response:
        session, fields, refused = await acting(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        accounts, t = admin.lantern.accounts, admin.tr(request)
        if not may(session.role, "POST", "/admin/accounts") or accounts is None:
            return redirect("/me", request)
        if account_of(admin, session.name) is not None:
            return redirect("/me#player", request)
        name = fields.get("name", "").strip()
        try:
            user = people.add_account(
                accounts,
                admin.runtime,
                name,
                presets.PRESETS["full"],
                role=session.role,
                actor=session.name,
            )
        except actions.Refused as error:
            return view(request, session, 400, t(error.text))
        if (problem := admin.store.tie(session.name, user.name, user.created)) is not None:
            return view(request, session, 400, t(problem))
        admin.runtime.history.event("account_changed", user.name, "tied to an operator", actor=session.name)
        return redirect("/me?m=player_tied#player", request)

    @router.post("/me/player/link")
    async def link(request: Request) -> Response:
        """An account that exists: its pages ask for its own sign-in, then tie it."""
        session, _, refused = await acting(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        if admin.space is None:
            return redirect("/me", request)
        response = admin.onward(request, "/account/tie")
        response.set_cookie(
            COOKIE,
            admin.space.ties.ask(session.name),
            max_age=ASK_SECONDS,
            path="/account",
            httponly=True,
            secure=admin.secure(request),
            samesite="lax",  # a single sign-on comes back from another site
        )
        return response

    @router.post("/me/player/open")
    async def switch(request: Request) -> Response:
        session, _, refused = await acting(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        space, user = admin.space, account_of(admin, session.name)
        if space is None or user is None:
            return redirect("/me#player", request)
        response = admin.onward(request, "/account")
        space.switch(response, request, user, session.name, by=short(request.cookies.get("lb_session", "")))
        log.info("an operator switched to their player account")
        return response

    @router.post("/me/player/untie")
    async def untie(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        if session.source == "local":
            user = account_of(admin, session.name)
            admin.store.untie(session.name)
            if admin.space is not None:
                admin.space.people.close_of_operator(session.name)
            if user is not None:
                admin.runtime.history.event("account_changed", user.name, "untied", actor=session.name)
        return redirect("/me?m=player_untied#player", request)
