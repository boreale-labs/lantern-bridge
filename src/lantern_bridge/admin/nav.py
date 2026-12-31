# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The menu: what each person sees, in one place, so the templates only draw it (_frame.html). One menu for every
page of the bridge: what is one's own first (the places of account/places.py), then what one's roles open.

Groups hold entries, an entry holds one page or several, shown as tabs under its title (the settings, which have too
many for tabs, list theirs on their first page: settings.py). A page says which one it is
with ``active`` (the key of its tab), and ``base.html`` draws the title, the tabs and the marks from that. To add a
page: a `Tab` here, its rule in ``permissions.py``, its key for `active`; nothing else has to know.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, replace
from typing import Any

from lantern_bridge.account.places import Places
from lantern_bridge.admin import settings
from lantern_bridge.admin.permissions import may

#: What the bar at the bottom of a phone offers beside the menu: the first four of these the role may open.
_BAR = ("home", "library", "messages", "consoles", "activity", "accounts")
_LEVELS = ("bad", "wait", "info")


@dataclass(frozen=True)
class Tab:
    key: str  # what a page gives as `active`, and the key of its count in `Admin.badges`
    label: str
    href: str


@dataclass(frozen=True)
class Entry:
    key: str
    label: str
    icon: str  # a name of _icons.html
    tabs: tuple[Tab, ...]  # never empty: the first is where the entry leads
    own: bool = False  # one of the person's own pages: no right opens it, and its dot is drawn once, not followed
    bar: str = ""  # its name in the bar of a phone, when the menu's does not fit there

    @property
    def href(self) -> str:
        return self.tabs[0].href

    @property
    def marks(self) -> str:
        """The keys whose counts this entry sums, as the script reads them."""
        return " ".join(tab.key for tab in self.tabs)

    def strip(self, active: str) -> list[tuple[str, str, bool, str]]:
        """The tabs as _parts.html draws them: name, address, whether it is this page, the marks of its dot."""
        return [(tab.label, tab.href, tab.key == active, tab.key) for tab in self.tabs]

    def holds(self, key: str) -> bool:
        return any(tab.key == key for tab in self.tabs)


@dataclass(frozen=True)
class Group:
    label: str  # empty for the home page, which stands alone
    entries: tuple[Entry, ...]


@dataclass(frozen=True)
class Menu:
    groups: tuple[Group, ...]
    deeds: tuple[dict[str, str], ...] = ()  # what the search box offers to do, beside the pages

    @property
    def entries(self) -> list[Entry]:
        return [entry for group in self.groups for entry in group.entries]

    @property
    def bar(self) -> list[Entry]:
        """The shortcuts of a phone on the pages of the administration."""
        found = {entry.key: entry for entry in self.entries}
        return [found[key] for key in _BAR if key in found][:4]

    @property
    def own_bar(self) -> list[Entry]:
        """The shortcuts of a phone on one's own pages."""
        return [entry for entry in self.entries if entry.own]

    @property
    def runs(self) -> bool:
        """Whether the menu holds pages that a right opens."""
        return any(not entry.own for entry in self.entries)

    def rest(self, shown: list[Entry]) -> str:
        """The marks of what a bar does not show: they go on its Menu button."""
        return " ".join(entry.marks for entry in self.entries if entry not in shown and not entry.own)

    def at(self, active: str) -> Entry | None:
        return next((entry for entry in self.entries if entry.holds(active)), None)

    @property
    def pages(self) -> list[dict[str, str]]:
        """Every page, for the search box: a tab says which entry it is in when its own name differs."""
        found = []
        for entry in (e for e in self.entries if not e.own):  # one's own are listed by places.py
            for n, tab in enumerate(entry.tabs):
                name, hint = (tab.label, entry.label) if n else (entry.label, tab.label)
                hint = hint if hint != name else ""
                found.append({"label": name, "hint": hint, "href": tab.href, "icon": entry.icon})
        return found


def joined(menu: Menu, places: Places | None, _: Callable[..., str]) -> Menu:
    """One menu from the two: a person's own places, then what their roles open. Somebody without a role has the first
    part alone, without a heading, so nothing says there is another."""
    if places is None:
        return menu
    own = tuple(
        Entry(
            f"own-{place.key}",
            place.label,
            place.icon,
            tuple(Tab(f"own-{tab.key}", tab.label, tab.href) for tab in place.tabs),
            own=True,
        )
        for place in places.all
    )
    if not menu.groups:
        return Menu((Group("", own),))
    # "Home" is the person's own: the page that sums up the bridge takes another name in the menu
    first = menu.groups[0]
    named = tuple(replace(e, label=_("Overview"), bar=e.label) if e.key == "home" else e for e in first.entries)
    groups = (Group(_("My space"), own), Group(_("Administration"), named), *menu.groups[1:])
    return Menu(groups, menu.deeds)


