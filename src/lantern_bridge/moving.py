# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the bridge kept for somebody who runs it follows them to their account: the notifications they chose, their
devices, their e-mail address, their feed and their drafts. Used when somebody a proxy or a single sign-on names makes
their account (`people.own_account`), and by the takeover of the operators of before (`takeover.py`).
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


def _rekey(path: Path, statement: str, values: tuple[Any, ...]) -> None:
    with contextlib.closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute(statement, values)


def follow(state: Path, old: tuple[str, str], new: tuple[str, str]) -> None:
    """What was kept for somebody who runs the bridge under `old` (their name, and when their operator was made or
    where they come from: `proxy`, `oidc`) is kept under `new` (their account's name, and when it was made). A file
    that is not there, or a table of another version, is left: these are choices one makes again, never a right."""
    for file in ("notices.sqlite3", "push.sqlite3", "mail.sqlite3", "feeds.sqlite3", "outbox.sqlite3"):
        path = state / file
        if not path.exists():
            continue
        try:
            with contextlib.closing(sqlite3.connect(path, timeout=5)) as db:
                tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
                columns = {t: {row[1] for row in db.execute(f'PRAGMA table_info("{t}")')} for t in tables}
            for table, has in columns.items():
                if file == "mail.sqlite3" and {"name", "created"} <= has:
                    statement = f'UPDATE OR REPLACE "{table}" SET name = ?, created = ? WHERE name = ? AND created = ?'  # noqa: S608 (a table this file names)
                    _rekey(path, statement, (f"@operator/{new[0]}", new[1], f"@operator/{old[0]}", old[1]))
                elif file == "feeds.sqlite3" and {"account", "account_created", "kind"} <= has:
                    statement = (
                        f'UPDATE OR REPLACE "{table}" SET account = ?, account_created = ? '  # noqa: S608
                        "WHERE kind = 'watch' AND account = ? AND account_created = ?"
                    )
                    _rekey(path, statement, (*new, *old))
                elif file == "outbox.sqlite3" and "owner" in has and old[0] != new[0]:
                    _rekey(path, f'UPDATE "{table}" SET owner = ? WHERE owner = ?', (new[0], old[0]))  # noqa: S608
                elif file in ("notices.sqlite3", "push.sqlite3") and {"kind", "name", "created"} <= has:
                    statement = (
                        f'UPDATE OR REPLACE "{table}" SET name = ?, created = ? '  # noqa: S608
                        "WHERE kind = 'operator' AND name = ? AND created = ?"
                    )
                    _rekey(path, statement, (*new, *old))
        except sqlite3.Error as error:
            log.warning("what %s kept for an operator did not follow to their account: %s", file, type(error).__name__)
