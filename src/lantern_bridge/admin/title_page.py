# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the page of one game says to an operator, beside its files: how much it is asked for, on which machines it is,
and from whom it is hidden. Counts alone: no console and no account is ever named beside a game.

What was downloaded and what is installed counts the consoles whose user agreed to be in the statistics (`fleet.py`);
what goes on now counts them all, as the pages of the traffic and of the waiting line do.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from lantern_bridge.account import game
from lantern_bridge.catalog import TitleInfo
from lantern_bridge.conditions import happened
from lantern_bridge.fleet import Unit
from lantern_bridge.game_requests import OPEN
from lantern_bridge.telemetry import MODELS

if TYPE_CHECKING:
    from lantern_bridge.accounts import BridgeAccounts
    from lantern_bridge.runtime import Runtime

MONTH = timedelta(days=30)
ALIKE = 8  # the games like this one a page shows


def neighbours(titles: Iterable[TitleInfo], title: TitleInfo) -> tuple[TitleInfo | None, TitleInfo | None]:
    """The games before and after this one by name: one pass, since a library may hold very many."""

    def key(one: TitleInfo) -> tuple[str, str]:
        return one.name.casefold(), one.title_id

    mine, before, after = key(title), None, None
    for one in titles:
        here = key(one)
        if here < mine and (before is None or here > key(before)):
            before = one
        elif here > mine and (after is None or here < key(after)):
            after = one
    return before, after


def alike[T](similar: Iterable[str], shelf: Mapping[str, T], skip: Iterable[str]) -> list[T]:
    """The games most like this one among those of `shelf` (what the reader may see), without those of `skip`."""
    out = set(skip)
    return [shelf[i] for i in dict.fromkeys(similar) if i in shelf and i not in out][:ALIKE]


@dataclass(frozen=True, slots=True)
class Demand:
    """How many consoles took a game, and how many have it."""

    taken: int  # in the last thirty days
    sharing: int  # the consoles that share what they download
    have: int
    late: int  # among them, those with an older version than here
    listing: int  # the consoles that say which games they have
    older: int = 0  # the Switch consoles that would have to update their system to run what they would take
    telling: int = 0  # the Switch consoles that say which system they run


@dataclass(frozen=True, slots=True)
class Now:
    """What goes on for a game at this moment."""

    going: int  # files of it on their way
    waiting: int  # consoles in the waiting line for it
    asked: int  # requests that wait for an answer


@dataclass(frozen=True, slots=True)
class Reach:
    """Who sees a game. `hidden`: the accounts an age limit, or a choice about a friend's bridge, hides it from."""

    accounts: int
    hidden: int
    limited: int  # accounts with an age limit
    bridges: int  # linked bridges that are given the game


@dataclass(frozen=True, slots=True)
class Copies:
    """The mirrors that hold what this server gives of a game."""

    whole: int
    some: int
    mirrors: int


def _behind(unit: Unit, title_id: str, offered: game.Offer) -> bool:
    """Whether this console runs a system older than what it would take of the game: all of it when it does not
    have it, or does not say; the update when it has an older one; nothing when it is up to date."""
    have = unit.titles.get(title_id) if unit.titles is not None else None
    kinds = game.KINDS if have is None else ("update",) if have.late else ()
    return game.too_old(offered, unit.sheet.version or "", kinds) is not None


def demand(units: Sequence[Unit], title_id: str, now: datetime, offered: game.Offer | None = None) -> Demand:
    sharing = [unit.taken for unit in units if unit.taken is not None]
    listing = [unit.titles for unit in units if unit.titles is not None]
    held = [titles[title_id] for titles in listing if title_id in titles]
    telling = [u for u in units if u.sheet.version and u.sheet.model in MODELS.values()]
    return Demand(
        sum(bool(happened(taken.log(title_id), now - MONTH, now)) for taken in sharing),
        len(sharing),
        len(held),
        sum(bool(one.late) for one in held),
        len(listing),
        sum(_behind(u, title_id, offered) for u in telling) if offered is not None else 0,
        len(telling),
    )


def ongoing(runtime: Runtime, title: TitleInfo, behind: Callable[[str], tuple[str, str] | None]) -> Now:
    """`behind`: the title and the part an address of a file leads to."""
    files = {f.sha256 for f in title.files if f.sha256}
    rows = runtime.line.rows() if runtime.line is not None else []
    asked = runtime.asks.requests() if runtime.asks is not None else []
    going = (behind(one.path) for one in runtime.traffic.crossings() if not one.done)
    return Now(
        sum(found is not None and found[0] == title.title_id for found in going),
        sum(row.state == "waiting" and not files.isdisjoint(row.files) for row in rows),
        sum(r.platform == "switch" and r.title_id == title.title_id and r.status == OPEN for r in asked),
    )


def reach(accounts: BridgeAccounts, title_id: str, bridges: Iterable[str]) -> Reach:
    """`bridges`: the accounts of the linked bridges, which are nobody's."""
    others, said = set(bridges), dict[str, bool]()
    people = hidden = limited = given = 0
    for user in accounts.users():
        if "library" not in user.scopes:  # somebody who only runs the bridge: no console of theirs lists the games
            continue
        limit = accounts.limit(user)
        if limit.key not in said:  # the same is hidden from all of these
            said[limit.key] = limit.hides(title_id)
        if user.name in others:
            given += not said[limit.key]
            continue
        people += 1
        hidden += said[limit.key]
        limited += user.rating_cap is not None
    return Reach(people, hidden, limited, given)


def copies(runtime: Runtime, title: TitleInfo) -> Copies | None:
    """None without a mirror in use."""
    found = [m for m in runtime.mirrors.all() if m.standing == "on"] if runtime.mirrors is not None else []
    files = {f.sha256 for f in title.files if f.served and f.sha256}
    if not found or not files:
        return None
    whole = sum(files <= m.held for m in found)
    return Copies(whole, sum(not files.isdisjoint(m.held) for m in found) - whole, len(found))
