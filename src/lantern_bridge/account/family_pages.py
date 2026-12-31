# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What a parent sees and does from their own pages for the accounts an operator had them look after (family.py), and
the page that tells everybody who can read what.

A child is always looked up through the account of the session, at each request: a link kept from before opens nothing
once an operator took it away. A parent sees no game their own age limit hides, and widens no limit beyond theirs. An
operator's freeze is not theirs to lift.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from lantern import ratings
from lantern.server.accounts import User

from lantern_bridge import people
from lantern_bridge.actions import Refused
from lantern_bridge.admin import presets, wishes
from lantern_bridge.game_requests import DECLINED, OPEN

if TYPE_CHECKING:
    from lantern_bridge.account.pages import Space
    from lantern_bridge.account.store import PersonSession

    Signed = tuple[PersonSession, User]

log = logging.getLogger("lantern_bridge.account")

#: Downloads shown on the page of a child.
LATEST = 10
#: A parent acts as a manager does, on a child alone: an account that holds more than a manager may give stays closed.
ROLE = "manager"
DONE = {
    "family_limit": "The age limit is changed: it holds from now on, on every console of this account.",
    "family_paused": "Paused: its consoles can do nothing here until you lift the pause.",
    "family_resumed": "The pause is lifted: its consoles work again.",
    "family_agreed": "Your word is given: the person who runs the server sees it beside the request.",
    "family_declined": "Declined: they are told so, with your words.",
}
_NOT_KEPT = "The server could not keep it: try again later."


@dataclass(frozen=True, slots=True)
class Asked:
    """A game a child asks for, as its parent reads it."""

    id: str
    name: str
    at: str
    agreed: str  # which parent is for it
    above: bool  # the child's age limit hides it: it would stay hidden once added


def waiting(space: Space, child: User) -> int:
    """How many games a child asks for and nobody answered."""
    return len(_ids(space, child))


def _ids(space: Space, child: User) -> list[str]:
    return [r.id for r in space.asked(child.name) if r.status == OPEN]


def to_decide(space: Space, parent: User, child: User) -> list[Asked]:
    """What the child asks for and nobody answered, the oldest first."""
    care = space.runtime.family.care(child)
    agreed = care.agreed if care is not None else {}
    out = []
    for r in sorted((r for r in space.asked(child.name) if r.status == OPEN), key=lambda r: r.created):
        ours = r.platform == "switch"
        hidden = ours and space.hides(parent, r.title_id)
        name = (space.name_for(parent, r.title_id) if ours else None) or (None if hidden else r.name) or r.title_id
        here = ours and not hidden and space.runtime.projection.title(r.title_id) is not None
        above = here and space.runtime.projection.hides(r.title_id, child.rating_cap)
        out.append(Asked(r.id, name, r.created, agreed.get(r.id, ""), above))
    return out


def child_of(space: Space, parent: User, name: str) -> User | None:
    """The account of this name, if this parent looks after it now."""
    user = space.accounts.user(name) if not parent.frozen else None
    held = (
        user is not None
        and space.runtime.family.looks_after(parent, user)
        and people.may_change(space.runtime, user, ROLE)
    )
    return user if held else None


def children(space: Space, parent: User) -> list[User]:
    """The accounts this one looks after, as they are now."""
    found = (child_of(space, parent, name) for name, _ in space.runtime.family.children(parent))
    return [user for user in found if user is not None]


def line(space: Space, child: User) -> dict[str, Any]:
    """What the list says of a child."""
    devices = space.accounts.devices(child.name)
    seen = [at for d in devices if (at := people.last_used(space.runtime, d)) is not None]
    return {
        "user": child,
        "age": child.rating_cap.age if child.rating_cap is not None else None,
        "online": [d.device for d in devices if not d.frozen and space.runtime.traffic.online(d.id)],
        "last": max(seen, default=None),
        "asked": waiting(space, child),
        "paused_child": space.runtime.family.paused_by(child),
    }


def sheet(space: Space, parent: User, child: User) -> dict[str, Any]:
    """The page of a child."""
    theirs, ours = parent.rating_cap, child.rating_cap
    held = "library" in child.scopes and "library" in parent.scopes
    mine = space.shelves.of(parent).titles if held else {}
    lines = [
        one
        for one in space.activity(child)
        if one.kind == "download" and not (one.title_id and space.hides(parent, one.title_id))
    ]
    care = space.runtime.family.care(child)
    return line(space, child) | {
        "devices": space.devices(child),
        "requests": to_decide(space, parent, child),
        "lines": lines[:LATEST],
        "kept": space.runtime.diary.on,
        "days": space.config.account_pages.activity_days,
        "hide_unrated": ours is not None and ours.unrated == "hide",
        "most_age": theirs.age if theirs is not None else None,
        "must_hide": theirs is not None and theirs.unrated == "hide",
        "sees": len(space.shelves.of(child).titles.keys() & mine.keys()) if held else None,
        "of": len(mine),
        "others": [name for name, _ in care.parents if name != parent.name] if care is not None else [],
    }


def limit(space: Space, parent: User, child: User, fields: dict[str, str]) -> None:
    """Sets the age limit of a child, never beyond the parent's own. Raises `Refused`."""
    if not fields.get("age", "").strip():
        raise Refused("age", "An age is a number from 1 to 99.")
    cap, wrong = presets.cap_from("", fields["age"], bool(fields.get("hide_unrated")))
    if wrong is not None or cap is None:
        raise Refused("age", wrong or "")
    kept = ratings.stricter(cap, parent.rating_cap)
    people.change_account(
        space.accounts,
        space.runtime,
        child,
        rating_cap=kept,
        role=ROLE,
        actor=parent.name,
        detail="their family set the age limit",
    )


