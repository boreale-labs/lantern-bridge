# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The game saves the consoles keep here (Lantern spec § 9), with what each was made from (§ 9.6).

The SDK does the protocol and the folder (``saves/``: ``index.json``, ``schema`` 1, ``archives/`` and ``uploads/``);
this adds what a bridge needs around it: the command line that deletes an account beside a running server, and what the
account's page shows. An encrypted backup is kept as sent: the bridge never has the key.

Two consoles that both went on from the same save leave two backups that name the same parent. Both stay: nothing here
ever picks one, a person does, on a console.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from pathlib import Path

from lantern._base import SCHEMA, DocumentError
from lantern.models import Save
from lantern.server import FileSaveStore, SaveLimits, UploadSession
from lantern.server.files import FileRef

from lantern_bridge.config import GameSaves

log = logging.getLogger("lantern_bridge.game_saves")

FOLDER = "saves"
_MIB = 1 << 20


def limits_of(settings: GameSaves) -> SaveLimits:
    """What the SDK holds to, and tells the consoles."""
    size = settings.size_mib * _MIB
    return SaveLimits(
        body=min(SaveLimits().body, size), size=size, kept=settings.kept, total=settings.account_mib * _MIB
    )


def diverged(saves: Iterable[Save]) -> set[str]:
    """The backups of one title that went separate ways: those nothing else was made from, when there are several.
    A backup that does not say what it was made from (an older app) is never counted."""
    saves = list(saves)
    named = {parent for save in saves for parent in save.parents or ()}
    heads = {save.save_id for save in saves if save.parents is not None and save.save_id not in named}
    return heads if len(heads) > 1 else set()


class BridgeGameSaves(FileSaveStore):
    def __init__(self, state_dir: Path) -> None:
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
            self.index, self.writable = {"schema": SCHEMA, "saves": [], "uploads": {}}, True
            self._load()
            self._seen = stamp

    def _write(self) -> None:
        try:
            super()._write()
        except OSError:
            self._seen = (0, 0, 0)  # what is in memory was not kept: read the file again
            raise
        self._seen = self._stamp()

    def saves(self, user: str) -> list[Save]:
        with self._lock:
            self._fresh()
            return super().saves(user)

    def archive(self, user: str, save_id: str) -> FileRef | None:
        with self._lock:
            self._fresh()
            return super().archive(user, save_id)

    def keep(self, user: str, save: Save, data: bytes) -> None:
        with self._lock:
            self._fresh()
            super().keep(user, save, data)

    def drop(self, user: str, save_id: str) -> bool:
        with self._lock:
            self._fresh()
            return super().drop(user, save_id)

    def keep_device(self, user: str, save_id: str, device_id: str) -> None:
        with self._lock:
            self._fresh()
            super().keep_device(user, save_id, device_id)

    def devices(self, user: str) -> Mapping[str, str]:
        with self._lock:
            self._fresh()
            return super().devices(user)

    def open_upload(self, session: UploadSession) -> None:
        with self._lock:
            self._fresh()
            super().open_upload(session)

    def upload(self, upload_id: str) -> UploadSession | None:
        with self._lock:
            self._fresh()
            return super().upload(upload_id)

    def uploads(self) -> list[UploadSession]:
        with self._lock:
            self._fresh()
            return super().uploads()

    def keep_upload(self, upload_id: str, save: Save) -> None:
        with self._lock:
            self._fresh()
            super().keep_upload(upload_id, save)

    def abandon(self, upload_id: str) -> None:
        with self._lock:
            self._fresh()
            super().abandon(upload_id)

    def forget(self, user: str) -> None:
        with self._lock:
            self._fresh()
            super().forget(user)


def open_game_saves(state_dir: Path) -> BridgeGameSaves | None:
    """The store; None, and the folder left alone, when its index cannot be read or a newer bridge wrote it."""
    try:
        store = BridgeGameSaves(state_dir)
        if store.writable:
            return store
        log.warning("game saves are off: %s/%s comes from a newer version", FOLDER, store.path.name)
    except (DocumentError, OSError) as error:
        log.warning("game saves are off: %s cannot be used (%s)", FOLDER, type(error).__name__)
    return None


def over_the_room(store: FileSaveStore, users: Iterable[str], limits: SaveLimits) -> list[str]:
    """The accounts that hold more than the room allows: they keep everything, and no new backup is taken."""
    return [user for user in users if sum(s.size for s in store.saves(user)) > limits.total]
