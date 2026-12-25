# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The page of the standby: where this bridge leaves its sealed copies, the bridges that leave theirs here, and what a
person decides the day one of them is gone (`lantern_bridge.standby`,
`lantern_bridge.deposits`, `lantern_bridge.standin`).

Nothing here happens by itself: a place is taken, and given back, by somebody who holds the recovery key. While this
bridge is closed, this is the only page of the administration that opens.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from fastapi import APIRouter, Request
from fastapi.responses import Response
from lantern.server.http import ProblemError

from lantern_bridge import nearby, standby, standin
from lantern_bridge.backup import BackupError
from lantern_bridge.config import COPIES, Config, ConfigError, LanternSource

if TYPE_CHECKING:
    from lantern_bridge.admin import Admin
    from lantern_bridge.admin.auth import Session
    from lantern_bridge.deposits import Deposit
    from lantern_bridge.standin import StandIn

log = logging.getLogger("lantern_bridge.admin")

CHANGED = "This changed since the page was drawn: look at it again."
NOT_WRITTEN = "This could not be saved: the disk of the server does not take it."
NOT_BACK = "This could not be taken back: something of the same name is here now, or it is gone."

#: What each gesture makes of a bridge that leaves its copies here (None: forgotten), the word of the journal, and what
#: the page says then.
_DEEDS: dict[str, tuple[str | None, str, str]] = {
    "accept": ("on", "copies_accepted", "copies_on"),
    "refuse": ("refused", "copies_refused", "copies_refused"),
    "forget": (None, "copies_forgotten", "copies_forgotten"),
}
#: The same for a bridge that runs here in the place of another.
_RUNS: dict[str, tuple[str | None, str, str]] = {
    "start": ("on", "stand_in_started", "stand_in_on"),
    "stop": ("stopped", "stand_in_stopped", "stand_in_off"),
    "erase": (None, "stand_in_erased", "stand_in_gone"),
}
DONE = {
    "copies_on": "Accepted: its first copy comes in a moment.",
    "copies_refused": "Refused: its copies are erased.",
    "copies_forgotten": "Forgotten. If that bridge still asks, it waits here again.",
    "copies_left": "Saved. Somebody now accepts the copies over there.",
    "copies_kept": "Saved. No copy leaves for that bridge any more; those it has stay there.",
    "stood_in": "It starts here. Now send its address to this machine, as said below.",
    "stand_in_on": "It starts again.",
    "stand_in_off": "It is stopped. What it holds stays here.",
    "stand_in_gone": "Erased from this machine.",
    "coming_back": "Asked: the other machine closes and makes a last copy.",
    "not_back": "This bridge stays closed. The other machine opens again.",
    "opened": "This bridge opens again, as it was.",
    "stray_back": "Taken back.",
    "stray_left": "Left aside.",
}

#: What went wrong, as the page says it.
WHY = {
    standby.NO_KEY: "There is no recovery key yet: a copy cannot be sealed without one.",
    standby.WRONG_KEY: standin.WRONG_KEY,
    standby.OTHER_BRIDGE: "This copy is the one of another bridge.",
    standby.GONE: "The bridge that holds the copies is no longer among the sources.",
    standby.FULL: "The disk over there is full: the copy did not fit.",
    standby.DAMAGED: "The copy arrived damaged. It is tried again by itself.",
}


@dataclass(frozen=True, slots=True)
class Scene:
    """The drawing on top: the two machines, which one gives the games, and whether copies cross the bridge."""

    left: str
    right: str
    left_lit: bool = True
    right_lit: bool = False
    crossing: str = ""  # `right`, `left`, or empty: nothing crosses


@dataclass(frozen=True, slots=True)
class Holding:
    """A bridge that leaves its copies here, with what runs in its place."""

    deposit: Deposit
    latest: float | None
    size: int
    run: StandIn | None


