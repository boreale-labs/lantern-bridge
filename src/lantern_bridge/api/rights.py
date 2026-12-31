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
    "sources.scan",
    "sources.hash",
    "mirrors.run",
    "maintenance.write",
    "library.read",
    "library.match",
    "library.convert",
    "library.pin",
    "homebrew.write",
    "sheets.write",
    "sheets.age",
    "files.delete",
    "inbox.read",
    "inbox.undo",
    "people.read",
    "accounts.write",
    "people.delete",
    "devices.write",
    "pairings.approve",
    "invitations.write",
    "queue.write",
    "requests.read",
    "requests.ask",
    "requests.answer",
    "messages.read",
    "messages.send",
    "journal.read",
    "statistics.read",
    "settings.read",
    "settings.write",
    "backup.run",
    "webhooks.run",
)

#: Rights only a member's token may hold: what they open is done in the name of an account.
MEMBERS_ONLY = frozenset({"requests.ask"})

#: What a token of the bridge may hold.
BRIDGE_RIGHTS = tuple(right for right in RIGHTS if right not in MEMBERS_ONLY)

#: Ready-made choices. None holds a right that deletes, reaches people or changes the settings.
TEMPLATES: dict[str, tuple[str, ...]] = {
    "read": ("status.read", "library.read", "requests.read"),
    "automation": ("status.read", "sources.scan", "library.read", "requests.read"),
}

#: What a member's token may hold at most, and the scope the account needs for each.
MEMBER_RIGHTS = {"library.read": "library", "requests.read": "requests", "requests.ask": "requests"}

#: The rights of the file of schema 1, each with those that took its place: together they open what it opened, so that
#: a token made before keeps exactly what it could do. Read once, by `TokenStore` and the settings file.
#: To remove, with `taken_over`, after the first release.
_SPLIT: dict[str, tuple[str, ...]] = {
    "status.run": ("sources.scan", "sources.hash", "mirrors.run"),
    "library.write": ("library.match", "library.convert", "library.pin", "homebrew.write"),
    "sheets.write": ("sheets.write", "sheets.age"),
    "people.write": ("accounts.write", "devices.write", "pairings.approve", "invitations.write", "queue.write"),
    "settings.write": ("settings.write", "backup.run", "webhooks.run"),
}


#: What a token may be limited to: some sources of games, some accounts.
SOURCES, ACCOUNTS = "sources", "accounts"
BOTH = (SOURCES, ACCOUNTS)
_WHOLE = (  # what tells of the whole bridge at once: no limit keeps to it
    "journal.read",
    "statistics.read",
    "mirrors.run",
    "maintenance.write",
    "queue.write",
    "settings.read",
    "settings.write",
    "backup.run",
    "webhooks.run",
    "inbox.read",  # the arrival folder is no source of anybody's
    "inbox.undo",
)
#: The rights that open nothing to a token with such a limit; a test compares them with the routes.
CLOSED = {SOURCES: frozenset((*_WHOLE, "homebrew.write")), ACCOUNTS: frozenset((*_WHOLE, "pairings.approve"))}


def taken_over(rights: Collection[str], *, member: bool) -> tuple[str, ...]:
    """The rights of today that open what `rights`, of schema 1, opened. `member`: they are a member's token's, which
    could only ask for games with ``requests.write``; the bridge's own could only answer."""
    asked = {"requests.write": ("requests.ask",) if member else ("requests.answer",)}
    return ordered({new for old in rights for new in (asked.get(old) or _SPLIT.get(old, (old,)))})


#: The rights a route asks for today, those only the events of ``GET /events`` do, and those of a route a member's
#: token opens: the pages say of any other that nothing uses it yet. A lot that adds a route adds its right here; a
#: test compares them with the routes and the events.
ROUTED = frozenset(RIGHTS)
#: Those a route asks for only for some of what it does: no route names them as its own.
IN_ROUTES = frozenset({"sheets.age"})
OF_EVENTS: frozenset[str] = frozenset()
MEMBER_ROUTED = frozenset(MEMBER_RIGHTS)


def ordered(rights: Collection[str]) -> tuple[str, ...]:
    """These rights in the usual order, without those this version does not know."""
    return tuple(r for r in RIGHTS if r in rights)


def for_member(scopes: Collection[str], allowed: Collection[str]) -> tuple[str, ...]:
    """The most a member's token may do: what the settings allow members (`allowed`) and the account's `scopes` give."""
    return tuple(r for r in RIGHTS if r in allowed and MEMBER_RIGHTS.get(r) in scopes)
