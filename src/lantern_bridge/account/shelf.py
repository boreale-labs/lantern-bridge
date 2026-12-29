# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The library as an account browses it on its own pages: the games it may download, and nothing that tells of the
others.

A game an age limit hides is not counted, not named by a search, and not told apart from one the server does not have
(spec § 5.6 and § 24.1). So what the server lacks is only ever proposed to an account without a limit: to the others,
"we do not have it" would say that it was not merely hidden.

The games of a friend's bridge are hidden in the same way from whoever was not chosen to see them. One shelf serves
every account from which the same is hidden, and is kept until something of the library changes.
"""

from __future__ import annotations

import heapq
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from lantern.server.accounts import User

from lantern_bridge.accounts import BridgeAccounts
from lantern_bridge.arrivals import Arrivals, game_of
from lantern_bridge.catalog import (
    CONSOLES,
    FIGURES,
    Page,
    TitleInfo,
    build,
    by_figure,
    cut,
    figured,
    fits,
    themes_of,
)
from lantern_bridge.finding import plain, rank, words
from lantern_bridge.sight import Limit
from lantern_bridge.telemetry import Sheet

if TYPE_CHECKING:
    from lantern_bridge.runtime import Runtime

NEW_DAYS = 30  # how long a game or an update is new here
_AGAIN = 300.0  # seconds before what is new is looked at again
PROPOSED = 6  # games of Atlas, for a search the library does not answer
#: What the shelf can be narrowed to, beside words, a genre and a console.
ONLY = ("new", "mine", "updates")
SORTS = ("name", "new", "size", *FIGURES)


@dataclass(frozen=True, slots=True)
class New:
    """What came lately for a game."""

    kind: str  # "game", or "update"
    version: str  # as the game writes it; empty when nobody said it
    at: datetime


@dataclass(frozen=True, slots=True)
class On:
    """A game on one of the person's consoles."""

    device: str
    version: str  # as the game writes it; empty when nobody said it
    late: bool  # this server has a version beyond it
    newer: str  # that version, likewise


@dataclass(frozen=True, slots=True)
class Shelf:
    titles: dict[str, TitleInfo]  # by name
    names: dict[str, str]  # title id -> the name as a search reads it
    genres: list[str]
    consoles: tuple[str, ...]
    themes: list[str]
    figures: tuple[bool, bool]  # whether a game here has a press score, a figure of popularity


@dataclass(frozen=True, slots=True)
class Asked:
    """What the address of the page says."""

    q: str = ""
    genre: str = ""
    console: str = ""
    only: str = ""
    sort: str = "name"
    theme: str = ""
    press: str = ""  # the press's score at least, as the address says it
    buzz: str = ""  # one of catalog.BUZZ

    @property
    def narrowed(self) -> bool:
        return bool(self.q.strip() or self.only or self.filters)

    @property
    def filters(self) -> int:
        """How many of the choices beside the search narrow the list."""
        return sum(map(bool, (self.genre, self.console, self.theme, self.press, self.buzz)))


