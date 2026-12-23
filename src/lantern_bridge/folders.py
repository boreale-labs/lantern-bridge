# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The folders of games this machine already shows to the bridge, which the setup guide offers in one gesture.

It looks where people put them: what a container mounts at the root (``/games``), ``/mnt``, ``/media``, ``/srv``,
``/Volumes`` and a few names of the home folder. Only names are read, never a file; a link is not followed. The look
is short (`SECONDS`), whatever the size of the disk or the state of a network share: it says what it found by then.
"""

from __future__ import annotations

import os
import re
import threading
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

SECONDS = 1.5  # how long the page waits for the look
MOST = 5  # the folders offered
_DEEP = 5  # levels under a place
_KEPT = 5.0  # seconds a look serves again: the same page asked twice

_PACKAGE = re.compile(r"\.(nsp|nsz|xci|xcz|nup)(\.\d{2,3})?$", re.IGNORECASE)
_PART = re.compile(r"\.\d*[1-9]$")  # a part after the first (.nsp.01; a NUP starts at .001)
_SHELVES = ("/mnt", "/media", "/srv", "/Volumes")
#: The root of a system, as Linux and macOS lay it out: nobody keeps games there.
_SYSTEM = frozenset(
    "app applications bin boot config cores dev etc home lib lib32 lib64 libx32 library lost+found media mnt nix opt "  # noqa: SIM905
    "private proc root run sbin snap srv sys system tmp users usr var volumes".split()
)
#: Offered even when empty: somebody made this folder for games, and the bridge sees it.
_NAMED = frozenset(["games", "game", "roms", "rom", "switch", "jeux", "spiele", "juegos", "giochi", "nsp"])


@dataclass(frozen=True, slots=True)
class Found:
    path: str
    files: int = 0  # the packages seen in it
    readable: bool = True


def in_container() -> bool:
    """Whether the bridge runs in a container, whose folders are the ones it was given."""
    return any(map(os.path.exists, ("/.dockerenv", "/run/.containerenv"))) or "KUBERNETES_SERVICE_HOST" in os.environ


def places(root: Path = Path("/"), home: Path | None = None) -> list[Path]:
    """Where to look, the likeliest first."""
    found: list[Path] = []

    def children(where: Path) -> list[Path]:
        try:
            return sorted(
                p for p in where.iterdir() if not p.name.startswith(".") and p.is_dir() and not p.is_symlink()
            )
        except OSError:
            return []

    found += [p for p in children(root) if p.name.lower() not in _SYSTEM]
    for shelf in _SHELVES:
        found += children(root / shelf.lstrip("/"))
    if home is not None and home != root:
        found += [p for p in children(home) if p.name.lower() in _NAMED]
    return sorted(found, key=lambda p: p.name.lower() not in _NAMED)


def _look(place: Path, avoid: Path, until: float) -> Found | None:
    """The narrowest folder of `place` that holds every package seen in it, level by level."""
    holds: list[str] = []
    files = 0
    queue = deque([(str(place), 0)])
    while queue and time.monotonic() < until:
        here, depth = queue.popleft()
        try:
            with os.scandir(here) as entries:
                before = files
                for entry in entries:
                    if time.monotonic() >= until:
                        break
                    if entry.name.startswith((".", "@", "#", "$")):  # hidden, or a NAS's own
                        continue
                    if _PACKAGE.search(entry.name):  # a folder of that name is a package in parts
                        files += 0 if _later_part(entry.name) else 1
                    elif depth < _DEEP and entry.is_dir(follow_symlinks=False) and Path(entry.path) != avoid:
                        queue.append((entry.path, depth + 1))
                if files > before:
                    holds.append(here)
        except PermissionError:
            if depth == 0:
                return Found(str(place), readable=False)
        except OSError:
            continue
    if holds:
        return Found(os.path.commonpath(holds), files)
    return Found(str(place)) if place.name.lower() in _NAMED else None


def _later_part(name: str) -> bool:
    if not _PART.search(name):
        return False
    return not name.lower().endswith(".nup.001")


def look(where: Iterable[Path], avoid: Path, seconds: float = SECONDS) -> list[Found]:
    """The folders to offer, the fullest first; those that cannot be opened last. `avoid`: the bridge's own folder."""
    found: list[Found] = []
    until = time.monotonic() + seconds

    def work() -> None:
        for place in where:
            if time.monotonic() >= until:
                return
            if place != avoid and (one := _look(place, avoid, until)) is not None:
                found.append(one)

    worker = threading.Thread(target=work, name="lantern-bridge-folders", daemon=True)
    worker.start()
    worker.join(seconds + 0.2)  # a share that hangs holds its thread, not the page
    seen = {one.path: one for one in list(found)}
    return sorted(seen.values(), key=lambda one: (not one.readable, -one.files, one.path))[:MOST]


class Finder:
    """`look`, kept for a moment."""

    def __init__(self, avoid: Path) -> None:
        self.avoid = avoid.resolve()
        self._lock = threading.Lock()
        self._kept: tuple[float, list[Found]] = (float("-inf"), [])

    def __call__(self) -> list[Found]:
        with self._lock:
            at, found = self._kept
            if time.monotonic() - at > _KEPT:
                try:
                    home: Path | None = Path.home()
                except RuntimeError:  # a user without a home folder
                    home = None
                found = look(places(home=home), self.avoid)
                self._kept = (time.monotonic(), found)
            return found


def name_for(where: str, taken: Iterable[str]) -> str:
    """The name of a source nobody named: its folder's, or its server's, with a number when it is taken."""
    last = re.sub(r"^[a-z]+://", "", where.strip(), flags=re.IGNORECASE).rstrip("/\\")
    last = re.split(r"[/\\]", last)[0 if "://" in where else -1]
    base = re.sub(r"[^A-Za-z0-9_]+", "-", last).strip("-")[:28] or "games"
    used, name, n = set(taken), base, 2
    while name in used:
        name, n = f"{base}-{n}", n + 1
    return name
