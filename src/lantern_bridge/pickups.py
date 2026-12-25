# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The games a person sends to their consoles (Lantern spec § 23, the feature `pickups`).

A game sent waits here until the console comes for it, and the console has the last word. The store is the SDK's
(``pickups.sqlite3``, in the complete copy), and so are its rules: which console takes what, the states, the limits, the
thirty days. What a person sees and does of it is in ``account/sends.py``. Only the account itself reads any of it: the
operators have a switch (`[pickups]`), and no page.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import TYPE_CHECKING

from lantern._base import JSONObject
from lantern.pickups import FINAL
from lantern.server.accounts import ordered_scopes
from lantern.server.events import NewEvent
from lantern.server.pickups import PickupLimits, StoredPickup
from lantern.server.sqlite_pickups import PickupsSchemaError, SqlitePickups

if TYPE_CHECKING:
    from lantern_bridge.accounts import BridgeAccounts

log = logging.getLogger("lantern_bridge.pickups")

FILE = "pickups.sqlite3"
SCOPE = "pickups"
#: What the handshake announces. A person with many consoles sends a game to all of them at once.
LIMITS = PickupLimits(days=30, per_console=50, per_account=1000)
#: The states in which nothing more comes from the console.
OVER = frozenset(FINAL)


def open_pickups(state_dir: Path, accounts: BridgeAccounts | None = None) -> SqlitePickups | None:
    """The store; None, and the file left alone, when a newer bridge wrote it or it cannot be read. `accounts`: those
    of the bridge that serves, given the right to send before the file is there for the first time."""
    path = state_dir / FILE
    try:
        if accounts is not None and not path.exists():
            _let_in(accounts)
        return SqlitePickups(path)
    except PickupsSchemaError as error:
        log.warning("sending games to the consoles is off: %s", error)
    except (OSError, sqlite3.Error) as error:
        log.warning("sending games to the consoles is off: %s cannot be used (%s)", FILE, type(error).__name__)
    return None


def _let_in(accounts: BridgeAccounts) -> None:
    """The accounts made before there was a right to send get it, once, as the text allows (§ 23): it reaches
    nothing but their own consoles, which ask first. A guest, who has the library and no account of their own to
    see, stays one.
    Only bridges older than the first release have such accounts: this goes with the second release."""
    for user in accounts.users():
        if SCOPE not in user.scopes and {"library", "account"} <= set(user.scopes):
            accounts.update_user(user.name, scopes=ordered_scopes((*user.scopes, SCOPE)))


def withdrawn(p: StoredPickup) -> NewEvent:
    """What the devices of an account are told of a game it withdrew (the event `pickup`, L-23.3-8)."""
    data: JSONObject = {"schema": 1, "id": p.id, "console": p.console, "platform": p.platform, "title_id": p.title_id}
    data["deleted"] = True
    return NewEvent("pickup", data, SCOPE, p.user, p.platform, p.title_id)