def total(badges: Mapping[str, Mapping[str, Any]], marks: str) -> dict[str, Any] | None:
    """The counts of several pages as one: their sum, with the most urgent level."""
    held = [badges[key] for key in marks.split() if key in badges]
    if not held:
        return None
    level = next(lv for lv in _LEVELS if any(b["level"] == lv for b in held))
    return {"n": sum(b["n"] for b in held), "level": level}


def build(
    role: str | None,
    developer: bool,
    _: Callable[..., str],
    *,
    far: bool = True,
    line: bool = True,
    off: Collection[str] = (),
) -> Menu:
    """The menu for a role; `None` (the sign-in page) has none. `far`: a source is a shop or a slow folder; `line`: the
    waiting line is of some use here; `off`: the pages of the services that are turned off (services.py)."""
    if role is None:
        return Menu(())

    def entry(key: str, label: str, icon: str, *tabs: tuple[str, str, str]) -> Entry | None:
        # Each role is offered what the table of permissions lets it open, and nothing else
        allowed = tuple(
            Tab(k, name, "/admin/" + path)
            for k, name, path in tabs
            if k not in off and may(role, "GET", "/admin/" + path)
        )
        return Entry(key, label, icon, allowed) if allowed else None

    accounts, consoles, sources = _("Accounts"), _("Consoles"), _("Sources")
    groups = (
        ("", [entry("home", _("Home"), "home", ("overview", _("Home"), ""))]),
        (
            _("Content"),
            [
                entry(
                    "library",
                    _("Library"),
                    "library",
                    ("library", _("Library"), "library"),
                    ("homebrew", _("Homebrew"), "homebrew"),
                    ("cleanup", _("Clean up"), "library/cleanup"),
                    ("inbox", _("Arrivals"), "library/arrivals"),
                    # What a far source sent is only kept where there is one
                    *([("kept", _("Kept games"), "library/kept")] if far else []),
                ),
                entry(
                    "sources",
                    sources,
                    "sources",
                    ("sources", sources, "sources"),
                    ("bridges", _("Linked bridges"), "bridges"),
                    ("mirrors", _("Mirrors"), "mirrors"),
                    ("standby", _("Standby"), "standby"),
                    ("tasks", _("Tasks"), "tasks"),
                ),
            ],
        ),
        (
            _("People"),
            [
                entry(
                    "accounts",
                    accounts,
                    "accounts",
                    ("accounts", accounts, "accounts"),
                    ("pairings", _("Pairings"), "pairings"),
                    ("invitations", _("Invitations"), "invitations"),
                ),
                entry(
                    "consoles",
                    consoles,
                    "consoles",
                    ("devices", consoles, "devices"),
                    ("app-backups", _("App backups"), "app-backups"),
                ),
                entry("requests", _("Game requests"), "requests", ("requests", _("Game requests"), "requests")),
                entry(
                    "messages",
                    _("Messages"),
                    "messages",
                    ("messages", _("Conversations"), "messages"),
                    ("messages-outbox", _("To send"), "messages/outbox"),
                    ("messages-sent", _("Messages sent"), "messages/sent"),
                ),
            ],
        ),
        (
            _("Monitoring"),
            [
                entry(
                    "activity",
                    _("Activity"),
                    "activity",
                    ("activity", _("Activity"), "activity"),
                    ("traffic", _("Traffic"), "activity/traffic"),
                    ("network", _("Network"), "activity/network"),
                    *([("queue", _("Waiting line"), "activity/queue")] if line else []),
                ),
                entry("statistics", _("Statistics"), "statistics", ("statistics", _("Statistics"), "statistics")),
            ],
        ),
        (
            _("Bridge"),
            [
                entry(
                    "settings",
                    _("Settings"),
                    "settings",
                    ("config", _("Settings"), "config"),
                    *(
                        (f"config-{x.key}", _(x.label), x.href.removeprefix("/admin/"))
                        for x in settings.TOPICS.values()
                        if far or x.key != "cache"  # as the page Kept games, above
                    ),
                ),
                entry(
                    "health",
                    _("Health and logs"),
                    "health",
                    ("status", _("Health"), "status"),
                    ("maintenance", _("Maintenance"), "maintenance"),
                    ("diagnostic", _("Diagnostic"), "diagnostic"),
                    ("logs", _("Logs"), "logs"),
                    *([("developer", _("Developer"), "developer")] if developer else []),
                ),
            ],
        ),
    )
    drawn = ((label, tuple(e for e in entries if e is not None)) for label, entries in groups)
    deeds = tuple(
        {"label": label, "href": href, "icon": "plus"}
        for label, href in (
            (_("Invite someone"), "/admin/invitations/new"),
            (_("New message"), "/admin/messages/new"),
            (_("Add a source"), "/admin/sources#add"),
        )
        if may(role, "GET", href) and not ("messages" in off and href == "/admin/messages/new")
    )
    return Menu(tuple(Group(label, entries) for label, entries in drawn if entries), deeds)
