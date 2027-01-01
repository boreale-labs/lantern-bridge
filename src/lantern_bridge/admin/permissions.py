# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What may be done in the administration: named permissions, the roles made of them, and which one each request
needs. The gate, the menu and the pages' buttons all read this one table. The roles one makes are in ``roles.py``.

A permission is ``area.verb``. A role is a set of permissions; the four of ``auth.ROLES`` each hold what the ones
before them hold. A request no rule names needs ``system.manage``, which only the administrator and the owner have: a
route added without thinking about this is closed to the others, not open to them (and ``tests/test_permissions.py``
fails until it is named here).
"""

from __future__ import annotations

import re
from collections.abc import Collection

#: The built-in roles, from the least to the most: each may do what the ones before it may.
ROLES = ("observer", "manager", "admin", "owner")
#: What anybody signed in may do: their own session, sign-in and notifications, and the pages' files.
SIGNED_IN = ""

_OBSERVER = frozenset({"dashboard.view", "library.view"})
_MANAGER = _OBSERVER | {
    "accounts.manage",  # the accounts of the people who play
    "devices.manage",  # pairing, the consoles, the invitations
    "app_backups.manage",
    "news.publish",
    "statistics.view",
    "requests.manage",  # the games people ask for
    "queue.manage",
    "journal.export",
}
_ADMIN = _MANAGER | {
    "accounts.logins",  # tying an account to a user of an AeroFoil, which holds the name of a secret
    "accounts.advanced_rights",  # the scopes that reach further than playing (`presets.ADVANCED_SCOPES`)
    "statistics.curate",
    "library.manage",
    "inbox.manage",  # the arrival folder: what is filed, set aside, taken back
    "sheets.edit",  # what is written in place of what the sources say of a game
    "homebrew.manage",
    "sources.manage",
    "settings.manage",
    "messages.manage",
    "maintenance.manage",
    "bridges.manage",  # the linked bridges and the mirrors
    "standby.view",
    "access.view",
    "api_tokens.view",
    "api_tokens.revoke",
    "sessions.manage",
    "system.view",  # the tasks, the logs, the diagnostic, the developer's mode, the first steps
    "system.manage",
}
_OWNER = _ADMIN | {
    "roles.manage",  # the roles, and which accounts hold them
    "access.manage",  # who may reach the library and these pages
    "api_tokens.create",
    "backups.manage",  # backups, export and import
    "standby.manage",
}

#: What each built-in role may do.
ROLE_PERMISSIONS: dict[str, frozenset[str]] = dict(zip(ROLES, (_OBSERVER, _MANAGER, _ADMIN, _OWNER), strict=True))
#: Every permission there is.
PERMISSIONS: frozenset[str] = frozenset(_OWNER)

#: What a permission cannot be used without: a role holding it holds these too.
_NEEDS = {
    "library.manage": ("library.view",),
    "sheets.edit": ("library.view",),
    "inbox.manage": ("library.view",),
    "statistics.curate": ("statistics.view",),
    "accounts.logins": ("accounts.manage",),
    "accounts.advanced_rights": ("accounts.manage",),
    "bridges.manage": ("accounts.manage", "devices.manage"),  # its pages make accounts and invite consoles
    "access.manage": ("access.view",),
    "api_tokens.revoke": ("api_tokens.view",),
    "api_tokens.create": ("api_tokens.view",),
    "standby.manage": ("standby.view",),
    "system.manage": ("system.view",),
}

#: The permission a person needs to hand a right of the API to a token: nobody makes a token that does more than they.
TOKEN_RIGHTS = {
    "status.read": "dashboard.view",
    "sources.scan": "system.manage",
    "sources.hash": "system.manage",
    "mirrors.run": "bridges.manage",
    "maintenance.write": "maintenance.manage",
    "library.read": "library.view",
    "library.match": "library.manage",
    "library.convert": "library.manage",
    "library.pin": "library.manage",
    "homebrew.write": "homebrew.manage",
    "sheets.write": "sheets.edit",
    "sheets.age": "sheets.edit",
    "files.delete": "library.manage",
    "inbox.read": "inbox.manage",
    "inbox.undo": "inbox.manage",
    "people.read": "accounts.manage",
    "accounts.write": "accounts.manage",
    "people.delete": "accounts.manage",
    "devices.write": "devices.manage",
    "pairings.approve": "devices.manage",
    "invitations.write": "devices.manage",
    "queue.write": "queue.manage",
    "requests.read": "requests.manage",
    "requests.ask": "requests.manage",
    "requests.answer": "requests.manage",
    "messages.read": "messages.manage",
    "messages.send": "messages.manage",
    "journal.read": "journal.export",
    "statistics.read": "statistics.view",
    "settings.read": "settings.manage",
    "settings.write": "settings.manage",
    "backup.run": "backups.manage",
    "webhooks.run": "settings.manage",
}


def complete(held: Collection[str]) -> frozenset[str]:
    """These permissions, with what they cannot do without and the home page every role opens."""
    found = {*held, "dashboard.view"}
    for permission in held:
        found.update(_NEEDS.get(permission, ()))
    return frozenset(found)


_READS = ("GET", "HEAD")

#: (path, permission, whether the rule is for reading only). The first rule that fits wins.
_RULES: tuple[tuple[re.Pattern[str], str, bool], ...] = tuple(
    (re.compile(pattern), permission, reads)
    for pattern, permission, reads in (
        # One's own: signing out, password, second factor, passkeys, notifications.
        (r"/admin/(logout|me(/.+)?|notifications(/.*)?)", SIGNED_IN, False),
        (r"/admin/static/.+", SIGNED_IN, True),
        (r"/admin/roles(/.*)?", "roles.manage", False),
        (r"/admin/accounts/[^/]+/roles", "roles.manage", False),  # which roles an account holds
        (r"/admin/(config/(export|import|transfer|backup(/.*)?)|start/backup)", "backups.manage", False),
        # Whose copies are here, and which machine gives the games
        (r"/admin/start/services", "settings.manage", False),
        (r"/admin/standby", "standby.view", True),
        (r"/admin/standby(/.+)?", "standby.manage", False),
        (r"/admin/config/(access|two-factor)", "access.view", True),
        (r"/admin/config/(access|two-factor)", "access.manage", False),
        # The tokens of the API: reading the page, ending one that leaked, making one
        (r"/admin/config/api", "api_tokens.view", True),
        (r"/admin/config/api/(revoke|limit)", "api_tokens.revoke", False),
        (r"/admin/config/api/token/[^/]+", "api_tokens.view", True),
        (r"/admin/config/api(/.*)?", "api_tokens.create", False),
        (r"/admin/config/(sources(/.*)?)", "sources.manage", False),
        (r"/admin/(sources|connections(/.*)?)", "sources.manage", False),
        (r"/admin/config/services/rights", "accounts.manage", False),
        (r"/admin/config(/.*)?", "settings.manage", False),
        (r"/admin/accounts/[^/]+/login(/remove)?", "accounts.logins", False),
        (r"/admin/statistics/messages", "statistics.curate", False),
        (r"/admin/statistics/rankings/.+", "statistics.curate", False),
        (r"/admin/statistics(/.*)?", "statistics.view", False),
        # Asking a linked bridge for a game, and sharing the one it asks for
        (r"/admin/requests/(ask|unask|share)", "bridges.manage", False),
        (r"/admin/requests(/.*)?", "requests.manage", False),
        (r"/admin/accounts(/.*)?", "accounts.manage", False),
        (r"/admin/(pair|pairings|devices|holds|invitations)(/.*)?", "devices.manage", False),
        (r"/admin/app-backups(/.*)?", "app_backups.manage", False),
        (r"/admin/news(/.*)?", "news.publish", False),
        (r"/admin/activity/export", "journal.export", False),
        (r"/admin/activity/queue", "dashboard.view", True),
        (r"/admin/activity/queue", "queue.manage", False),
        # Saying which game an ignored file is (the list of the ignored files is for whoever reads the library)
        (r"/admin/library/ignored/.+", "library.manage", False),
        (
            r"/admin(/find|/api/state|/api/badges|/activity(/traffic|/network)?|/live|/status|/maintenance/bar)?",
            "dashboard.view",
            True,
        ),
        (r"/admin/library/arrivals(/.*)?", "inbox.manage", False),
        (r"/admin/library/[^/]+/sheet", "sheets.edit", False),
        # What the folders could do without, with its paths on this machine
        (r"/admin/library/cleanup(/.*)?", "library.manage", False),
        (r"/admin/library(/.*)?", "library.view", True),
        (r"/admin/(library/.+|scan)", "library.manage", False),
        (r"/admin/homebrew(/.*)?", "homebrew.manage", False),
        (r"/admin/messages(/.*)?", "messages.manage", False),
        (r"/admin/maintenance(/.*)?", "maintenance.manage", False),
        (r"/admin/(bridges|mirrors)(/.*)?", "bridges.manage", False),
        (r"/admin/sessions(/.*)?", "sessions.manage", False),
        (r"/admin/(tasks(/.*)?|logs(/.*)?|diagnostic(\.json)?|developer(/.*)?|start(/address)?)", "system.view", False),
    )
)

#: The changes somebody at an open session must not make by the session alone: the password or the code is asked again
#: when the last check is old (`Admin.confirmed`). What only closes (revoking, ending sessions) stays quick.
_CONFIRMED = tuple(
    re.compile(pattern)
    for pattern in (
        r"/admin/me/two-factor/(start|codes|off)",
        r"/admin/me/passkeys/(start|remove)",
        r"/admin/me/feed(/renew)?",
        r"/admin/me/email",
        r"/admin/roles(/.*)?",
        r"/admin/config/(access|two-factor|import|backup(/(key|key/new|copy|check|offsite(/(trust|check|remove))?))?|undo)",
        # The tokens of the API, and where the webhooks send
        r"/admin/config/api(/new)?",
        r"/admin/config/webhooks(/[^/]+/(edit|allow|secret))?",
        # An account, and the way in to its pages
        r"/admin/accounts/[^/]+/(access|delete|two-factor|roles)",
        # Which machine gives the games of a bridge
        r"/admin/standby/(leave/[^/]+|held/[^/]+/accept|back|open)",
        # A bridge that makes accounts here from now on
        r"/admin/bridges/copied/[^/]+/accept",
    )
)


def confirmed(path: str) -> bool:
    """Whether a form sent there needs a fresh check of who sends it."""
    return any(pattern.fullmatch(path.rstrip("/")) for pattern in _CONFIRMED)


def rule(method: str, path: str) -> str | None:
    """The permission the table names for this request (``SIGNED_IN``: none beyond being signed in); None when no rule
    names it."""
    path = re.split(r"[?#]", path, maxsplit=1)[0].rstrip("/") or "/admin"
    for pattern, permission, reads in _RULES:
        if pattern.fullmatch(path) and (not reads or method.upper() in _READS):
            return permission
    return None


def needed(method: str, path: str) -> str:
    """The permission this request needs."""
    found = rule(method, path)
    return "system.manage" if found is None else found


def holds(role: str | None, permission: str) -> bool:
    """Whether an operator of `role` has `permission`. A role one made says so itself (`roles.Granted`); any other name
    this version does not know has none."""
    granted: frozenset[str] | None = getattr(role, "permissions", None)
    if granted is None:
        granted = ROLE_PERMISSIONS.get(role or "")
    return granted is not None and (permission == SIGNED_IN or permission in granted)


def minimum(method: str, path: str) -> str:
    """The least of the built-in roles that may make this request."""
    permission = needed(method, path)
    return next(role for role in ROLES if holds(role, permission))


def may(role: str | None, method: str, path: str) -> bool:
    """Whether an operator of `role` may make this request."""
    return holds(role, needed(method, path))
