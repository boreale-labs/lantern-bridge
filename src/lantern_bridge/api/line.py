# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The waiting line through the API (`lantern_bridge.line`): how it goes, who waits, and what an operator does of a
place. How it goes names nobody; who waits is for who may read the people. None is open to a member's token."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Annotated, Literal

from fastapi import Path as InPath
from fastapi import Query, Request
from lantern.server.http import ProblemError, not_found
from pydantic import BaseModel, Field

from lantern_bridge.api.routes import Asked, Document, Routes
from lantern_bridge.api.writing import actor_of
from lantern_bridge.line import Kind, Line, LineOff

if TYPE_CHECKING:
    from lantern_bridge.accounts import BridgeAccounts
    from lantern_bridge.runtime import Runtime

#: The most places one answer has.
MOST = 5000

Place = Annotated[str, InPath(max_length=100, description="The `id` of a place, as the list gives it.")]
Name = Annotated[str, InPath(max_length=64, description="The name of an account, or the id of a console.")]


class Queue(Document):
    """The waiting line as it is now."""

    mode: Literal["auto", "fixed", "off"] = Field(description="As the settings have it.")
    open: bool = Field(description="Whether a console that asks for a game now waits.")
    downloading: int = Field(description="Consoles that have their turn.")
    waiting: int
    wait: int | None = Field(
        default=None,
        description="About how many seconds a console that comes now would wait. Absent when nobody waits, or when "
        "there are not enough measurements to tell.",
    )
    capacity: int | None = Field(
        default=None, description="Bytes a second the server can send, as was said or as was seen. Absent: not known."
    )
    least: int = Field(description="Bytes a second each console is to have at least.")


class PlaceLine(BaseModel):
    id: str = Field(description="Of the place: it is the console's, and the same as long as it is paired.")
    console: str | None = Field(default=None, description="The id of the console. Absent: it is not paired.")
    name: str | None = Field(default=None, description="The name of the console.")
    account: str | None = None
    state: Literal["turn", "waiting"]
    position: int | None = Field(default=None, description="1 for the next one. Absent for one that has its turn.")
    wait: int | None = Field(default=None, description="In about how many seconds its turn comes, when that is known.")
    since: int = Field(description="For how many seconds it waits, or has its turn.")
    rank: Literal["fast", "usual", "last"] = Field(
        description="`fast`: it has a fast pass, or always goes first. `last`: it goes after the others."
    )
    here: bool = Field(description="False: its turn came and it was not there. It is first once it is back.")
    old: bool = Field(description="Its app does not know the line: its files come very slowly until its turn.")
    left: int = Field(description="Bytes it still has to take of what it asked for.")


class Places(Document):
    total: int
    items: list[PlaceLine]


class Move(Asked):
    to: Literal["first", "last"]


class RankLine(BaseModel):
    kind: Literal["account", "console"]
    name: str = Field(description="The name of the account, or the id of the console.")
    rank: Literal["fast", "last"]


class Ranks(Document):
    items: list[RankLine]


class RankChange(Asked):
    rank: Literal["fast", "last"]


