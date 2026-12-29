# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The games and the series a person follows: they are told when something new comes to the library for them.

A game followed tells of the game itself, its updates and its DLC; a series, of its games when they come. The series
are Atlas's, known by their Wikidata id, so that a name that changes loses nobody. The follows are kept with the
choices of the notices (`notices.sqlite3`); who is told, and when, is in `notice_events.py`.

What a page finds here is what the strictest age limit among the account and its consoles lets through, as a notice is
read away from the consoles: a series with no game a person may see is not found.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from lantern_bridge.feeds.content import title_of
from lantern_bridge.identify import edition_title

if TYPE_CHECKING:
    from lantern_bridge.runtime import Runtime

GAME, SERIES = "game", "series"
MOST = 200  # followed by one person
#: What came of a game, the most important first.
BASE, UPDATE, DLC = PARTS = ("base", "update", "dlc")
_GAME_ID = re.compile(r"[0-9A-F]{16}")


@dataclass(frozen=True, slots=True)
class Follow:
    what: str  # GAME or SERIES
    id: str  # a title id, or the id of a series
    label: str  # its name when it was followed, for the day nothing here knows it any more
    at: float


def part_of(app_id: str, first: bool) -> tuple[str, str] | None:
    """The game something that came belongs to, and what it is. None for a DLC that only has a newer version."""
    title, low = title_of(app_id), int(app_id, 16) & 0x1FFF
    if low == 0 or edition_title(app_id) is not None:
        return title, BASE if first else UPDATE
    if low == 0x800:
        return title, UPDATE
    return (title, DLC) if first else None


def came(parts: Mapping[str, Collection[str]]) -> str:
    """What came for each game, as the facts of a notice hold it."""
    return "\n".join(f"{title} {part}" for title, mine in parts.items() for part in PARTS if part in mine)


def named(facts: Mapping[str, str], name: Callable[[str], str | None], t: Callable[..., str]) -> list[str]:
    """The games of a notice this person may see, each with what came for it when the notice says so."""
    parts: dict[str, set[str]] = {}
    for line in facts.get("came", "").split("\n"):
        title, _, part = line.partition(" ")
        parts.setdefault(title, set()).add(part)
    out = []
    for title in dict.fromkeys(i for i in facts.get("games", "").split("\n") if i):
        if (game := name(title)) is None:
            continue
        mine = parts.get(title, set())
        if BASE in mine:
            game = t("{game}: new game", game=game)
        elif said := [t(word) for part, word in ((UPDATE, "update"), (DLC, "DLC")) if part in mine]:
            game = t("{game}: {what}", game=game, what=", ".join(said))
        out.append(game)
    return out


@dataclass(frozen=True, slots=True)
class Series:
    id: str
    name: str
    games: tuple[str, ...]  # those of the library


class Shelf:
    """The series of the library's games, made once for each state of the library and of Atlas's copy."""

    def __init__(self, runtime: Runtime) -> None:
        self.runtime = runtime
        self._lock = threading.Lock()
        self._made: tuple[tuple[object, ...], dict[str, Series]] | None = None

    def series(self) -> dict[str, Series]:
        atlas, projection = self.runtime.atlas, self.runtime.projection
        if atlas is None:
            return {}
        state = (projection.edition, atlas.fetched)
        with self._lock:
            if self._made is None or self._made[0] != state:
                names: dict[str, str] = {}
                games: dict[str, list[str]] = {}
                for title in dict.fromkeys(app.title_id for app in projection.library.apps()):
                    for ident, name in atlas.series(title):
                        names.setdefault(ident, name)
                        games.setdefault(ident, []).append(title)
                self._made = (state, {i: Series(i, name, tuple(games[i])) for i, name in names.items()})
            return self._made[1]

    def same(self, title_id: str) -> str:
        """The id a game is compared by: its regional editions are one game."""
        atlas = self.runtime.atlas
        return (atlas.edition_of(title_id) if atlas is not None else None) or title_id


def game_id(text: str) -> bool:
    """Whether this is the id of a game, not of an update or a DLC."""
    return _GAME_ID.fullmatch(text) is not None and int(text, 16) & 0x1FFF == 0


def matching(text: str, names: Iterable[tuple[str, str]]) -> list[str]:
    """The keys whose name holds every word of `text`: the names that begin with it first, then from A."""
    words = text.casefold().split()
    found = [(key, low) for key, name in names if words and all(w in (low := name.casefold()) for w in words)]
    begins = " ".join(words)
    return [key for key, low in sorted(found, key=lambda one: (not one[1].startswith(begins), one[1], one[0]))]
