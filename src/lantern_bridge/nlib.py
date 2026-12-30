# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Nlib: the eShop's description and screenshots of a Switch game, read by the bridge itself, game by game.

Atlas publishes nothing of the publishers (their texts and their pictures are theirs). An operator who wants
them on the sheets of the own library turns one setting on (``nlib``, off by default): the bridge then asks
`Nlib <https://api.nlib.cc>`_ about each game it serves and no source describes, one request at a time, a few
seconds apart, under its own name (``User-Agent``), and keeps what it read in a folder of its state directory.
The consoles, the phones and the pages never call Nlib: the screenshots are served from ``/v1/media`` like every
other image (SPEC.md § 7.1, L-7.1-2).

What Nlib learns: the address of the bridge and the title ids of the games it serves. Nothing else leaves (no
account, no console, no file). Only one host is ever called, over HTTPS, no redirect followed: the address of a
screenshot is built here from the title id and a number, never taken from what Nlib answered. An image is judged
by its first bytes.

A game is asked once, then again after a month (:data:`KEEP`); one Nlib does not know is asked again after a
month too, one that failed after a day. The folder has a size limit (1 GiB by default): once full, no more
screenshot is taken (nothing is evicted, so nothing is fetched twice), and the games that left the library give
their room back. With the setting off the folder is removed (:func:`discard`).

The index of the folder is ``index.json``, with a ``schema``: a newer one is read as absent and never written
over.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from lantern.digest import sha256_hex

from lantern_bridge import __version__
from lantern_bridge.atlas_images import Stored, jpeg_size
from lantern_bridge.sources.sheets import image_kind

log = logging.getLogger("lantern_bridge.nlib")

HOST = "https://api.nlib.cc"
#: How the bridge names itself there, so that Nlib can tell who asks and write to the project.
AGENT = f"lantern-bridge/{__version__} (+https://github.com/boreale-labs/lantern-bridge)"
SCHEMA = 1
MAX_DOCUMENT = 256 << 10
MAX_IMAGE = 2 << 20
MAX_SHOTS = 6
MAX_TEXT = 8000  # characters of a description kept
MAX_LINE = 200  # characters of an introduction kept
DEFAULT_CAP_MIB = 1024
#: The size a screenshot of the eShop has, used when the file does not say its own.
WIDTH, HEIGHT = 1280, 720
#: The seconds between two requests, whatever they ask.
PAUSE = 2.0
#: The seconds a game read is kept before it is read again; before one that failed is; before one Nlib has not is.
KEEP, RETRY, RETRY_MISSING = 30 * 24 * 3600.0, 24 * 3600.0, 30 * 24 * 3600.0
#: The ids Nlib is asked about: the base games of the Switch (never an update, an add-on or a Switch 2 id).
ID = re.compile(r"01[0-9A-F]{10}[02468ACE]000")
_SHA = re.compile(r"[0-9a-f]{64}")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


@dataclass(frozen=True, slots=True)
class Words:
    """What Nlib said of a game: the eShop's description and its one-line introduction."""

    description: str | None
    intro: str | None


def _text(value: object, most: int) -> str | None:
    """A text of the eShop, cleaned: no control character, the ends trimmed, cut at `most` on a whole word."""
    if not isinstance(value, str):
        return None
    text = _CONTROL.sub("", value.replace("\r\n", "\n").replace("\r", "\n")).strip()
    text = re.sub(r"\n{3,}", "\n\n", text)
    if len(text) > most:
        text = text[:most].rsplit(None, 1)[0].rstrip(" ,;:") + "…"
    return text or None


def _intro(value: object) -> str | None:
    """The introduction, unless it shouts (many are in capitals) or runs over several lines."""
    text = _text(value, MAX_LINE)
    if text is None or "\n" in text or (text.upper() == text and any(c.isalpha() for c in text)):
        return None
    return text


