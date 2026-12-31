# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The mirrors over the API: how each does, and the gestures that say nothing new of where consoles are sent (a pause,
its end, new copies).

Never the address of one, and no way to accept one: that hands whole games over to a machine and sends consoles to it,
so a person does it on the page that shows the address (`admin/mirrors.py`).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Literal

from fastapi import Request
from lantern.server.http import ProblemError, not_found
from pydantic import BaseModel, Field

from lantern_bridge.api.answers import Listed
from lantern_bridge.api.routes import Document, Routes, stamp
from lantern_bridge.api.writing import actor_of

if TYPE_CHECKING:
    from lantern_bridge.mirrors import Mirror, Mirrors
    from lantern_bridge.runtime import Runtime

log = logging.getLogger("lantern_bridge.api")


class MirrorLine(BaseModel):
    id: str = Field(description="The console identity it came in with, among the devices of its account.")
    name: str
    account: str
    state: Literal["waiting", "moved", "on", "starting", "paused", "refused", "silent", "unreached", "wrong"] = Field(
        description="`on`: consoles are sent there. `starting`: it holds nothing yet, or was not reached yet. "
        "`waiting`: nobody accepted it. `moved`: it gives another address than the one accepted. `silent`: it says "
        "nothing any more. `unreached`: the bridge gets no file at its address. `wrong`: it gave something else than a "
        "file it says it holds, and stays out until somebody decides."
    )
    since: str | None = Field(default=None, description="When it stopped serving, for one that should.")
    heard: str | None = Field(default=None, description="When it last said how it does.")
    version: str | None = None
    load: Literal["low", "medium", "high"] | None = Field(default=None, description="How busy it says it is.")
    rate: int | None = Field(default=None, description="Bytes a second it sends now.")
    line: int | None = Field(default=None, description="Bytes a second its line can send, when somebody said it.")
    sending: int = Field(description="Files it is sending now.")
    consoles: int = Field(description="Consoles sent there in the last quarter of an hour.")
    copies: int = Field(description="Files it holds.")
    size: int = Field(description="Bytes of its copies.")
    room: int = Field(description="Bytes it keeps for copies.")
    passes: bool = Field(
        description="Whether a console that has a pass finds its games there while this bridge is down."
    )
    withdrawn_asked: str | None = Field(
        default=None, description="When it last asked which passes were withdrawn, since this bridge started."
    )
    networks: list[str] = Field(description="The named networks whose consoles take their games there, nowhere else.")


class LibraryCopies(BaseModel):
    """What the consoles would still find while this bridge is down."""

    games: int = Field(description="Games of the library, whatever their updates.")
    alone: int = Field(description="Those no mirror has: `/library/titles?state=unmirrored`.")
    size: int = Field(description="Bytes of these.")
    files: int = Field(description="Files of the library.")
    compressed: int = Field(description="Those in NSZ or XCZ, which a console that installed one cannot give.")


class MirrorList(Listed):
    items: list[MirrorLine]
    library: LibraryCopies | None = Field(default=None, description="Absent without a mirror.")


class OneMirror(Document, MirrorLine):
    """A mirror, and how it does."""


def _line(one: Mirror) -> dict[str, object]:
    state = {"quiet": "silent", "on": "on" if one.reached and one.held else "starting"}.get(one.standing, one.standing)
    spoke = not one.quiet and one.at is not None
    return {
        "id": one.device,
        "name": one.name,
        "account": one.account,
        "state": state,
        "since": stamp(one.since) if one.since is not None else None,
        "heard": stamp(one.at) if one.at is not None else None,
        "version": one.version or None,
        "load": one.load if spoke else None,
        "rate": one.rate if spoke else None,
        "line": one.most or None,
        "sending": one.sending if spoke else 0,
        "consoles": one.taking,
        "copies": len(one.held),
        "size": one.size,
        "room": one.room,
        "passes": one.takes_passes,
        "withdrawn_asked": stamp(one.asked_at) if one.asked_at is not None else None,
        "networks": list(one.places),
    }


def add_routes(routes: Routes, runtime: Runtime) -> None:
    """Every route of this file."""

    def known(ident: str) -> tuple[Mirrors, Mirror]:
        mirrors = runtime.mirrors
        one = next((m for m in mirrors.all() if m.device == ident), None) if mirrors is not None else None
        if mirrors is None or one is None:
            raise not_found("No such mirror.")
        return mirrors, one

    def done(request: Request, ident: str, state: str, among: tuple[str, ...], event: str) -> OneMirror:
        mirrors, one = known(ident)
        if one.state not in among or one.moved:
            raise ProblemError(409, "not_accepted", "Somebody has to accept this mirror on its page first.")
        try:
            if state == "again":
                mirrors.again(ident)
            elif one.state != state:
                mirrors.set(ident, state)
            else:
                return OneMirror.model_validate(_line(one))
        except OSError as error:
            log.error("the mirrors could not be written: %s", error)
            raise ProblemError(500, "not_done", "The mirrors cannot be written.") from None
        runtime.history.event(event, one.account, one.name, actor=actor_of(request))
        return OneMirror.model_validate(_line(one))

    @routes.add("GET", "/mirrors", "status.read", MirrorList)
    def list_mirrors() -> MirrorList:
        """The mirrors of this bridge, those that wait to be accepted first.

        Never their address: the pages show it to whoever accepts one.
        """
        found = runtime.mirrors.all() if runtime.mirrors is not None else []
        left = runtime.mirrors.coverage() if runtime.mirrors is not None and runtime.mirrors.any() else None
        return MirrorList(
            total=len(found),
            items=[MirrorLine.model_validate(_line(one)) for one in found],
            library=LibraryCopies(
                games=left.games, alone=len(left.alone), size=left.size, files=left.files, compressed=left.packed
            )
            if left is not None
            else None,
        )

    @routes.add("GET", "/mirrors/{mirror}", "status.read", OneMirror)
    def get_mirror(mirror: str) -> OneMirror:
        """One mirror, and how it does."""
        return OneMirror.model_validate(_line(known(mirror)[1]))

    @routes.add("POST", "/mirrors/{mirror}/pause", "mirrors.run", OneMirror)
    def pause_mirror(request: Request, mirror: str) -> OneMirror:
        """Sends no more console to a mirror. It keeps its copies up to date.

        The downloads it is giving go on. Already paused, nothing happens.
        """
        return done(request, mirror, "paused", ("on", "paused"), "mirror_paused")

    @routes.add("POST", "/mirrors/{mirror}/resume", "mirrors.run", OneMirror)
    def resume_mirror(request: Request, mirror: str) -> OneMirror:
        """Sends consoles again to a mirror that was paused.

        Never to one that nobody accepted, or whose address changed since: that is done on its page.
        """
        return done(request, mirror, "on", ("on", "paused"), "mirror_accepted")

    @routes.add("POST", "/mirrors/{mirror}/copy-again", "mirrors.run", OneMirror, heavy=True)
    def copy_mirror_again(request: Request, mirror: str) -> OneMirror:
        """Has a mirror erase its copies and take them again.

        The bridge gives the games itself meanwhile. It is also how one that gave something wrong is taken back.
        """
        return done(request, mirror, "again", ("on", "paused"), "mirror_emptied")