def pause(space: Space, parent: User, child: User, on: bool) -> None:
    """Pauses a child's account, or lifts the pause a parent made. Raises `Refused`, `OSError`."""
    runtime, family = space.runtime, space.runtime.family
    if on:
        if not child.frozen:
            people.set_accounts_state(
                space.lantern, runtime, [child.name], "frozen", actor=parent.name, detail="paused by their family"
            )
            try:
                family.pause(child, parent.name)
            except OSError:  # nobody would know whose pause it is: they could not lift it
                people.set_accounts_state(space.lantern, runtime, [child.name], "active", actor=parent.name)
                raise
        return
    if child.frozen and not family.paused_by(child):
        raise Refused("frozen", "The person who runs the server froze this account: only they can thaw it.")
    people.set_accounts_state(
        space.lantern, runtime, [child.name], "active", actor=parent.name, detail="their family lifted the pause"
    )


def answer(space: Space, parent: User, child: User, fields: dict[str, str]) -> str:
    """Says yes or no to a game the child asks for; the word of what was done, empty when it waits no more."""
    ident, still = fields.get("id", ""), _ids(space, child)
    if ident not in still:
        return ""
    if fields.get("answer") == "no":
        word = " ".join(fields.get("reason", "").split())[: wishes.WORD]
        done = people.answer_requests(space.lantern, space.runtime, [ident], DECLINED, word, actor=parent.name)
        return "family_declined" if done else ""
    space.runtime.family.agree(child, ident, parent.name, still)
    return "family_agreed"


def readers(space: Space, user: User) -> dict[str, Any]:
    """What the page of who can read what speaks of: only what this server does for this account."""
    runtime, store = space.runtime, space.accounts.app_backups
    care = runtime.family.care(user) if runtime.family_on else None
    return {
        "parents": [name for name, _ in care.parents] if care is not None else [],
        "activity": runtime.diary.on,
        "requests": space.asks(user),
        "wishes": space.wants(user) or space.watches(user),
        "site_lists": space.accounts.lists is not None and bool(space.accounts.lists.of(user)),
        "sent": space.sends.on(user),
        "messages": runtime.messages is not None and "messages" in user.scopes,
        "saves": "saves" in user.scopes and runtime.saves is not None,
        "apps": store is not None and space.keeps(user),
        "telemetry": space.shares(user),
        "feeds": bool(space.feeds(user)),
        "mail": space.writes or (space.mail is not None and space.mail.mailbox(user) is not None),
    }


def mount(
    router: APIRouter,
    space: Space,
    *,
    authed: Callable[[Request], Awaitable[tuple[Signed | None, dict[str, str], Response | None]]],
    redirect: Callable[[str], Response],
) -> None:
    def offered() -> None:
        if not space.runtime.family_on:
            raise HTTPException(404)

    def theirs(who: Signed, name: str) -> User:
        """The child of this name; nothing tells an account that is not theirs from one that does not exist."""
        offered()
        child = child_of(space, who[1], name)
        if child is None:
            raise HTTPException(404)
        return child

    def page(request: Request, who: Signed, child: User, status: int = 200, **said: Any) -> Response:
        shown = sheet(space, who[1], child)
        return space.page(request, "child.html", who, status, active="family", longest=wishes.WORD, **shown, **said)

    @router.get("/family")
    async def family(request: Request) -> Response:
        """The accounts this one looks after."""
        who, _, refused = await authed(request)
        if who is None:
            return refused or redirect("/login")
        offered()
        rows = await asyncio.to_thread(lambda: [line(space, one) for one in children(space, who[1])])
        return space.page(request, "family.html", who, active="family", rows=rows)

    @router.get("/family/{name}")
    async def child_page(name: str, request: Request) -> Response:
        who, _, refused = await authed(request)
        if who is None:
            return refused or redirect("/login")
        return await asyncio.to_thread(page, request, who, theirs(who, name))

    @router.post("/family/{name}/{deed}")
    async def child_deed(name: str, deed: str, request: Request) -> Response:
        """The age limit, the pause, or an answer to a game the child asks for."""
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        child, on = theirs(who, name), fields.get("pause") == "on"

        def act() -> str:
            if deed == "limit":
                limit(space, who[1], child, fields)
                return "family_limit"
            if deed == "pause":
                pause(space, who[1], child, on)
                return "family_paused" if on else "family_resumed"
            return answer(space, who[1], child, fields)

        if deed not in ("limit", "pause", "answer"):
            raise HTTPException(404)
        try:
            done = await asyncio.to_thread(act)
        except Refused as error:
            t, status = space.admin.tr(request), 400 if error.code == "age" else 409
            typed = fields.get("age", "")[:4] if error.code == "age" else None
            return await asyncio.to_thread(page, request, who, child, status, error=t(error.text), typed=typed)
        except OSError as error:
            log.error("%s could not be written: %s", space.runtime.family.path.name, error)
            return await asyncio.to_thread(page, request, who, child, 503, error=space.admin.tr(request)(_NOT_KEPT))
        return redirect(f"/family/{child.name}?m={done}#content")

    @router.get("/privacy")
    async def privacy(request: Request) -> Response:
        """Who can read what of this account."""
        who, _, refused = await authed(request)
        if who is None:
            return refused or redirect("/login")
        return space.page(request, "privacy.html", who, active="privacy", **readers(space, who[1]))