def add_routes(routes: Routes, runtime: Runtime, accounts: BridgeAccounts, line: Line) -> None:
    """Every route of this file."""

    def shown() -> Queue:
        now = line.view()
        return Queue(
            mode=now.mode,  # type: ignore[arg-type]
            open=now.open,
            downloading=now.turns,
            waiting=now.waiting,
            wait=now.wait,
            capacity=now.capacity or None,
            least=now.least,
        )

    def ranked_now() -> Ranks:
        return Ranks(
            items=[RankLine(kind=kind, name=name, rank=rank) for (kind, name), rank in line.ranks().items()]  # type: ignore[arg-type]
        )

    def done(request: Request, place: str, event: str, what: Callable[[str], bool], detail: str = "") -> Queue:
        found = next((row for row in line.rows() if row.key == place), None)
        if found is None:
            raise not_found("No such place.")
        if not what(place):
            raise ProblemError(409, "conflict", "Its turn came, or it cannot go before the others.")
        device = accounts.device(found.device) if found.device else None
        said = ": ".join(x for x in (device.device[:48] if device is not None else "", detail) if x)
        runtime.history.event(event, found.user, said, actor=actor_of(request))
        return shown()

    @routes.add("GET", "/queue", "status.read", Queue)
    def get_queue() -> Queue:
        """The waiting line.

        While there is room for everybody there is none: nobody waits, and `open` is false.
        """
        return shown()

    @routes.add("GET", "/queue/places", "people.read", Places)
    def list_places(limit: Annotated[int, Query(ge=1, le=MOST)] = 100) -> Places:
        """The consoles that have their turn, then those that wait, in their order.

        It moves all the time, so it has no pages: `limit` says how many to give, and `total` how many there are.
        """
        rows = line.rows()
        names = {d.id: d.device for d in accounts.devices()} if rows else {}
        return Places(
            total=len(rows),
            items=[
                PlaceLine(
                    id=row.key,
                    console=row.device or None,
                    name=names.get(row.device),
                    account=row.user or None,
                    state=row.state,
                    position=row.position,
                    wait=row.wait,
                    since=int(row.since),
                    rank=row.rank,
                    here=row.here,
                    old=row.old,
                    left=row.left,
                )
                for row in rows[:limit]
            ],
        )

    @routes.add("POST", "/queue/places/{place}/pass", "people.write", Queue)
    def give_pass(request: Request, place: Place) -> Queue:
        """Gives a place a fast pass, for this time.

        It goes before the others, within the part of the turns the settings leave to the passes. Given again, nothing
        happens. None is taken from those of its account.
        """
        return done(request, place, "queue_pass", line.give_pass)

    @routes.add("POST", "/queue/places/{place}/move", "people.write", Queue)
    def move_place(request: Request, place: Place, asked: Move) -> Queue:
        """Puts a place before all the others, or after them."""
        return done(request, place, "queue_moved", lambda key: line.move(key, asked.to), asked.to)

    @routes.add("DELETE", "/queue/places/{place}", "people.write", Queue)
    def remove_place(request: Request, place: Place) -> Queue:
        """Takes a place or a turn away.

        A console that still wants its game asks again by itself, and has a new place after the others. What is on its
        way to it is not cut.
        """
        return done(request, place, "queue_removed", line.remove)

    @routes.add("GET", "/queue/ranks", "people.read", Ranks)
    def list_ranks() -> Ranks:
        """The accounts and the consoles that always go before the others, or after them."""
        return ranked_now()

    def ranked(request: Request, kind: Kind, name: str, rank: Literal["fast", "last"] | None) -> Ranks:
        device = accounts.device(name) if kind == "console" else None
        if device is None if kind == "console" else accounts.user(name) is None:
            raise not_found("No such console." if kind == "console" else "No such account.")
        if line.ranks().get((kind, name)) != rank:
            try:
                line.set_rank(kind, name, rank)
            except LineOff:
                raise ProblemError(500, "not_done", "The file of the waiting line cannot be written.") from None
            said = [device.device[:48]] if device is not None else []
            subject = device.user if device is not None else name
            runtime.history.event("queue_rank", subject, ": ".join([*said, rank or "usual"]), actor=actor_of(request))
        return ranked_now()

    @routes.add("PUT", "/queue/ranks/{kind}/{name}", "people.write", Ranks)
    def set_rank(request: Request, kind: Kind, name: Name, asked: RankChange) -> Ranks:
        """Has an account or a console always go before the others (`fast`), or after them (`last`).

        What is said of a console wins over what is said of its account. Another bridge always goes last.
        """
        return ranked(request, kind, name, asked.rank)

    @routes.add("DELETE", "/queue/ranks/{kind}/{name}", "people.write", Ranks)
    def forget_rank(request: Request, kind: Kind, name: Name) -> Ranks:
        """Has it wait like everybody again."""
        return ranked(request, kind, name, None)
