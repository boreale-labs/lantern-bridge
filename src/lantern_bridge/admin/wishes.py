# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The games people ask for, as the pages show them: a line per game, whoever asked, and what helps to answer.

A line knows whether the library has the game, whether Atlas gives it a day to come, and who would not see it because
of an age limit. It also knows which friends' bridges can be asked for the game, and what they said. What a linked
bridge asks for is a line of its own, which says whether it could be shared. What was answered stays as it was said:
these are for a line that waits.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from lantern import ratings
from lantern.server.accounts import User, utc

from lantern_bridge.admin.bridges import name_of
from lantern_bridge.admin.listing import Column, Listing, arrange
from lantern_bridge.catalog import TitleInfo
from lantern_bridge.game_requests import DECLINED, DONE, OPEN, Ask, gather
from lantern_bridge.shares import GAMES, NOTHING, Asked, Share
from lantern_bridge.sight import Limit, Sight
from lantern_bridge.sources.lantern import LanternShop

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
class Friend:
    """A friend's bridge, for a game people here wait for."""

    source: str
    name: str
    asked: Asked | None  # None: it was not asked
    can: bool  # it can be asked now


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
    friends: tuple[Friend, ...] = ()  # those that can be asked for it, or were
    bridge: Share | None = None  # the linked bridge that asks for it, when it is no person
    #: Why that bridge does not see a game of this one: `share` (one press shares it), `choice` (what it sees is chosen
    #: otherwise), `age` (its age limit) or `passed` (it came from another bridge). `seen`: it sees it now.
    kept_from: str = ""

    @property
    def told(self) -> list[Friend]:
        return [f for f in self.friends if f.asked is not None]

    @property
    def names(self) -> list[str]:
        """Who asks, as the pages call them."""
        return [self.bridge.name] if self.bridge is not None else self.ask.people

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
    titles, asked_of = runtime.browser.catalog().titles, _friends(runtime)
    agreed = runtime.family.agreed()
    return [
        _row(
            runtime,
            ask,
            titles.get(ask.title_id.upper()) if ask.platform == "switch" else None,
            people,
            asked_of,
            agreed=agreed,
        )
        for ask in gather(requests, runtime.shares.accounts())
    ]


def _friends(runtime: Runtime) -> list[tuple[str, str, bool, dict[str, Asked]]]:
    """The friends' bridges this one reads: source, name, whether it can be asked for games, and what it was."""
    found = []
    for source in runtime.friends:
        shop, asked = runtime.shops.get(source), runtime.shares.asked(source)
        can = isinstance(shop, LanternShop) and shop.neighbour.asks and not runtime.shares.silent(source)
        if can or asked:
            found.append((source, name_of(runtime, source), can, asked))
    return sorted(found, key=lambda f: (f[1].casefold(), f[0]))


def _kept_from(runtime: Runtime, share: Share, title_id: str, user: User | None) -> str:
    """Why a linked bridge does not see this game; empty when it is not here."""
    library = runtime.projection
    places = library.of_title.get(title_id, ())
    if not places:
        return ""
    if all(place.source in library.linked for place in places):
        return "passed"
    if not Sight(library, share).title("switch", title_id):
        return "share" if lendable(share) else "choice"
    return "age" if Limit(library, user.rating_cap if user is not None else None).hides(title_id) else "seen"


def lendable(share: Share) -> bool:
    """Whether one more game can be shared by a press: never when that would share others as well."""
    return share.what == GAMES or (share.what == NOTHING and not share.titles)


def shared(
    found: Sequence[Row], every: Sequence[StoredRequest], person: str, bridges: Collection[str] = ()
) -> list[Row]:
    """The rows of `person`, each with the others who wait for the same game."""
    waiting = {
        (a.platform, a.title_id): a.people
        for a in gather(r for r in every if r.status == OPEN and r.user not in bridges)
    }
    return [
        replace(r, also=tuple(p for p in waiting.get((r.ask.platform, r.ask.title_id), ()) if p != person))
        if r.ask.status == OPEN and r.bridge is None
        else r
        for r in found
    ]


def _row(
    runtime: Runtime,
    ask: Ask,
    title: TitleInfo | None,
    people: Mapping[str, User],
    friends: Sequence[tuple[str, str, bool, dict[str, Asked]]],
    *,
    agreed: Mapping[str, str],
) -> Row:
    title_id, atlas = ask.title_id.upper(), runtime.atlas
    ours = ask.platform == "switch"  # what the library and Atlas know of
    name = title.name if title is not None else (runtime.game_name(title_id) if ours else None) or ask.name or title_id
    sheet = runtime.projection.title(title_id) if ours else None
    due: str | None = None
    barred: tuple[str, ...] = ()
    unshown: tuple[str, ...] = ()
    asked_of: tuple[Friend, ...] = ()
    share, kept_from = runtime.shares.of(ask.people[0]), ""
    if ask.status == OPEN and share is not None:
        kept_from = _kept_from(runtime, share, title_id, people.get(share.account)) if ours else ""
    elif ask.status == OPEN and ours:
        asked_of = tuple(
            Friend(source, called, asked.get(title_id), can and title is None)
            for source, called, can, asked in friends
            if title_id in asked or (can and title is None)
        )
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
        friends=asked_of,
        bridge=share,
        kept_from=kept_from,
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
        text=lambda r: " ".join((r.name, r.ask.name or "", *r.names)),
        kinds=[
            (OPEN, t("To decide"), lambda r: r.ask.status == OPEN),
            (DONE, t("Games added"), lambda r: r.ask.status == DONE),
            (DECLINED, t("Games declined"), lambda r: r.ask.status == DECLINED),
        ],
        usual=OPEN,
        steady=True,
    )
