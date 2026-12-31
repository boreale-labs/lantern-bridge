# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The backups the consoles' apps make of their own data (Lantern spec § 9.5), as the bridge keeps them.

They are encrypted on the console, under a key the bridge never has: it keeps bytes, and beside them which app, which
device, when and how large. The SDK does the protocol and the folder (``app-backups/``: ``index.json``, ``schema`` 1,
and ``data/``); this adds what a bridge needs around it: what one console and one account may take, the command line
that deletes an account beside a running server, and what the pages show.

The folder is not in the bridge's own backup: a restoration would bring back what somebody erased.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from lantern._base import SCHEMA, DocumentError
from lantern.models import AppBackup
from lantern.server import AppBackupLimits, FileAppBackups
from lantern.server.app_backups import StoredAppBackup
from lantern.server.files import FileRef
from lantern.server.http import ProblemError
from lantern.server.library import Library

from lantern_bridge.config import AppBackups

log = logging.getLogger("lantern_bridge.app_backups")

FOLDER = "app-backups"
_MIB = 1 << 20
_STRAY = 3600.0  # bytes no entry names are left alone this long: their entry may be about to be written


def limits_of(settings: AppBackups) -> AppBackupLimits:
    """What the SDK holds to, and tells the apps."""
    return AppBackupLimits(size=settings.size_mib * _MIB, kept=settings.kept, total=settings.account_mib * _MIB)


@dataclass(frozen=True, slots=True)
class Held:
    """What one account keeps, for a page: never what is in it, which the bridge cannot read."""

    user: str
    count: int
    size: int
    last: str  # when the latest came


