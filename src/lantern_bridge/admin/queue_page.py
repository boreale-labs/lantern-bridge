# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The page of the waiting line (`lantern_bridge.line`): who downloads, who waits, and what an operator does of a place;
and what of it is on the pages of an account, of a console and of the settings.

It moves by itself, for thousands of consoles perhaps: the games are only looked up for the lines that are shown, or
when the search asks for one.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

from lantern_bridge import people
from lantern_bridge.actions import Refused
from lantern_bridge.admin.listing import arrange
from lantern_bridge.config import MBPS, QueuePlan

if TYPE_CHECKING:
    from lantern_bridge.admin import Admin
    from lantern_bridge.admin.auth import Session
    from lantern_bridge.line import Kind, Line, Rank, Row

PATH = "/admin/activity/queue"
#: The turns the page names: the page of the network has every console.
SHOWN = 8
#: The games it names for one console.
NAMED = 2
#: From how many paired consoles on it is worth saying who goes first.
MANY = 4

DONE = {
    "queue_pass": "It has a fast pass: it goes before the others, this time.",
    "queue_first": "It is the next one",
    "queue_last": "It goes after those who wait now.",
    "queue_remove": "Its place is taken away. If it still wants its game, it has a new one after the others.",
    "queue_rank": "Saved: it counts from now on.",
}
FAILED = {"queue_gone": people.NO_PLACE, "queue_late": people.NO_MOVE, "queue_not_done": people.NOT_WRITTEN}
_FAILURES = {"gone": "queue_gone", "conflict": "queue_late", "not_done": "queue_not_done"}
_DEEDS = ("pass", "first", "last", "remove")
_RANKS: dict[str, Rank | None] = {"fast": "fast", "last": "last", "usual": None}


@dataclass(frozen=True, slots=True)
class Console:
    """A line of the page. `always`: an operator had it, or its account, go first or last whatever happens."""

    row: Row
    name: str
    account: str
    always: str
    games: tuple[str, ...] = ()
    others: int = 0  # games that are not named

    @property
    def done(self) -> float | None:
        """The part it has of what it asked for, from 0 to 1."""
        return 1 - self.row.left / self.row.size if self.row.size else None

    @property
    def ends(self) -> float | None:
        """In how many seconds it has it all, at its speed of now."""
        return self.row.left / self.row.rate if self.row.rate and self.row.left else None

    @property
    def away(self) -> bool:
        return self.row.kept is not None

    @property
    def pushable(self) -> bool:
        """Whether a fast pass would change something."""
        return self.row.state == "waiting" and self.row.rank != "fast" and self.row.here and not self.row.linked


def games(admin: Admin, files: Sequence[str]) -> list[str]:
    """The names of what these files are part of, the last one asked for first."""
    titles, found = admin.runtime.browser.catalog().titles, []
    for sha256 in files:
        title = titles.get(admin.runtime.projection.title_behind(sha256) or "")
        if title is not None and title.name and title.name not in found:
            found.append(title.name)
    return found


def _named(admin: Admin, one: Console) -> Console:
    known = games(admin, one.row.files)
    return Console(one.row, one.name, one.account, one.always, tuple(known[:NAMED]), max(0, len(known) - NAMED))


def everyone(admin: Admin, line: Line) -> list[Console]:
    accounts = admin.lantern.accounts
    rows, ranks = line.rows(), line.ranks()
    known = {d.id: d for d in accounts.devices()} if rows and accounts is not None else {}
    return [
        Console(
            row,
            known[row.device].device if row.device in known else "",
            row.user,
            ranks.get(("console", row.device)) or ranks.get(("account", row.user)) or "",
        )
        for row in rows
    ]


def ranked(admin: Admin, line: Line) -> list[tuple[str, str, str, str, str]]:
    """Who always goes first or last: kind, name or id, what to call it, its account, rank."""
    accounts = admin.lantern.accounts
    known = {d.id: d for d in accounts.devices()} if accounts is not None else {}
    return [
        (kind, name, *((known[name].device, known[name].user) if name in known else (name, "")), rank)
        for (kind, name), rank in line.ranks().items()
    ]


