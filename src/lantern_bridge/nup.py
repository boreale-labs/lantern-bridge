# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Read what a ``.nup`` file says of itself (the NX Package format, version 1 draft).

A NUP holds the *decrypted* ExeFS and RomFS of a Switch or Switch 2 dump. No console installs it: a launcher on
the SD card runs it, so the bridge serves it as an app of format ``nup`` that needs ``sd-launcher`` (SPEC.md
Annex A.1), its identity taken from the file itself, never from its name. Only the superblock, the table of contents
and the small meta blocks are read (never the blob region), each bounds-checked against the file size; the file
name is a label, never a path.
"""

from __future__ import annotations

import hashlib
import io
import re
import struct
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, BinaryIO

from lantern_bridge.identify import SWITCH_2, VERSION_NAME_MAX, Identity, clean_name, console_of, edition_title
from lantern_bridge.package import ReadAt

#: The largest table of contents read. A dump of a big game holds some tens of thousands of files (a few MiB).
MAX_TOC = 64 * 1024 * 1024
#: The most packages one file may hold: a game, its update and every add-on an id leaves room for are far fewer.
MAX_PACKAGES = 8192
#: The largest meta block read for one package (icons are a few hundred KiB at most).
MAX_META = 16 * 1024 * 1024

_MAGIC = b"NUP\x01"
_SUPERBLOCK = struct.Struct("<4sHHQQ32sQQII16s32s")  # 0x80 bytes
_TOC_HEAD = struct.Struct("<4sIQQQQQ")  # 0x30 bytes
_PACKAGE = struct.Struct("<QIIIIBBHIQI20s")  # 0x40 bytes
_TLV = struct.Struct("<HHI")
#: The most bytes read of one NUP: its superblock, its table, and two meta blocks (the one that names it, its update).
MAX_READ = _SUPERBLOCK.size + MAX_TOC + 2 * MAX_META
_KINDS = {0: "base", 1: "update", 2: "addon"}
_NAME, _DISPLAY_VERSION, _PUBLISHER = 0x0005, 0x0004, 0x0006


#: The first part of a NUP split for a FAT32 card (``name.nup.001``, then ``.002``…): the parts, put end to end, are
#: the NUP (the launcher's own rule, Pulka ``nup_place``).
FIRST_PART = ".nup.001"
_PART = re.compile(r"(?<=\.nup)\.\d{3}$", re.IGNORECASE)
_READ = 1024 * 1024
_PACKED = re.compile(r"\.nup$", re.IGNORECASE)  # what the stem of a split one (``name.nup.001``) still ends with


def is_nup(path: str) -> bool:
    """Whether a name is the one of a NUP in a single file."""
    return path.lower().endswith(".nup")


def whole_of(path: str) -> str:
    """The path of a NUP as if it were one file: `path` itself unless it is a part of a split one."""
    return _PART.sub("", path)


def is_first_part(path: str) -> bool:
    return path.lower().endswith(FIRST_PART)


def part_files(first: Path) -> list[Path]:
    """The parts of a split NUP, in order, from its ``.001`` file: the numbers run on without a gap (a part that is
    missing ends the list, and the header then says the size is short). A file that is not a first part is itself."""
    name = first.name
    if not is_first_part(name):
        return [first]
    stem = name[: -len(".001")]
    parts = [first]
    while (nxt := first.with_name(f"{stem}.{len(parts) + 1:03d}")).is_file() and not nxt.is_symlink():
        parts.append(nxt)
    return parts


def stat_of(path: Path) -> tuple[int, int]:
    """(size, mtime_ns) of a file, or of all the parts of a split NUP together (their sizes added, the newest date)."""
    sizes = mtimes = 0
    for part in part_files(path):
        info = part.stat()
        sizes += info.st_size
        mtimes = max(mtimes, info.st_mtime_ns)
    return sizes, mtimes


class _Parts(io.RawIOBase):
    """The parts of a split NUP read as one file (read-only, seekable)."""

    def __init__(self, parts: list[Path]) -> None:
        self._parts = parts
        self._sizes = [part.stat().st_size for part in parts]
        self.size = sum(self._sizes)
        self._at = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._at

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._at, io.SEEK_END: self.size}[whence]
        self._at = max(0, base + offset)
        return self._at

    def read(self, size: int = -1) -> bytes:
        want = self.size - self._at if size < 0 else min(size, max(0, self.size - self._at))
        out = b"".join(read_parts(self._parts, self._at, want, self._sizes))
        self._at += len(out)
        return out


def read_parts(parts: list[Path], first: int, length: int, sizes: list[int] | None = None) -> Iterator[bytes]:
    """`length` bytes from offset `first` of the parts end to end, as pieces (fewer if the parts are shorter)."""
    sizes = sizes if sizes is not None else [part.stat().st_size for part in parts]
    skip = first
    left = length
    for part, size in zip(parts, sizes, strict=True):
        if left <= 0:
            return
        if skip >= size:
            skip -= size
            continue
        with part.open("rb") as handle:
            handle.seek(skip)
            take = min(left, size - skip)
            skip = 0
            while take > 0:
                chunk = handle.read(min(_READ, take))
                if not chunk:
                    break
                take -= len(chunk)
                left -= len(chunk)
                yield chunk


def read_all(path: Path) -> Iterator[bytes]:
    """The bytes of a file, or of the parts of a split NUP end to end."""
    for part in part_files(path):
        with part.open("rb") as handle:
            while chunk := handle.read(_READ):
                yield chunk


def sha256_of(path: Path) -> str:
    """SHA-256 of a file, or of the parts of a split NUP end to end."""
    digest = hashlib.sha256()
    for chunk in read_all(path):
        digest.update(chunk)
    return digest.hexdigest()


class NupError(ValueError):
    """The file is not a NUP this reader accepts (the message says why, without any content of the file)."""


@dataclass(frozen=True, slots=True)
class NupPackage:
    title_id: str  # 16 hex digits, upper case
    kind: str  # base, update or addon
    version: int  # the NCM version, opaque
    standalone_update: bool


@dataclass(frozen=True, slots=True)
class NupInfo:
    packages: tuple[NupPackage, ...]
    name: str = ""
    display_version: str = ""
    publisher: str = ""
    #: The display version of the newest update the file holds merged into its base ("" when it does not say).
    update_display_version: str = ""

    @property
    def title_id(self) -> str:
        """The base title id, else the first package's."""
        for package in self.packages:
            if package.kind == "base":
                return package.title_id
        return self.packages[0].title_id

    @property
    def update(self) -> NupPackage | None:
        """The newest update of the base the file holds, None without a base or without an update of it."""
        base = next((p for p in self.packages if p.kind == "base"), None)
        if base is None:
            return None
        mine = int(base.title_id, 16) & _BASE_MASK
        held = [p for p in self.packages if p.kind == "update" and int(p.title_id, 16) & _BASE_MASK == mine]
        return max(held, key=lambda p: p.version, default=None)

    @property
    def version_read(self) -> str:
        """The version a person reads for what the file holds: its merged update's when there is one (the base's would
        be out of date), and nothing for a bare internal number (``V65536``)."""
        text = self.update_display_version if self.update is not None else self.display_version
        number = _INTERNAL.fullmatch(text)
        return "" if number is not None and int(number[1]) >= _FIRST_UPDATE else text

    def version_shown(self, file_name: str) -> str:
        """`version_read`, or the version the file name states (``(v1.2.1 & DLC)``) when the file holds no update
        that says its own: the base's would be the one the game came out with. Shown only, never compared."""
        stated = _STATED.search(file_name)
        if stated is not None and not (self.update is not None and self.version_read):
            return stated[1]
        return self.version_read

    @property
    def switch2(self) -> bool:
        """Whether the title id is of a Switch 2 title (its ids start with 04, Switch 1's with 01)."""
        return console_of(self.title_id) == SWITCH_2

    def record(self) -> dict[str, Any]:
        """What the file says, as plain values to keep; `from_record` reads it back."""
        return {
            "packages": [[p.title_id, p.kind, p.version, p.standalone_update] for p in self.packages],
            "name": self.name,
            "display_version": self.display_version,
            "publisher": self.publisher,
            "update_display_version": self.update_display_version,
        }

    @classmethod
    def from_record(cls, raw: dict[str, Any]) -> NupInfo | None:
        """The same from what was kept, None when that is not whole."""
        try:
            packages = tuple(
                NupPackage(f"{int(title_id, 16):016X}", str(kind), int(version), bool(standalone))
                for title_id, kind, version, standalone in raw["packages"]
            )
            texts = [str(raw[key]) for key in ("name", "display_version", "publisher")]
            texts.append(str(raw.get("update_display_version", "")))  # absent from a record that predates it
        except (KeyError, TypeError, ValueError):
            return None
        return cls(packages, *texts) if packages and all(p.kind in _KINDS.values() for p in packages) else None


