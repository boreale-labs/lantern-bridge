# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The games a person wishes for (Lantern spec § 20, the collection `wishes`), the same on their pages and on every
console of theirs that syncs them.

The store is the SDK's (``sync.sqlite3``, in the sealed copy). It also holds what each console says it has installed,
once its person agreed to that on the console. What the pages change goes through the SDK's own route, so that it is
merged and told to the consoles as a change made on one of them.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from lantern.http import Headers
from lantern.server import LanternApp, ServerRequest
from lantern.server.library import Account
from lantern.server.sqlite_sync import SqliteSync, SyncSchemaError
from lantern.sync import COLLECTIONS, ms, parse_updated

log = logging.getLogger("lantern_bridge.wishes")

FILE = "sync.sqlite3"
WISHES = "wishes"


def open_sync(state_dir: Path) -> SqliteSync | None:
    """The store; None, and the file left alone, when a newer bridge wrote it or it cannot be read."""
    try:
        return SqliteSync(state_dir / FILE)
    except SyncSchemaError as error:
        log.warning("sync is off: %s", error)
    except (OSError, sqlite3.Error) as error:
        log.warning("sync is off: %s cannot be used (%s)", FILE, type(error).__name__)
    return None


@dataclass(frozen=True, slots=True)
class Wish:
    platform: str
    title_id: str
    name: str | None
    updated: str

    @property
    def key(self) -> str:
        return f"{self.platform}/{self.title_id}"


def wishes(store: SqliteSync, user: str) -> list[Wish]:
    """What this account wishes for, the latest first."""
    found = []
    for item in store.read(user, WISHES, None)[2]:
        platform, _, title_id = item.key.partition("/")
        name = item.value.get("name") if isinstance(item.value, dict) else None
        found.append(Wish(platform, title_id, name if isinstance(name, str) else None, item.updated))
    return sorted(found, key=lambda w: (w.updated, w.key), reverse=True)


def change(lantern: LanternApp, account: Account, key: str, name: str | None, *, wished: bool) -> None:
    """Adds a game to the wishes of this account, or takes it off. ProblemError when the list is full."""
    store = lantern.sync
    if store is None:
        return
    platform, _, title_id = key.partition("/")
    at = datetime.now(UTC)
    for _ in range(2):
        item: dict[str, Any] = {"key": key, "updated": ms(at)}
        if wished:
            item["value"] = {"platform": platform, "title_id": title_id, **({"name": name} if name else {})}
        else:
            item["deleted"] = True
        body = {"schema": 1, "generation": store.overview(account.name or "")[0], "items": [item]}
        sent = json.dumps(body, ensure_ascii=False).encode()
        request = ServerRequest("PATCH", "/", headers=Headers({"Content-Type": "application/json"}), body=sent)
        answer = lantern.h_sync_write(request, account, (WISHES,))
        (kept,) = json.loads(b"".join(answer.iter_body()))["items"]
        if ("deleted" not in kept) == wished:
            return
        # a console whose clock is ahead changed it "later": this change, made after, is dated after it
        at = (parse_updated(kept["updated"]) or at) + timedelta(milliseconds=1)


def document(store: SqliteSync, user: str) -> dict[str, list[dict[str, Any]]]:
    """Everything synced for this account, for the copy its person downloads."""
    return {name: [i.to_json() for i in store.read(user, name, None)[2]] for name in COLLECTIONS}