class BridgeAppBackups(FileAppBackups):
    def __init__(self, state_dir: Path, settings: AppBackups | None = None) -> None:
        self.settings = settings or AppBackups()
        self._seen: tuple[int, int, int] | None = None
        super().__init__(state_dir / FOLDER)
        self._seen = self._stamp()

    # -- the index, which another process (the command line) may have written -------------------

    def _stamp(self) -> tuple[int, int, int] | None:
        try:
            found = self.path.stat()
        except FileNotFoundError:
            return None
        return found.st_mtime_ns, found.st_size, found.st_ino

    def _fresh(self) -> None:
        """Reads the index again when it is no longer the one in memory. Called under the lock."""
        stamp = self._stamp()
        if stamp != self._seen:
            self.index, self.writable = {"schema": SCHEMA, "count": 0, "backups": []}, True
            self._load()
            self._seen = stamp

    def _write(self) -> None:
        try:
            super()._write()
        except OSError:
            self._seen = (0, 0, 0)  # what is in memory was not kept: read the file again
            raise
        self._seen = self._stamp()

    # -- the store ----------------------------------------------------------------------------

    def backups(self, user: str) -> Sequence[StoredAppBackup]:
        with self._lock:
            self._fresh()
            return super().backups(user)

    def archive(self, user: str, backup_id: str) -> FileRef | None:
        with self._lock:
            self._fresh()
            return super().archive(user, backup_id)

    def keep(self, user: str, entry: AppBackup, data: bytes) -> None:
        with self._lock:
            self._fresh()
            self._check_room(user, entry, len(data))
            try:
                super().keep(user, entry, data)
            except OSError as error:
                self._data(entry.backup_id).unlink(missing_ok=True)
                log.error("an app's backup could not be written: %s", error.strerror or type(error).__name__)
                raise ProblemError(
                    503, "unavailable", "The server could not write this backup.", headers={"Retry-After": "3600"}
                ) from None

    def _check_room(self, user: str, entry: AppBackup, size: int) -> None:
        """What one console keeps in all, and how many one account has. The SDK counts the rest: the size of one, how
        many of an app and a console, and the account's bytes. What the new one replaces does not count."""
        mine = [b.entry for b in super().backups(user)]
        console = [e for e in mine if e.device_id == entry.device_id]
        same = [e for e in console if (e.homebrew, e.platform) == (entry.homebrew, entry.platform)]
        going = {e.backup_id for e in same[: max(0, len(same) + 1 - self.settings.kept)]}
        if sum(e.size for e in console if e.backup_id not in going) + size > self.settings.device_mib * _MIB:
            raise ProblemError(
                413, "too_large", f"A device keeps {self.settings.device_mib} MiB of apps' backups here: erase some."
            )
        if len(mine) - len(going) + 1 > self.settings.account_kept:
            raise ProblemError(
                413, "too_large", f"An account keeps {self.settings.account_kept} apps' backups here: erase some."
            )

    def _erase(self, user: str, chosen: Callable[[str], bool]) -> None:
        with self._lock:
            self._fresh()
            super()._erase(user, chosen)

    def forget(self, user: str) -> None:
        """Erases an account's. What cannot be erased is said in the log: the account itself is gone all the same."""
        try:
            super().forget(user)
        except (ProblemError, DocumentError, OSError) as error:
            log.error("the apps' backups of a deleted account are still in %s: %s", FOLDER, type(error).__name__)

    def erase(self, user: str) -> int:
        """Erases all an account keeps, and says how many. Raises when the disk or a newer index refuses."""
        with self._lock:
            count = len(self.backups(user))
            super().forget(user)
        return count

    def forget_parts(self) -> None:
        """Erases what each backup said it holds, and keeps the backups: what a server does once it asks no more."""
        with self._lock:
            self._fresh()
            try:
                super().forget_parts()
            except OSError as error:  # tried again at the next start; nothing is shown meanwhile
                self._seen = (0, 0, 0)
                log.error("what the apps' backups hold is still written in %s: %s", FOLDER, type(error).__name__)

    def told(self) -> int:
        """How many backups say what they hold."""
        with self._lock:
            self._fresh()
            return sum(isinstance(raw, dict) and ("parts" in raw or "app_version" in raw) for raw in self._entries())

    # -- for the pages ---------------------------------------------------------------------------

    def held(self) -> list[Held]:
        """One line for each account that keeps something, the largest first."""
        with self._lock:
            self._fresh()
            users = {u for raw in self._entries() if isinstance(raw, dict) and isinstance(u := raw.get("user"), str)}
            kept = {user: [b.entry for b in super(BridgeAppBackups, self).backups(user)] for user in users}
        lines = [Held(u, len(e), sum(x.size for x in e), max(x.created for x in e)) for u, e in kept.items() if e]
        return sorted(lines, key=lambda line: (-line.size, line.user))

    def of(self, user: str, device_id: str | None = None) -> list[AppBackup]:
        """An account's, or those of one of its devices, the latest first."""
        entries = [b.entry for b in reversed(self.backups(user))]
        return [e for e in entries if device_id in (None, e.device_id)]

    def usable(self) -> bool:
        """Whether the family may be offered: not when a newer bridge wrote the index."""
        with self._lock:
            self._fresh()
            return self.writable

    def empty(self) -> bool:
        with self._lock:
            self._fresh()
            return not self._entries()

    def sweep(self) -> None:
        """Removes the bytes no entry names, which a power cut may leave."""
        with self._lock:
            self._fresh()
            folder = self.folder / "data"
            if not self.writable or not folder.is_dir():
                return
            named = {raw.get("backup_id") for raw in self._entries() if isinstance(raw, dict)}
            for path in folder.iterdir():
                if path.name not in named and time.time() - path.stat().st_mtime > _STRAY:
                    path.unlink(missing_ok=True)


def _n(text: str) -> str:
    """Marks a text for translation; the template translates it."""
    return text


#: The kinds of data our apps name in a backup; any other is shown as its id.
PART_NAMES = {
    "settings": _n("Settings"),
    "activity": _n("Activity"),
    "owners": _n("Homebrew accounts"),
    "names": _n("Names"),
    "covers": _n("Thumbnails"),
    "profiles": _n("Profiles"),
    "rules": _n("Rules"),
    "controls": _n("Parental controls"),
    "wishlist": _n("Wish list"),
    "put_away": _n("Games set aside"),
}


def app_names(library: Library) -> dict[str, str]:
    """The names of the apps the library holds, by id: any other app is shown by its id."""
    return {entry.id: entry.name for entry in library.homebrew(())}


def open_app_backups(state_dir: Path, settings: AppBackups | None = None) -> BridgeAppBackups | None:
    """The store; None, and the folder left alone, when its index cannot be read or a newer bridge wrote it."""
    try:
        store = BridgeAppBackups(state_dir, settings)
        if store.writable:
            store.sweep()
            return store
        log.warning("the apps' backups are off: %s comes from a newer version", store.path.name)
    except (DocumentError, OSError) as error:
        log.warning("the apps' backups are off: %s cannot be used (%s)", FOLDER, type(error).__name__)
    return None
