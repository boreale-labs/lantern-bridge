# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the folders of games could do without, and how much room that is.

**Nothing is deleted or moved here**: the page lists files with their paths, for a person to act on. Only the files of
the folder sources count, those on the disk of this server: a copy in a shop or on another server is never a reason to
propose the file here, and is never proposed.

Three findings, each line saying why:

- ``old_update``: an update (or DLC) whose newer version is on this disk too.
- ``same_content`` and ``same_version``: two files for one version of one program. The one to keep is named.
- ``untaken``: a game no file of which was asked of the bridge for a while. The bridge only knows what it sent itself,
  since it began counting (history.py): one date a game, no account and no console.

A person can keep a line aside (``cleanup.json``, ``schema`` 1): it is not proposed again until they say so.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lantern_bridge import nup, split
from lantern_bridge.catalog import FileInfo, TitleInfo, cell

log = logging.getLogger("lantern_bridge.cleanup")

SCHEMA = 1
KINDS = ("old_update", "same_content", "same_version", "untaken")
#: The days without a download after which a game is proposed, and the one used unless another is asked.
WINDOWS = (90, 180, 365)
#: Under this many days of counting, "not downloaded" says nothing yet: no game is proposed for it.
COUNTED_AT_LEAST = 30
_DAY = 86400.0


@dataclass(frozen=True, slots=True)
class Found:
    """A file of a folder source, as it is on the disk."""

    file: FileInfo
    #: Every path it is made of (several when the package is cut in parts), as the server sees them.
    paths: tuple[str, ...]
    #: The device and inode of each: two files that share them are one on the disk.
    inodes: tuple[tuple[int, int], ...]


@dataclass(frozen=True, slots=True)
class Line:
    """Something the folders could do without."""

    kind: str
    title_id: str
    name: str
    files: tuple[Found, ...]
    #: The file that stays and makes this one needless (not for ``untaken``).
    other: Found | None = None
    #: For ``untaken``: when a file of the game was last sent; None when not since the bridge counts.
    last: float | None = None

    @property
    def size(self) -> int:
        return sum(f.file.size for f in self.files)

    @property
    def key(self) -> tuple[str, str, str]:
        """What a person keeps aside: the game for ``untaken``, the file for the others."""
        if self.kind == "untaken":
            return ("title", self.title_id, "")
        return ("file", self.files[0].file.source, self.files[0].file.path)


@dataclass(frozen=True, slots=True)
class Report:
    lines: list[Line]
    aside: list[Line]
    #: Since when the bridge counts what it sends; None when it does not.
    since: float | None
    #: Whether it has counted long enough to say a game was not downloaded.
    counted: bool


def gain(lines: Iterable[Line]) -> int:
    """The room these lines would free together: a file in two of them, or under two names, counts once."""
    seen: set[tuple[int, int]] = set()
    total = 0
    for line in lines:
        for found in line.files:
            if not seen.issuperset(found.inodes):
                total += found.file.size
                seen.update(found.inodes)
    return total


def paths(lines: Iterable[Line]) -> list[str]:
    """Every path of these lines, once each."""
    return list(dict.fromkeys(p for line in lines for found in line.files for p in found.paths))


