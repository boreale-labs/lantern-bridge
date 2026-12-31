# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The games still to come, as Atlas's ``dates.json`` announces them, for a person to add to their wishes.

Those with a day or a month are filed under their month; a quarter or a year is shown as it was said, after them. What
is out already is not listed, nor a Switch 2 Edition: its id is not that of a game, so nothing can be wished under it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from itertools import groupby
from typing import Any

from lantern_bridge import links, wish_releases
from lantern_bridge.catalog import TitleInfo

#: The cards of a page.
PAGE = 60
#: Up to this many days ahead, a card says how long it is.
SOON = 14
CONSOLES = ("switch1", "switch2")
MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


@dataclass(frozen=True, slots=True)
class Coming:
    title_id: str
    name: str
    out: wish_releases.Release
    days: int | None = None  #: from today to its day

    @property
    def switch2(self) -> bool:
        return self.title_id.startswith("04")

    @property
    def console(self) -> str:
        return "switch2" if self.switch2 else "switch1"

    @property
    def initials(self) -> str:
        return TitleInfo(self.title_id, self.name).initials

    @property
    def tone(self) -> int:
        return TitleInfo(self.title_id, self.name).tone

    @property
    def month(self) -> str:
        """The month it is filed under, ``AAAA-MM``; empty when only a quarter or a year was said."""
        if self.out.day:
            return self.out.day[:7]
        return self.out.month if self.out.precision == "month" else ""

    @property
    def order(self) -> tuple[str, str, str]:
        month = self.month
        # in a month the days come first, then what has none; after the months, by the start of the period
        return (month or "9999", self.out.day or self.out.first or "9999", self.name.casefold())


def coming(
    games: Mapping[str, Mapping[str, Any]], lang: str, today: date, hidden: Callable[[str], bool]
) -> list[Coming]:
    """The games still to come for who reads `lang`, the soonest first. `hidden`: what this account must not see."""
    found = []
    for title_id, raw in games.items():
        if not links.valid("switch", title_id):
            continue
        out = wish_releases.release(raw, lang)
        if out is None:
            continue
        days = None
        if out.day:
            days = (date.fromisoformat(out.day) - today).days
            if days < 0:
                continue
        elif not (out.precision and _last_day(out) >= today):
            continue
        if not hidden(title_id):
            found.append(Coming(title_id, " ".join(str(raw["name"]).split()), out, days))
    return sorted(found, key=lambda c: c.order)


def _last_day(out: wish_releases.Release) -> date:
    year, month = int(out.first[:4]), int(out.first[5:7])
    month += {"month": 0, "quarter": 2, "year": 12 - month}.get(out.precision, 0)
    following = date(year + month // 12, month % 12 + 1, 1)
    return date.fromordinal(following.toordinal() - 1)


def narrowed(games: list[Coming], q: str, console: str) -> list[Coming]:
    words = q.casefold().split()
    return [g for g in games if (not console or g.console == console) and all(w in g.name.casefold() for w in words)]


def months(games: list[Coming]) -> list[tuple[str, list[Coming]]]:
    """The games of a page under their months (``AAAA-MM``, empty for the later ones)."""
    return [(month, list(rows)) for month, rows in groupby(games, key=lambda c: c.month)]
