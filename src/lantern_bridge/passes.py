# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The passes this bridge gives its consoles for the days it does not answer (SPEC.md § 27, where they are called
permits): with one, a console takes from a mirror the games it could read here.

The SDK signs them and takes them back; what it has to remember for that is in ``offline.sqlite3``. A pass cannot be
called back: what is withdrawn goes in a signed list, that each mirror asks for every minute. So **a mirror that reaches
this bridge refuses within a minute; one that does not goes on until the pass ends**, `[offline] days` at most, which
the settings say next to that number.

**A bridge that forgot what it signed could never withdraw it.** When its file is not there (a first start, a
restoration, which leaves it out on purpose), the key everything is signed with is drawn again: the passes and the
grants of before open nothing any more, the mirrors learn the new key within a minute, and each console gets a new pass
at its next visit.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

from lantern.server.offline import OfflineSchemaError, OfflineSettings, SqliteOffline
from lantern.server.secrets_file import SecretsFile, SecretsSchemaError

from lantern_bridge.complete import OFFLINE, SECRETS
from lantern_bridge.config import OfflinePlan

log = logging.getLogger("lantern_bridge.passes")

FILE = OFFLINE
DAY = 86400


class _Secrets(SecretsFile):
    def forget(self, name: str) -> None:
        """The secret of this name is drawn again the next time it is asked for."""
        with self._lock, self._exclusive():
            doc = self._read()
            kept = doc["secrets"]
            if isinstance(kept, dict) and kept.pop(name, None) is not None:
                self._write(doc)


def signing_key(state_dir: Path) -> bytes | None:
    """What the grants and the passes are signed with; None when it cannot be kept: there is then no mirror. To be read
    before `open_offline`, which makes the file that says it is still good."""
    secrets = _Secrets(state_dir / SECRETS)
    try:
        if not (state_dir / FILE).exists():
            secrets.forget("grant")
        return secrets.get("grant", 32)
    except (OSError, ValueError, SecretsSchemaError) as error:
        log.error("%s cannot be used: %s", SECRETS, error)
        return None


def open_offline(state_dir: Path) -> SqliteOffline | None:
    """The store; None, and the file left alone, when a newer bridge wrote it or it cannot be read: no pass is given
    then, and the mirrors, which get no list any more, take none."""
    try:
        return SqliteOffline(state_dir / FILE)
    except OfflineSchemaError as error:
        log.warning("no pass is given to the consoles: %s", error)
    except (OSError, sqlite3.Error) as error:
        log.warning("no pass is given to the consoles: %s cannot be used (%s)", FILE, type(error).__name__)
    return None


def settings_of(plan: OfflinePlan) -> OfflineSettings:
    return OfflineSettings(on=plan.days > 0, lifetime=max(1, plan.days) * DAY, peers=plan.days > 0 and plan.peers)