def to_csv(lines: Iterable[Line]) -> str:
    """One row a file, for a spreadsheet."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(("finding", "title_id", "title", "path", "size", "stays", "last_download"))
    for line in lines:
        stays = line.other.paths[0] if line.other is not None else ""
        last = time.strftime("%Y-%m-%d", time.gmtime(line.last)) if line.last else ""
        for found in line.files:
            for n, path in enumerate(found.paths):
                size = found.file.size if n == 0 else ""  # the whole of a cut package, once
                row = (line.kind, line.title_id, line.name, path, size, stays, last)
                writer.writerow([cell(v) for v in row])
    return out.getvalue()


def _on_disk(root: Path, file: FileInfo) -> Found | None:
    """The file with its parts and inodes; None when it is not there as a plain file any more."""
    first = root.joinpath(*file.path.split("/"))
    try:
        if nup.is_first_part(file.path):
            parts = nup.part_files(first)
        elif split.is_head(file.path):
            cut = split.parts_of(root, file.path)
            if cut is None:
                return None
            parts = [root.joinpath(*p.path.split("/")) for p in cut]
        else:
            parts = [first]
        stats = [p.stat() for p in parts]
    except OSError:
        return None
    return Found(file, tuple(str(p) for p in parts), tuple((s.st_dev, s.st_ino) for s in stats))


def _program(app_id: str) -> int:
    """A game and its updates share it (`04…001` of a Switch 2 Edition is another one than its Switch game)."""
    return int(app_id, 16) & ~0x800


def _better(found: Found) -> tuple[int, bool, bool, int, str, str]:
    """Which of two files of one version stays: the one that holds the newest version, that the library lists, whose
    name agrees with it, then the smallest."""
    f = found.file
    return (-f.held, f.refused, bool(f.problem), f.size, f.source, f.path)


def _needless(title: TitleInfo, local: list[Found]) -> list[Line]:
    """The old updates and the duplicates among the files of one title; a file is in one line at most."""
    lines: list[Line] = []
    # only a file that was read whole, and that the library lists, can make another needless
    sound = [f for f in local if f.file.sha256 is not None and not f.file.refused]
    newest: dict[int, Found] = {}
    for found in sorted(sound, key=_better):
        if found.file.type != "dlc":
            game = _program(found.file.app_id)
            if game not in newest or found.file.held > newest[game].file.held:
                newest[game] = found
    for found in sound:
        f = found.file
        if f.type == "update":
            keeper = newest.get(_program(f.app_id))
        elif f.type == "dlc":
            versions = [o for o in sound if o.file.app_id == f.app_id]
            keeper = max(versions, key=lambda o: o.file.version)
        else:
            continue
        if keeper is not None and keeper.file.held > f.held and set(keeper.inodes).isdisjoint(found.inodes):
            lines.append(Line("old_update", title.title_id, title.name, (found,), keeper))
    old = {line.files[0] for line in lines}
    groups: dict[tuple[str, str, int], list[Found]] = {}
    for found in sound:
        if found not in old:
            groups.setdefault((found.file.type, found.file.app_id, found.file.version), []).append(found)
    for same in groups.values():
        keeper, *others = sorted(same, key=_better)
        for found in others:
            if found.file.held > keeper.file.held or not set(keeper.inodes).isdisjoint(found.inodes):
                continue
            # a copy of exactly the same bytes may be the one to stay, whatever the version's other files are
            twin = next(
                (
                    o
                    for o in sorted(same, key=_better)
                    if o is not found
                    and o.file.sha256 == found.file.sha256
                    and _better(o) < _better(found)
                    and set(o.inodes).isdisjoint(found.inodes)
                ),
                None,
            )
            kind = "same_content" if twin is not None else "same_version"
            lines.append(Line(kind, title.title_id, title.name, (found,), twin or keeper))
    return lines


def report(
    titles: Mapping[str, TitleInfo],
    roots: Mapping[str, Path],
    *,
    since: float | None,
    taken: Mapping[str, float],
    arrived: Mapping[tuple[str, int], float],
    window: int,
    kept: Kept,
    now: float,
) -> Report:
    """What the folder sources (`roots`) could do without. `since`, `taken`: what the bridge sent (history.py);
    `arrived`: when each version came; `window`: the days without a download. It reads the disk."""
    counted = since is not None and now - since >= COUNTED_AT_LEAST * _DAY
    cutoff = now - window * _DAY
    lines: list[Line] = []
    aside: list[Line] = []
    for title in titles.values():
        local = [
            found
            for f in title.files
            if (root := roots.get(f.source)) is not None and (found := _on_disk(root, f)) is not None
        ]
        if not local:
            continue
        for line in _needless(title, local):
            (aside if kept.has(line.key) else lines).append(line)
        last = taken.get(title.title_id)
        if not counted or (last is not None and last > cutoff):
            continue
        if any(arrived.get((f.file.app_id, f.file.version), 0) > cutoff for f in local):
            continue  # it, or a version of it, has not been there long enough
        line = Line("untaken", title.title_id, title.name, tuple(local), last=last)
        (aside if kept.has(line.key) else lines).append(line)
    for found_lines in (lines, aside):
        found_lines.sort(key=lambda x: (KINDS.index(x.kind), -x.size, x.name.lower(), x.key))
    return Report(lines, aside, since, counted)


@dataclass(slots=True)
class Kept:
    """``cleanup.json``: the lines a person keeps aside. Safe to share between threads."""

    path: Path
    #: Why the file cannot be used (then nothing is aside, and nothing is written), or None.
    locked: str | None = field(default=None, init=False)
    _found: dict[tuple[str, str, str], dict[str, Any]] = field(default_factory=dict, init=False, repr=False)
    _document: dict[str, Any] = field(default_factory=dict, init=False, repr=False)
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
        rows = document.get("kept") if isinstance(document, dict) else None
        if isinstance(schema, int) and not isinstance(schema, bool) and schema > SCHEMA:
            self._lock_out(f"it has schema {schema}, this version reads up to {SCHEMA}")
            return
        if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1 or not isinstance(rows, list):
            self._lock_out("it is not a list of kept files")
            return
        self._document = {k: v for k, v in document.items() if k not in ("schema", "kept")}
        for raw in rows:
            if (key := _key(raw)) is not None:
                self._found[key] = raw

    def _lock_out(self, why: str) -> None:
        self.locked = why
        log.warning("%s is left as it is: %s; nothing is kept aside", self.path.name, why)

    def has(self, key: tuple[str, str, str]) -> bool:
        return key in self._found

    def put(self, key: tuple[str, str, str]) -> None:
        """Keep a line aside. Raises `OSError` when it cannot be written: nothing is changed then."""
        kind, first, path = key
        row = {"kind": kind, "title_id": first} if kind == "title" else {"kind": kind, "source": first, "path": path}
        self._change(key, row)

    def remove(self, key: tuple[str, str, str]) -> None:
        """Propose it again. Raises `OSError` as `put` does."""
        self._change(key, None)

    def _change(self, key: tuple[str, str, str], row: dict[str, Any] | None) -> None:
        with self._lock:
            if self.locked is not None:
                raise OSError(f"{self.path.name} is left as it is: {self.locked}")
            found = dict(self._found)
            if row is None:
                found.pop(key, None)
            else:
                found.setdefault(key, row)
            tmp = self.path.with_name(f".{self.path.name}.tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    rows = [found[k] for k in sorted(found)]
                    json.dump({**self._document, "schema": SCHEMA, "kept": rows}, handle, indent=2, ensure_ascii=False)
                tmp.replace(self.path)
            finally:
                tmp.unlink(missing_ok=True)
            self._found = found


def _key(raw: object) -> tuple[str, str, str] | None:
    if not isinstance(raw, dict):
        return None
    if raw.get("kind") == "title" and isinstance(raw.get("title_id"), str):
        return ("title", raw["title_id"], "")
    if raw.get("kind") == "file" and isinstance(raw.get("source"), str) and isinstance(raw.get("path"), str):
        return ("file", raw["source"], raw["path"])
    return None
