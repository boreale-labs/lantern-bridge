# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The rankings of the games (Lantern spec § 5.10 and § 6.5): what the accounts of this server play and have the most.

The SDK counts them, once a week, from the consoles whose user agreed to that use (``rankings``), keeps the order alone
and gives it to the accounts, each without the games its age limit hides. This adds what the bridge decides: which lists
are given, their names in the pages' languages, when they are counted, and `Board`, what the administration shows.

A game needs so many accounts to be in a list (`TelemetryPlan.rankings_accounts`), a number each person is told before
they agree. The page therefore never says how many accounts a game has, nor which games would pass with another number:
at 1, that is who plays what.

The most downloaded games are not counted yet: the pages of the accounts do not say that the activity is read for it.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta

from lantern.server.rankings import FEWEST_APPS, MOST_APPS, Rankings, period_of
from lantern.server.telemetry import TelemetryRecords
from lantern.telemetry import week_start

from lantern_bridge.config import TelemetryPlan

PLATFORM = "switch"
USE = "rankings"
#: The name of each list, in English: the pages and the apps get it in their own language.
TITLES = {"most-played": "Most played", "rising": "Rising", "most-installed": "Most installed"}
#: The section of the telemetry each one reads.
READS = {"most-played": "play", "rising": "play", "most-installed": "apps"}
_EVERY = 3600.0


def given(plan: TelemetryPlan) -> tuple[str, ...]:
    """The lists this server makes: those chosen, of the sections it asks the consoles for."""
    return tuple(k for k in plan.rankings_kinds if READS[k] in plan.sections) if plan.rankings else ()


def titles(
    languages: Iterable[str], translator: Callable[[str], Callable[..., str]]
) -> Mapping[str, Mapping[str, str]]:
    """The names of the lists by language, for the apps that show them as they come."""
    return {kind: {code: translator(code)(name) for code in languages} for kind, name in TITLES.items()}


def ranker(count: Callable[[], Rankings | None]) -> Callable[[], None]:
    """What asks for the rankings once an hour, so that each week's are counted when it begins, and not when an app
    first asks. `count` gives None as long as the library is not read."""
    last: float | None = None

    def rank() -> None:
        nonlocal last
        if (last is None or time.monotonic() - last >= _EVERY) and count() is not None:
            last = time.monotonic()

    return rank


@dataclass(frozen=True, slots=True)
class Ranked:
    """One list as it is given; `games` is empty when too few games have enough accounts, and it is then not given."""

    kind: str
    name: str  # in English
    games: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Board:
    """What the page shows. `agreed` is how many accounts take part, all games together."""

    agreed: int
    next: date  # the day of the next count
    lists: list[Ranked] = field(default_factory=list)
    calculated: str | None = None  # None: not counted yet, for the library is being read
    first: date | None = None
    last: date | None = None
    accounts: int = 0  # the number these lists were counted with, which may be higher than the one set since


def standing(records: TelemetryRecords | None) -> Rankings | None:
    """The lists already counted for this week, None when they are yet to be: this never counts them."""
    kept = Rankings.from_json(records.store.rankings()) if records is not None else None
    if records is None or kept is None or USE not in records.settings.uses:
        return None
    weeks = period_of(records.now().date())
    if kept.period != (weeks[0], weeks[-1]) or kept.accounts < records.settings.rankings_accounts:
        return None
    return records.rankings({})


def agreed(records: TelemetryRecords) -> int:
    """How many accounts are counted: those with a console whose user agreed, to this number or a lower one."""
    return len({entry.user for entry in records.entries(use=USE)})


def board(records: TelemetryRecords, found: Rankings | None, today: date) -> Board:
    people = agreed(records)
    monday = today + timedelta(days=7 - today.weekday())
    if found is None:
        return Board(people, monday)
    lists = []
    for kind in records.settings.rankings:
        games = tuple(title_id for _, title_id in found.kinds.get(kind, ()))[:MOST_APPS]
        lists.append(Ranked(kind, TITLES[kind], games if len(games) >= FEWEST_APPS else ()))
    first, last = (week_start(week) for week in found.period)
    return Board(
        people,
        monday,
        lists,
        found.calculated,
        first,
        last + timedelta(days=6) if last is not None else None,
        found.accounts,
    )
