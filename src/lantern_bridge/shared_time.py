# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Shared play time: the consoles of one account tell one another what was played (Lantern spec § 28, family `groups`).

The routes and the rules are the SDK's; the bridge keeps the last sealed document of each console in ``groups.sqlite3``
and cannot read it. A service that is off erases it all. It is left out of every copy of the bridge: a console sends
again what the server lost.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

from lantern.server.groups import GroupStore
from lantern.server.sqlite_groups import GroupsSchemaError, SqliteGroups

log = logging.getLogger("lantern_bridge.shared_time")

FILE = "groups.sqlite3"


def open_groups(state_dir: Path, *, create: bool) -> SqliteGroups | None:
    """The store; None, and the file left alone, when a newer bridge wrote it or it cannot be read. Without `create`,
    a bridge that never had one gets none."""
    if not create and not (state_dir / FILE).exists():
        return None
    try:
        return SqliteGroups(state_dir / FILE)
    except GroupsSchemaError as error:
        log.warning("shared play time is off: %s", error)
    except (OSError, sqlite3.Error) as error:
        log.warning("shared play time is off: %s cannot be used (%s)", FILE, type(error).__name__)
    return None


def consoles(store: GroupStore | None) -> int:
    """How many consoles share their play time here."""
    if store is None:
        return 0
    try:
        return len({(user, document.device) for user in store.users() for document in store.documents(user)})
    except sqlite3.Error as error:
        log.warning("shared play time could not be counted: %s", type(error).__name__)
        return 0
