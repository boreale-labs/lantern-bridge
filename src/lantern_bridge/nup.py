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
import struct
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from lantern_bridge.identify import SWITCH_2, VERSION_NAME_MAX, Identity, console_of, identify, name_parts
from lantern_bridge.package_facts import facts_of, reconcile
from lantern_bridge.shop_headers import identity_of as shop_identity

#: The largest table of contents read. A dump of a big game holds some tens of thousands of files (a few MiB).
MAX_TOC = 64 * 1024 * 1024
#: The largest meta block read for one package (icons are a few hundred KiB at most).
MAX_META = 16 * 1024 * 1024

_MAGIC = b"NUP\x01"
_SUPERBLOCK = struct.Struct("<4sHHQQ32sQQII16s32s")  # 0x80 bytes
_TOC_HEAD = struct.Struct("<4sIQQQQQ")  # 0x30 bytes
_PACKAGE = struct.Struct("<QIIIIBBHIQI20s")  # 0x40 bytes
_TLV = struct.Struct("<HHI")
_KINDS = {0: "base", 1: "update", 2: "addon"}
_NAME, _DISPLAY_VERSION, _PUBLISHER = 0x0005, 0x0004, 0x0006


#: The first part of a NUP split for a FAT32 card (``name.nup.001``, then ``.002``…): the parts, put end to end, are
#: the NUP (the launcher's own rule, PlayShelf ``nup_place``).
FIRST_PART = ".nup.001"
_READ = 1024 * 1024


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


def sha256_of(path: Path) -> str:
    """SHA-256 of a file, or of the parts of a split NUP end to end."""
    digest = hashlib.sha256()
    for part in part_files(path):
        with part.open("rb") as handle:
            while chunk := handle.read(_READ):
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

    @property
    def title_id(self) -> str:
        """The base title id, else the first package's."""
        for package in self.packages:
            if package.kind == "base":
                return package.title_id
        return self.packages[0].title_id

    @property
    def switch2(self) -> bool:
        """Whether the title id is of a Switch 2 title (its ids start with 04, Switch 1's with 01)."""
        return console_of(self.title_id) == SWITCH_2


def _text(payload: bytes) -> str:
    return payload.decode("utf-8", errors="replace").replace("\x00", "").strip()[:200]


def _meta(handle, offset: int, size: int, file_size: int) -> dict[int, bytes]:  # type: ignore[no-untyped-def]
    """The TLV records of a meta block that matter here; unknown ones are skipped, a broken block gives none."""
    if size == 0 or size > MAX_META or offset + size > file_size:
        return {}
    handle.seek(offset)
    block = handle.read(size)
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


def read_nup(path: Path) -> NupInfo:
    """What a NUP file says: its packages (title id, kind, version) and the name, version and publisher of its base.

    Raises `NupError` for anything that is not a valid v1 container; the table of contents is verified against
    its SHA-256 before any of it is used. Raises OSError when the file cannot be read.
    """
    parts = part_files(path)
    with _Parts(parts) if len(parts) > 1 or is_first_part(path.name) else path.open("rb") as handle:
        size = handle.size if isinstance(handle, _Parts) else path.stat().st_size
        head = handle.read(_SUPERBLOCK.size)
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
        if count < 1 or toc_size < _TOC_HEAD.size + count * _PACKAGE.size or toc_size > MAX_TOC:
            raise NupError("bad table of contents")
        handle.seek(toc_offset)
        toc = handle.read(toc_size)
        if len(toc) != toc_size or hashlib.sha256(toc).digest() != toc_sha:
            raise NupError("table of contents does not match its hash")
        toc_magic, toc_count, *_ = _TOC_HEAD.unpack_from(toc)
        if toc_magic != b"TOC\x01" or toc_count != count:
            raise NupError("bad table of contents")
        packages: list[NupPackage] = []
        meta: dict[int, bytes] = {}
        picked = False  # the metadata is the base's, else the first package's
        for n in range(count):
            (title_id, _, _, _, version, kind, pflags, _, _, meta_offset, meta_size, _) = _PACKAGE.unpack_from(
                toc, _TOC_HEAD.size + n * _PACKAGE.size
            )
            if kind not in _KINDS:
                raise NupError("unknown package kind")
            packages.append(NupPackage(f"{title_id:016X}", _KINDS[kind], version, bool(pflags & 1)))
            if (kind == 0 and not picked) or n == 0:
                meta = _meta(handle, meta_offset, meta_size, size)
                picked = picked or kind == 0
        return NupInfo(
            tuple(packages),
            name=_text(meta.get(_NAME, b"")),
            display_version=_text(meta.get(_DISPLAY_VERSION, b"")),
            publisher=_text(meta.get(_PUBLISHER, b"")),
        )


