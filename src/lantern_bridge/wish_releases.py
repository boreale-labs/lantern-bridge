# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""When a wished game comes out, as Atlas's ``dates.json`` says it, and where its page in the eShop is.

The file gives a day per eShop region (US, GB for Europe, JP), with the id of the game there, and for a game no eShop
dates yet, what was announced and how precise it is. A person is told the day of the region of their language, else the
earliest known one. Only a day is ever announced: a month, a quarter or a year is shown and nothing more, and a day 0
is the placeholder of a store.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

#: A language of the bridge -> the region of `dates.json`, then the country and language of the eShop's address.
_PLACES = {
    "en": ("US", "US", "en"),
    "fr": ("GB", "FR", "fr"),
    "fr-CA": ("US", "CA", "fr"),
    "de": ("GB", "DE", "de"),
    "es": ("GB", "ES", "es"),
    "es-419": ("US", "MX", "es"),
    "it": ("GB", "IT", "it"),
    "nl": ("GB", "NL", "nl"),
    "pt": ("GB", "PT", "pt"),
    "pt-BR": ("US", "BR", "pt"),
    "ru": ("GB", "RU", "ru"),
    "ja": ("JP", "JP", "ja"),
}
#: Where a region's own page is, for who has none in theirs.
_HOMES = {"US": ("US", "en"), "GB": ("GB", "en"), "JP": ("JP", "ja")}
_PAGE = "https://ec.nintendo.com/{}/{}/titles/{}"
_VAGUE = ("month", "quarter", "year")


@dataclass(frozen=True, slots=True)
class Release:
    day: str | None = None  #: ``AAAA-MM-JJ``: the only thing that is announced
    precision: str = ""  #: without a day, "month", "quarter" or "year"
    first: str = ""  #: and the first day of that period
    url: str | None = None  #: the game's page in the eShop

    @property
    def year(self) -> str:
        return self.first[:4]

    @property
    def month(self) -> str:
        return self.first[:7]

    @property
    def quarter(self) -> int:
        return (int(self.first[5:7]) + 2) // 3 if self.first else 0


def _day(value: object) -> str | None:
    if not isinstance(value, int) or isinstance(value, bool):
        return None
    try:
        return date(value // 10000, value // 100 % 100, value % 100).isoformat()
    except ValueError:  # 0, a store's placeholder, is no day
        return None


def _store(raw: object) -> dict[str, tuple[str | None, str]]:
    """The regions of a game: the day, and its id in that eShop."""
    found = {}
    for region, row in raw.items() if isinstance(raw, Mapping) else ():
        if region in _HOMES and isinstance(row, list) and len(row) == 2:
            ident = row[1] if isinstance(row[1], str) and row[1].isascii() and row[1].isdigit() else ""
            found[region] = (_day(row[0]), ident)
    return found


def release(raw: Mapping[str, Any] | None, lang: str) -> Release | None:
    """What a game of `dates.json` says to somebody who reads `lang`; None when it says nothing."""
    if raw is None:
        return None
    region, country, tongue = _PLACES.get(lang, _PLACES["en"])
    store = _store(raw.get("eshop"))
    day, ident = store.get(region, (None, ""))
    url = _PAGE.format(country, tongue, ident) if ident else None
    if url is None:
        other = next((r for r in _HOMES if r in store and store[r][1]), None)
        url = _PAGE.format(*_HOMES[other], store[other][1]) if other else None
    day = day or min((d for d, _ in store.values() if d), default=None)
    expected = raw.get("expected")
    if day is None and isinstance(expected, list) and len(expected) == 2 and (first := _day(expected[0])):
        if expected[1] == "day":
            day = first
        elif expected[1] in _VAGUE:
            return Release(precision=expected[1], first=first, url=url)
    return Release(day=day, url=url) if day or url else None


def line(title_id: str, day: str, url: str | None, name: str) -> str:
    """A release as the facts of a notice hold it, one line per game."""
    return "\t".join((title_id, day, url or "", " ".join(name.split())))


def lines(facts: Mapping[str, str]) -> list[tuple[str, str, str, str]]:
    """The (title id, day, address, name) of the releases a notice tells of."""
    found = (row.split("\t") for row in facts.get("out", "").split("\n"))
    return [(row[0], row[1], row[2], row[3]) for row in found if len(row) == 4]
