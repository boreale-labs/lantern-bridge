# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Local hashing: the packages of the folders, queued by what the names say. Reading and recording the hashes is
the SDK's (``lantern.server.file_index``)."""

from __future__ import annotations

import hashlib
import os
import threading
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from lantern.server.file_index import Entry, IndexStore, scan

from lantern_bridge.compress import WORK
from lantern_bridge.game_cache import Pieces
from lantern_bridge.nup import is_first_part
from lantern_bridge.nup import stat_of as nup_stat_of
from lantern_bridge.rows import identify_row
from lantern_bridge.split import classify, parts_of, read_all, stat_of, total

#: What looks like a Switch package but that the name does not identify is reported, a few at most
#: (the pages say why a file is missing from the library).
IGNORED_LIMIT = 500
_PACKAGE_SUFFIXES = (".nsp", ".nsz", ".xci", ".xcz")


def scan_packages(
    root: Path,
    ignored: list[tuple[str, int]] | None = None,
    nups: list[tuple[str, int, int]] | None = None,
    source: str | None = None,
) -> Iterator[Entry]:
    """The Switch packages under ``root`` the names identify, with their queue priority.

    Other files are not hashed: nothing would list them. A package the name does not identify is appended to
    `ignored` as (path, size) when that list is given. A ``.nup`` is identified by what the file says of itself: a
    valid one is a package of the library like the others, a broken or unfinished one is not hashed; every ``.nup``
    (and the first part of a split one, ``.nup.001``) is also appended to `nups` as (path, size, mtime_ns) when that
    list is given, for the page that says what each one is. With `source`, a file a person said the game of
    (`associations`) is identified too.
    """
    cut: dict[str, list[Entry]] = {}  # a package cut in parts: its path as a whole -> its parts
    for entry in scan(root):
        if WORK in entry.path:
            continue  # a conversion in progress: its half-written file is not a package yet
        if (part := classify(entry.path)) is not None:
            cut.setdefault(part[0], []).append(entry)
            continue
        lower = entry.path.lower()
        if is_first_part(lower):
            # A NUP split in parts is one file of the library: its size is the parts' together, its date the newest.
            try:
                size, mtime_ns = nup_stat_of(root / entry.path)
            except OSError:
                continue
            entry = Entry(entry.path, size, mtime_ns, entry.priority)  # noqa: PLW2901
        if lower.endswith((".nup", ".nup.001")) and nups is not None and len(nups) < IGNORED_LIMIT:
            nups.append((entry.path, entry.size, entry.mtime_ns))
        identity = identify_row(root, entry.path, entry.size, entry.mtime_ns, shop=source)
        if identity is not None:
            yield Entry(entry.path, entry.size, entry.mtime_ns, identity.priority)
        elif ignored is not None and entry.path.lower().endswith(_PACKAGE_SUFFIXES) and len(ignored) < IGNORED_LIMIT:
            ignored.append((entry.path, entry.size))
    yield from _cut_packages(root, cut, ignored, source)


def _cut_packages(
    root: Path, cut: dict[str, list[Entry]], ignored: list[tuple[str, int]] | None, source: str | None
) -> Iterator[Entry]:
    """The packages cut in parts, one row each (the first part's path, the parts' total size and newest date), when
    the name identifies them and the parts run from 0 without a gap; any other set is reported as ignored."""
    for whole, entries in sorted(cut.items()):
        head = min(entries, key=lambda e: classify(e.path)[1])  # type: ignore[index]
        parts = parts_of(root, head.path) if classify(head.path) == (whole, 0) else None
        # known by the size and the date the index keeps for it, those of the whole
        size, mtime_ns = total(parts) if parts is not None else (head.size, head.mtime_ns)
        identity = identify_row(root, head.path, size, mtime_ns, shop=source) if parts is not None else None
        if identity is not None:
            yield Entry(head.path, size, mtime_ns, identity.priority)
        elif ignored is not None and len(ignored) < IGNORED_LIMIT and whole.lower().endswith(_PACKAGE_SUFFIXES):
            ignored.append((head.path, sum(e.size for e in entries)))


#: The most files hashed at once when the machine decides: a spinning disk or a network share is slowed by more.
AUTO_MAX = 4


def workers(asked: int = 0, cores: int | None = None) -> int:
    """How many files are hashed at once: the number asked, or (0) half the cores, from one to `AUTO_MAX`."""
    if asked > 0:
        return asked
    count = cores if cores is not None else (os.cpu_count() or 1)
    return max(1, min(AUTO_MAX, count // 2))


def hash_many(
    store: IndexStore,
    roots: Mapping[str, Path],
    *,
    threads: int,
    limit: int = 100,
    on_hashed: Callable[[str, str], object] | None = None,
    should_stop: Callable[[], bool] | None = None,
    learn: Callable[[str, int, bytes], object] | None = None,
) -> int:
    """`hash_pending` of the SDK (the parts of a split package hashed end to end) with several files read at once.

    hashlib lets go of the interpreter while it hashes, so the threads run on as many cores. A file that changed
    while it was read stays pending, as there; `on_hashed` is called one at a time.
    `learn` is given the SHA-256, the size and the digests of the pieces of each file, made in the same read, before its
    hash is recorded: a file is never listed without them."""
    threads = max(1, threads)
    rows = store.pending(limit, tuple(roots))
    lock = threading.Lock()

    def one(row) -> bool:  # type: ignore[no-untyped-def]
        if should_stop is not None and should_stop():
            return False
        root = roots[row.source]
        try:
            if stat_of(root, row.path) != (row.size, row.mtime_ns):
                return False
            whole, pieces = hashlib.sha256(), Pieces()
            for data in read_all(root, row.path):
                whole.update(data)
                if learn is not None:
                    pieces.update(data)
            digest = whole.hexdigest()
            if stat_of(root, row.path) != (row.size, row.mtime_ns):
                return False
        except OSError:
            return False
        if learn is not None:
            learn(digest, row.size, pieces.digests())
        if not store.set_hash(row, digest):
            return False
        if on_hashed is not None:
            with lock:
                on_hashed(row.source, row.path)
        return True

    with ThreadPoolExecutor(max_workers=max(1, threads), thread_name_prefix="lantern-bridge-hash") as pool:
        return sum(pool.map(one, rows))


def sha_instructions() -> str:
    """What the processor offers for SHA-256, as far as the system says (Linux): the dedicated instructions or the
    vector ones OpenSSL falls back on; "unknown" where it cannot be read. For the diagnostic page, not a decision."""
    try:
        text = Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "unknown"
    flags: set[str] = set()
    for line in text.splitlines():
        if line.startswith(("flags", "Features")):
            flags.update(line.partition(":")[2].split())
            break
    if flags & {"sha_ni", "sha2"}:
        return "dedicated instructions"
    if "avx2" in flags:
        return "vector instructions (AVX2)"
    return "plain instructions" if flags else "unknown"
