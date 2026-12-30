# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The images an administrator puts in place of those of the sources.

An image is judged by its bytes, never by its name: a PNG, a JPEG or a GIF, of 8 MiB and 4096 pixels a side at most.
It is never decoded: its blocks are walked, what a file says of the place, the day and the person who made it is left
out (a JPEG keeps its turn, and what its colours need), and so is anything after its end.

The files are in ``sheet-images/`` of the state folder, named by content, 512 MiB together at most; `sheet_edits` says
which game shows which.
"""

from __future__ import annotations

import contextlib
import os
import re
import struct
from dataclasses import dataclass
from pathlib import Path

from lantern.digest import sha256_hex
from lantern.server.files import FileRef

FOLDER = "sheet-images"
#: The most bytes of one image, of all of them, and of one side.
MAX_IMAGE = 8 << 20
CAP = 512 << 20
MAX_SIDE = 4096
TYPES = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif"}
_NAME = r"[0-9a-f]{64}\.(?:png|jpg|gif)"
NAME = re.compile(_NAME)
#: A kept image, as a backup names it.
KEPT = re.compile(rf"{FOLDER}/{_NAME}")

_PNG = b"\x89PNG\r\n\x1a\n"
_PNG_PERSONAL = frozenset({b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME"})


class ImageProblem(ValueError):
    """Why an image cannot be used: `type`, `size`, `dimensions`, `broken`, or `full`."""

    def __init__(self, why: str) -> None:
        super().__init__(f"the image cannot be used: {why}")
        self.why = why


@dataclass(frozen=True, slots=True)
class Cleaned:
    """An image as it is kept: its bytes, its extension, and its size as it is shown."""

    data: bytes
    extension: str
    width: int
    height: int


def _png(data: bytes) -> Cleaned:
    out, at, size, pixels = [_PNG], len(_PNG), None, False
    while True:
        if at + 12 > len(data):
            raise ImageProblem("broken")
        length = int.from_bytes(data[at : at + 4], "big")
        kind, end = data[at + 4 : at + 8], at + 12 + length
        if end > len(data):
            raise ImageProblem("broken")
        if size is None:
            if kind != b"IHDR" or length != 13:
                raise ImageProblem("broken")
            size = struct.unpack(">II", data[at + 8 : at + 16])
        pixels = pixels or kind == b"IDAT"
        if kind not in _PNG_PERSONAL:
            out.append(data[at:end])
        if kind == b"IEND":
            if not pixels:
                raise ImageProblem("broken")
            return Cleaned(b"".join(out), "png", *size)
        at = end


def _orientation(exif: bytes) -> int:
    """How an EXIF block says the picture is turned (1 to 8); 1 when it does not say."""
    tiff = exif[6:]
    order = {b"II": "<", b"MM": ">"}.get(tiff[:2])
    if order is None:
        return 1
    with contextlib.suppress(struct.error):
        first = struct.unpack_from(f"{order}I", tiff, 4)[0]
        for n in range(struct.unpack_from(f"{order}H", tiff, first)[0]):
            tag, _, _, value = struct.unpack_from(f"{order}HHIH", tiff, first + 2 + 12 * n)
            if tag == 0x0112:
                return value if 1 <= value <= 8 else 1
    return 1


def _turn(orientation: int) -> bytes:
    """An EXIF segment that says the turn and nothing else."""
    tiff = b"MM\0*" + struct.pack(">IHHHIHHI", 8, 1, 0x0112, 3, 1, orientation, 0, 0)
    body = b"Exif\0\0" + tiff
    return b"\xff\xe1" + struct.pack(">H", len(body) + 2) + body


def _jpeg_keeps(marker: int, body: bytes) -> bool:
    """Whether a segment is part of the picture: the JFIF header, its colour profile, how Adobe wrote its colours."""
    if marker == 0xFE:
        return False
    if not 0xE0 <= marker <= 0xEF:
        return True
    return marker in (0xE0, 0xEE) or (marker == 0xE2 and body.startswith(b"ICC_PROFILE\0"))


def _jpeg(data: bytes) -> Cleaned:
    out, at, size, scanned, turned = [b"\xff\xd8"], 2, None, False, 1
    while True:
        while data[at : at + 2] == b"\xff\xff":  # a fill byte
            at += 1
        if at + 2 > len(data) or data[at] != 0xFF:
            raise ImageProblem("broken")
        marker = data[at + 1]
        if marker == 0xD9:
            if size is None or not scanned:
                raise ImageProblem("broken")
            out.append(b"\xff\xd9")
            break
        length = int.from_bytes(data[at + 2 : at + 4], "big")
        end = at + 2 + length
        if length < 2 or end > len(data):
            raise ImageProblem("broken")
        body = data[at + 4 : end]
        if marker == 0xE1 and body.startswith(b"Exif\0\0"):
            turned = _orientation(body)
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):  # the frame's header
            if len(body) < 5:
                raise ImageProblem("broken")
            height, width = struct.unpack(">HH", body[1:5])
            size = (width, height)
        if _jpeg_keeps(marker, body):
            out.append(data[at:end])
        at = end
        if marker == 0xDA:  # the pixels follow, up to the next marker that is neither a stuffed byte nor a restart
            scanned = True
            while True:
                at = data.find(b"\xff", at)
                if at < 0 or at + 1 >= len(data):
                    raise ImageProblem("broken")
                if data[at + 1] != 0 and not 0xD0 <= data[at + 1] <= 0xD7 and data[at + 1] != 0xFF:
                    break
                at += 1 if data[at + 1] == 0xFF else 2
            out.append(data[end:at])
    if turned != 1:
        out.insert(2 if len(out) > 1 and out[1][:2] == b"\xff\xe0" else 1, _turn(turned))
    width, height = size
    return Cleaned(b"".join(out), "jpg", *((height, width) if turned >= 5 else (width, height)))


def _sub_blocks(data: bytes, at: int) -> int:
    """Where the sub-blocks that start at `at` end, their terminator included."""
    while at < len(data):
        length = data[at]
        at += 1 + length
        if not length:
            return at
    raise ImageProblem("broken")


def _gif(data: bytes) -> Cleaned:
    if len(data) < 13:
        raise ImageProblem("broken")
    width, height, packed = struct.unpack_from("<HHB", data, 6)
    at = 13 + (3 * (2 << (packed & 7)) if packed & 0x80 else 0)
    if at > len(data):
        raise ImageProblem("broken")
    out, frames = [data[:at]], 0
    while at < len(data):
        block = data[at]
        if block == 0x3B and frames:
            out.append(b"\x3b")
            return Cleaned(b"".join(out), "gif", width, height)
        if block == 0x2C:  # a frame: its place, its colours, its pixels
            if at + 10 > len(data):
                raise ImageProblem("broken")
            flags = data[at + 9]
            start = at + 10 + (3 * (2 << (flags & 7)) if flags & 0x80 else 0)
            end = _sub_blocks(data, start + 1)
            out.append(data[at:end])
            frames += 1
        elif block == 0x21 and at + 2 < len(data):  # an extension: the timing of a frame and the loop only
            label, end = data[at + 1], _sub_blocks(data, at + 2)
            if label == 0xF9 or (label == 0xFF and data[at + 3 : at + 14] == b"NETSCAPE2.0"):
                out.append(data[at:end])
        else:
            raise ImageProblem("broken")
        at = end
    raise ImageProblem("broken")


def clean(data: bytes) -> Cleaned:
    """The image as it is kept; `ImageProblem` for bytes that are not one a sheet may show."""
    if len(data) > MAX_IMAGE:
        raise ImageProblem("size")
    if data.startswith(_PNG):
        found = _png(data)
    elif data.startswith(b"\xff\xd8\xff"):
        found = _jpeg(data)
    elif data.startswith((b"GIF87a", b"GIF89a")):
        found = _gif(data)
    else:
        raise ImageProblem("type")
    if not (1 <= found.width <= MAX_SIDE and 1 <= found.height <= MAX_SIDE):
        raise ImageProblem("dimensions")
    return found


class Folder:
    """The folder of the images put by hand."""

    def __init__(self, folder: Path, cap: int = CAP) -> None:
        self.folder = folder
        self.cap = cap

    @property
    def total(self) -> int:
        total = 0
        with contextlib.suppress(OSError):
            for path in self.folder.iterdir():
                if NAME.fullmatch(path.name):
                    total += path.stat().st_size
        return total

    def keep(self, image: Cleaned) -> str:
        """Writes an image; returns its name. `ImageProblem("full")` over the cap, OSError when it cannot be
        written."""
        name = f"{sha256_hex(image.data)}.{image.extension}"
        path = self.folder / name
        if path.is_file():
            return name
        if self.total + len(image.data) > self.cap:
            raise ImageProblem("full")
        self.folder.mkdir(parents=True, exist_ok=True)
        staging = self.folder / f".{name}.new"
        with os.fdopen(os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as out:
            out.write(image.data)
        os.replace(staging, path)
        return name

    def ref(self, name: str) -> FileRef | None:
        """How a kept image is served; None when it is not there."""
        if NAME.fullmatch(name) is None:
            return None
        path = self.folder / name
        try:
            size = path.stat().st_size
        except OSError:
            return None
        stem, extension = name.split(".")
        return FileRef(str(path), size, stem, TYPES[extension])

    def drop(self, name: str) -> None:
        """Removes an image nothing shows any more."""
        if NAME.fullmatch(name):
            with contextlib.suppress(OSError):
                (self.folder / name).unlink()
