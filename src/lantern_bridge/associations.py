# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Which game an ignored file is, when a person said so.

Some files never say it: a cartridge dump, a package whose ticket was removed. An administrator picks the game on the
page of the ignored files, and the file is served like the others from then on. Three rules keep that honest:

* a choice is made for one file: its source, its path, its size and its date, and its hash once the bridge has it. A
  file replaced by another one is a new question, and the choice made for the old one is dropped;
* what a file says of itself comes first. A choice its header contradicts is not used, and the pages say so until the
  person settles it (`against`);
* a game is only ever suggested from the name of a file (`candidates`): nothing here picks one.

The choices are in ``associations.json`` (0600, `schema` 1), beside the index and in the backup. A file of a newer
`schema`, or one that cannot be read, counts as absent and is never written over; the keys this version does not know
are kept when it writes.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import unicodedata
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any

from lantern_bridge.identify import Identity, build, console_of, name_parts
from lantern_bridge.package_facts import Facts

log = logging.getLogger("lantern_bridge.associations")

SCHEMA = 1
#: The reasons a file is ignored for that a choice settles: nothing says which game it is, or which version. A part
#: that is missing, an archive or a homebrew app is another matter.
SETTLED = frozenset({"id", "unread", "silent", "several", "odd", "version"})
#: The longest name of a game kept with a choice, and the highest version a package can have.
MAX_NAME = 200
MAX_VERSION = (1 << 32) - 1
_ID = re.compile(r"[0-9A-F]{16}")


@dataclass(frozen=True, slots=True)
class Association:
    """One choice: this file of this source is this version of this application."""

    source: str
    path: str
    size: int
    mtime_ns: int
    app_id: str
    version: int = 0
    #: The name of the game when it was picked; empty when only an id was given.
    name: str = ""
    #: The hash of the file, once known: the last word on whether it is still the same one.
    sha256: str | None = None
    #: What the file says instead, as last told to the journal; empty when nothing contradicts the choice.
    against: str = ""

    @property
    def identity(self) -> Identity:
        """What the choice says of the file."""
        parts = name_parts(self.path)
        named, fmt = (parts[1], parts[3]) if parts is not None else ("", "")
        return replace(build(self.app_id, self.version, self.name or named, fmt), confidence="hand")

    def fits(self, size: int, mtime_ns: int) -> bool:
        return (self.size, self.mtime_ns) == (size, mtime_ns)


def _loaded(raw: object) -> Association | None:
    """A choice as the file holds it; None for anything that is not one."""
    if not isinstance(raw, dict):
        return None
    texts = [raw.get(k) for k in ("source", "path", "app_id")]
    numbers = [raw.get(k) for k in ("size", "mtime_ns", "version")]
    if not all(isinstance(t, str) and t for t in texts) or _ID.fullmatch(str(raw["app_id"])) is None:
        return None
    if not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in numbers):
        return None
    name, sha256, said = raw.get("name"), raw.get("sha256"), raw.get("against")
    return Association(
        source=raw["source"],
        path=raw["path"],
        size=raw["size"],
        mtime_ns=raw["mtime_ns"],
        app_id=raw["app_id"],
        version=raw["version"],
        name=name if isinstance(name, str) else "",
        sha256=sha256 if isinstance(sha256, str) else None,
        against=said if isinstance(said, str) else "",
    )


