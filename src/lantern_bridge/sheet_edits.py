# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What an administrator wrote in place of what the sources say of a game.

A value written here goes before every source, field by field (`library.Projection`), and is kept apart from what the
sources give: reading Atlas or a source again never touches it, and removing it brings back what they say.

``ratings`` is one rating, written ``system:rating``: it takes the place of every rating of the sources, so that the age
it says is the one of every age limit, whatever board that limit is written in.

Images go the same way: their files are in `sheet_images.FOLDER`, and this file says which game shows which, as
``icon``, ``banner`` and ``screenshots``.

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
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Any

from lantern import ratings as age_ratings
from lantern._generated.models import Title

from lantern_bridge.sheet_images import NAME as IMAGE_NAME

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
    "ratings",
)
#: The images one may put, in the order of the page, and the most screenshots of a game.
IMAGE_FIELDS = ("icon", "banner", "screenshots")
MAX_SHOTS = 8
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

#: What a sheet may lack, and those that make it one to complete: many sources give no banner.
GAPS = ("icon", "banner", "screenshots", "description", "publisher", "release", "genres", "age")
INCOMPLETE = frozenset(GAPS) - {"banner"}
#: What the library can be narrowed to by its sheets.
FILTERS = ("edited", "incomplete", *(f"no_{gap}" for gap in GAPS))

#: A field's value: a text, a list of words, or the fewest and most players.
Value = str | tuple[str, ...] | tuple[int, int | None]


@dataclass(frozen=True, slots=True)
class Kept:
    """An image put for a game: the name of its file, and its size in pixels."""

    file: str
    width: int
    height: int


def _images(raw: object) -> dict[str, tuple[Kept, ...]]:
    """The images of one game that can be used."""
    found: dict[str, tuple[Kept, ...]] = {}
    for field in IMAGE_FIELDS:
        value = raw.get(field) if isinstance(raw, dict) else None
        listed = value if field == "screenshots" and isinstance(value, list) else [value]
        kept = []
        for one in listed[: MAX_SHOTS if field == "screenshots" else 1]:
            if not isinstance(one, dict):
                continue
            name, width, height = one.get("file"), one.get("width"), one.get("height")
            if isinstance(name, str) and IMAGE_NAME.fullmatch(name) and type(width) is int and type(height) is int:
                kept.append(Kept(name, width, height))
        if kept:
            found[field] = tuple(kept)
    return found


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
    if field == "ratings":
        system, _, rating = text.partition(":")
        if age_ratings.rating_age(system, rating) is None:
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


def gaps(title: Title) -> list[str]:
    """What this sheet lacks, of `GAPS`."""
    has = {
        "icon": title.icon,
        "banner": title.banner,
        "screenshots": title.screenshots,
        "description": title.summary or title.description,
        "publisher": title.publisher,
        "release": title.release,
        "genres": title.genres,
        "age": title.ratings,
    }
    return [gap for gap in GAPS if not has[gap]]


def age_said(title: Title) -> int | None:
    """The highest age the ratings of a sheet are read as; None when none of them can be read."""
    ages = (age_ratings.rating_age(r.system, r.rating) for r in title.ratings or ())
    return max((age for age in ages if age is not None), default=None)


def lower(rating: str, age: int | None) -> bool:
    """Whether a ``system:rating`` chosen by hand is read as an age below `age`."""
    system, _, value = rating.partition(":")
    mine = age_ratings.rating_age(system, value)
    return age is not None and mine is not None and mine < age


def narrowed(wanted: str, ids: Iterable[str], store: Store, sheet: Callable[[str], Title | None]) -> frozenset[str]:
    """Those of these games that the filter `wanted`, of `FILTERS`, keeps. One that is not served has no sheet to
    change: no filter keeps it."""
    looked_for = INCOMPLETE if wanted == "incomplete" else {wanted.removeprefix("no_")}
    found = []
    for title_id in ids:
        held = sheet(title_id)
        if held is None:
            continue
        if wanted == "edited":
            if store.get(title_id) or store.images(title_id):
                found.append(title_id)
        elif looked_for.intersection(gaps(held)):
            found.append(title_id)
    return frozenset(found)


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
        self._shown: dict[str, dict[str, tuple[Kept, ...]]] = {}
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
        self._shown = {t: shown for t, raw in self._titles.items() if (shown := _images(raw))}

    def _lock_out(self, why: str) -> None:
        self.locked = why
        log.warning("%s is left as it is: %s; the sheets say what the sources say", self.path.name, why)

    def get(self, title_id: str) -> Mapping[str, Value]:
        """The fields written for a game. The mapping is replaced on a change, never edited."""
        return self._found.get(title_id, {})

    def images(self, title_id: str) -> Mapping[str, tuple[Kept, ...]]:
        """The images put for a game, by field. The mapping is replaced on a change, never edited."""
        return self._shown.get(title_id, {})

    def image_names(self) -> frozenset[str]:
        """The files some game shows."""
        return frozenset(k.file for shown in list(self._shown.values()) for kept in shown.values() for k in kept)

    def put(
        self,
        title_id: str,
        values: Mapping[str, Value],
        images: Mapping[str, tuple[Kept, ...]] | None = None,
    ) -> list[str]:
        """Keeps these as all that is written for a game (`images` None: those it has stay); returns the fields that
        changed. Raises `OSError` when that cannot be kept (then nothing changes)."""
        with self._lock:
            if self.locked is not None:
                raise OSError(f"{self.path.name} is left as it is: {self.locked}")
            before, shown = self._found.get(title_id, {}), self._shown.get(title_id, {})
            after = shown if images is None else {f: k for f, k in images.items() if k}
            changed = [f for f in FIELDS if before.get(f) != values.get(f)]
            changed += [f for f in IMAGE_FIELDS if shown.get(f) != after.get(f)]
            if not changed:
                return []
            raw = {k: v for k, v in self._titles.get(title_id, {}).items() if k not in FIELDS}
            for field in (f for f in IMAGE_FIELDS if f in changed):  # one left alone keeps what it holds
                raw.pop(field, None)
                if listed := [asdict(k) for k in after.get(field, ())]:
                    raw[field] = listed if field == "screenshots" else listed[0]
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
            if after:
                self._shown[title_id] = dict(after)
            else:
                self._shown.pop(title_id, None)
            return changed

    def _write(self, titles: Mapping[str, Any]) -> None:
        document = {**self._document, "schema": SCHEMA, "titles": dict(sorted(titles.items()))}
        data = json.dumps(document, ensure_ascii=False, indent=1).encode()
        staging = self.path.with_name(f".{self.path.name}.new")
        with os.fdopen(os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as out:
            out.write(data)
        os.replace(staging, self.path)
