# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The menu: what each role sees, in one place, so the templates only draw it.

Groups hold entries, an entry holds one page or several, shown as tabs under its title (the settings, which have too
many for tabs, list theirs on their first page: settings.py). A page says which one it is
with ``active`` (the key of its tab), and ``base.html`` draws the title, the tabs and the marks from that. To add a
page: a `Tab` here, its rule in ``permissions.py``, its key for `active`; nothing else has to know.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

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
        found = {entry.key: entry for entry in self.entries}
        return [found[key] for key in _BAR if key in found][:4]

    @property
    def rest(self) -> str:
        """The marks of what the bar does not show: they go on its Menu button."""
        shown = self.bar
        return " ".join(entry.marks for entry in self.entries if entry not in shown)

    def at(self, active: str) -> Entry | None:
        return next((entry for entry in self.entries if entry.holds(active)), None)

    @property
    def pages(self) -> list[dict[str, str]]:
        """Every page, for the search box: a tab says which entry it is in when its own name differs."""
        found = []
        for entry in self.entries:
            for n, tab in enumerate(entry.tabs):
                name, hint = (tab.label, entry.label) if n else (entry.label, tab.label)
                hint = hint if hint != name else ""
                found.append({"label": name, "hint": hint, "href": tab.href, "icon": entry.icon})
        return found


def total(badges: Mapping[str, Mapping[str, Any]], marks: str) -> dict[str, Any] | None:
    """The counts of several pages as one: their sum, with the most urgent level."""
    held = [badges[key] for key in marks.split() if key in badges]
    if not held:
        return None
    level = next(lv for lv in _LEVELS if any(b["level"] == lv for b in held))
    return {"n": sum(b["n"] for b in held), "level": level}


def build(role: str | None, developer: bool, _: Callable[..., str], *, far: bool = True, line: bool = True) -> Menu:
    """The menu for a role; `None` (the sign-in page) has none. `far`: a source is a shop or a slow folder; `line`: the
    waiting line is of some use here."""
    if role is None:
        return Menu(())

    def entry(key: str, label: str, icon: str, *tabs: tuple[str, str, str]) -> Entry | None:
        # Each role is offered what the table of permissions lets it open, and nothing else
        allowed = tuple(Tab(k, name, "/admin/" + path) for k, name, path in tabs if may(role, "GET", "/admin/" + path))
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
        if may(role, "GET", href)
    )
    return Menu(tuple(Group(label, entries) for label, entries in drawn if entries), deeds)