def routes(
    router: APIRouter,
    admin: Admin,
    *,
    authed: Callable[[Request], Awaitable[tuple[Session | None, dict[str, str], Response | None]]],
    redirect: Callable[[str, Request], Response],
    done: dict[str, str],
    why: Callable[[str, Callable[..., str]], str],
) -> None:
    def holdings() -> list[Holding]:
        deposits, runs = admin.runtime.deposits, admin.runtime.standins
        found = []
        for one in deposits.all() if deposits is not None else []:
            left = deposits.left(one) if deposits is not None else []
            copies = [c for c in left if c.kind == "copy"]
            run = runs.get(one.device) if runs is not None else None
            found.append(Holding(one, copies[0].at if copies else None, sum(c.size for c in left), run))
        return found

    def scene(held: list[Holding]) -> Scene:
        """The one thing the page has to say first."""
        name, mine = admin.config.name, admin.runtime.standby
        if mine is not None and (closed := mine.closed) is not None:
            leaving = closed.get("why") == standby.LEAVING
            other = str(closed.get("name") or "")
            return Scene(name, other, False, not leaving, "left" if mine.coming is not None or leaving else "")
        for one in held:
            if one.run is not None and one.run.state == "on":
                return Scene(one.deposit.name, name, False, True, "left" if one.deposit.coming else "")
        for place in mine.places.values() if mine is not None else ():
            return Scene(name, place.name or place.source, True, False, "right" if place.state == "on" else "")
        for one in held:
            if one.deposit.state == "on":
                return Scene(one.deposit.name, name, True, False, "right")
        return Scene(name, "")

    def said_of(error: str, t: Callable[..., str]) -> str:
        return t(WHY[error]) if error in WHY else why(error, t) or error

    def view(request: Request, session: Session | None, status: int = 200, error: str = "") -> Response:
        t, runtime = admin.tr(request), admin.runtime
        said = done.get(request.query_params.get("m", ""))
        mine, deposits, runs = runtime.standby, runtime.deposits, runtime.standins
        held = holdings()
        coming = mine.coming if mine is not None else None
        closed = mine.closed if mine is not None else None
        failed = (mine.failed if mine is not None else "") or str((closed or {}).get("failed") or "")
        source = str((closed or {}).get("source") or "")
        locked = [x for x in (mine, deposits, runs) if x is not None and x.locked is not None]
        return admin.page(
            request,
            "_standby.html" if request.query_params.get("fragment") else "standby.html",
            session,
            status=status,
            active="standby",
            scene=scene(held),
            closed=closed,
            holder=mine.places.get(source) if mine is not None else None,
            coming=coming,
            weary=coming is not None and not coming.anyway and time.monotonic() - coming.since > standby.PATIENCE,
            failed=said_of(failed, t) if failed else "",
            places=[
                {"at": x, "plan": x.copies, "now": mine.places.get(x.id) if mine is not None else None}
                for x in runtime.config.sources
                if isinstance(x, LanternSource)
            ],
            said_of=lambda word: said_of(word, t),
            asking=[h for h in held if h.deposit.state == "waiting"],
            held=[h for h in held if h.deposit.state != "waiting"],
            strays=[{**s, "at": standby._time(s.get("created"))} for s in (mine.strays if mine is not None else [])],
            key=runtime.config.backup.key is not None,
            stands_for=nearby.HOST,
            locked=bool(locked),
            machine=request.url.hostname or "localhost",
            message=t(said) if said else None,
            error=t(error) if error else None,
        )

    async def again(request: Request, session: Session, status: int, error: str) -> Response:
        return await asyncio.to_thread(view, request, session, status, error)

    @router.get("/standby")
    async def page(request: Request) -> Response:
        """Where the copies of this bridge are, whose copies are here, and who gives the games."""
        session, _, refused = await authed(request)
        return refused if refused is not None else await asyncio.to_thread(view, request, session)

    # -- the copies this bridge leaves -------------------------------------------------------------------------------

    @router.post("/standby/leave/{sid}")
    async def leave(sid: str, request: Request) -> Response:
        """Leaves sealed copies at a bridge this one reads, with the apps' backups or without; or no longer does."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        chosen = fields.get("copies", "")
        if chosen not in ("", *COPIES):
            return await again(request, session, 400, CHANGED)

        def edit(config: Config) -> str | None:
            for n, source in enumerate(config.sources):
                if source.id == sid and isinstance(source, LanternSource):
                    config.sources[n] = replace(source, copies=chosen or None)
                    return None
            return CHANGED

        try:
            await admin.change(edit, session, "copies left at another bridge")
        except (ConfigError, OSError) as error:
            return await again(request, session, 400, CHANGED if isinstance(error, ConfigError) else NOT_WRITTEN)
        return redirect(f"/standby?m={'copies_left' if chosen else 'copies_kept'}", request)

    # -- the copies left here ----------------------------------------------------------------------------------------

    @router.post("/standby/held/{device}/{deed}")
    async def decide(device: str, deed: str, request: Request) -> Response:
        """Accepts the copies of a bridge, refuses them or forgets it: both erase what it left."""
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        deposits, runs = admin.runtime.deposits, admin.runtime.standins
        run = runs.get(device) if runs is not None else None
        if deposits is None or deed not in _DEEDS or (run is not None and run.state == "on" and deed != "accept"):
            return await again(request, session, 409, CHANGED)
        state, kind, said = _DEEDS[deed]
        try:
            if state is None:
                one = await asyncio.to_thread(deposits.remove, device)
            else:
                one = await asyncio.to_thread(deposits.set, device, state)
        except OSError as error:
            log.error("what is known of the copies left here could not be written: %s", error)
            return await again(request, session, 500, NOT_WRITTEN)
        if one is None:
            return await again(request, session, 404, CHANGED)
        admin.runtime.history.event(kind, one.account, one.name, actor=session.name)
        return redirect(f"/standby?m={said}", request)

    def form(
        request: Request, session: Session, one: Holding, *, status: int = 200, error: str = "", typed: str = ""
    ) -> Response:
        runs = admin.runtime.standins
        return admin.page(
            request,
            "standby_take.html",
            session,
            status=status,
            active="standby",
            one=one,
            port=typed or str(runs.proposed() if runs is not None else standin.PORT),
            there=error == standin.STILL_THERE or not one.deposit.quiet,
            error=admin.tr(request)(error) if error else None,
        )

    def waiting_for(device: str) -> Holding | None:
        """The bridge whose place can be taken here."""
        one = next((h for h in holdings() if h.deposit.device == device), None)
        return one if one is not None and one.latest is not None and (not one.run or one.run.state == "back") else None

    @router.get("/standby/take/{device}")
    async def take_form(device: str, request: Request) -> Response:
        """What it takes to start the bridge of somebody on this machine."""
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        one = await asyncio.to_thread(waiting_for, device)
        if one is None:
            return await again(request, session, 404, CHANGED)
        return await asyncio.to_thread(form, request, session, one)

    @router.post("/standby/take/{device}")
    async def take(device: str, request: Request) -> Response:
        """Starts the bridge that left its copies here, with its recovery key."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        one, runs = await asyncio.to_thread(waiting_for, device), admin.runtime.standins
        if one is None or runs is None:
            return await again(request, session, 404, CHANGED)
        typed = fields.get("port", "").strip()
        port = int(typed) if typed.isascii() and typed.isdigit() and len(typed) < 6 else 0
        insist = fields.get("insist") == "on"
        try:
            run = await asyncio.to_thread(runs.take, device, fields.get("key", ""), port, insist=insist)
        except (standin.Refused, BackupError) as error:
            return await asyncio.to_thread(form, request, session, one, status=400, error=str(error), typed=typed)
        except OSError as error:
            log.error("the place of %s could not be taken: %s", one.deposit.name, error)
            return await asyncio.to_thread(form, request, session, one, status=500, error=NOT_WRITTEN, typed=typed)
        admin.runtime.history.event("stood_in", one.deposit.account, run.name, actor=session.name)
        return redirect("/standby?m=stood_in", request)

    @router.post("/standby/run/{device}/{deed}")
    async def run(device: str, deed: str, request: Request) -> Response:
        """Starts, stops or erases the bridge that runs here in the place of another."""
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        runs = admin.runtime.standins
        if runs is None or deed not in _RUNS:
            return await again(request, session, 404, CHANGED)
        state, kind, said = _RUNS[deed]
        try:
            if state is None:
                one = await asyncio.to_thread(runs.remove, device)
            else:
                one = await asyncio.to_thread(runs.set, device, state)
        except OSError as error:
            log.error("the bridges that stand in for others could not be written: %s", error)
            return await again(request, session, 500, NOT_WRITTEN)
        if one is None:
            return await again(request, session, 409, CHANGED)
        admin.runtime.history.event(kind, "", one.name, actor=session.name)
        return redirect(f"/standby?m={said}", request)

    # -- a bridge that was replaced ----------------------------------------------------------------------------------

    @router.post("/standby/back")
    async def back(request: Request) -> Response:
        """Asks for the place back, with the recovery key."""
        session, fields, refused = await authed(request)
        mine = admin.runtime.standby
        if refused is not None or session is None or mine is None:
            return refused or redirect("/login", request)
        why_not = await asyncio.to_thread(mine.come_back, fields.get("key", ""))
        if why_not is not None:
            return await again(request, session, 400, WHY[why_not])
        admin.runtime.history.event("asked_back", actor=session.name)
        return redirect("/standby?m=coming_back", request)

    @router.post("/standby/back/latest")
    async def latest(request: Request) -> Response:
        """Does not wait for a last copy: the latest will do."""
        session, _, refused = await authed(request)
        mine = admin.runtime.standby
        if refused is not None or session is None or mine is None:
            return refused or redirect("/login", request)
        mine.take_latest()
        return redirect("/standby", request)

    @router.post("/standby/back/stop")
    async def stop(request: Request) -> Response:
        """Gives up coming back: the other one opens again."""
        session, _, refused = await authed(request)
        mine = admin.runtime.standby
        if refused is not None or session is None or mine is None:
            return refused or redirect("/login", request)
        mine.give_up()
        return redirect("/standby?m=not_back", request)

    @router.post("/standby/open")
    async def open_anyway(request: Request) -> Response:
        """Opens this bridge as it is, whatever the other one did since."""
        session, _, refused = await authed(request)
        mine = admin.runtime.standby
        if refused is not None or session is None or mine is None:
            return refused or redirect("/login", request)
        if mine.closed is None:
            return redirect("/standby", request)
        try:
            await asyncio.to_thread(mine.open_anyway)
        except OSError as error:
            log.error("%s", error)
            return await again(request, session, 500, NOT_WRITTEN)
        admin.runtime.history.event("opened_anyway", actor=session.name)
        return redirect("/standby?m=opened", request)

    # -- what was made here meanwhile --------------------------------------------------------------------------------

    @router.post("/standby/strays")
    async def strays(request: Request) -> Response:
        """Takes back something the other bridge never had, or leaves it aside."""
        session, fields, refused = await authed(request)
        mine = admin.runtime.standby
        if refused is not None or session is None or mine is None:
            return refused or redirect("/login", request)
        ident = fields.get("id", "")
        one = next((s for s in mine.strays if s.get("id") == ident), None)
        if fields.get("deed") == "all":
            await asyncio.to_thread(mine.drop_stray)
            return redirect("/standby?m=stray_left", request)
        if one is None:
            return await again(request, session, 404, CHANGED)
        if fields.get("deed") != "take":
            await asyncio.to_thread(mine.drop_stray, ident)
            return redirect("/standby?m=stray_left", request)
        try:
            await asyncio.to_thread(mine.take_stray, ident)
        except (OSError, sqlite3.Error, ProblemError, ValueError) as error:
            log.warning("something of before could not be taken back: %s", error)
            return await again(request, session, 409, NOT_BACK)
        user = str(one["name"] if one["kind"] == "account" else one["user"])
        admin.runtime.history.event("stray_taken", user, str(one["name"]), actor=session.name)
        return redirect("/standby?m=stray_back", request)