@dataclass(slots=True)
class Store:
    """``associations.json``. Safe to share between threads."""

    path: Path
    #: Why the file cannot be used (then nothing is associated, and nothing is written), or None.
    locked: str | None = field(default=None, init=False)
    _found: dict[tuple[str, str], Association] = field(default_factory=dict, init=False, repr=False)
    #: The document as it was read, and each choice with the keys this version does not know.
    _document: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
    _extra: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict, init=False, repr=False)
    _lock: threading.RLock = field(default_factory=threading.RLock, init=False, repr=False)

    def __post_init__(self) -> None:
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as error:
            self._lock_out(f"it cannot be read ({type(error).__name__})")
            return
        schema = document.get("schema") if isinstance(document, dict) else None
        files = document.get("files") if isinstance(document, dict) else None
        if isinstance(schema, int) and not isinstance(schema, bool) and schema > SCHEMA:
            self._lock_out(f"it has schema {schema}, this version reads up to {SCHEMA}")
            return
        if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1 or not isinstance(files, list):
            self._lock_out("it is not a file of associations")
            return
        self._document = {k: v for k, v in document.items() if k not in ("schema", "files")}
        known = {f.name for f in fields(Association)}
        for raw in files:
            if (one := _loaded(raw)) is not None:
                self._found[(one.source, one.path)] = one
                self._extra[(one.source, one.path)] = {k: v for k, v in raw.items() if k not in known}

    def _lock_out(self, why: str) -> None:
        self.locked = why
        log.warning("%s is left as it is: %s; the files chosen by hand are ignored again", self.path.name, why)

    def _write(self) -> None:
        rows = [{**self._extra.get(key, {}), **asdict(one)} for key, one in sorted(self._found.items())]
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({**self._document, "schema": SCHEMA, "files": rows}, handle, indent=2, ensure_ascii=False)
            tmp.replace(self.path)
        finally:
            tmp.unlink(missing_ok=True)

    def get(self, source: str, path: str) -> Association | None:
        return self._found.get((source, path))

    def all(self, source: str | None = None) -> list[Association]:
        """The choices made (for one source when given), by source and path."""
        with self._lock:
            return [one for key, one in sorted(self._found.items()) if source is None or key[0] == source]

    def put(self, one: Association) -> None:
        """Keep a choice in the place of the one made for the same file. Raises `OSError` when it cannot be written:
        nothing is changed then."""
        self._change((one.source, one.path), one)

    def remove(self, source: str, path: str) -> Association | None:
        """Forget the choice made for a file; returns it. Raises `OSError` as `put` does."""
        with self._lock:
            before = self._found.get((source, path))
            if before is not None:
                self._change((source, path), None)
            return before

    def swap(self, before: Association, after: Association | None) -> bool:
        """Put `after` in the place of `before` (None: forget it), unless a person changed the choice meanwhile; says
        whether it did. Raises `OSError` as `put` does."""
        key = (before.source, before.path)
        with self._lock:
            if self._found.get(key) is not before:
                return False
            self._change(key, after)
            return True

    def _change(self, key: tuple[str, str], one: Association | None) -> None:
        with self._lock:
            if self.locked is not None:
                raise OSError(f"{self.path.name} is left as it is: {self.locked}")
            before = self._found.get(key)
            if one is None:
                self._found.pop(key, None)
            else:
                self._found[key] = one
            try:
                self._write()
            except OSError:
                if before is None:
                    self._found.pop(key, None)
                else:
                    self._found[key] = before
                raise
            if one is None:
                self._extra.pop(key, None)


#: The store the process uses (set by the runtime); None in a tool that has none.
STORE: Store | None = None


def stated(facts: Facts | None) -> set[str]:
    """The application ids the header of a file names, even when they do not say which one the file is."""
    return {*facts.tickets, *(x["id"] for x in facts.xml)} if facts is not None else set()


def against(one: Association, own: Identity | None, facts: Facts | None) -> str:
    """What the file says of itself that contradicts the choice (an id, with its version when that is what differs);
    empty when nothing does."""
    if own is not None:
        if own.app_id != one.app_id:
            return own.app_id
        # a ticket gives no version: only one that is stated can contradict
        return f"{own.app_id} v{own.version_code}" if own.version_code not in (0, one.version) else ""
    ids = {i for i in stated(facts) if console_of(i) is not None}
    titles = {build(i, 0, "", "nsp").title_id for i in ids}
    return ", ".join(sorted(ids)) if titles and one.identity.title_id not in titles else ""


# Making a choice.


class ChoiceError(ValueError):
    """The choice cannot be kept; the text (English, translated by the page) says why."""


