# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the bridge knows of its complete copies (complete.py), in ``copies.json`` (0600, ``schema`` 1) beside the state.

Five entries, each there once it happened: ``copy``, the last one made and what it holds; ``checked``, the last one the
bridge restored in a scratch folder right after writing it; ``opened``, the last one somebody opened with the recovery
key itself; ``restored``, the copy this very bridge comes from; ``kept``, when
somebody decided that this one goes on although another had taken its place (`standby`). The file is in no copy: it
says what happened here.

A file of a newer schema, or one that cannot be read, is taken for one that is not there and is never written over.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any

log = logging.getLogger("lantern_bridge.copies")

FILE = "copies.json"
SCHEMA = 1


def when(entry: dict[str, Any], key: str = "at") -> float | None:
    """A time an entry holds; None for anything else."""
    value = entry.get(key)
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


class Record:
    """The file, read each time it is asked for: a command line may have written it beside a bridge that runs."""

    _lock = threading.Lock()

    def __init__(self, state_dir: Path) -> None:
        self.path = state_dir / FILE

    def _read(self) -> tuple[dict[str, Any], bool]:
        """What it holds, and whether it may be written."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}, True
        except (OSError, ValueError):
            return {}, False
        schema = data.get("schema") if isinstance(data, dict) else None
        if not isinstance(schema, int) or isinstance(schema, bool) or not 1 <= schema <= SCHEMA:
            return {}, False
        return dict(data), True

    def get(self, name: str) -> dict[str, Any] | None:
        entry = self._read()[0].get(name)
        return dict(entry) if isinstance(entry, dict) else None

    def set(self, **entries: dict[str, Any]) -> bool:
        """Writes these entries, and leaves the others. Whether it did: a record that cannot be kept stops nothing."""
        with self._lock:
            data, writable = self._read()
            if not writable:
                log.warning("%s is left as it is: this version cannot read it", FILE)
                return False
            tmp = self.path.with_name(f".{FILE}.tmp")
            try:
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump({**data, **entries, "schema": SCHEMA}, handle, indent=2)
                os.replace(tmp, self.path)
            except OSError as error:
                log.warning("%s cannot be written: %s", FILE, type(error).__name__)
                return False
        return True

    @property
    def restorations(self) -> int:
        """How many restorations separate this bridge from the first of its name: the younger of two has more."""
        said = [(self.get(name) or {}).get("count") for name in ("restored", "kept")]
        return max((n for n in said if isinstance(n, int) and not isinstance(n, bool) and n > 0), default=0)

    def amend(self, name: str, **fields: Any) -> None:
        """Changes some fields of an entry that is there."""
        if (entry := self.get(name)) is not None:
            self.set(**{name: {**entry, **fields}})