def looked(admin: Admin, line: Line, asked: Mapping[str, str], t: Callable[..., str]) -> dict[str, Any]:
    """What the page shows (from a thread: the order is worked out, and the consoles are read)."""
    now, all_of_them = line.view(), everyone(admin, line)
    having = [one for one in all_of_them if one.row.state == "turn"]
    waiting = [one for one in all_of_them if one.row.state == "waiting"]
    q = asked.get("q", "").strip()
    words = {id(one): " ".join(games(admin, one.row.files)) for one in waiting} if q else {}
    shown = arrange(
        waiting,
        asked,
        PATH,
        {},
        text=lambda one: f"{one.name} {one.account} {words.get(id(one), '')}",
        kinds=(
            ("fast", t("Before the others"), lambda one: one.row.rank == "fast"),
            ("last", t("After the others"), lambda one: one.row.rank == "last"),
            ("away", t("Not there"), lambda one: one.away),
        ),
        per_page=25,
        anchor="waiting",
    )
    return {
        "line": now,
        "rate": line.rate,
        "having": [_named(admin, one) for one in having[:SHOWN]],
        "more": max(0, len(having) - SHOWN),
        "list": shown,
        "waiting": [_named(admin, one) for one in shown.rows],
        "ranks": ranked(admin, line),
        "at_once": line.at_once(line.plan),
        "tells": line.plan.tell_place,
        "keep": line.plan.keep_minutes * 60,
    }


def given(admin: Admin, plan: QueuePlan) -> dict[str, Any]:
    """What these settings give on this server, for their page."""
    line, accounts = admin.runtime.line, admin.lantern.accounts
    return {
        "at_once": line.at_once(plan) if line is not None else None,
        "capacity": line.capacity if line is not None else 0,
        "least": plan.least_mbps * MBPS,
        "paired": len(accounts.devices()) if accounts is not None else 0,
    }


def rank_of(admin: Admin, kind: Kind, name: str) -> str | None:
    """The rank an operator gave, `usual` without one; None when it is not worth a word: nobody waits here."""
    line, accounts = admin.runtime.line, admin.lantern.accounts
    if line is None or accounts is None or not line.on:
        return None
    if not line.matters and len(accounts.devices()) < MANY:
        return None
    return line.ranks().get((kind, name), "usual")


def routes(
    router: APIRouter,
    admin: Admin,
    *,
    authed: Callable[[Request], Awaitable[tuple[Session | None, dict[str, str], Response | None]]],
    redirect: Callable[..., Response],
    back: Callable[[dict[str, str], str, str], Response],
) -> None:
    @router.get("/activity/queue")
    async def queue(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        line, t, said = admin.runtime.line, admin.tr(request), request.query_params.get("m", "")
        if line is None:
            raise HTTPException(404)
        return admin.page(
            request,
            "_queue.html" if request.query_params.get("fragment") else "queue.html",
            session,
            active="queue",
            **await run_in_threadpool(looked, admin, line, request.query_params, t),
            message=t(DONE[said]) if said in DONE else None,
            error=t(FAILED[said]) if said in FAILED else None,
        )

    @router.post("/activity/queue")
    async def queue_deed(request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        accounts, deed = admin.lantern.accounts, fields.get("do", "")
        if accounts is None or deed not in _DEEDS:
            return back(fields, PATH, "")
        try:
            await run_in_threadpool(
                people.change_place, admin.runtime, accounts, fields.get("place", ""), deed, actor=session.name
            )
        except Refused as error:
            return back(fields, PATH, _FAILURES[error.code])
        return back(fields, PATH, f"queue_{deed}")

    async def ranked_as(request: Request, kind: Literal["account", "console"], name: str, page: str) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        accounts, rank = admin.lantern.accounts, fields.get("rank", "")
        if accounts is None or rank not in _RANKS:
            return redirect(page, request)
        said = "queue_rank"
        try:
            await run_in_threadpool(
                people.rank_in_line, admin.runtime, accounts, kind, name, _RANKS[rank], actor=session.name
            )
        except Refused as error:
            said = _FAILURES[error.code]
        if fields.get("back") == "queue":
            return back({}, PATH, said)
        return redirect(f"{page}?m={said}", request)

    @router.post("/accounts/{account}/queue")
    async def account_rank(account: str, request: Request) -> Response:
        return await ranked_as(request, "account", account, f"/accounts/{account}/access")

    @router.post("/devices/{device_id}/queue")
    async def device_rank(device_id: str, request: Request) -> Response:
        return await ranked_as(request, "console", device_id, f"/devices/{device_id}/access")
