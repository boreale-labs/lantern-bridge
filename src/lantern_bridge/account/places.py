# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Where things are in the accounts' own pages: four places, each with its pages.

Home (the consoles and what is new), the games (the library, the wishes, the games sent to a console, the
requests), the messages, and one's own account, whose first page lists the others. A phone shows the four at the bottom
of the screen, a wide one at the top.
To add a page: a `Tab` of a place here, or of `mine` for what is about the account, and its key as `active`.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Tab:
    key: str  # what a page gives as `active`
    label: str
    href: str
    icon: str = ""  # a name of _icons.html
    what: str = ""  # a line under its name, on the page of the account


@dataclass(frozen=True, slots=True)
class Place:
    key: str
    label: str
    icon: str
    tabs: tuple[Tab, ...]  # never empty: the first is where the place leads

    @property
    def href(self) -> str:
        return self.tabs[0].href


@dataclass(frozen=True, slots=True)
class Places:
    all: tuple[Place, ...]
    mine: tuple[Tab, ...]  # what the page of the account lists

    @property
    def pages(self) -> list[dict[str, str]]:
        """Every page, for the search box, with the place it is in when its name is another."""
        found = [
            {"label": tab.label, "hint": place.label if tab.label != place.label else "", "href": tab.href}
            | {"icon": place.icon}
            for place in self.all
            for tab in place.tabs
        ]
        return found + [{"label": tab.label, "hint": tab.what, "href": tab.href, "icon": tab.icon} for tab in self.mine]

    def at(self, active: str) -> Place | None:
        """The place a page is in. Pairing a device starts from home; any other page is one's account's."""
        found = next((p for p in self.all if any(tab.key == active for tab in p.tabs)), None)
        if found is not None or not active:
            return found
        key = {"pair": "home", "game": "games", "share": "games", "site-list": "games"}.get(active, "me")
        return next((p for p in self.all if p.key == key), None)


def build(has: Collection[str], _: Callable[..., str]) -> Places:
    """The places of an account. `has`: what of the server it may use (`Space.has`)."""

    def held(*tabs: Tab) -> tuple[Tab, ...]:
        return tuple(tab for tab in tabs if tab.key in has)

    games = held(
        Tab("games", _("Library"), "/account/games"),
        Tab("wishes", _("My wishes"), "/account/wishes"),
        Tab("upcoming", _("Upcoming"), "/account/upcoming"),
        Tab("follows", _("What I follow"), "/account/follows"),
        Tab("sent", _("Sent to my consoles"), "/account/sent"),
        Tab("requests", _("Game requests"), "/account/requests"),
    )
    messages = held(Tab("messages", _("Messages"), "/account/messages"))
    places = [Place("home", _("Home"), "home", (Tab("home", _("Home"), "/account"),))]
    if games:
        places.append(Place("games", _("Games"), "library", games))
    if messages:
        places.append(Place("messages", _("Messages"), "messages", messages))
    places.append(Place("me", _("My account"), "me", (Tab("me", _("My account"), "/account/me"),)))
    mine = (
        Tab(
            "notifications", _("Notifications"), "/account/notifications", "bell", _("What you are told of, and where")
        ),
        Tab("security", _("Security"), "/account/security", "key", _("Password, passkeys, e-mail address and tokens")),
        *held(Tab("family", _("My family"), "/account/family", "accounts", _("The accounts you look after"))),
        Tab("privacy", _("Who can read what"), "/account/privacy", "eye", _("What others know of this account")),
        *held(
            Tab("activity", _("Activity"), "/account/activity", "activity", _("What your devices did here")),
            Tab("game-saves", _("Game saves"), "/account/game-saves", "save", _("What your consoles saved here")),
            Tab(
                "app-backups",
                _("App backups"),
                "/account/app-backups",
                "archive",
                _("What the apps of your consoles keep here"),
            ),
            Tab(
                "telemetry",
                _("Telemetry"),
                "/account/telemetry",
                "consoles",
                _("What your consoles share, and how to stop it"),
            ),
            Tab("feeds", _("My RSS feeds"), "/account/feeds", "feed", _("What is new, in the feed reader you use")),
            Tab("status", _("Status"), "/account/status", "health", _("Whether the services of this server work")),
        ),
    )
    return Places(tuple(places), mine)
