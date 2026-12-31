# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What a person sees and does of the games they send to their consoles: which console a game may go to, and what became
of those sent (`pickups.py` keeps them, with the SDK's rules).

Every console is looked up among the devices of the account that signed in: an id a browser sends is only ever compared
with those. A console shows why it cannot be chosen, and the server checks again when the form comes. A person may have
a thousand consoles: a page lists the latest used, a name finds the others, and they can all be sent a game at once.
"""

from __future__ import annotations

import secrets
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import batched
from typing import TYPE_CHECKING, Any

from lantern import ratings
from lantern.pickups import CONSOLES_LIMIT
from lantern.server.http import ProblemError
from lantern.server.pickups import StoredPickup
from lantern.text import caseless

from lantern_bridge.pickups import LIMITS, SCOPE, withdrawn

if TYPE_CHECKING:
    from lantern.models import RatingCap
    from lantern.server import LanternApp
    from lantern.server.accounts import User

    from lantern_bridge.accounts import BridgeAccounts
    from lantern_bridge.runtime import Runtime

#: Consoles listed at once on the page of a game; the others are found by their name.
CONSOLES = 12
#: On the page of what was sent: games on one page, consoles under each, and consoles on the page of one game.
GAMES, UNDER, ROWS = 20, 5, 100
#: What the chips of that page show.
SHOWS: Mapping[str, frozenset[str]] = {
    "way": frozenset({"waiting", "seen", "queued"}),
    "done": frozenset({"installed"}),
    "not": frozenset({"declined", "failed", "expired"}),
}
#: Each state as the page says it, how it looks, and how far the game went: from the bridge (0) to the console (3).
STATES: Mapping[str, tuple[str, str, int]] = {
    "waiting": ("Waits for the console", "wait", 0),
    "seen": ("Shown on the console", "wait", 1),
    "queued": ("Accepted: the console downloads it", "go", 2),
    "installed": ("Installed", "ok", 3),
    "declined": ("Declined on the console", "off", 1),
    "failed": ("Not installed", "bad", 2),
    "expired": ("The console never came for it", "off", 0),
}
REASONS: Mapping[str, str] = {
    "space": "There is no room left on the console.",
    "incompatible": "This console cannot run it.",
    "gone": "The server no longer had the game.",
    "download": "The download failed.",
    "install": "The installation failed.",
    "other": "Something went wrong on the console.",
}
#: Why a console cannot be chosen, as its line says it.
WHY: Mapping[str, str] = {
    "here": "Has this game already",
    "coming": "Already on its way",
    "age": "Its age limit hides this game",
    "none": "Takes no game sent from here",
    "suspended": "Suspended by the person who runs the server",
    "full": "Too many games already wait for it",
}


@dataclass(frozen=True, slots=True)
class Place:
    """A console of this person, for one game. `state`: `free`, or a key of `WHY`."""

    id: str
    name: str
    state: str
    accept: str  # "ask" or "auto"
    online: bool
    last: str | None  # when it was last used

    @property
    def free(self) -> bool:
        return self.state == "free"


@dataclass(frozen=True, slots=True)
class Row:
    """A game sent to one console, as it stands."""

    pickup: StoredPickup
    console: str
    online: bool

    @property
    def words(self) -> str:
        return STATES[self.pickup.state][0]

    @property
    def look(self) -> str:
        return STATES[self.pickup.state][1]

    @property
    def step(self) -> int:
        return STATES[self.pickup.state][2]

    @property
    def why(self) -> str | None:
        reason = self.pickup.reason
        return REASONS.get(reason, REASONS["other"]) if self.pickup.state == "failed" and reason else None

    @property
    def again(self) -> bool:
        return self.pickup.state in SHOWS["not"]


@dataclass(slots=True)
class Sent:
    """A game, and the consoles it was sent to."""

    platform: str
    title_id: str
    name: str
    rows: list[Row] = field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.platform}/{self.title_id}"

    @property
    def open(self) -> int:
        return sum(r.pickup.open for r in self.rows)

    @property
    def counts(self) -> list[tuple[str, int]]:
        """How many consoles are at each chip, those with none left out."""
        many = Counter(show for r in self.rows for show, states in SHOWS.items() if r.pickup.state in states)
        return [(show, many[show]) for show in SHOWS if many[show]]


class Sends:
    def __init__(self, lantern: LanternApp, accounts: BridgeAccounts, runtime: Runtime) -> None:
        self.lantern, self.accounts, self.runtime = lantern, accounts, runtime

    def on(self, user: User) -> bool:
        """Whether the pages speak of it to this account: the server lets people send, and this one may."""
        there = self.lantern.pickups_on and self.accounts.pickups is not None
        return there and not user.frozen and {"library", SCOPE} <= set(user.scopes)

    # -- where a game may go ------------------------------------------------------------------------------------------

    def _hidden(self, user: User, title_id: str) -> Callable[[RatingCap | None], bool]:
        """Whether this game is hidden from a console with this age limit. Many share one limit, or have none."""
        found: dict[str, bool] = {}

        def hidden(cap: RatingCap | None) -> bool:
            if (key := repr(cap)) not in found:
                found[key] = self.accounts.limit_of(user.name, cap).hides(title_id)
            return found[key]

        return hidden

    def _holding(self, user: User, platform: str, title_id: str) -> set[str]:
        """The consoles that said they have this game: what each one syncs of what is installed there."""
        store, found = self.accounts.sync if self.runtime.wishes_on else None, set()
        for item in store.read(user.name, "installed", None)[2] if store is not None else ():
            value = item.value
            apps = value.get("apps") if isinstance(value, dict) and value.get("platform") == platform else None
            if isinstance(apps, list) and any(isinstance(a, dict) and a.get("app_id") == title_id for a in apps):
                found.add(item.key)
        return found

    def places(self, user: User, platform: str, title_id: str) -> tuple[list[Place], int]:
        """The consoles of this person, the latest used first, those a game may go to before the others; and how many
        of their devices never said that they take one."""
        said = {c.id: c for c in self.lantern.pickup_consoles(user.name) if c.platform == platform}
        waiting = [p for p in self.lantern.pickups_of(user.name) if p.open]
        many = Counter(p.console for p in waiting)
        coming = {p.console for p in waiting if (p.platform, p.title_id) == (platform, title_id)}
        holding, hidden = self._holding(user, platform, title_id), self._hidden(user, title_id)
        found, silent = [], 0
        for device in self.accounts.devices(user.name):
            console = said.get(device.id)
            if console is None:
                silent += 1
                continue
            if device.frozen:
                state = "suspended"
            elif hidden(ratings.stricter(user.rating_cap, device.rating_cap)):
                state = "age"
            elif console.accept == "none":
                state = "none"
            elif device.id in coming:
                state = "coming"
            elif device.id in holding:
                state = "here"
            else:
                state = "full" if many[device.id] >= LIMITS.per_console else "free"
            online = not device.frozen and self.runtime.traffic.online(device.id)
            found.append(Place(device.id, device.device, state, console.accept, online, device.last_used))
        found.sort(key=lambda p: (caseless(p.name), p.id))
        found.sort(key=lambda p: (p.free, p.online, p.last or ""), reverse=True)
        return found, silent

    def choice(self, user: User, platform: str, title_id: str, text: str = "") -> dict[str, Any]:
        """What the page of a game offers. `text`: a part of the name of the consoles looked for."""
        places, silent = self.places(user, platform, title_id)
        found = _named(places, text)
        return {
            "all": len(places),
            "one": places[0] if len(places) == 1 else None,
            "rows": found[:CONSOLES],
            "more": max(len(found) - CONSOLES, 0),
            "free": sum(p.free for p in found),
            "search": len(places) > CONSOLES,
            "text": text,
            "silent": silent,
            "draw": secrets.token_urlsafe(18),  # this very form: sent twice, it sends the game once
        }

    def send(
        self, user: User, platform: str, title_id: str, *, to: Collection[str] | None, text: str, draw: str
    ) -> tuple[int, int]:
        """Sends a game to these consoles, or to all those the search found (None): how many it left for, and how many
        it could not. ProblemError when the bridge may not do it now."""
        places = self.places(user, platform, title_id)[0]
        chosen = _named(places, text) if to is None else [p for p in places if p.id in to]
        ids = sorted(p.id for p in chosen if p.free or p.state == "coming")  # the same form sent again: the same ids
        gone = 0
        for number, some in enumerate(batched(ids, CONSOLES_LIMIT)):
            try:
                gone += len(
                    self.lantern.leave_pickups(
                        user.name, platform, [title_id], some, client_id=f"{draw}-{number}"
                    ).items
                )
            except ProblemError as problem:
                if problem.status != 409:
                    raise
        return gone, len(chosen) - gone

    # -- what became of them ------------------------------------------------------------------------------------------

    def sent(self, user: User, name: Callable[[User, str], str | None]) -> list[Sent]:
        """The games sent, the latest first, each with the latest word of each console. `name`: as this account may be
        told it; a game its age limit hides is left out."""
        devices = {d.id: d for d in self.accounts.devices(user.name)}
        games: dict[tuple[str, str], Sent] = {}
        seen: set[tuple[str, str, str]] = set()
        for p in self.lantern.pickups_of(user.name):
            device, once = devices.get(p.console), (p.platform, p.title_id, p.console)
            if device is None or once in seen:
                continue
            seen.add(once)
            game = games.get(once[:2])
            if game is None:
                known = name(user, p.title_id) if p.platform == "switch" else None
                game = games[once[:2]] = Sent(p.platform, p.title_id, known or p.name or p.title_id)
            online = not device.frozen and self.runtime.traffic.online(device.id)
            game.rows.append(Row(p, device.device, online))
        for game in games.values():
            game.rows.sort(key=lambda r: caseless(r.console))
        return list(games.values())

    def withdraw(self, user: User, wanted: Callable[[StoredPickup], bool]) -> int:
        """Cancels what waits, takes the rest off the page. What a console said of a game before goes with it."""
        kept, store = self.lantern.pickups_of(user.name), self.accounts.pickups
        same = {(p.platform, p.title_id, p.console) for p in kept if wanted(p)}
        gone = [p for p in kept if (p.platform, p.title_id, p.console) in same]
        if store is not None and gone:
            store.remove(user.name, {p.id for p in gone})
            self.lantern.emit_all([withdrawn(p) for p in gone])
        return len(gone)

    def clear(self, user: User) -> int:
        """Takes off the page every game no console has to answer for any more."""
        waiting = {(p.platform, p.title_id, p.console) for p in self.lantern.pickups_of(user.name) if p.open}
        return self.withdraw(user, lambda p: (p.platform, p.title_id, p.console) not in waiting)

    def again(self, user: User, pickup_id: str) -> str | None:
        """Sends a game a console did not take once more. None when it left, else why not (`PickupRefusal.reason`)."""
        kept = self.lantern.pickups_of(user.name)
        old = next((p for p in kept if p.id == pickup_id and not p.open), None)
        if old is None:
            return None
        if any(d.id == old.console and d.frozen for d in self.accounts.devices(user.name)):
            return "console"
        left = self.lantern.leave_pickups(user.name, old.platform, [old.title_id], [old.console])
        if not left.items:
            return left.refused[0].reason
        before = {
            p.id for p in kept if (p.platform, p.title_id, p.console) == (old.platform, old.title_id, old.console)
        }
        if self.accounts.pickups is not None:  # what it said before is told by the new one
            self.accounts.pickups.remove(user.name, before)
        return None


def _named(places: Sequence[Place], text: str) -> list[Place]:
    wanted = caseless(" ".join(text.split()))
    return [p for p in places if wanted in caseless(p.name)]


def chosen(games: Iterable[Sent], show: str) -> list[Sent]:
    """The games with a console at this chip, and those consoles alone; all of them for another word."""
    states = SHOWS.get(show)
    if states is None:
        return list(games)
    out = []
    for g in games:
        if rows := [r for r in g.rows if r.pickup.state in states]:
            out.append(Sent(g.platform, g.title_id, g.name, rows))
    return out
