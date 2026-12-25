# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The games people ask for, as the pages show them: a line per game, whoever asked, and what helps to answer.

A line knows whether the library has the game, whether Atlas gives it a day to come, and who would not see it because
of an age limit. What was answered stays as it was said: these are for a line that waits.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from lantern import ratings
from lantern.server.accounts import User, utc

from lantern_bridge.admin.listing import Column, Listing, arrange
from lantern_bridge.catalog import TitleInfo
from lantern_bridge.game_requests import DECLINED, DONE, OPEN, Ask, gather

if TYPE_CHECKING:
    from collections.abc import Callable

    from lantern.server.title_requests import StoredRequest

    from lantern_bridge.runtime import Runtime

PATH = "/admin/requests"
#: What a person writes to whoever asked fits in what § 11 allows, whatever the script: 160 signs are 480 bytes at most.
WORD = 160
#: What fits on a line: over this many people, how many others there are.
NAMED = 4


@dataclass(frozen=True, slots=True)
class Row:
    ask: Ask
    name: str  # the library's or Atlas's, else the one it was asked by, else its id
    listed: bool  # the library has it: the name leads to it
    icon: bool
    due: str | None = None  # the day it comes out, when that is to come
    barred: tuple[str, ...] = ()  # those whose age limit would hide it
    unshown: tuple[str, ...] = ()  # those who do not see it: only a friend's bridge has it, and shows it to others
    also: tuple[str, ...] = ()  # on the page of one person: the others who wait for it, whom the answer does not reach

    agreed: tuple[str, ...] = ()  # those of a family who said yes to it, for the accounts they look after

    @property
    def initials(self) -> str:
        return TitleInfo(self.ask.title_id, self.name).initials

    @property
    def tone(self) -> int:
        """Its colour, the one of the library for a game of the Switch."""
        try:
            return TitleInfo(self.ask.title_id, self.name).tone
        except ValueError:  # the ids of other platforms are not all numbers
            return sum(self.ask.title_id.encode()) % 12

    @property
    def key(self) -> str:
        return self.ask.requests[0].id

    @property
    def shown(self) -> list[str]:
        people = self.ask.people
        return people if len(people) <= NAMED + 1 else people[:NAMED]

    @property
    def others(self) -> int:
        return len(self.ask.people) - len(self.shown)


def rows(runtime: Runtime, requests: Sequence[StoredRequest], people: Mapping[str, User]) -> list[Row]:
    titles, agreed = runtime.browser.catalog().titles, runtime.family.agreed()
    return [
        _row(runtime, ask, titles.get(ask.title_id.upper()) if ask.platform == "switch" else None, people, agreed)
        for ask in gather(requests)
    ]


def shared(found: Sequence[Row], every: Sequence[StoredRequest], person: str) -> list[Row]:
    """The rows of `person`, each with the others who wait for the same game."""
    waiting = {(a.platform, a.title_id): a.people for a in gather(r for r in every if r.status == OPEN)}
    return [
        replace(r, also=tuple(p for p in waiting.get((r.ask.platform, r.ask.title_id), ()) if p != person))
        if r.ask.status == OPEN
        else r
        for r in found
    ]


def _row(
    runtime: Runtime, ask: Ask, title: TitleInfo | None, people: Mapping[str, User], agreed: Mapping[str, str]
) -> Row:
    title_id, atlas = ask.title_id.upper(), runtime.atlas
    ours = ask.platform == "switch"  # what the library and Atlas know of
    name = title.name if title is not None else (runtime.game_name(title_id) if ours else None) or ask.name or title_id
    sheet = runtime.projection.title(title_id) if ours else None
    due: str | None = None
    barred: tuple[str, ...] = ()
    unshown: tuple[str, ...] = ()
    if ask.status == OPEN:
        known = atlas.get(title_id) if atlas is not None and ours else None
        due = known.release if known is not None and known.release and known.release > utc()[:10] else None
        rated = sheet.ratings if sheet is not None else ()
        barred = tuple(p for p in ask.people if rated and p in people and ratings.hidden(rated, people[p].rating_cap))
        if ours and runtime.asks is not None and runtime.projection.borrowed(title_id):
            known_to = (p for p in ask.people if p in people and p not in barred)
            unshown = tuple(p for p in known_to if runtime.asks.hides(p, title_id))
    return Row(
        ask,
        name,
        title is not None,
        title is not None and sheet is not None and sheet.icon is not None,
        due,
        barred,
        unshown=unshown,
        agreed=tuple(sorted({agreed[r.id] for r in ask.requests if r.id in agreed})) if ask.status == OPEN else (),
    )


def listing(found: Sequence[Row], asked: Mapping[str, str], t: Callable[..., str]) -> Listing[Row]:
    return arrange(
        found,
        asked,
        PATH,
        {
            "last": Column(t("Newest"), lambda r: r.ask.last, down=True),
            "people": Column(t("Most asked for"), lambda r: len(r.ask.people), down=True),
            "name": Column(t("Name"), lambda r: r.name),
        },
        default="-last",
        text=lambda r: " ".join((r.name, r.ask.name or "", *r.ask.people)),
        kinds=[
            (OPEN, t("To decide"), lambda r: r.ask.status == OPEN),
            (DONE, t("Games added"), lambda r: r.ask.status == DONE),
            (DECLINED, t("Games declined"), lambda r: r.ask.status == DECLINED),
        ],
        usual=OPEN,
        steady=True,
    )