def _text(payload: bytes) -> str:
    return payload.decode("utf-8", errors="replace").replace("\x00", "").strip()[:200]


def _meta(source: ReadAt, offset: int, size: int) -> dict[int, bytes]:
    """The TLV records of a meta block that matter here; unknown ones are skipped, a broken block gives none."""
    if size == 0 or size > MAX_META or offset + size > source.size:
        return {}
    block = source.read_at(offset, size)
    found: dict[int, bytes] = {}
    at = 0
    while at + _TLV.size <= len(block):
        kind, _, length = _TLV.unpack_from(block, at)
        at += _TLV.size
        if at + length > len(block):
            break
        if kind in (_NAME, _DISPLAY_VERSION, _PUBLISHER):
            found.setdefault(kind, block[at : at + length])
        at += length
    return found


class _Handle:
    """An open file as `read_source` reads it."""

    def __init__(self, handle: BinaryIO | _Parts, size: int) -> None:
        self.handle, self.size = handle, size

    def read_at(self, offset: int, length: int) -> bytes:
        self.handle.seek(offset)
        return self.handle.read(length)


def read_nup(path: Path) -> NupInfo:
    """What a NUP file of a folder says (`read_source`), its parts read as one file when it is split. Raises
    `NupError`, or OSError when the file cannot be read."""
    parts = part_files(path)
    if len(parts) > 1 or is_first_part(path.name):
        with _Parts(parts) as split:
            return read_source(_Handle(split, split.size))
    with path.open("rb") as handle:
        return read_source(_Handle(handle, path.stat().st_size))