class Shelves:
    def __init__(self, runtime: Runtime, accounts: BridgeAccounts) -> None:
        self.runtime, self.accounts = runtime, accounts
        self._lock = threading.Lock()
        self._mark: tuple[object, ...] | None = None
        self._all: dict[str, TitleInfo] = {}
        self._shelves: dict[str, Shelf] = {}  # by what is hidden from its readers
        self._new: tuple[float, dict[str, New]] | None = None
        self._atlas: tuple[object, list[tuple[str, str, str]]] | None = None

    def _fresh(self) -> None:
        """Forgets what was made of a library that changed. With the lock."""
        now = self.runtime.projection.mark()
        if self._mark is not None and all(a is b for a, b in zip(self._mark, now, strict=True)):
            return
        titles = build(self.runtime.browser.index, self.runtime.projection).titles.values()
        offered = (t for t in titles if self.runtime.projection.title(t.title_id) is not None)
        self._all = {t.title_id: t for t in sorted(offered, key=lambda t: (plain(t.name), t.title_id))}
        self._shelves.clear()
        self._new = None
        self._mark = now

    def of(self, user: User) -> Shelf:
        """What this account may see."""
        limit = self.accounts.limit(user)
        with self._lock:
            self._fresh()
            held = self._shelves.get(limit.key)
            if held is None:
                held = self._shelves[limit.key] = self._shelf(limit)
            return held

    def _shelf(self, limit: Limit) -> Shelf:
        titles = self._all
        if limit.cap is not None or limit.sight is not None:
            titles = {k: limit.trim(t) for k, t in titles.items() if not limit.hides(k)}
        return Shelf(
            titles,
            {k: plain(t.name) for k, t in titles.items()},
            sorted({g for t in titles.values() for g in t.genres}),
            tuple(c for c in CONSOLES if any(c in t.consoles for t in titles.values())),
            themes_of(titles.values()),
            figured(titles.values()),
        )

    def new(self, user: User) -> dict[str, New]:
        """The games that came or were updated lately, the newest first, each once."""
        shelf = self.of(user)
        with self._lock:
            held = self._new
            if held is None or time.monotonic() - held[0] > _AGAIN:
                held = self._new = (time.monotonic(), self._lately())
        limit, part = self.accounts.limit(user), {"game": "base", "update": "update"}
        return {k: v for k, v in held[1].items() if k in shelf.titles and limit.shows_part(k, part[v.kind])}

    def _lately(self) -> dict[str, New]:
        out: dict[str, New] = {}
        arrivals = Arrivals(self.runtime.history, self.runtime.projection)
        for one in arrivals.latest(now=datetime.now(UTC), days=NEW_DAYS):
            title = game_of(one.id)
            if title is None:  # a homebrew
                continue
            # A version nobody named is only a number of the system's own: it says nothing to a person
            version = "" if one.version == f"v{one.code}" else one.version
            if title == one.id:  # the game itself: that it came says more than its later update
                out[title] = New("game", version if one.code else "", one.at)
            else:
                out.setdefault(title, New("update", version, one.at))
        return out

    def browse(self, user: User, asked: Asked, on: Mapping[str, Sequence[On]], page: int) -> Page:
        """The games asked for, on one page."""
        shelf, sought = self.of(user), words(asked.q)
        new = self.new(user) if asked.only == "new" or asked.sort == "new" else {}

        def keep(t: TitleInfo) -> bool:
            if asked.genre and asked.genre not in t.genres:
                return False
            if asked.console in CONSOLES and asked.console not in t.consoles:
                return False
            if not fits(t, asked.theme, asked.press, asked.buzz):
                return False
            if asked.only == "new" and t.title_id not in new:
                return False
            if asked.only == "mine" and t.title_id not in on:
                return False
            return asked.only != "updates" or any(one.late for one in on.get(t.title_id, ()))

        found = [t for t in shelf.titles.values() if keep(t)]
        if sought:
            ranked = [(r, n, t) for n, t in enumerate(found) if (r := self._rank(shelf, t, sought)) is not None]
            if asked.sort == "name":  # the best answer first
                ranked.sort(key=lambda one: one[:2])
            found = [t for _, _, t in ranked]
        if asked.sort in FIGURES:
            found = by_figure(found, asked.sort)
        elif asked.sort == "size":
            found.sort(key=lambda t: -t.size)
        elif asked.sort == "new":
            place = {title_id: n for n, title_id in enumerate(new)}
            found.sort(key=lambda t: place.get(t.title_id, len(place)))
        return cut(found, page)

    @staticmethod
    def _rank(shelf: Shelf, title: TitleInfo, sought: list[str]) -> int | None:
        found = rank(shelf.names[title.title_id], sought)
        return 4 if found is None and sought == [title.title_id.lower()] else found

    def elsewhere(self, user: User, asked: str) -> list[tuple[str, str]]:
        """Games Atlas knows by these words and this server does not have, as (title id, name): what a person may wish
        for or ask for. Never for an account with an age limit: "we do not have it" would say that it is not hidden. A
        game hidden because only a friend's bridge has it is proposed, as if nobody had it."""
        sought, atlas = words(asked), self.runtime.projection.atlas
        if user.rating_cap is not None or atlas is None or len("".join(sought)) < 2:
            return []
        here = self.of(user).titles
        with self._lock:
            data = atlas.sides["names"].data
            if self._atlas is None or self._atlas[0] is not data:
                self._atlas = data, [(plain(name), key.upper(), name) for key, name in atlas.names()]
            known = self._atlas[1]
        ranked = (
            (r, len(name), name, title_id, shown)
            for name, title_id, shown in known
            if (r := rank(name, sought)) is not None and title_id not in here
        )
        out: dict[str, tuple[str, str]] = {}  # one line for a name, whatever the number of its editions
        for _, _, name, title_id, shown in heapq.nsmallest(PROPOSED * 4, ranked):
            out.setdefault(name, (title_id, shown))
        return list(out.values())[:PROPOSED]


def on_consoles(sheets: Sequence[Sheet], hides: Callable[[str], bool]) -> dict[str, list[On]]:
    """Where the person has each game, as the apps of their consoles say it to this server: only the consoles that
    share their list of games are known."""

    def said(version: str | None) -> str:
        """A code of the system's own (v65536) says nothing to a person."""
        return "" if version is None or re.fullmatch(r"v[0-9]+", version) else version

    out: dict[str, dict[str, On]] = {}
    for sheet in sheets:
        for item in sheet.games or () if sheet.listed else ():
            if item.version is not None and not hides(item.id):
                late = item.newer is not None and not item.elsewhere
                mine = On(sheet.device, said(item.version), late, said(item.newer) if late else "")
                out.setdefault(item.id, {}).setdefault(sheet.device, mine)
    return {title_id: list(devices.values()) for title_id, devices in out.items()}
