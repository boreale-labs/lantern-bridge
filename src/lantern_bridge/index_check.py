# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The integrity of the index (``index.sqlite3``, the SHA-256 of every file served).

The index is what the bridge computed, not what an administrator typed: a damaged file (a disk that lied, a crash
at the wrong moment, a restore of half an archive) is better rebuilt than served. At start the file is checked
with SQLite's own ``quick_check`` and with the rules a row must follow (a size is not negative, a hash is 64
lowercase hexadecimal digits); a file that fails is set aside as ``index.sqlite3.corrupt-<date>`` (kept for the
administrator to look at) and an empty index is created, which the next pass fills by reading the sources and
hashing again. While the bridge runs the same check is made once a day and a damage fails the health: the
file is not replaced under a running server, a restart does it.
"""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

from lantern.server.file_index import SqliteIndex

#: What the periodic check waits between two runs.
EVERY = 86_400.0

#: At most this many problems are named.
_MAX = 5

_HEX = frozenset("0123456789abcdef")


def problems(path: str | os.PathLike[str]) -> list[str]:
    """What is wrong with the index file (an empty list: nothing, or no file yet). Reads only."""
    file = Path(path)
    if not file.exists():
        return []
    found: list[str] = []
    try:
        db = sqlite3.connect(f"{file.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error as error:
        return [f"the file cannot be opened: {error}"]
    try:
        for (line,) in db.execute("PRAGMA quick_check"):
            if line != "ok":
                found.append(f"the database is damaged: {line}")
                if len(found) >= _MAX:
                    return found
        found.extend(_rows(db, _MAX - len(found)))
    except sqlite3.Error as error:  # "file is not a database", a missing table, a truncated page…
        found.append(f"the database is damaged: {error}")
    finally:
        db.close()
    return found[:_MAX]


def _rows(db: sqlite3.Connection, room: int) -> list[str]:
    """The rows the database accepts but the library cannot serve."""
    found: list[str] = []
    [(negative,)] = db.execute("SELECT count(*) FROM files WHERE size < 0 OR typeof(size) != 'integer'")
    if negative:
        found.append(f"{negative} file(s) have a size that is not a number of bytes")
    bad = 0
    for (value,) in db.execute("SELECT sha256 FROM files WHERE sha256 IS NOT NULL"):
        if not (isinstance(value, str) and len(value) == 64 and _HEX.issuperset(value)):
            bad += 1
    if bad:
        found.append(f"{bad} file(s) have a hash that is not a SHA-256")
    return found[: max(room, 0)]


def open_sound(path: str | os.PathLike[str], now: float | None = None) -> tuple[SqliteIndex, Path | None]:
    """The index at `path`; a file that fails the check is set aside first and an empty one is made.

    Returns the index and where the damaged file went (None when it was sound). A file of a newer schema is not
    damaged: it is left as it is and the error is the SDK's.
    """
    file = Path(path)
    aside: Path | None = None
    if problems(file):
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(time.time() if now is None else now))
        aside = file.with_name(f"{file.name}.corrupt-{stamp}")
        n = 1
        while aside.exists():
            n += 1
            aside = file.with_name(f"{file.name}.corrupt-{stamp}-{n}")
        file.replace(aside)
        for suffix in ("-wal", "-shm"):  # the journal of the damaged file must not be replayed on the new one
            side = file.with_name(file.name + suffix)
            if side.exists():
                side.replace(aside.with_name(aside.name + suffix))
    return SqliteIndex(file), aside
