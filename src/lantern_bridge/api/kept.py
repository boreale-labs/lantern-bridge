# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the API says and does of the kept games: the room they take, why each is here, which are pinned (keeping.py).

A pin made here is the page's own (actions.py), with the same line in the journal. None is open to a member's token.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from fastapi import Request
from lantern.server.http import bad_request, not_found
from pydantic import BaseModel, Field

from lantern_bridge import actions
from lantern_bridge.api.answers import Listed, Queued
from lantern_bridge.api.door import Caller
from lantern_bridge.api.reading import Cursor, Reader, Size, within
from lantern_bridge.api.rights import ACCOUNTS, BOTH, SOURCES
from lantern_bridge.api.routes import Document, Routes, stamp
from lantern_bridge.api.writing import actor_of, refusals
from lantern_bridge.config import FolderSource

if TYPE_CHECKING:
    from lantern.server.paging import SortKey

    from lantern_bridge.keeping import Row

_WHY = {"seen": "before"}


class Cache(Document):
    """The games of the shops and of the slow folders that are kept on the bridge's own disk."""

    enabled: bool = Field(description="Whether they are kept. Everything else is 0 when they are not.")
    problem: str | None = Field(
        default=None,
        description="Why nothing new can be kept: `unwritable`, `full`, or `newer` when a newer version of the bridge "
        "left its games there.",
    )
    games: int = Field(default=0, description="Files that are here whole.")
    parts: int = Field(default=0, description="Files that are here in part.")
    held: int = Field(default=0, description="The bytes they take.")
    room: int = Field(default=0, description="The most they may take now.")
    sent: int = Field(default=0, description="Bytes of them sent to the consoles since the bridge started.")
    read: int = Field(default=0, description="Bytes read at the shops and in the slow folders for that.")
    early: int = Field(default=0, description="Of `read`, what was read before anybody asked.")
    again: int = Field(default=0, description="Of `read`, what had been here a while ago and had made room for others.")
    dropped: int = Field(default=0, description="Files that made room for others since the bridge started.")
    waiting: int = Field(default=0, description="Files to read ahead that are not here whole yet.")
    no_room: int = Field(default=0, description="Files to read ahead that there is no room for.")
    filling: bool = Field(default=False, description="Whether one is being read ahead now.")
    open: bool = Field(default=False, description="Whether the hours of the settings allow it now.")


class KeptLine(BaseModel):
    sha256: str | None = Field(
        default=None, description="Absent for a pinned game that no shop and no slow folder has now."
    )
    title_id: str | None = Field(
        default=None, description="Absent for a file that left the library: it goes within a day."
    )
    name: str | None = None
    type: str | None = Field(default=None, description="`base`, `update` or `dlc`.")
    version: str | None = None
    source: str | None = None
    why: Literal["pinned", "update", "asked", "before"] = Field(
        description="Why it is here, or is to be: somebody pinned the game, it is a new update many consoles should "
        "ask for, consoles asked for it lately, or did a while ago (it makes room first)."
    )
    state: Literal["whole", "part", "reading", "waiting", "no_room", "local"] = Field(
        description="`reading`: ahead of any console. `waiting`: not here yet. `local`: a pinned game that needs no "
        "copy, since no shop and no slow folder has it now."
    )
    size: int
    held: int = Field(description="The bytes of it that are here.")
    wanted: int = Field(description="The consoles that asked for it lately, or should ask for it.")
    taken: str | None = Field(default=None, description="When a console last took some of it.")


class KeptList(Listed):
    items: list[KeptLine]


class Pin(Document):
    """Whether a game always stays here."""

    title_id: str
    pinned: bool


