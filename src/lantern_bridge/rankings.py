# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The rankings of the games (Lantern spec § 5.10 and § 6.5): what the accounts of this server play, have and
download the most.

The SDK counts them, once a week, from the consoles whose user agreed to that use (``rankings``), keeps the order alone
and gives it to the accounts, each without the games its age limit hides. This adds what the bridge decides: which lists
are given, their names in the pages' languages, when they are counted, and `Board`, what the administration shows.

A game needs so many accounts to be in a list (`TelemetryPlan.rankings_accounts`), a number each person is told before
they agree. The page therefore never says how many accounts a game has, nor which games would pass with another number:
at 1, that is who plays what.

The most downloaded games come from the accounts' activity (account/diary.py), of the people who agreed to have it read
as well, the use ``downloads``: nothing more is kept. That list is only made of 4 weeks the activity holds whole, so the
activity has to be kept a little longer than that (`ACTIVITY_DAYS`), and it waits for a Monday when it does.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from lantern.server.accounts import parse_time
from lantern.server.rankings import FEWEST_APPS, MOST_APPS, PERIOD_WEEKS, Rankings, period_of
from lantern.server.telemetry import TelemetryRecords
from lantern.telemetry import week_start

from lantern_bridge.config import TelemetryPlan

PLATFORM = "switch"
DOWNLOADED = "most-downloaded"
USE = "rankings"
#: The name of each list, in English: the pages and the apps get it in their own language.
TITLES = {
    "most-played": "Most played",
    "rising": "Rising",
    "most-installed": "Most installed",
    DOWNLOADED: "Most downloaded",
}
#: The section of the telemetry each one reads; the most downloaded games read none.
READS = {"most-played": "play", "rising": "play", "most-installed": "apps"}
_PERIOD = timedelta(weeks=PERIOD_WEEKS)
#: For how many days the activity has to be kept to hold the period of a list all through the Monday it is counted on.
ACTIVITY_DAYS = _PERIOD.days + 1
_EVERY = 3600.0


def given(plan: TelemetryPlan, activity_days: int) -> tuple[str, ...]:
    """The lists this server makes: those chosen, of the sections it asks the consoles for, and of the activity when it
    is kept long enough. The use wants games or play time (spec § 5.10): without either, no list is made."""
    downloads = activity_days >= ACTIVITY_DAYS and "downloads" not in plan.refused
    if not plan.rankings or not set(plan.sections) & set(READS.values()):
        return ()
    return tuple(k for k in plan.rankings_kinds if (READS[k] in plan.sections if k in READS else downloads))


def _start(first: date) -> datetime:
    return datetime(first.year, first.month, first.day, tzinfo=UTC)


def covers(whole: str | None, first: date) -> bool:
    """Whether the activity, whole since that moment, holds a period that begins on the day `first`."""
    since = parse_time(whole)
    return since is not None and since <= _start(first)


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
    waits: date | None = None  # not counted this week: the day it can be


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


def most_downloaded(records: TelemetryRecords | None) -> tuple[str, ...]:
    """The games in this week's list of the most downloaded, as every account is shown it; nothing while there is
    none, or too few to be a list."""
    found = standing(records)
    games = tuple(title_id for _, title_id in found.kinds.get(DOWNLOADED, ()))[:MOST_APPS] if found is not None else ()
    return games if len(games) >= FEWEST_APPS else ()


def agreed(records: TelemetryRecords) -> int:
    """How many accounts are counted: those with a console whose user agreed, to this number or a lower one."""
    return len({entry.user for entry in records.entries(use=USE)})


def _waits(monday: date, whole: str | None) -> date:
    """The first Monday, from the next one on, when the activity holds the 4 weeks before it."""
    since = parse_time(whole)
    if since is None or since <= _start(monday - _PERIOD):
        return monday
    ready = since.astimezone(UTC).date() + _PERIOD + timedelta(days=1)  # the day after: that one is not whole
    return ready + timedelta(days=-ready.weekday() % 7)


def board(records: TelemetryRecords, found: Rankings | None, today: date, whole: str | None = None) -> Board:
    """`whole`: since when the activity holds everything (`Diary.whole_since`)."""
    people = agreed(records)
    monday = today + timedelta(days=7 - today.weekday())
    if found is None:
        return Board(people, monday)
    lists = []
    for kind in records.settings.rankings:
        if kind not in found.kinds:
            lists.append(Ranked(kind, TITLES[kind], (), _waits(monday, whole)))
            continue
        games = tuple(title_id for _, title_id in found.kinds[kind])[:MOST_APPS]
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
