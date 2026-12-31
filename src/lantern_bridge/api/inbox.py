# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The arrival folder through the API: what waits in it, what was filed or set aside and why, and a filing undone.

The files are told by their names only, never by where they are: no path leaves the bridge. None of this is open to a
member's token.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Literal, cast

from fastapi import Request
from lantern.server.http import ProblemError, not_found
from pydantic import BaseModel, Field

from lantern_bridge import inbox
from lantern_bridge.api.answers import Listed
from lantern_bridge.api.reading import Cursor, Reader, Size
from lantern_bridge.api.routes import Document, Routes, stamp
from lantern_bridge.api.writing import actor_of

#: The moves of the journal a list goes back to.
MOST_MOVES = 1000
#: The names of the files that wait, at most: `waiting` counts them all.
MOST_WAITING = 100

State = Literal["pending", "done", "undoing", "undone", "returning", "returned", "failed"]


class ArrivalMove(BaseModel):
    number: int = Field(description="What `POST /library/inbox/{number}/undo` takes.")
    at: str
    kind: Literal["filed", "aside"]
    state: State
    why: str | None = Field(
        default=None,
        description="Why it was set aside: `not_a_package`, `incomplete`, `damaged`, `unknown`, `duplicate`, "
        "`same_version` or `name_taken`; `undone` for a filing taken back. More may come.",
    )
    checked: str | None = Field(
        default=None, description="How far the content was looked at: `content` or `structure`."
    )
    title_id: str | None = Field(default=None, description="The game, when it is known.")
    files: list[str] = Field(description="The names of the files.")


class Arrivals(Listed):
    """The arrival folder, and what was done with what came in it, the last first."""

    problem: str | None = Field(default=None, description="Why nothing moves; absent when all is well.")
    waiting: int = Field(description="Files, or packages in parts, that are in it and not filed yet.")
    waiting_files: list[str] = Field(description=f"Their names, {MOST_WAITING} at most.")
    items: list[ArrivalMove]


class Undone(Document):
    """A filing taken back: its files are now with what is set aside."""

    move: ArrivalMove


def _move(line: inbox.Filed) -> ArrivalMove:
    why = line.reason or ("undone" if line.state == "undone" else "")
    return ArrivalMove(
        number=line.id,
        at=stamp(line.at),
        kind="filed" if line.kind == "filed" else "aside",
        state=cast("State", line.state),
        why=why or None,
        checked=line.checked or None,
        title_id=line.title_id or None,
        files=[PurePosixPath(where).name for where, _ in line.files],
    )


def add_routes(routes: Routes, reader: Reader) -> None:
    runtime = reader.runtime

    def engine() -> inbox.Inbox:
        if runtime.inbox is None:
            raise ProblemError(409, "turned_off", "There is no arrival folder.")
        return runtime.inbox

    @routes.add("GET", "/library/inbox", "inbox.read", Arrivals)
    def list_arrivals_folder(request: Request, cursor: Cursor = None, page_size: Size = None) -> Arrivals:
        """The arrival folder: what waits, what was filed and what was set aside.

        The last 1000 moves at most.
        """
        arrivals = engine()
        problem = arrivals.check()
        waiting = [] if problem else inbox.units(arrivals.plan.path)
        journal = inbox.Journal(arrivals.state / inbox.JOURNAL, write=False)
        try:
            if journal.newer:
                problem = "the journal is of a newer version: nothing is moved"
            moves = journal.lines(MOST_MOVES)
        finally:
            journal.close()
        items, said = reader.cut(request, moves, lambda line: (-line.id,), cursor, page_size)
        return Arrivals(
            problem=problem or None,
            waiting=len(waiting),
            waiting_files=[PurePosixPath(unit.key).name for unit in waiting[:MOST_WAITING]],
            items=[_move(line) for line in items],
            **said,
        )

    @routes.add("POST", "/library/inbox/{number}/undo", "inbox.undo", Undone, heavy=True)
    def undo_arrival(request: Request, number: int) -> Undone:
        """Takes a filing back.

        The files leave the library for the folder of what is set aside. Refused (409) when that cannot be done safely:
        another tool moved the file, it changed since, or files are being moved. A request this game closed, and what
        was told of it, stay as they are.
        """
        arrivals = engine()
        try:
            done = arrivals.undo(number, actor_of(request))
        except inbox.InboxError as error:
            if str(error).startswith("there is no filing"):
                raise not_found(str(error)) from None
            raise ProblemError(409, "conflict", str(error)) from None
        return Undone(move=_move(done))
