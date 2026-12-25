# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Packages cut in parts, read as one file.

A package that does not fit a FAT32 card is cut in parts of 4 GiB less one byte at most. Three layouts exist and the
bridge reads them all:

* ``Game [id][v0].nsp.00``, ``.nsp.01``… (and ``.xci``, ``.nsz``, ``.xcz``): the parts side by side;
* ``Game [id][v0].xc0``, ``.xc1``… (and ``.ns0``…): the old one-digit suffixes;
* ``Game [id][v0].nsp/00``, ``.nsp/01``…: a folder named like the package, the way the console reads a
  concatenation file (a folder with the archive bit); the bit itself is not read, the name and the parts say it.

The package is one file of the library: its identity comes from the name without the part suffix, its size is the
sum of the parts, its SHA-256 is the one of the parts put end to end, and a range of it is read across the parts.
Only the first part is a row of the index (the others are never listed apart); the set is complete when the parts
are numbered from 0 without a gap. A set with a gap is not served and is reported with the files the names do not
identify.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

_PACKAGE = r"\.(?:nsp|nsz|xci|xcz)"
#: ``Game.nsp.00``: the name of the package, then the number of the part.
_SUFFIXED = re.compile(rf"^(?P<whole>.+{_PACKAGE})\.(?P<n>\d{{2,3}})$", re.IGNORECASE)
#: ``Game.xc0``: one digit replaces the last letter of the format.
_SHORT = re.compile(r"^(?P<stem>.+)\.(?P<kind>xc|ns)(?P<n>\d)$", re.IGNORECASE)
_SHORT_FORMAT = {"xc": "xci", "ns": "nsp"}
#: ``Game.nsp/00``: the folder is named like the package, its files are numbered.
_FOLDER = re.compile(rf"{_PACKAGE}$", re.IGNORECASE)
_NUMBER = re.compile(r"^\d{2,3}$")
#: A set has at most as many parts as this: 4 GiB less one byte each, so far more than any game.
MAX_PARTS = 999
_READ = 1 << 20


@dataclass(frozen=True, slots=True)
class Part:
    path: str  # inside the folder of the source, with "/"
    size: int
    mtime_ns: int


def classify(path: str) -> tuple[str, int] | None:
    """(the package's path as if it were one file, the number of the part) when `path` is a part of a cut
    package; None for any other path."""
    where = PurePosixPath(path)
    name = where.name
    parent = where.parent
    if (found := _SUFFIXED.match(name)) is not None:
        return str(parent / found["whole"]), int(found["n"])
    if (found := _SHORT.match(name)) is not None:
        return str(parent / f"{found['stem']}.{_SHORT_FORMAT[found['kind'].lower()]}"), int(found["n"])
    if _NUMBER.match(name) and _FOLDER.search(parent.name):
        return str(parent), int(name)
    return None


def logical(path: str) -> str:
    """The path of the package as if it were one file: `path` itself unless it is a part of a cut package."""
    found = classify(path)
    return path if found is None else found[0]


def is_head(path: str) -> bool:
    """Is this the first part of a cut package (the one the index lists)?"""
    found = classify(path)
    return found is not None and found[1] == 0


def _sibling_parts(root: Path, head: str) -> list[tuple[int, Path]]:
    """The files that may be parts of the package whose first part is `head`, with their numbers, unordered."""
    whole = classify(head)
    if whole is None:
        return []
    wanted, _ = whole
    first = root.joinpath(*head.split("/"))
    folder = first.parent
    found: list[tuple[int, Path]] = []
    try:
        names = sorted(folder.iterdir())
    except OSError:
        return []
    for candidate in names:
        if candidate.is_symlink() or not candidate.is_file():
            continue
        relative = candidate.relative_to(root).as_posix()
        other = classify(relative)
        if other is not None and other[0] == wanted:
            found.append((other[1], candidate))
    return found


def parts_of(root: Path, head: str) -> list[Part] | None:
    """The parts of the package whose first part is `head`, in order; None when a number is missing or twice there
    (a set with a gap is not served: its bytes would not be the package's)."""
    numbered = sorted(_sibling_parts(root, head), key=lambda item: item[0])
    if not numbered or len(numbered) > MAX_PARTS or [n for n, _ in numbered] != list(range(len(numbered))):
        return None
    parts: list[Part] = []
    for _, file in numbered:
        try:
            info = file.stat()
        except OSError:
            return None
        parts.append(Part(file.relative_to(root).as_posix(), info.st_size, info.st_mtime_ns))
    return parts


def total(parts: list[Part]) -> tuple[int, int]:
    """(size, newest date) of a set: what the index keeps for the row of its first part."""
    return sum(p.size for p in parts), max(p.mtime_ns for p in parts)


def stat_of(root: Path, path: str) -> tuple[int, int]:
    """(size, mtime_ns) of a file of a source: for the first part of a cut package, of all its parts together.
    Raises OSError when the file, or a part, is gone or the set is not complete any more."""
    if not is_head(path):
        from lantern_bridge import nup  # here: nup needs identify, which needs this module

        return nup.stat_of(root.joinpath(*path.split("/")))  # a file, or the parts of a split NUP
    parts = parts_of(root, path)
    if parts is None:
        raise FileNotFoundError(path)
    return total(parts)


def read_range(root: Path, parts: list[Part], first: int, length: int) -> Iterator[bytes]:
    """`length` bytes from byte `first` of the parts put end to end."""
    offset = 0
    end = first + length
    for part in parts:
        start, stop = offset, offset + part.size
        offset = stop
        if stop <= first:
            continue
        if start >= end:
            return
        low, high = max(first, start) - start, min(end, stop) - start
        with root.joinpath(*part.path.split("/")).open("rb") as handle:
            handle.seek(low)
            left = high - low
            while left > 0:
                chunk = handle.read(min(_READ, left))
                if not chunk:
                    raise OSError(f"{part.path} is shorter than it was")
                left -= len(chunk)
                yield chunk


def read_all(root: Path, path: str) -> Iterator[bytes]:
    """The bytes of a file of a source, in order; the parts end to end for the first part of a cut package."""
    if not is_head(path):
        from lantern_bridge import nup

        yield from nup.read_all(root.joinpath(*path.split("/")))
        return
    parts = parts_of(root, path)
    if parts is None:
        raise FileNotFoundError(path)
    yield from read_range(root, parts, 0, total(parts)[0])


def sha256_of(root: Path, path: str) -> str:
    """The SHA-256 of a file of a source, of the parts end to end for the first part of a cut package."""
    digest = hashlib.sha256()
    for chunk in read_all(root, path):
        digest.update(chunk)
    return digest.hexdigest()
