# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The time played on the consoles, week by week, by game and by console (the page *Play time* of the statistics).

It reads the part ``play`` of the telemetry of the consoles whose user agreed to be counted (fleet.py) and, for those
that have a history (console_history.py), the weeks that were over before the twelve a console sends. A console says
the minutes of a game in a week, all its users together: never who, which day or at what hour. So a period is made of
whole weeks, Monday to Sunday in the console's own time.

**What is not known is never 0** (L-5.10-17). A week a console does not cover is left out of every figure, a week no
console covers is a gap, and one covered in part is counted for what is known and said. A comparison is between the
same consoles: those that cover both periods whole.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

from lantern.telemetry import week_of, week_start

from lantern_bridge.fleet import KEPT_WEEKS, SENT_WEEKS, WEEKS, Unit, View, _scale, choose, play_weeks

TOP = 8  # the games, and the consoles, one card lists
_WEEK = timedelta(weeks=1)


def span(view: View, today: date) -> list[date]:
    """The weeks of a view, by their Mondays: the last ones that are over. As many as a console sends end with the one
    under way, for its twelve hold it; not in a comparison, which is between whole weeks."""
    known = play_weeks(today, KEPT_WEEKS)
    if view.weeks is None:
        return [day for day in known if view.week_from and view.week_to and view.week_from <= day <= view.week_to]
    return known[-SENT_WEEKS:] if view.weeks == SENT_WEEKS and not view.compare else known[-1 - view.weeks : -1]


def known_from(fleet: Iterable[Unit], today: date) -> date:
    """The first week one of these consoles can speak of: further back than those a console sends with a history."""
    oldest, *_ = play_weeks(today, KEPT_WEEKS)
    kept = [day for u in fleet if u.past is not None for week in u.past.play if (day := week_start(week)) is not None]
    return max(oldest, min([play_weeks(today)[0], *kept]))


def periods(view: View, known: date, today: date) -> list[int]:
    """The numbers of weeks to offer, `known` being the first week that is: a longer one when it adds a week to the one
    before it, and the one asked."""
    monday = play_weeks(today)[-1]
    return [
        n
        for n, less in zip(WEEKS, (0, *WEEKS), strict=False)
        if n <= SENT_WEEKS or n == view.weeks or known < monday - _WEEK * less
    ]


@dataclass(frozen=True, slots=True)
class _Told:
    """What a console says of the weeks asked."""

    games: Mapping[date, Mapping[str, int]]  # the minutes by game of each week it covers
    partial: frozenset[date]  # those of them it covers in part

    @property
    def minutes(self) -> int:
        return sum(sum(games.values()) for games in self.games.values())

    def whole(self, weeks: Iterable[date]) -> bool:
        return all(week in self.games and week not in self.partial for week in weeks)


def _told(unit: Unit, weeks: Sequence[date]) -> _Told | None:
    """None when it says nothing of any of these weeks. A week it sent whole once is known by its history, even
    when what it sent last does not cover it, or only in part."""
    play, kept = unit.play, unit.past.play if unit.past is not None else {}
    first = week_start(play.first_week) if play is not None else None
    last = week_start(play.last_week) if play is not None else None
    games: dict[date, Mapping[str, int]] = {}
    partial = set()
    for day in weeks:
        week = week_of(day)
        sent = play is not None and first is not None and last is not None and first <= day <= last
        part = play is not None and week in (play.partial or ())
        if play is not None and sent and not (part and week in kept):
            games[day] = {t.title_id: n for t in play.titles if (n := t.weeks.get(week, 0))}
            if part:
                partial.add(day)
        elif week in kept:
            games[day] = kept[week]
    return _Told(games, frozenset(partial)) if games else None


def minutes(unit: Unit, weeks: Sequence[date]) -> int | None:
    """What was played on a console in the weeks it covers among these; None when it covers none of them."""
    told = _told(unit, weeks)
    return told.minutes if told is not None else None


@dataclass(frozen=True, slots=True)
class Week:
    monday: date
    minutes: int | None  # None: no console covers it
    consoles: int = 0  # how many cover it
    before: int | None = None  # the same week of the period before, with a comparison
    now: bool = False  # it is not over


@dataclass(frozen=True, slots=True)
class Named:
    """The time played on a console whose user agreed to be seen. `weeks`: how many of the period it covers."""

    unit: Unit
    minutes: int
    weeks: int


