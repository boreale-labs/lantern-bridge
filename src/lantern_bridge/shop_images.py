# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The images of the shops' sheets, kept on the disk while the library serves them.

A library of a thousand games has several thousand covers and screenshots: they are files of a folder, named by
content (``<sha256>.<ext>``), never held in memory. The folder is a cache the bridge fills again by itself: it has
no index, and what no sheet names any more is removed. Over its size limit nothing more is taken.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
from collections.abc import Collection
from pathlib import Path

from lantern.digest import sha256_hex
from lantern.server.files import FileRef

log = logging.getLogger("lantern_bridge.shop_images")

#: The most bytes the folder holds.
CAP = 512 << 20
TYPES = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}
_NAME = re.compile(r"[0-9a-f]{64}\.(?:png|jpg|gif|webp|tmp)")


class ShopImages:
    """The folder of the shops' images."""

    def __init__(self, folder: Path, cap: int = CAP) -> None:
        self.folder = folder
        self.cap = cap
        self._held: dict[str, int] = {}  # name -> size of the files kept since the start

    @property
    def total(self) -> int:
        return sum(self._held.values())

    def keep(self, data: bytes, extension: str) -> FileRef:
        """Write an image; returns how it is served. ValueError when the folder is full, OSError when it cannot be
        written."""
        sha256 = sha256_hex(data)
        name = f"{sha256}.{extension}"
        path = self.folder / name
        if name not in self._held:
            if self.total + len(data) > self.cap:
                raise ValueError(f"the images of the shops already take {self.cap >> 20} MiB")
            self.folder.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, path)
            self._held[name] = len(data)
        return FileRef(str(path), len(data), sha256, TYPES[extension])

    def hold(self, name: str, ref: FileRef) -> None:
        """Count an image of this folder that is served already, kept before a change of the settings."""
        if ref.path == str(self.folder / name):
            self._held[name] = ref.size

    def drop(self, name: str) -> None:
        """Remove an image nothing names any more."""
        if self._held.pop(name, None) is not None:
            with contextlib.suppress(OSError):
                (self.folder / name).unlink()

    def sweep(self, named: Collection[str]) -> int:
        """Remove what an earlier run left and nothing names; returns how many files went."""
        gone = 0
        with contextlib.suppress(OSError):
            for path in list(self.folder.iterdir()):
                if path.name not in named and path.name not in self._held and _NAME.fullmatch(path.name):
                    path.unlink()
                    gone += 1
        if gone:
            log.debug("the images of the shops: %d file(s) of an earlier run removed", gone)
        return gone
