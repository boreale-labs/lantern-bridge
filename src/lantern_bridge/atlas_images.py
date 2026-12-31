# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The covers and artworks Atlas names (IGDB image ids), taken once by the bridge and served from its own origin.

Atlas's games carry ``igdb_cover`` and ``igdb_art``, the ids of two images on IGDB's image server. A client is
never sent there (that would tell IGDB the address of a home network): the bridge takes each image once, on
demand (the first time the sheet of a served title is made), one request at a time and with a pause between two,
keeps it in a folder of its own named by content (``<sha256>.<ext>``) and serves it from ``/v1/media``
(SPEC.md § 7.1, L-7.1-2). Only one address is ever called (IGDB's image host, no redirect followed), and what
comes back is judged by its first bytes, never by what the server says.

The folder has a size limit (512 MiB by default): over it, the images least recently used leave first. An image
that cannot be taken is tried again later (a day; a week when IGDB says it does not exist), never in a loop. An
administrator can have them all taken again (:meth:`AtlasImages.renew`): each stays until its new copy is here. The
index of the folder is ``index.json``, with a ``schema``: a newer one is read as absent and not written over. Its
``sizes`` says in which IGDB size each image was taken.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from lantern.digest import sha256_hex

from lantern_bridge.sources.sheets import image_kind

log = logging.getLogger("lantern_bridge.atlas_images")

HOST = "https://images.igdb.com/igdb/image/upload"
#: Which IGDB size each kind of image is taken in, and the most that size is when IGDB sends it (the real size is
#: read from the file when it can be). A cover takes the retina size: a card on a phone is some 500 pixels wide.
#: An image held in another size than this one is taken again, and the new copy takes its place.
KINDS: dict[str, tuple[str, int, int]] = {
    "cover": ("t_cover_big_2x", 528, 748),
    "art": ("t_screenshot_big", 889, 500),
}
SCHEMA = 1
MAX_IMAGE = 2 << 20
DEFAULT_CAP_MIB = 512
#: The seconds before an image that could not be taken is tried again, and before one IGDB does not have is.
RETRY, RETRY_MISSING = 24 * 3600.0, 7 * 24 * 3600.0
ID = re.compile(r"[a-z0-9]{3,40}")


@dataclass(frozen=True, slots=True)
class Stored:
    """An image of the folder."""

    path: Path
    sha256: str
    extension: str
    size: int
    width: int
    height: int


def jpeg_size(data: bytes) -> tuple[int, int] | None:
    """(width, height) of a JPEG, read from its frame header; None when it cannot be told."""
    i = 2
    while i + 9 < len(data) and data[0:2] == b"\xff\xd8":
        if data[i] != 0xFF:
            return None
        marker = data[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        length = int.from_bytes(data[i + 2 : i + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            height, width = int.from_bytes(data[i + 5 : i + 7], "big"), int.from_bytes(data[i + 7 : i + 9], "big")
            return (width, height) if width and height else None
        if length < 2:
            return None
        i += 2 + length
    return None


class AtlasImages:
    """The folder of Atlas's images, and the way it fills and trims itself."""

    def __init__(
        self,
        folder: Path,
        *,
        cap_mib: int = DEFAULT_CAP_MIB,
        client: httpx.Client | None = None,
        pause: float = 0.5,
    ) -> None:
        self.folder = folder
        self.cap = max(1, cap_mib) << 20
        self.pause = pause
        # Redirects are not followed: the only address called is IGDB's image host.
        self._client = client or httpx.Client(
            timeout=20.0, follow_redirects=False, headers={"User-Agent": "lantern-bridge"}
        )
        self._lock = threading.Lock()
        #: One image is taken at a time, whoever asks: the runtime's pass or a page.
        self._taking = threading.Lock()
        #: "<kind>/<id>" -> (sha256, extension, size, width, height, last used)
        self._have: dict[str, tuple[str, str, int, int, int, float]] = {}
        #: "<kind>/<id>" -> the time it may be tried again
        self._later: dict[str, float] = {}
        #: The images held that are to be taken again.
        self._stale: set[str] = set()
        #: "<kind>/<id>" -> the IGDB size the image held was taken in
        self._sizes: dict[str, str] = {}
        #: The files taken out since the last call of :meth:`evicted` (named ``<sha256>.<ext>``).
        self._gone: list[str] = []
        self._dirty = False
        self._writable = True
        self._last_request = 0.0
        self._load()

    def __len__(self) -> int:
        return len(self._have)

    @property
    def total(self) -> int:
        """The bytes the folder holds (each file once, even when two images are the same bytes)."""
        return sum(size for _, size in self._files().items())

    def _files(self) -> dict[str, int]:
        return {f"{sha}.{ext}": size for sha, ext, size, *_ in self._have.values()}

    # -- the folder ----------------------------------------------------------------------------

    def _index(self) -> Path:
        return self.folder / "index.json"

    def _load(self) -> None:
        try:
            data = json.loads(self._index().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict) or not isinstance(data.get("schema"), int) or data["schema"] < 1:
            return
        if data["schema"] > SCHEMA:
            self._writable = False  # another version's folder: read as absent, never written over
            return
        images = data.get("images")
        sizes = data.get("sizes")
        sizes = sizes if isinstance(sizes, dict) else {}
        for key, row in (images if isinstance(images, dict) else {}).items():
            if not (isinstance(key, str) and isinstance(row, list) and len(row) == 6):
                continue
            sha, ext, size, width, height, used = row
            if (
                isinstance(sha, str)
                and re.fullmatch(r"[0-9a-f]{64}", sha)
                and ext in ("jpg", "png", "webp", "gif")
                and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in (size, width, height))
                and isinstance(used, (int, float))
                and (self.folder / f"{sha}.{ext}").is_file()
            ):
                self._have[key] = (sha, ext, size, width, height, float(used))
                spec = KINDS.get(key.partition("/")[0])
                if isinstance(taken := sizes.get(key), str):
                    self._sizes[key] = taken
                if spec is not None and taken != spec[0]:
                    self._stale.add(key)

    def save(self) -> None:
        """Write the index when it changed. Never raises."""
        if not self._dirty or not self._writable:
            return
        with self._lock:
            body = {
                "schema": SCHEMA,
                "images": {key: list(row) for key, row in self._have.items()},
                "sizes": {key: size for key, size in self._sizes.items() if key in self._have},
            }
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            tmp = self._index().with_suffix(".tmp")
            tmp.write_text(json.dumps(body, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, self._index())
            self._dirty = False
        except OSError as error:
            log.warning("the index of Atlas's images cannot be written (%s)", error)

    # -- reading -------------------------------------------------------------------------------

    def get(self, kind: str, image_id: str) -> Stored | None:
        """The image if the folder has it (and notes it as used just now); no network."""
        key = f"{kind}/{image_id}"
        with self._lock:
            row = self._have.get(key)
            if row is None:
                return None
            sha, ext, size, width, height, _ = row
            path = self.folder / f"{sha}.{ext}"
            if not path.is_file():  # taken from under us: forget it, it is fetched again when asked
                del self._have[key]
                self._dirty = True
                return None
            self._have[key] = (sha, ext, size, width, height, time.time())
            self._dirty = True
            return Stored(path, sha, ext, size, width, height)

    def due(self, kind: str, image_id: str) -> bool:
        """May this image be fetched now (not held or to be taken again, and not waiting for its next try)?"""
        key = f"{kind}/{image_id}"
        return (key not in self._have or key in self._stale) and self._later.get(key, 0.0) <= time.time()

    def renew(self) -> None:
        """Take every image held again, and try at once those that could not be taken. An image stays until its new
        copy is here."""
        with self._lock:
            self._stale = set(self._have)
            self._later.clear()

    @property
    def stale(self) -> int:
        """How many images are still to be taken again."""
        with self._lock:
            return len(self._stale & self._have.keys())

    # -- fetching ------------------------------------------------------------------------------

    def obtain(self, kind: str, image_id: str) -> Stored | None:
        """The image from the folder, else taken now; for a page that shows a game the library does not serve."""
        with self._taking:
            stored = self.get(kind, image_id)
            return stored if stored is not None or not self.due(kind, image_id) else self._fetch(kind, image_id)

    def fetch(self, kind: str, image_id: str) -> Stored | None:
        """Take one image from IGDB (after the pause that keeps the requests apart); None when it cannot be
        taken, which is noted so that it is not asked again before its time. Never raises."""
        with self._taking:
            return self._fetch(kind, image_id)

    def _fetch(self, kind: str, image_id: str) -> Stored | None:
        spec = KINDS.get(kind)
        if spec is None or not ID.fullmatch(image_id) or not self._writable:
            return None
        size_name, width, height = spec
        key = f"{kind}/{image_id}"
        wait = self._last_request + self.pause - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.monotonic()
        url = f"{HOST}/{size_name}/{image_id}.jpg"
        try:
            with self._client.stream("GET", url, headers={"Accept": "image/*"}) as reply:
                if reply.status_code in (403, 404):
                    self._later[key] = time.time() + RETRY_MISSING
                    log.debug("Atlas image %s: IGDB has none (%d)", key, reply.status_code)
                    return None
                if reply.status_code != 200:
                    raise ValueError(f"answered {reply.status_code}")
                data = bytearray()
                for chunk in reply.iter_bytes():
                    data += chunk
                    if len(data) > MAX_IMAGE:
                        raise ValueError("the image is larger than 2 MiB")
        except (httpx.HTTPError, ValueError) as error:
            self._later[key] = time.time() + RETRY
            log.warning("Atlas image %s cannot be taken (%s: %s)", key, type(error).__name__, str(error)[:120])
            return None
        body = bytes(data)
        extension = image_kind(body)
        if extension is None:
            self._later[key] = time.time() + RETRY
            log.warning("Atlas image %s is not an image the library serves", key)
            return None
        sha = sha256_hex(body)
        real = jpeg_size(body) if extension == "jpg" else None
        width, height = real or (width, height)
        path = self.folder / f"{sha}.{extension}"
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            if not path.is_file():
                tmp = path.with_suffix(".tmp")
                tmp.write_bytes(body)
                os.replace(tmp, path)
        except OSError as error:
            self._later[key] = time.time() + RETRY
            log.warning("Atlas image %s cannot be kept (%s)", key, error)
            return None
        with self._lock:
            before = self._have.get(key)
            self._have[key] = (sha, extension, len(body), width, height, time.time())
            self._stale.discard(key)
            self._sizes[key] = size_name
            self._dirty = True
            if before is not None:
                self._drop_unnamed(before[0], before[1])
            self._trim(keep=key)
        log.debug("Atlas image %s: %d bytes (%dx%d)", key, len(body), width, height)
        return Stored(path, sha, extension, len(body), width, height)

    def _trim(self, keep: str) -> None:
        """Over the limit, the images used longest ago leave first (never the one just taken)."""
        files = self._files()
        total = sum(files.values())
        if total <= self.cap:
            return
        for key, row in sorted(self._have.items(), key=lambda kv: kv[1][5]):
            if total <= self.cap:
                break
            if key == keep:
                continue
            sha, ext = row[0], row[1]
            del self._have[key]
            name = f"{sha}.{ext}"
            if not any(r[0] == sha and r[1] == ext for r in self._have.values()):
                total -= files.get(name, 0)
                self._gone.append(name)
                with contextlib.suppress(OSError):
                    (self.folder / name).unlink()
        log.info("Atlas images: the folder is over its limit, %d file(s) removed", len(self._gone))

    def _drop_unnamed(self, sha: str, ext: str) -> None:
        """Remove the file of an image that was replaced, unless another image is the same bytes."""
        if any(r[0] == sha and r[1] == ext for r in self._have.values()):
            return
        name = f"{sha}.{ext}"
        self._gone.append(name)
        with contextlib.suppress(OSError):
            (self.folder / name).unlink()

    def evicted(self) -> list[str]:
        """The names of the files taken out of the folder since the last call."""
        with self._lock:
            gone, self._gone = self._gone, []
        return gone

    def close(self) -> None:
        self.save()
        self._client.close()


def stats(images: AtlasImages | None) -> dict[str, Any]:
    """The numbers the administration shows: how many images, how many bytes, the limit."""
    if images is None:
        return {"images": 0, "bytes": 0, "cap": 0}
    return {"images": len(images), "bytes": images.total, "cap": images.cap}
