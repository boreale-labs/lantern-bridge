# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What an administrator wrote in place of what the sources say of a game.

A value written here goes before every source, field by field (`library.Projection`), and is kept apart from what the
sources give: reading Atlas or a source again never touches it, and removing it brings back what they say.

The values are in ``sheet-edits.json`` (0600, `schema` 1), beside the index and in the backup. A file of a newer
`schema`, or one that cannot be read, counts as absent and is never written over; the keys and the fields this version
does not know are kept when it writes.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

log = logging.getLogger("lantern_bridge.sheet_edits")

SCHEMA = 1
FILE = "sheet-edits.json"
#: The fields one may write, in the order of the page.
FIELDS = (
    "name",
    "summary",
    "description",
    "developer",
    "publisher",
    "release",
    "genres",
    "tags",
    "languages",
    "players",
)
#: Lantern's genres (SPEC.md § 7.1), `other` aside.
GENRES = (
    "action",
    "adventure",
    "rpg",
    "strategy",
    "simulation",
    "sports",
    "racing",
    "puzzle",
    "platformer",
    "shooter",
    "fighting",
    "music",
    "party",
    "education",
)
#: The most bytes of a text field (SPEC.md § 13).
LIMITS = {"name": 512, "developer": 512, "publisher": 512, "summary": 4096, "description": 4096}
MAX_TAGS, MAX_TAG, MAX_LANGUAGES, MAX_PLAYERS = 32, 64, 32, 999
_LANGUAGE = re.compile(r"[a-z]{2,3}(-[A-Za-z0-9]{2,8})*")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

#: A field's value: a text, a list of words, or the fewest and most players.
Value = str | tuple[str, ...] | tuple[int, int | None]


class EditError(ValueError):
    """A value a sheet cannot carry. `field` is the one to correct."""

    def __init__(self, field: str) -> None:
        super().__init__(f"{field} cannot be used")
        self.field = field


def _words(text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(w for w in (part.strip() for part in text.split(",")) if w))


def parse(field: str, text: str) -> Value | None:
    """The value a text of the form gives a field; None when the text is empty (nothing is written). Raises
    `EditError`."""
    text = text.replace("\r\n", "\n").strip()
    if not text:
        return None
    if field != "description" and "\n" in text:
        text = " ".join(text.split())
    if field in LIMITS:
        if len(text.encode()) > LIMITS[field]:
            raise EditError(field)
        return text
    if field == "release":
        try:
            if _DATE.fullmatch(text) is None:
                raise EditError(field)
            date.fromisoformat(text)
        except ValueError:
            raise EditError(field) from None
        return text
    if field == "genres":
        found = _words(text)
        if any(g not in GENRES for g in found):
            raise EditError(field)
        return found or None
    if field == "tags":
        found = _words(text)
        if len(found) > MAX_TAGS or any(len(t) > MAX_TAG for t in found):
            raise EditError(field)
        return found or None
    if field == "languages":
        found = _words(text)
        if len(found) > MAX_LANGUAGES or any(len(t) > 35 or _LANGUAGE.fullmatch(t) is None for t in found):
            raise EditError(field)
        return found or None
    if field == "players":
        match = re.fullmatch(r"([0-9]{1,3})(?:\s*-\s*([0-9]{1,3}))?", text)
        if match is None:
            raise EditError(field)
        fewest, most = int(match[1]), int(match[2]) if match[2] else None
        if fewest < 1 or (most is not None and not fewest <= most <= MAX_PLAYERS):
            raise EditError(field)
        return (fewest, most if most is not None else fewest)
    raise EditError(field)


def written(field: str, value: Value) -> str:
    """A value as the form writes it (the reverse of `parse`)."""
    if isinstance(value, str):
        return value
    if field == "players":
        fewest, most = value
        return str(fewest) if most in (None, fewest) else f"{fewest}-{most}"
    return ", ".join(str(v) for v in value)


def _loaded(raw: object) -> dict[str, Value]:
    """The fields of one game that can be used; a value this version cannot carry is not one."""
    found: dict[str, Value] = {}
    for field, value in raw.items() if isinstance(raw, dict) else ():
        if field not in FIELDS:
            continue
        text = ("-" if field == "players" else ", ").join(map(str, value)) if isinstance(value, list) else value
        if isinstance(text, str):
            try:
                if (parsed := parse(field, text)) is not None:
                    found[field] = parsed
            except EditError:
                log.warning("%s: a %s cannot be used and is left out", FILE, field)
    return found


class Store:
    """``sheet-edits.json``. Safe to share between threads."""

    def __init__(self, path: Path) -> None:
        self.path = path
        #: Why the file cannot be used (then nothing is changed, and nothing is written), or None.
        self.locked: str | None = None
        self._lock = threading.RLock()
        self._document: dict[str, Any] = {}
        self._titles: dict[str, dict[str, Any]] = {}  # as the file holds them, unknown fields included
        self._found: dict[str, dict[str, Value]] = {}
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as error:
            self._lock_out(f"it cannot be read ({type(error).__name__})")
            return
        schema = document.get("schema") if isinstance(document, dict) else None
        titles = document.get("titles") if isinstance(document, dict) else None
        if isinstance(schema, int) and not isinstance(schema, bool) and schema > SCHEMA:
            self._lock_out(f"it has schema {schema}, this version reads up to {SCHEMA}")
            return
        if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1 or not isinstance(titles, dict):
            self._lock_out("it is not a file of changed sheets")
            return
        self._document = {k: v for k, v in document.items() if k not in ("schema", "titles")}
        self._titles = {t: raw for t, raw in titles.items() if isinstance(raw, dict)}
        self._found = {t: found for t, raw in self._titles.items() if (found := _loaded(raw))}

    def _lock_out(self, why: str) -> None:
        self.locked = why
        log.warning("%s is left as it is: %s; the sheets say what the sources say", self.path.name, why)

    def get(self, title_id: str) -> Mapping[str, Value]:
        """The fields written for a game. The mapping is replaced on a change, never edited."""
        return self._found.get(title_id, {})

    def put(self, title_id: str, values: Mapping[str, Value]) -> list[str]:
        """Keeps these as all that is written for a game; returns the fields that changed. Raises `OSError` when that
        cannot be kept (then nothing changes)."""
        with self._lock:
            if self.locked is not None:
                raise OSError(f"{self.path.name} is left as it is: {self.locked}")
            before = self._found.get(title_id, {})
            changed = [f for f in FIELDS if before.get(f) != values.get(f)]
            if not changed:
                return []
            raw = {k: v for k, v in self._titles.get(title_id, {}).items() if k not in FIELDS}
            raw |= {f: list(v) if isinstance(v, tuple) else v for f, v in values.items()}
            titles = dict(self._titles)
            if raw:
                titles[title_id] = raw
            else:
                titles.pop(title_id, None)
            self._write(titles)
            self._titles = titles
            if values:
                self._found[title_id] = dict(values)
            else:
                self._found.pop(title_id, None)
            return changed

    def _write(self, titles: Mapping[str, Any]) -> None:
        document = {**self._document, "schema": SCHEMA, "titles": dict(sorted(titles.items()))}
        data = json.dumps(document, ensure_ascii=False, indent=1).encode()
        staging = self.path.with_name(f".{self.path.name}.new")
        with os.fdopen(os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as out:
            out.write(data)
        os.replace(staging, self.path)