def _line(row: Row) -> KeptLine:
    kept = row.kept
    wanted = kept.asked if row.why == "pinned" else max(kept.asked, kept.worth)
    return KeptLine(
        sha256=kept.sha256 or None,
        title_id=row.title_id or None,
        name=row.name or None,
        type=row.type or None,
        version=row.version or None,
        source=row.source or None,
        why=_WHY.get(row.why, row.why),  # type: ignore[arg-type]
        state=row.state,  # type: ignore[arg-type]
        size=kept.size,
        held=kept.held,
        wanted=round(wanted),
        taken=stamp(kept.used) if kept.used and kept.asked else None,
    )


def _place(line: KeptLine) -> SortKey:
    return (line.name or "").lower(), line.title_id or "", line.sha256 or ""


def add_routes(routes: Routes, reader: Reader) -> None:
    """Every route of this file."""
    runtime = reader.runtime

    @routes.add("GET", "/cache", "status.read", Cache)
    def get_cache() -> Cache:
        """What the bridge keeps of its shops and its slow folders.

        The room it takes, what it spared them, and what is still to be read ahead.
        """
        if runtime.cache is None or not (now := runtime.cache.standing()).on:
            return Cache(enabled=False)
        return Cache(
            enabled=True,
            problem=now.trouble or None,
            games=now.games,
            parts=now.parts,
            held=now.held,
            room=now.room,
            sent=now.sent,
            read=now.read,
            early=now.early,
            again=now.again,
            dropped=now.dropped,
            waiting=now.waiting,
            no_room=now.no_room,
            filling=now.filling,
            open=now.open,
        )

    @routes.add("GET", "/cache/files", "library.read", KeptList, keeps=(SOURCES,))
    def list_kept(request: Request, cursor: Cursor = None, page_size: Size = None) -> KeptList:
        """The files that are kept or are to be, by name, and why."""
        rows = (row for row in runtime.keeper.rows() if within(request, row.source or ""))
        lines = sorted((_line(row) for row in rows), key=_place)
        items, said = reader.cut(request, lines, _place, cursor, page_size)
        return KeptList(items=items, **said)

    @routes.add("PUT", "/cache/pins/{title_id}", "library.pin", Pin, keeps=BOTH)
    def pin_title(request: Request, title_id: str) -> Pin:
        """Pins a game: it always stays here.

        Its game, its newest update and its add-ons are read ahead, in the hours of the settings, and never make room
        for others. Only a game that a shop or a slow folder has can be pinned (404). Pinned again, nothing changes.
        """
        return _pin(request, title_id, True)

    @routes.add("DELETE", "/cache/pins/{title_id}", "library.pin", Pin, keeps=BOTH)
    def unpin_title(request: Request, title_id: str) -> Pin:
        """Unpins a game.

        What is here of it stays while consoles ask for it. A game that is not pinned is left as it is.
        """
        return _pin(request, title_id, False)

    def _pin(request: Request, title_id: str, on: bool) -> Pin:
        ident = title_id.upper()
        if len(ident) != 16 or not set(ident) <= set("0123456789ABCDEF"):
            raise bad_request("A title id is 16 hexadecimal digits.")
        caller: Caller = request.state.caller
        if caller.sources is not None:  # only a game that one of its own sources has to keep
            title = reader.library(request).catalog.titles.get(ident)
            slow = {s.id for s in runtime.config.sources if isinstance(s, FolderSource) and s.slow}
            if title is None or not any(f.source in runtime.shops or f.source in slow for f in title.files):
                raise not_found("No such game in a shop or a slow folder.")
        with refusals():
            actions.pin(runtime, ident, on, actor=actor_of(request))
        return Pin(title_id=ident, pinned=on)

    @routes.add("POST", "/cache/read", "sources.scan", Queued, status=202, keeps=(ACCOUNTS,))
    def read_ahead(request: Request) -> Queued:
        """Reads what is missing now.

        The pinned games and the new updates that are not here yet, without waiting for the hours of the settings.
        Asked for again within ten seconds, it is the same reading.
        """
        actions.fill(runtime, actor=actor_of(request))
        return Queued()