@dataclass(slots=True)
class PlayTime:
    weeks: list[Week]
    counted: int = 0  # the consoles behind the figures
    kept: int = 0  # those the filters keep, of `total`; `unknown` did not say what these ask
    total: int = 0
    unknown: int = 0
    silent: int = 0  # they do not share the time played
    away: int = 0  # they say nothing of this period
    partial: int = 0  # one of the weeks that are over is covered in part
    comparable: int = 0  # how many consoles cover this period and the one before whole
    compared: bool = False  # the figures are those of these consoles alone
    minutes: int = 0
    before: int = 0
    mean: int | None = None  # minutes by console and by week, over the weeks covered whole
    games: list[tuple[str, int]] = field(default_factory=list)  # the most played first
    consoles: list[Named] = field(default_factory=list)  # the same
    unlisted: int = 0  # counted, but their user did not agree to be shown one by one
    top: int = 2  # the top of the chart's scale, in hours

    @property
    def last_day(self) -> date:
        return self.weeks[-1].monday + timedelta(days=6)

    @property
    def change(self) -> int | None:
        """In percent; None when nothing was played before."""
        return round((self.minutes - self.before) * 100 / self.before) if self.before else None

    @property
    def gaps(self) -> bool:
        return any(week.minutes is None for week in self.weeks)


def played(view: View, counted: Sequence[Unit], seen: Sequence[Unit], now: datetime) -> PlayTime:
    """The figures of the consoles `counted` that the filters keep, and the names of those that may be `seen`: these
    are judged, and their time read, on what their user lets be seen."""
    known = known_from(counted, now.date())

    def asked(compare: bool) -> tuple[list[date], list[date]]:
        """The weeks, and those of the period before. Between two dates, none is from before anybody can say."""
        days = span(replace(view, compare=compare), now.date())
        if view.weeks is None:
            days = [day for day in days if day >= known] or days
        return days, [day - _WEEK * len(days) for day in days]

    days, earlier = asked(True)
    chosen, unknown = choose(view.rule, counted, now)
    out = PlayTime([], kept=len(chosen), total=len(counted), unknown=unknown)

    both = [u for u in chosen if (t := _told(u, [*earlier, *days])) is not None and t.whole([*earlier, *days])]
    out.comparable = len(both)
    out.compared = view.compare and bool(both)
    if not out.compared:
        days, earlier = asked(False)
    told = {u.key: t for u in (both if out.compared else chosen) if (t := _told(u, days)) is not None}
    out.counted = len(told)
    out.silent = sum(1 for u in chosen if u.play is None and not (u.past is not None and u.past.play))
    out.away = 0 if out.compared else len(chosen) - out.silent - len(told)

    current = play_weeks(now.date())[-1]
    past = [t for u in both if (t := _told(u, earlier)) is not None] if out.compared else []
    for day, back in zip(days, earlier, strict=True):
        here = [sum(t.games[day].values()) for t in told.values() if day in t.games]
        before = sum(sum(t.games[back].values()) for t in past) if out.compared else None
        out.weeks.append(Week(day, sum(here) if here else None, len(here), before, day == current))
    out.minutes = sum(week.minutes or 0 for week in out.weeks)
    out.before = sum(week.before or 0 for week in out.weeks)
    out.partial = sum(1 for t in told.values() if t.partial - {current})
    whole = [sum(games.values()) for t in told.values() for day, games in t.games.items() if day not in t.partial]
    out.mean = round(sum(whole) / len(whole)) if whole else None
    out.top = _scale(max((-(-max(w.minutes or 0, w.before or 0) // 60) for w in out.weeks), default=0))

    by_game: Counter[str] = Counter()
    for t in told.values():
        for games in t.games.values():
            by_game.update(games)
    out.games = sorted(by_game.items(), key=lambda g: (-g[1], g[0]))

    keys = {u.key for u in counted}
    names, _ = choose(view.rule, [u for u in seen if u.key in keys], now)
    for unit in names:
        t = _told(unit, days)
        if t is None or (out.compared and unit.key not in told):
            continue
        out.consoles.append(Named(unit, t.minutes, len(t.games)))
    out.consoles.sort(key=lambda n: (-n.minutes, n.unit.sheet.user.casefold(), n.unit.key))
    out.unlisted = len(told.keys() - {n.unit.key for n in out.consoles})
    return out
