# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The rights of a token. They are the bridge's own: a Lantern scope says what a console may do, these say what a
script may.

A token of the bridge has the rights its maker ticked. A token of a member (the holder of an account) never goes past
three limits, looked at again on every request: the rights it was made with, those the settings let members have, and
those the account's own scopes give. No right that reaches other people, the settings or the bridge itself is ever
open to a member.
"""

from __future__ import annotations

from collections.abc import Collection

RIGHTS = (
    "status.read",
    "status.run",
    "maintenance.write",
    "library.read",
    "library.write",
    "sheets.write",
    "files.delete",
    "people.read",
    "people.write",
    "people.delete",
    "requests.read",
    "requests.write",
    "messages.read",
    "messages.send",
    "journal.read",
    "statistics.read",
    "settings.read",
    "settings.write",
)

#: Ready-made choices. None holds a right that deletes, reaches people or changes the settings.
TEMPLATES: dict[str, tuple[str, ...]] = {
    "read": ("status.read", "library.read", "requests.read"),
    "automation": ("status.read", "status.run", "library.read", "requests.read"),
}

#: What a member's token may hold at most, and the scope the account needs for each.
MEMBER_RIGHTS = {"library.read": "library", "requests.read": "requests", "requests.write": "requests"}

#: The rights a route asks for today, those only the events of ``GET /events`` do, and those of a route a member's
#: token opens: the pages say of any other that nothing uses it yet. A lot that adds a route adds its right here; a
#: test compares them with the routes and the events.
ROUTED = frozenset(
    {
        "status.read",
        "status.run",
        "maintenance.write",
        "journal.read",
        "statistics.read",
        "library.read",
        "library.write",
        "sheets.write",
        "files.delete",
        "people.read",
        "people.write",
        "people.delete",
        "requests.read",
        "requests.write",
        "messages.read",
        "messages.send",
        "settings.read",
        "settings.write",
    }
)
OF_EVENTS: frozenset[str] = frozenset()
MEMBER_ROUTED = frozenset(MEMBER_RIGHTS)


def ordered(rights: Collection[str]) -> tuple[str, ...]:
    """These rights in the usual order, without those this version does not know."""
    return tuple(r for r in RIGHTS if r in rights)


def for_member(scopes: Collection[str], allowed: Collection[str]) -> tuple[str, ...]:
    """The most a member's token may do: what the settings allow members (`allowed`) and the account's `scopes` give."""
    return tuple(r for r in RIGHTS if r in allowed and MEMBER_RIGHTS.get(r) in scopes)