class Nlib:
    """The folder of what Nlib said of the games, and the way it fills itself."""

    def __init__(
        self,
        folder: Path,
        *,
        cap_mib: int = DEFAULT_CAP_MIB,
        client: httpx.Client | None = None,
        pause: float = PAUSE,
    ) -> None:
        self.folder = folder
        self.cap = max(1, cap_mib) << 20
        self.pause = pause
        # Redirects are not followed: the only address called is Nlib's.
        self._client = client or httpx.Client(timeout=20.0, follow_redirects=False, headers={"User-Agent": AGENT})
        self._lock = threading.Lock()
        #: title id -> (when it was read, the description, the introduction, how many screenshots Nlib has);
        #: a game Nlib does not know has no text and no screenshot.
        self._games: dict[str, tuple[float, str | None, str | None, int]] = {}
        #: "<title id>/<n>" -> (sha256, extension, size, width, height)
        self._have: dict[str, tuple[str, str, int, int, int]] = {}
        #: title id, or "<title id>/<n>" -> the time it may be tried again
        self._later: dict[str, float] = {}
        #: The files taken out since the last call of :meth:`evicted` (named ``<sha256>.<ext>``).
        self._gone: list[str] = []
        self._dirty = False
        self._writable = True
        self._last_request = 0.0
        self.error: str | None = None  # why the last request failed, None once one worked
        self._load()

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
        games = data.get("games")
        for title_id, row in (games if isinstance(games, dict) else {}).items():
            if not (isinstance(title_id, str) and ID.fullmatch(title_id) and isinstance(row, dict)):
                continue
            read, shots = row.get("read"), row.get("shots", 0)
            if not isinstance(read, (int, float)) or isinstance(read, bool):
                continue
            if not isinstance(shots, int) or isinstance(shots, bool):
                continue
            self._games[title_id] = (
                float(read),
                _text(row.get("description"), MAX_TEXT),
                _intro(row.get("intro")),
                max(0, min(MAX_SHOTS, shots)),
            )
        images = data.get("images")
        for key, row in (images if isinstance(images, dict) else {}).items():
            if not (isinstance(key, str) and isinstance(row, list) and len(row) == 5):
                continue
            sha, ext, size, width, height = row
            title_id, _, number = key.partition("/")
            if (
                title_id in self._games
                and number.isascii()
                and number.isdigit()
                and 1 <= int(number) <= MAX_SHOTS
                and isinstance(sha, str)
                and _SHA.fullmatch(sha)
                and ext in ("jpg", "png", "webp")
                and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in (size, width, height))
                and (self.folder / f"{sha}.{ext}").is_file()
            ):
                self._have[key] = (sha, ext, size, width, height)

    def save(self) -> None:
        """Write the index when it changed. Never raises."""
        if not self._dirty or not self._writable:
            return
        with self._lock:
            body = {
                "schema": SCHEMA,
                "games": {
                    title_id: {
                        "read": read,
                        **({"description": description} if description else {}),
                        **({"intro": intro} if intro else {}),
                        **({"shots": shots} if shots else {}),
                    }
                    for title_id, (read, description, intro, shots) in self._games.items()
                },
                "images": {key: list(row) for key, row in self._have.items()},
            }
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            tmp = self._index().with_suffix(".tmp")
            tmp.write_text(json.dumps(body, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, self._index())
            self._dirty = False
        except OSError as error:
            log.warning("the index of what Nlib said cannot be written (%s)", error)

    def __len__(self) -> int:
        """The games Nlib said something of."""
        return sum(1 for _, description, intro, shots in self._games.values() if description or intro or shots)

    @property
    def asked(self) -> int:
        """The games Nlib was asked about, those it does not know among them."""
        return len(self._games)

    @property
    def images(self) -> int:
        return len(self._have)

    def _files(self) -> dict[str, int]:
        return {f"{sha}.{ext}": size for sha, ext, size, *_ in self._have.values()}

    @property
    def total(self) -> int:
        """The bytes the folder holds (each file once, even when two images are the same bytes)."""
        return sum(self._files().values())

    @property
    def full(self) -> bool:
        """Whether the folder reached its limit: no more screenshot is taken then."""
        return self.total >= self.cap

    # -- reading -------------------------------------------------------------------------------

    def words(self, title_id: str) -> Words | None:
        """What Nlib said of a game, from the folder; no network."""
        row = self._games.get(title_id)
        return Words(row[1], row[2]) if row is not None and (row[1] or row[2]) else None

    def shots(self, title_id: str) -> list[tuple[int, Stored]]:
        """The screenshots held of a game, in their order, each with its number; no network."""
        out: list[tuple[int, Stored]] = []
        with self._lock:
            for number in range(1, (self._games.get(title_id) or (0, None, None, 0))[3] + 1):
                key = f"{title_id}/{number}"
                row = self._have.get(key)
                if row is None:
                    continue
                sha, ext, size, width, height = row
                path = self.folder / f"{sha}.{ext}"
                if not path.is_file():  # taken from under us: forget it, it is fetched again when asked
                    del self._have[key]
                    self._dirty = True
                    continue
                out.append((number, Stored(path, sha, ext, size, width, height)))
        return out

    def due(self, title_id: str) -> bool:
        """May Nlib be asked about this game now (never asked, or long ago, and not waiting for its next try)?"""
        if not ID.fullmatch(title_id) or not self._writable:
            return False
        now = time.time()
        if self._later.get(title_id, 0.0) > now:
            return False
        row = self._games.get(title_id)
        if row is None:
            return True
        known = row[1] or row[2] or row[3]
        return row[0] + (KEEP if known else RETRY_MISSING) <= now

    def wanted(self, title_id: str) -> list[int]:
        """The numbers of the screenshots of a game that may be taken now."""
        row = self._games.get(title_id)
        if row is None or not self._writable or self.full:
            return []
        now = time.time()
        return [
            number
            for number in range(1, row[3] + 1)
            if (key := f"{title_id}/{number}") not in self._have and self._later.get(key, 0.0) <= now
        ]

    # -- fetching ------------------------------------------------------------------------------

    def _get(self, path: str, accept: str, most: int) -> tuple[int, bytes]:
        """One request to Nlib, after the pause that keeps them apart: (status, body). Raises what httpx raises,
        or ValueError for a body over `most`."""
        wait = self._last_request + self.pause - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.monotonic()
        with self._client.stream("GET", f"{HOST}{path}", headers={"Accept": accept}) as reply:
            if reply.status_code != 200:
                return reply.status_code, b""
            data = bytearray()
            for chunk in reply.iter_bytes():
                data += chunk
                if len(data) > most:
                    raise ValueError(f"the answer is larger than {most >> 10} KiB")
            return 200, bytes(data)

    def _failed(self, key: str, error: Exception | str) -> None:
        self._later[key] = time.time() + RETRY
        self.error = (f"{type(error).__name__}: {error}" if isinstance(error, Exception) else error)[:200]
        log.warning("Nlib: %s cannot be read (%s)", key, self.error)

    def read(self, title_id: str) -> bool:
        """Ask Nlib about one game; True when the folder knows more of it than before. A game Nlib does not know
        is noted, so that it is not asked again before its time. Never raises."""
        if not ID.fullmatch(title_id) or not self._writable:
            return False
        try:
            status, body = self._get(f"/nx/{title_id}", "application/json", MAX_DOCUMENT)
            if status == 404:
                document: object = None
            elif status != 200:
                raise ValueError(f"answered {status}")
            else:
                document = json.loads(body)
                if not isinstance(document, dict) or str(document.get("id", "")).upper() != title_id:
                    raise ValueError("not the sheet of this game")
        except (httpx.HTTPError, ValueError) as error:
            self._failed(title_id, error)
            return False
        self.error = None
        description = intro = None
        count = 0
        if isinstance(document, dict):
            description, intro = _text(document.get("description"), MAX_TEXT), _intro(document.get("intro"))
            screens = document.get("screens")
            said = screens.get("count") if isinstance(screens, dict) else None
            count = max(0, min(MAX_SHOTS, said)) if isinstance(said, int) and not isinstance(said, bool) else 0
        with self._lock:
            before = self._games.get(title_id)
            self._games[title_id] = (time.time(), description, intro, count)
            self._later.pop(title_id, None)
            for number in range(count + 1, MAX_SHOTS + 1):  # Nlib has fewer than before
                self._drop(f"{title_id}/{number}")
            self._dirty = True
        log.debug("Nlib %s: %s, %d screenshot(s)", title_id, "a description" if description else "no text", count)
        return before is None or before[1:] != (description, intro, count)

    def fetch(self, title_id: str, number: int) -> Stored | None:
        """Take one screenshot of a game; None when it cannot be taken, which is noted so that it is not asked
        again before its time. Never raises."""
        row = self._games.get(title_id)
        if row is None or not 1 <= number <= row[3] or not self._writable or self.full:
            return None
        key = f"{title_id}/{number}"
        try:
            status, body = self._get(f"/nx/{title_id}/screen/{number}", "image/*", MAX_IMAGE)
            if status == 404:
                self._later[key] = time.time() + RETRY_MISSING
                return None
            if status != 200:
                raise ValueError(f"answered {status}")
            extension = image_kind(body)
            if extension not in ("jpg", "png", "webp"):
                raise ValueError("not an image the library serves")
        except (httpx.HTTPError, ValueError) as error:
            self._failed(key, error)
            return None
        self.error = None
        sha = sha256_hex(body)
        width, height = (jpeg_size(body) if extension == "jpg" else None) or (WIDTH, HEIGHT)
        path = self.folder / f"{sha}.{extension}"
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            if not path.is_file():
                tmp = path.with_suffix(".tmp")
                tmp.write_bytes(body)
                os.replace(tmp, path)
        except OSError as error:
            self._failed(key, error)
            return None
        with self._lock:
            self._have[key] = (sha, extension, len(body), width, height)
            self._dirty = True
        log.debug("Nlib %s: %d bytes (%dx%d)", key, len(body), width, height)
        return Stored(path, sha, extension, len(body), width, height)

    # -- leaving -------------------------------------------------------------------------------

    def _drop(self, key: str) -> None:
        """Forget one screenshot, and its file unless another one is the same bytes. Under the lock."""
        row = self._have.pop(key, None)
        if row is None:
            return
        sha, ext = row[0], row[1]
        if any(r[0] == sha and r[1] == ext for r in self._have.values()):
            return
        self._gone.append(f"{sha}.{ext}")
        with contextlib.suppress(OSError):
            (self.folder / f"{sha}.{ext}").unlink()

    def keep(self, served: set[str]) -> None:
        """Forget the games that are no longer served: their texts and their screenshots give their room back."""
        if not self._writable:
            return
        with self._lock:
            for title_id in [t for t in self._games if t not in served]:
                del self._games[title_id]
                for number in range(1, MAX_SHOTS + 1):
                    self._drop(f"{title_id}/{number}")
                self._dirty = True
        for key in [k for k in self._later if k.partition("/")[0] not in served]:
            del self._later[key]

    def evicted(self) -> list[str]:
        """The names of the files taken out of the folder since the last call."""
        with self._lock:
            gone, self._gone = self._gone, []
        return gone

    def close(self) -> None:
        self.save()
        self._client.close()


def discard(folder: Path) -> None:
    """Remove the folder: the setting is off, nothing of the publishers stays on the disk. A folder of a newer
    version is left alone."""
    index = folder / "index.json"
    try:
        data = json.loads(index.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if not folder.is_dir():
            return
        data = None
    except (OSError, ValueError):
        data = None
    if isinstance(data, dict) and isinstance(data.get("schema"), int) and data["schema"] > SCHEMA:
        return
    shutil.rmtree(folder, ignore_errors=True)
    log.info("Nlib is off: what was kept of it is removed")


def stats(nlib: Nlib | None) -> dict[str, Any]:
    """The numbers the administration shows."""
    if nlib is None:
        return {"games": 0, "asked": 0, "images": 0, "bytes": 0, "cap": 0, "full": False, "error": None}
    return {
        "games": len(nlib),
        "asked": nlib.asked,
        "images": nlib.images,
        "bytes": nlib.total,
        "cap": nlib.cap,
        "full": nlib.full,
        "error": nlib.error,
    }
