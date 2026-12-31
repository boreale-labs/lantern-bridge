# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Who looks after an account (family.py), on its *Access* page: an operator names them one by one, found by a search,
for a bridge may have a thousand accounts."""

from __future__ import annotations

import asyncio
import heapq
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Request
from fastapi.responses import Response
from lantern.server.accounts import User

from lantern_bridge import finding, people
from lantern_bridge.actions import Refused
from lantern_bridge.family import MOST

if TYPE_CHECKING:
    from lantern_bridge.admin import Admin
    from lantern_bridge.admin.auth import Session
    from lantern_bridge.runtime import Runtime

#: Accounts a search shows.
FOUND = 6


def shown(runtime: Runtime, every: Sequence[User], user: User, asked: str) -> dict[str, Any]:
    """What the section says of an account: who looks after it, or whom it looks after, and what a search finds."""
    family, words = runtime.family, finding.words(asked)
    care = family.care(user)
    parents = [name for name, _ in care.parents] if care is not None else []
    out: dict[str, Any] = {
        "hidden": not runtime.family_on,
        "parents": sorted(parents, key=finding.plain),
        "children": [name for name, _ in family.children(user)],
        "paused_by": family.paused_by(user),
        "locked": family.locked is not None,
        "why_not": people.why_not_looked_after(runtime, user),
        "full": len(parents) >= MOST,
        "q": asked,
        "found": [],
        "more": 0,
    }
    if words and not out["why_not"] and not out["full"]:
        bridges = {share.account for share in runtime.shares.given()}
        names = [
            (finding.plain(one.name), one.name)
            for one in every
            if one.name != user.name and one.name not in parents and one.name not in bridges
            if all(word in finding.plain(one.name) for word in words) and family.care(one) is None
        ]
        out["found"] = [name for _, name in heapq.nsmallest(FOUND, names)]
        out["more"] = max(0, len(names) - FOUND)
    return out


def routes(
    router: APIRouter,
    admin: Admin,
    *,
    authed: Callable[[Request], Awaitable[tuple[Session | None, dict[str, str], Response | None]]],
    redirect: Callable[[str, Request], Response],
    view: Callable[..., Response],
) -> None:
    @router.post("/accounts/{account}/family")
    async def account_family(account: str, request: Request) -> Response:
        """Names somebody who looks after this account, or takes them away."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        accounts, name = admin.lantern.accounts, fields.get("person", "")
        child = accounts.user(account) if accounts is not None else None
        if accounts is None or child is None:
            return Response("No such account.", 404)

        def act() -> None:
            if fields.get("deed") == "drop":
                people.stop_looking_after(admin.runtime, child, name, role=session.role, actor=session.name)
                return
            parent = accounts.user(name)
            if parent is None:
                raise Refused("gone", "No such account.")
            people.look_after(admin.runtime, child, parent, role=session.role, actor=session.name)
            admin.events.looks_after(parent)

        try:
            await asyncio.to_thread(act)
        except Refused as error:
            status = {"protected": 403, "gone": 404, "not_done": 503}.get(error.code, 409)
            return view(request, session, account, status=status, error=admin.tr(request)(error.text))
        return redirect(f"/accounts/{account}/access?m=account_changed#family", request)