def read_source(source: ReadAt) -> NupInfo:
    """What a NUP says, wherever it is: its packages (title id, kind, version), the name, version and publisher of
    its base, and the version of the update merged into it. At most `MAX_READ` bytes of it are asked for.

    Raises `NupError` for anything that is not a valid v1 container; the table of contents is verified against
    its SHA-256 before any of it is used.
    """
    size = source.size
    head = source.read_at(0, _SUPERBLOCK.size)
    if len(head) < _SUPERBLOCK.size:
        raise NupError("too short")
    (magic, header_size, _, toc_offset, toc_size, toc_sha, blob_offset, file_size, count, flags, _, _) = (
        _SUPERBLOCK.unpack(head)
    )
    if magic != _MAGIC:
        raise NupError("not a NUP (version 1) file")
    if flags != 0:
        raise NupError("unknown flags")
    if header_size < _SUPERBLOCK.size or toc_offset != header_size or blob_offset % 16:
        raise NupError("bad layout")
    if file_size != size or blob_offset < toc_offset + toc_size or blob_offset > size:
        raise NupError("sizes do not match the file")
    if not 1 <= count <= MAX_PACKAGES or toc_size < _TOC_HEAD.size + count * _PACKAGE.size or toc_size > MAX_TOC:
        raise NupError("bad table of contents")
    toc = source.read_at(toc_offset, toc_size)
    if len(toc) != toc_size or hashlib.sha256(toc).digest() != toc_sha:
        raise NupError("table of contents does not match its hash")
    toc_magic, toc_count, *_ = _TOC_HEAD.unpack_from(toc)
    if toc_magic != b"TOC\x01" or toc_count != count:
        raise NupError("bad table of contents")
    packages: list[NupPackage] = []
    metas: list[tuple[int, int]] = []  # where each package's meta block is
    for n in range(count):
        (title_id, _, _, _, version, kind, pflags, _, _, meta_offset, meta_size, _) = _PACKAGE.unpack_from(
            toc, _TOC_HEAD.size + n * _PACKAGE.size
        )
        if kind not in _KINDS:
            raise NupError("unknown package kind")
        packages.append(NupPackage(f"{title_id:016X}", _KINDS[kind], version, bool(pflags & 1)))
        metas.append((meta_offset, meta_size))
    info = NupInfo(tuple(packages))
    named = next((n for n, p in enumerate(packages) if p.kind == "base"), 0)  # the base's, else the first's
    meta = _meta(source, *metas[named])
    update = info.update
    merged = _meta(source, *metas[packages.index(update)]) if update is not None else {}
    return replace(
        info,
        name=_text(meta.get(_NAME, b"")),
        display_version=_text(meta.get(_DISPLAY_VERSION, b"")),
        publisher=_text(meta.get(_PUBLISHER, b"")),
        update_display_version=_text(merged.get(_DISPLAY_VERSION, b"")),
    )


