# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""From the file an author released to the package a console installs.

A source (`open_source.py`) says where a file goes on the SD card; Lantern says where a homebrew may write
(SPEC.md § 8.3, Annex A.1): its own folders, and `/atmosphere/` or `/switch/.overlays/` once the person agrees. What
fits both is served:

- a `.nro` or an `.ovl`, alone or alone in its archive, at the path Lantern gives it;
- an archive whose files all go where a homebrew may write. When it is laid out like the card it is the author's own
  file, whose manifest names the part to take; otherwise the archive is made again with the files at their place.

The others are not served, and `Unservable` says why. An archive is a stranger's file: nothing of it is written before
its names, its number of files and their size are checked.
"""

from __future__ import annotations

import hashlib
import io
import stat
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import PurePosixPath

from lantern import limits
from lantern.consoles import PROGRAM_HEAD, PROGRAMS, package_consoles, program_console
from lantern.homebrew import manifest_sha256
from lantern.models import ManifestEntry, Package
from lantern.profiles import profile
from lantern.server.files import FileRef
from lantern.server.library import make_package

from lantern_bridge.open_source import File, Install, inner

MAX_FILE = 256 << 20
MAX_UNPACKED = 1 << 30
MAX_ENTRIES = 20_000
PLATFORM = "switch"

#: The sentences of this module that say the same thing every time: the pages translate them.
FIXED = frozenset(
    {
        "The source gives no file to download: only its author's page.",
        "The source does not say where it goes on the SD card: it is installed by hand.",
        "The file is bigger than the bridge takes.",
        "A 7z archive cannot be served to the consoles.",
        "Only .nro, .ovl and .zip files can be served to the consoles.",
        "The archive is damaged, or protected by a password.",
        "The archive has too many files, or they are too big once unpacked.",
        "The archive holds a file name that is not safe.",
        "The archive has nothing at the place the source names.",
        "Some of its files go where a server may not write on a console: it is installed by hand.",
    }
)


class Unservable(Exception):
    """A homebrew this server shows and does not serve; said in a sentence. `path`: the file that is in the way."""

    def __init__(self, why: str, path: str = "") -> None:
        super().__init__(why)
        self.path = path


@dataclass(frozen=True, slots=True)
class Packed:
    """A package and the bytes it serves (the author's own file, or what was made of it)."""

    package: Package
    data: bytes


def states_no_console(packed: Packed) -> bool:
    """Whether no program of a package states its console. `package.consoles` is also absent when its programs
    disagree, and the publisher's word must not stand in for that (L-8.2-14)."""
    if packed.package.consoles:
        return False
    if packed.package.format != "zip":
        return program_console(packed.data[:PROGRAM_HEAD]) is None
    with zipfile.ZipFile(io.BytesIO(packed.data)) as archive:
        for info in archive.infolist():
            if info.is_dir() or not info.filename.lower().endswith(tuple("." + p for p in PROGRAMS)):
                continue
            with archive.open(info) as member:
                if program_console(member.read(PROGRAM_HEAD)) is not None:
                    return False
    return True


def refusal(file: File) -> str | None:
    """Why a file cannot be served, as far as the source tells before it is downloaded; None when it may be."""
    if not file.there or file.name is None or file.size is None:
        return "The source gives no file to download: only its author's page."
    if file.install is None:
        return "The source does not say where it goes on the SD card: it is installed by hand."
    if not 0 < file.size <= MAX_FILE:
        return "The file is bigger than the bridge takes."
    name = file.name.lower()
    if file.install.how == "archive":
        if name.endswith(".7z"):
            return "A 7z archive cannot be served to the consoles."
        if not name.endswith(".zip"):
            return "Only .nro, .ovl and .zip files can be served to the consoles."
    else:
        try:
            _single(file.install.to)
        except Unservable as error:
            return str(error)
    return None


def _single(path: str) -> str:
    """The format of a program that goes at `path`: it must be started from where Lantern would put it too."""
    if path.lower().endswith(".nro") and path.startswith("switch/"):
        return "nro"
    if path.lower().endswith(".ovl") and path.startswith("switch/.overlays/"):
        return "ovl"
    if path.lower().endswith((".nro", ".ovl")):
        raise Unservable(
            "Some of its files go where a server may not write on a console: it is installed by hand.", path
        )
    raise Unservable("Only .nro, .ovl and .zip files can be served to the consoles.", path)


def pack(data: bytes, file: File, ident: str) -> Packed:
    """The package of the homebrew `ident` from the author's file, whose hash was checked."""
    if (why := refusal(file)) is not None or file.install is None:
        raise Unservable(why or "")
    return _program(data, file.install.to, ident) if file.install.how == "file" else _archive(data, file.install, ident)


def _program(data: bytes, path: str, ident: str) -> Packed:
    package, _ = make_package(
        data, _single(path), platform=PLATFORM, homebrew_id=ident, file_name=PurePosixPath(path).name
    )
    return Packed(package, data)


def _taken(rest: str, take: tuple[str, ...]) -> bool:
    return not take or any(rest == one or rest.startswith(one if one.endswith("/") else one + "/") for one in take)


def _archive(data: bytes, install: Install, ident: str) -> Packed:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            return _unpacked(data, archive, install, ident)
    except (zipfile.BadZipFile, zlib.error, NotImplementedError, RuntimeError, EOFError, UnicodeError, OSError):
        raise Unservable("The archive is damaged, or protected by a password.") from None


def _unpacked(data: bytes, archive: zipfile.ZipFile, install: Install, ident: str) -> Packed:
    everything = archive.infolist()
    if len(everything) > MAX_ENTRIES:
        raise Unservable("The archive has too many files, or they are too big once unpacked.")
    chosen: dict[str, zipfile.ZipInfo] = {}
    for info in everything:
        if info.is_dir() or not info.filename.startswith(install.start):
            continue
        rest = info.filename[len(install.start) :]
        if not _taken(rest, install.take):
            continue
        kind = stat.S_IFMT(info.external_attr >> 16)
        if inner(info.orig_filename) is None or kind not in (0, stat.S_IFREG) or install.to + rest in chosen:
            raise Unservable("The archive holds a file name that is not safe.", rest[:200])
        chosen[install.to + rest] = info
    if not chosen:
        raise Unservable("The archive has nothing at the place the source names.")
    if len(chosen) > limits.MANIFEST_FILES or sum(info.file_size for info in chosen.values()) > MAX_UNPACKED:
        raise Unservable("The archive has too many files, or they are too big once unpacked.")
    if any(info.flag_bits & 1 for info in chosen.values()):
        raise Unservable("The archive is damaged, or protected by a password.")
    if len(chosen) == 1:
        [(path, info)] = chosen.items()
        if path.lower().endswith((".nro", ".ovl")):
            return _program(archive.read(info), path, ident)
    _places(chosen, ident)
    as_it_is = not install.start and not install.to
    out = io.BytesIO()
    manifest = []
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as made:
        for path, info in sorted(chosen.items()):
            digest = hashlib.sha256()
            with archive.open(info) as member:
                if as_it_is:
                    while block := member.read(1 << 20):
                        digest.update(block)
                else:
                    with made.open(zipfile.ZipInfo(path, (1980, 1, 1, 0, 0, 0)), "w") as copy:
                        while block := member.read(1 << 20):
                            digest.update(block)
                            copy.write(block)
            manifest.append(ManifestEntry(path="/" + path, size=info.file_size, sha256=digest.hexdigest()))
    data = data if as_it_is else out.getvalue()
    ref = FileRef.of_bytes(data)
    package = Package(
        format="zip",
        file=f"sha256:{ref.sha256}",
        size=ref.size,
        sha256=ref.sha256,
        manifest_sha256=manifest_sha256(manifest),
        manifest=manifest,
        consoles=package_consoles(PLATFORM, "zip", data),
    )
    return Packed(package, data)


def _places(paths: dict[str, zipfile.ZipInfo], ident: str) -> None:
    """Every file of the homebrew goes where Lantern lets it write, or none does."""
    switch = profile(PLATFORM)
    if switch is None:
        raise RuntimeError("no profile for the Switch")
    free, asked = switch.roots(ident)
    for path in sorted(paths):
        if not ("/" + path).startswith((*free, *asked)):
            raise Unservable(
                "Some of its files go where a server may not write on a console: it is installed by hand.", path
            )