def choice(kind: str, given: str, version: str = "", dlc: str = "") -> tuple[str, int]:
    """(application id, version) from what the form holds: the kind of file (`base`, `update` or `dlc`), the id of the
    game or of the file itself, the version of an update, and which DLC. Raises `ChoiceError`."""
    app_id = given.strip().removeprefix("0x").upper()
    if not app_id:
        raise ChoiceError("Choose a game, or type its id.")
    if _ID.fullmatch(app_id) is None or console_of(app_id) is None:
        raise ChoiceError(
            "This is not the id of a Switch game: 16 digits, from 0 to 9 and A to F, that start with 01 or 04."
        )
    if kind not in ("base", "update", "dlc"):
        raise ChoiceError("Say what the file is: the game, an update or a DLC.")
    number = _version(version)
    is_a = build(app_id, 0, "", "nsp").type
    if is_a not in ("base", kind):
        raise ChoiceError(
            "This id is that of an update: say that the file is one, or type the id of the game."
            if is_a == "update"
            else "This id is that of a DLC: say that the file is one, or type the id of the game."
        )
    if kind == "update":
        if not number:
            raise ChoiceError("Type the version of the update, as 65536 or v65536.")
        return app_id[:13] + "800", number
    if kind == "dlc" and is_a == "base":
        return _dlc(app_id, dlc), number or 0
    return app_id, number or 0


def _version(text: str) -> int | None:
    digits = text.strip().lower().removeprefix("v")
    if not digits:
        return None
    if not digits.isascii() or not digits.isdigit() or len(digits) > 10 or int(digits) > MAX_VERSION:
        raise ChoiceError("The version is a whole number, as 65536 or v65536.")
    return int(digits)


def _dlc(title_id: str, text: str) -> str:
    """The id of a DLC of a game, from its number (1, 2…) or its whole id."""
    said = text.strip().upper()
    if said.isascii() and said.isdigit() and len(said) <= 4:
        app_id = f"{(int(title_id, 16) + 0x1000 + int(said)):016X}" if 0 < int(said) <= 0xFFF else ""
    else:
        app_id = said if _ID.fullmatch(said) else ""
    if app_id:
        found = build(app_id, 0, "", "nsp")
        if found.type == "dlc" and found.title_id == title_id:
            return app_id
    raise ChoiceError("Say which DLC of the game it is: its number (1, 2…) or its whole id.")


# Finding the game.


@dataclass(frozen=True, slots=True)
class Candidate:
    title_id: str
    name: str


#: Words of a file name that say nothing of the game.
_NOISE = frozenset(
    (
        *("nsp", "nsz", "xci", "xcz", "nsw", "switch", "eur", "usa", "jpn", "jap", "world"),
        *("rev", "update", "dlc", "base", "trimmed", "repack", "multi", "the", "of"),
    )
)
_WORDS = re.compile(r"\w+")
#: How much of the words two names must share for one to be suggested for the other.
CLOSE = 0.34


def _words(text: str) -> list[str]:
    plain = "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))
    return _WORDS.findall(plain.replace("_", " ").replace("'", "").replace("\u2019", ""))


def query_of(path: str) -> str:
    """What to look for, from the name of a file: its words without the tags."""
    parts = name_parts(path)
    return " ".join((parts[1] if parts is not None else "").replace("_", " ").replace(".", " ").split())[:100]


def candidates(query: str, names: Iterable[tuple[str, str]], limit: int = 12) -> list[Candidate]:
    """The games (title id, name) a text may be about, the closest first. Every word of the text found in the name, as
    a person types it, or enough words in common, as a file is named."""
    asked = _words(query)
    if not asked:
        return []
    told = {w for w in asked if w not in _NOISE} or set(asked)
    whole = " ".join(asked)
    ranked: dict[str, tuple[float, int, str]] = {}
    for title_id, name in names:
        words = _words(name)
        text = " ".join(words)
        if text == whole:
            score = 3.0
        elif all(w in text for w in asked):
            score = 2.0 + (0.5 if text.startswith(whole) else 0.0)
        else:
            kept = {w for w in words if w not in _NOISE} or set(words)
            score = len(kept & told) / max(1, len(kept | told))
            if score < CLOSE:
                continue
        row = (-score, len(name), name)
        if title_id not in ranked or row < ranked[title_id]:
            ranked[title_id] = row
    best = sorted(ranked.items(), key=lambda r: (r[1], r[0]))[:limit]
    return [Candidate(title_id, row[2]) for title_id, row in best]