#: A server gives every app of format `nup` this token (SPEC.md L-A.1-1).
REQUIRES = "sd-launcher"
#: At most this many versions in `includes` (SPEC.md § 6.1).
INCLUDES_MAX = 16
_BASE_MASK = ~0xFFF
#: An NCM version goes up by this with each update: a "display version" that is such a number is not one.
_FIRST_UPDATE = 0x10000
_BRACKETED = re.compile(r"\s*\[[^\]]*\]")
_INTERNAL = re.compile(r"[Vv]?(\d+)")
_STATED = re.compile(r"[(\[][Vv](\d{1,4}(?:\.\d{1,4}){1,3})\b")


def _app_id(package: NupPackage) -> str:
    """The id the catalogue gives a package: a base's own, an update's `…800`, an add-on's own."""
    value = int(package.title_id, 16)
    if package.kind == "update":
        return f"{(value & _BASE_MASK) | 0x800:016X}"
    return package.title_id


def _title_of(info: NupInfo, app_id: str, file_name: str) -> str:
    """The name shown, without bracketed marks. The tool that writes a NUP puts what it likes in it (``HWAoI``), so
    a file named after the usual ``Title [its id][v0].nup`` gives the title; else what the file says, else the file."""
    stem = _PACKED.sub("", file_name)
    if f"[{app_id}]" in stem.upper() and (named := clean_name(stem)):
        return named
    return _BRACKETED.sub("", info.name).strip() or clean_name(stem) or app_id


def identity_of(info: NupInfo, name_fallback: str = "") -> Identity:
    """The catalogue entry of a NUP (SPEC.md Annex A.1): the base's identity, else the update's, else the add-on's.

    The other packages the file holds go to `includes` (at most 16), so that a client does not offer the platform's
    update over a base that has it merged in; a NUP of an update alone is an app of type `update`.
    """
    primary = next((p for p in info.packages if p.kind == "base"), info.packages[0])
    app_id = _app_id(primary)
    value = int(app_id, 16)
    kind = {"base": "base", "update": "update"}.get(primary.kind, "dlc")
    title_id = {"base": edition_title(app_id) or app_id, "update": f"{value & _BASE_MASK:016X}"}.get(
        primary.kind, f"{(value & _BASE_MASK) - 0x1000:016X}"
    )
    held: list[tuple[str, int]] = []
    for package in info.packages:
        entry = (_app_id(package), package.version)
        if package is not primary and entry != (app_id, primary.version) and entry not in held:
            held.append(entry)
    return Identity(
        app_id=app_id,
        title_id=title_id,
        type=kind,
        version_code=primary.version,
        name=_title_of(info, app_id, name_fallback),
        format="nup",
        version_name=info.version_shown(name_fallback)[:VERSION_NAME_MAX] or None,
        requires=(REQUIRES,),
        includes=tuple(held[:INCLUDES_MAX]),
    )
