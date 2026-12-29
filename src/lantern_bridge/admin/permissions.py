# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What each role may open: the one table the gate, the menu and the pages' buttons all read.

A role goes as far as the roles before it (``auth.ROLES``), so a rule names the lowest role that may. A page or
a gesture no rule names needs an admin: a route added without thinking about this is closed to the observers and
the managers, not open to them.
"""

from __future__ import annotations

import re

from lantern_bridge.admin.auth import rank

#: (path, the lowest role, whether the rule is for reading only). The first rule that fits wins.
_RULES: tuple[tuple[re.Pattern[str], str, bool], ...] = tuple(
    (re.compile(pattern), role, reads)
    for pattern, role, reads in (
        # Everybody: signing out, one's own password, second factor, passkeys and notifications.
        (r"/admin/(logout|me(/.+)?|notifications(/.*)?)", "observer", False),
        # The owner's: the operators, and what takes the whole bridge out or puts one in.
        (r"/admin/operators(/.*)?", "owner", False),
        (r"/admin/config/(export|import|transfer|backup(/.*)?)", "owner", False),
        # Whose copies are here, and which machine gives the games: an admin reads it, only the owner decides.
        (r"/admin/standby", "admin", True),
        (r"/admin/standby/.+", "owner", False),
        # Who may reach the library and these pages: an admin reads it, only the owner changes it.
        (r"/admin/config/(access|two-factor)", "admin", True),
        (r"/admin/config/(access|two-factor)", "owner", False),
        # The tokens of the API are the owner's to make; an admin reads the page, and ends one that leaked
        (r"/admin/config/api", "admin", True),
        (r"/admin/config/api/revoke", "admin", False),
        (r"/admin/config/api(/.*)?", "owner", False),
        # An admin's: tying an account to a user of an AeroFoil, which holds the name of a secret
        (r"/admin/accounts/[^/]+/login(/remove)?", "admin", False),
        # An admin's, as the messages are: what was seen of them
        (r"/admin/statistics/messages", "admin", False),
        # An admin's: which games no ranking shows, a setting
        (r"/admin/statistics/rankings/.+", "admin", False),
        # An admin's, as the linked bridges are: asking one for a game, and sharing the one it asks for
        (r"/admin/requests/(ask|unask|share)", "admin", False),
        # A manager's: who may use the bridge, and the consoles that do.
        (
            r"/admin/(accounts|pair|pairings|devices|invitations|app-backups|news|statistics|requests)(/.*)?",
            "manager",
            False,
        ),
        # The journal, which the page of the activity shows to who may take it away
        (r"/admin/activity/export", "manager", False),
        # A manager's: what is done of a place in the waiting line, which everybody may read
        (r"/admin/activity/queue", "observer", True),
        (r"/admin/activity/queue", "manager", False),
        # An admin's: saying which game an ignored file is (the page of the ignored files is everybody's to read)
        (r"/admin/library/ignored/.+", "admin", False),
        # What an observer looks at, and cannot change.
        (
            r"/admin(/find|/api/state|/api/badges|/activity(/traffic|/network)?|/live|/status|/maintenance/bar)?",
            "observer",
            True,
        ),
        (r"/admin/(library|static)(/.*)?", "observer", True),
    )
)

_READS = ("GET", "HEAD")

#: The changes somebody at an open session must not make by the session alone: the password or the code is asked again
#: when the last check is old (`Admin.confirmed`). What only closes (revoking, ending sessions) stays quick.
_CONFIRMED = tuple(
    re.compile(pattern)
    for pattern in (
        r"/admin/me/two-factor/(start|codes|off)",
        r"/admin/me/passkeys/(start|remove)",
        r"/admin/me/feed(/renew)?",
        r"/admin/me/email",
        # One's own player account: a way into an account's pages
        r"/admin/me/player/(create|link)",
        r"/admin/operators(/.*)?",
        r"/admin/config/(access|two-factor|import|backup(/(key|key/new|copy|check))?|undo)",
        # The tokens of the API, and where the webhooks send
        r"/admin/config/api(/new)?",
        r"/admin/config/webhooks(/[^/]+/(edit|allow|secret))?",
        # An account, and the way in to its pages
        r"/admin/accounts/[^/]+/(access|delete|two-factor)",
        # Which machine gives the games of a bridge
        r"/admin/standby/(leave/[^/]+|held/[^/]+/accept|back|open)",
        # A bridge that makes accounts here from now on
        r"/admin/bridges/copied/[^/]+/accept",
    )
)


def confirmed(path: str) -> bool:
    """Whether a form sent there needs a fresh check of who sends it."""
    return any(pattern.fullmatch(path.rstrip("/")) for pattern in _CONFIRMED)


def minimum(method: str, path: str) -> str:
    """The lowest role that may make this request."""
    path = re.split(r"[?#]", path, maxsplit=1)[0].rstrip("/") or "/admin"
    for pattern, role, reads in _RULES:
        if pattern.fullmatch(path) and (not reads or method.upper() in _READS):
            return role
    return "admin"


def may(role: str | None, method: str, path: str) -> bool:
    """Whether an operator of `role` may make this request."""
    return rank(role) >= rank(minimum(method, path))
