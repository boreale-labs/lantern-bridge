# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the Roles page says of each permission: by area, in words, and which ones reach as far as an owner."""

from __future__ import annotations

from dataclasses import dataclass


def _n(text: str) -> str:
    """Marks a text for translation; the template translates it."""
    return text


@dataclass(frozen=True, slots=True)
class Permission:
    key: str
    label: str
    #: Set when whoever holds it can end up with every right.
    warning: str = ""


#: (area, its permissions). Every permission is here once (`tests/test_custom_roles.py`).
AREAS: tuple[tuple[str, tuple[Permission, ...]], ...] = (
    (
        _n("Home and library"),
        (
            Permission("dashboard.view", _n("See Home and the activity")),
            Permission("library.view", _n("See the library")),
            Permission("library.manage", _n("Manage the library")),
            Permission("inbox.manage", _n("Manage the arrival folder")),
            Permission("sheets.edit", _n("Change the sheets of games")),
            Permission("homebrew.manage", _n("Manage the homebrew")),
            Permission("sources.manage", _n("Manage the sources")),
        ),
    ),
    (
        _n("People and consoles"),
        (
            Permission("accounts.manage", _n("Manage the accounts")),
            Permission("accounts.logins", _n("Tie an account to a login of a source")),
            Permission("accounts.advanced_rights", _n("Give the advanced rights to an account")),
            Permission("devices.manage", _n("Manage consoles, pairing and invitations")),
            Permission("app_backups.manage", _n("Manage what the apps keep")),
            Permission("requests.manage", _n("Answer the requests for games")),
            Permission("queue.manage", _n("Manage the waiting line")),
        ),
    ),
    (
        _n("Messages and news"),
        (
            Permission("news.publish", _n("Close the notes of an update on Home")),
            Permission("messages.manage", _n("Write messages")),
        ),
    ),
    (
        _n("Statistics and journal"),
        (
            Permission("statistics.view", _n("See the statistics")),
            Permission("statistics.curate", _n("Choose what the statistics show")),
            Permission("journal.export", _n("Export the journal")),
        ),
    ),
    (
        _n("The bridge"),
        (
            Permission("settings.manage", _n("Change most settings")),
            Permission("maintenance.manage", _n("Plan maintenance")),
            Permission("bridges.manage", _n("Manage linked bridges and mirrors")),
            Permission("system.view", _n("See the logs, the tasks and the diagnostic")),
            Permission("system.manage", _n("Change what no other permission names")),
            Permission("standby.view", _n("See the standby")),
            Permission("standby.manage", _n("Manage the standby")),
        ),
    ),
    (
        _n("Access and security"),
        (
            Permission(
                "roles.manage",
                _n("Manage the administrators and the roles"),
                _n("Only up to their own rights."),
            ),
            Permission("sessions.manage", _n("End sessions")),
            Permission("access.view", _n("See who may reach the library and these pages")),
            Permission(
                "access.manage",
                _n("Change who may reach the library and these pages"),
                _n("Reaches as far as an owner: it decides who is believed at sign-in."),
            ),
            Permission("api_tokens.view", _n("See the tokens of the API")),
            Permission("api_tokens.revoke", _n("End tokens of the API")),
            Permission("api_tokens.create", _n("Make tokens of the API, within their own rights")),
            Permission(
                "backups.manage",
                _n("Back up, export and import"),
                _n("Reaches as far as an owner: an import replaces the settings."),
            ),
        ),
    ),
)