#: A server gives every app of format `nup` this token (SPEC.md L-A.1-1).
REQUIRES = "sd-launcher"
#: At most this many versions in `includes` (SPEC.md § 6.1).
INCLUDES_MAX = 16
_BASE_MASK = ~0xFFF
_IDENTITIES: dict[tuple[str, int, int], Identity | None] = {}
_CACHE_MAX = 20000


def _app_id(package: NupPackage) -> str:
    """The id the catalogue gives a package: a base's own, an update's `…800`, an add-on's own."""
    value = int(package.title_id, 16)
    if package.kind == "update":
        return f"{(value & _BASE_MASK) | 0x800:016X}"
    return package.title_id


def identity_of(info: NupInfo, name_fallback: str = "") -> Identity:
    """The catalogue entry of a NUP (SPEC.md Annex A.1): the base's identity, else the update's, else the add-on's.

    The other packages the file holds go to `includes` (at most 16), so that a client does not offer the platform's
    update over a base that has it merged in; a NUP of an update alone is an app of type `update`.
    """
    primary = next((p for p in info.packages if p.kind == "base"), info.packages[0])
    app_id = _app_id(primary)
    value = int(app_id, 16)
    kind = {"base": "base", "update": "update"}.get(primary.kind, "dlc")
    title_id = {"base": app_id, "update": f"{value & _BASE_MASK:016X}"}.get(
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
        name=info.name or name_fallback or app_id,
        format="nup",
        version_name=info.display_version[:VERSION_NAME_MAX] or None,
        requires=(REQUIRES,),
        includes=tuple(held[:INCLUDES_MAX]),
    )


def identify_row(root: Path | None, path: str, size: int, mtime_ns: int, *, shop: str | None = None) -> Identity | None:
    """What a file of a folder is: the name's answer, or for a ``.nup`` what the file says of itself. Without a
    `root`, the file is one of the source `shop`, which is asked nothing here (`shop_headers.identity_of`).

    A ``.nup`` that is not complete or valid (a copy in progress, a broken file) is nothing yet: it is not hashed
    nor offered, and the pages say why. The answer is kept for as long as the size and the date stay the same.
    """
    if root is None and shop is not None:
        return shop_identity(shop, path, size, mtime_ns)
    found = identify(path)
    if root is not None and (parts := name_parts(path)) is not None:
        # a package says more of itself than its name: its ticket and its cnmt.xml come first. Only a file whose name
        # says no id is read here (it is nothing without); the others are read when they are hashed.
        facts = facts_of(root, path, size, mtime_ns, read_now=not parts[0])
        if facts is not None or not parts[0]:
            return reconcile(path, facts)
    if found is not None or root is None or not path.lower().endswith((".nup", FIRST_PART)):
        return found
    key = (str(root / path), size, mtime_ns)
    if key in _IDENTITIES:
        return _IDENTITIES[key]
    try:
        value: Identity | None = identity_of(read_nup(root / path), PurePosixPath(path).stem)
    except (NupError, OSError):
        value = None
    if len(_IDENTITIES) >= _CACHE_MAX:
        _IDENTITIES.clear()
    _IDENTITIES[key] = value
    return value
