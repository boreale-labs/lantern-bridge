# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Read what a Switch game package says of itself, without any console key.

A NSP and a NSZ are PFS0 containers; a XCI and a XCZ are HFS0 containers (a XCI also begins with the 0x200 bytes of
the cartridge header). Their headers and the table of names are in the clear. What the games are made of (the NCA
files, their own header included) is encrypted with keys of the console: **it is never read**, nor the key block of a
ticket, nor the encrypted part of the cartridge header. A NCZ is read only for the two numbers of each of its
sections that say where it ends once decompressed (offset and size, 16 bytes each): never the key and the counter that
follow them. A reader that is handed a file whose bytes in those places are booby-trapped never touches them
(``tests/test_package.py``).

What stays readable: the names and sizes of the files (so the count of NCA, the presence of a ticket, a certificate,
``*.cnmt.xml`` and the other files that tools such as NSC_Builder add), the **rights id** of a ticket (its first
8 bytes are the title id; its last byte is the key generation, which bounds the system version the game asks for),
the trimmed or full state of a XCI, and the partitions of a cartridge.

Everything read is bounds-checked against the size of the file: a header that lies (a huge count, a table of names
outside the file, a name with ``..`` or a NUL, a size that overflows) is refused with `PackageError`, never an
exception of another kind and never a large allocation (the reader holds at most `HEADER_LIMIT` bytes at once).
A package that is only cut short (a size that goes past the file) is read, with the fact in ``problems``.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from lantern_bridge import split

#: The largest header (entries and names) read from one container: 1 MiB, a NSP of some thousand files at most.
HEADER_LIMIT = 1 << 20
#: The largest member read whole (an XML, an icon): a bigger one is refused.
MEMBER_LIMIT = 1 << 20
#: A name inside a package is at most this many bytes.
NAME_MAX = 255
#: A cartridge has four partitions (update, normal, secure, logo); more is not one.
MAX_PARTITIONS = 8
#: Sizes and offsets stay below this: a number above it is a lie, not a big game.
_LIMIT = 1 << 62

_PFS0 = struct.Struct("<4sIII")
_PFS0_ENTRY = struct.Struct("<QQII")  # 0x18 bytes
_HFS0_ENTRY = struct.Struct("<QQII8x32x")  # 0x40 bytes
_CART_MAGIC_AT = 0x100
#: The cartridge header read in the clear: from the magic to the address of the root partition (0x140 excluded).
_CART_CLEAR = (0x100, 0x140)
#: What of the header of a cartridge is encrypted or a hash we do not need: never read.
_CART_PROTECTED = (0x140, 0x200)
_MEDIA_UNIT = 0x200
_TICKET_SIGNATURES = {  # type -> (length of the signature, padding after it)
    0x10000: (0x200, 0x3C),
    0x10001: (0x100, 0x3C),
    0x10002: (0x3C, 0x40),
    0x10003: (0x200, 0x3C),
    0x10004: (0x100, 0x3C),
    0x10005: (0x3C, 0x40),
}
#: In the body of a ticket: the key block (0x40 to 0x140) is never read; the fields that follow it are.
_TICKET_KEY_BLOCK = (0x40, 0x140)
_TICKET_FIELDS = (0x140, 0x170)

#: A NCZ (a compressed NCA): the first 0x4000 bytes are the NCA header as it was (encrypted), then the magic and the
#: count of sections, then one 0x40-byte record per section: offset and size (the only 16 bytes read), then the type of
#: encryption, a padding, the key and the counter (never read).
_NCZ_HEADER = 0x4000
_NCZ_SECTIONS = _NCZ_HEADER + 0x10
_NCZ_RECORD = 0x40
#: A NCA has four sections; a NCZ that says more than this one is not read.
_NCZ_MAX_SECTIONS = 64

#: The first system version that has each key generation (the public table of the master keys; a generation above
#: the last one known gives no version). A ticket's generation is a floor, not the exact version of the game.
SYSTEM_VERSION_OF_GENERATION = (
    "1.0.0",
    "2.0.0",
    "3.0.0",
    "3.0.1",
    "4.0.0",
    "5.0.0",
    "6.0.0",
    "6.2.0",
    "7.0.0",
    "8.1.0",
    "9.0.0",
    "9.1.0",
    "12.1.0",
    "13.0.0",
    "14.0.0",
    "15.0.0",
    "16.0.0",
    "17.0.0",
    "18.0.0",
    "19.0.0",
    "20.0.0",
    "21.0.0",
    "22.0.0",
    "23.0.0",
)


class PackageError(ValueError):
    """The file is not a package the reader can follow (the message says why)."""


class ReadAt(Protocol):
    size: int

    def read_at(self, offset: int, length: int) -> bytes:
        """Up to `length` bytes from `offset` (fewer only at the end of the file)."""
        ...


class FileSource:
    """A package in one file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.size = path.stat().st_size

    def read_at(self, offset: int, length: int) -> bytes:
        with self.path.open("rb") as handle:
            handle.seek(offset)
            return handle.read(length)


class PartsSource:
    """A package cut in parts, read as one file (`lantern_bridge.split`)."""

    def __init__(self, root: Path, parts: list[split.Part]) -> None:
        self.root = root
        self.parts = parts
        self.size = split.total(parts)[0]

    def read_at(self, offset: int, length: int) -> bytes:
        length = max(0, min(length, self.size - offset))
        return b"".join(split.read_range(self.root, self.parts, offset, length))


def open_path(path: Path) -> ReadAt:
    """The source of a package file: the whole of the parts for the first part of a cut package.
    Raises `PackageError` for another part, or for a set with a gap, and `OSError` when a file is unreadable."""
    path = path.resolve()
    found = split.classify(f"{path.parent.name}/{path.name}")
    if found is None:
        return FileSource(path)
    if found[1] != 0:
        raise PackageError("this is not the first part of the package: give the first one (…00, …xc0, …/00)")
    # a folder part (Name.nsp/00) lives one level deeper than the package's name
    root = path.parent.parent if path.parent.suffix.lower() in {".nsp", ".nsz", ".xci", ".xcz"} else path.parent
    parts = split.parts_of(root, path.relative_to(root).as_posix())
    if parts is None:
        raise PackageError("the parts of this package are not all there (a number is missing)")
    return PartsSource(root, parts)


@dataclass(frozen=True, slots=True)
class Entry:
    name: str  # inside its container; "secure/…" for a file of a cartridge partition
    offset: int  # from the start of the package
    size: int
    partition: str = ""

    @property
    def kind(self) -> str:
        lower = self.name.lower()
        for suffix, kind in (
            (".cnmt.nca", "cnmt.nca"),
            (".nca", "nca"),
            (".ncz", "ncz"),
            (".tik", "tik"),
            (".cert", "cert"),
            (".cnmt.xml", "cnmt.xml"),
            (".nacp.xml", "nacp.xml"),
            (".programinfo.xml", "programinfo.xml"),
            (".legalinfo.xml", "legalinfo.xml"),
            (".xml", "xml"),
            (".jpg", "jpg"),
        ):
            if lower.endswith(suffix):
                return kind
        return "other"

    @property
    def encrypted(self) -> bool:
        """Is the content of this file one the reader never reads?"""
        return self.kind in {"nca", "cnmt.nca", "ncz"}


@dataclass(frozen=True, slots=True)
class Ticket:
    entry: str
    rights_id: str  # 32 hex digits
    title_id: str  # the first 8 bytes of the rights id, 16 hex digits, upper case
    key_generation: int
    min_system: str | None  # the first system version that has this generation, None above the table


@dataclass(slots=True)
class Package:
    kind: str  # nsp, nsz, xci or xcz
    size: int
    entries: list[Entry] = field(default_factory=list)
    partitions: list[str] = field(default_factory=list)
    tickets: list[Ticket] = field(default_factory=list)
    #: XCI only: where the data of the cartridge ends (bytes), and whether the file stops there (trimmed).
    declared_end: int | None = None
    trimmed: bool | None = None
    problems: list[str] = field(default_factory=list)
    #: What the contents take once installed: the NCA as they are, a NCZ as its sections say once decompressed.
    #: `installed_exact` is False when a NCZ could not be read (its compressed size stands in for it).
    installed_size: int = 0
    installed_exact: bool = True

    def of_kind(self, *kinds: str) -> list[Entry]:
        return [entry for entry in self.entries if entry.kind in kinds]

    @property
    def nca_count(self) -> int:
        return len(self.of_kind("nca", "cnmt.nca", "ncz"))

    def find(self, name: str) -> Entry | None:
        return next((entry for entry in self.entries if entry.name == name), None)


class _Reader:
    """Reads a package through one guarded door: a read that would touch a protected zone is refused."""

    def __init__(self, source: ReadAt, *, unpacked: bool = True) -> None:
        self.source = source
        self.size = source.size
        self.unpacked = unpacked
        self._protected: list[tuple[int, int]] = []

    def protect(self, start: int, end: int) -> None:
        if end > start:
            self._protected.append((start, end))

    def ncz_words(self, entry: Entry, relative: int) -> tuple[int, int]:
        """The two 64-bit numbers a NCZ has at `relative` (its magic and count, or the offset and size of a section):
        the only bytes of a NCZ that are read. Any other place of it is refused, so that the key and the counter of a
        section (bytes 0x20-0x3F of its record) cannot be asked for by mistake."""
        first = relative == _NCZ_HEADER
        record = relative >= _NCZ_SECTIONS and (relative - _NCZ_SECTIONS) % _NCZ_RECORD == 0
        if not (first or record) or relative + 16 > entry.size:
            raise PackageError("a read of a NCZ outside the words of its header")
        raw = self.source.read_at(entry.offset + relative, 16)
        if len(raw) != 16:
            raise PackageError("the file ends inside a NCZ header")
        return struct.unpack("<QQ", raw)

    def read(self, offset: int, length: int) -> bytes:
        if offset < 0 or length < 0 or offset > _LIMIT or length > HEADER_LIMIT:
            raise PackageError("a read outside what the reader allows")
        for start, end in self._protected:
            if offset < end and offset + length > start:
                # a file whose members overlap (a ticket inside an NCA): it lies, and the zone stays unread
                raise PackageError(f"a read would enter the encrypted zone {start:#x}-{end:#x}")
        return self.source.read_at(offset, length)

    def exact(self, offset: int, length: int, what: str) -> bytes:
        data = self.read(offset, length)
        if len(data) != length:
            raise PackageError(f"{what}: the file ends inside it")
        return data


def _name(raw: bytes, start: int) -> str:
    if start >= len(raw):
        raise PackageError("a name starts outside the table of names")
    end = raw.find(b"\0", start)
    if end < 0:
        raise PackageError("a name has no end in the table of names")
    chunk = raw[start:end]
    if not chunk or len(chunk) > NAME_MAX:
        raise PackageError("a name is empty or too long")
    try:
        name = chunk.decode("utf-8")
    except UnicodeDecodeError:
        raise PackageError("a name is not UTF-8") from None
    if "\\" in name or "/" in name or any(ord(c) < 0x20 or ord(c) == 0x7F for c in name) or ".." in name.split("."):
        raise PackageError("a name holds a separator, a control character or '..'")
    return name


def _container(reader: _Reader, base: int, limit: int, magic: bytes, partition: str) -> list[Entry]:
    """The files of the PFS0 or HFS0 that starts at `base` and spans at most `limit` bytes (`limit` the size of the
    file, or of the partition)."""
    entry_size = _PFS0_ENTRY.size if magic == b"PFS0" else _HFS0_ENTRY.size
    head = reader.exact(base, _PFS0.size, "the header")
    found, count, strings, _ = _PFS0.unpack(head)
    if found != magic:
        raise PackageError(f"not a {magic.decode()} (found {found!r})")
    table = _PFS0.size + count * entry_size + strings
    if count > HEADER_LIMIT or strings > HEADER_LIMIT or table > HEADER_LIMIT:
        raise PackageError("the table of files is larger than the reader accepts (1 MiB)")
    if table > limit:
        raise PackageError("the table of files goes past the end of the file")
    raw = reader.exact(base + _PFS0.size, table - _PFS0.size, "the table of files")
    names = raw[count * entry_size :]
    data = base + table
    unpack = _PFS0_ENTRY if magic == b"PFS0" else _HFS0_ENTRY
    entries: list[Entry] = []
    seen: set[str] = set()
    for i in range(count):
        offset, size, name_at, _ = unpack.unpack_from(raw, i * entry_size)
        if offset > _LIMIT or size > _LIMIT:
            raise PackageError("a file has a size or an offset that cannot be real")
        name = _name(names, name_at)
        if name in seen:
            raise PackageError(f"two files are named {name!r}")
        seen.add(name)
        entries.append(Entry(name, data + offset, size, partition))
    return entries


def _protect(reader: _Reader, entries: list[Entry]) -> None:
    for entry in entries:
        if entry.encrypted:
            reader.protect(entry.offset, entry.offset + entry.size)


def _outside(package: Package, entries: list[Entry], limit: int, base: int = 0) -> None:
    for entry in entries:
        if entry.offset + entry.size > base + limit:
            package.problems.append(f"{entry.name} goes past the end of the file (the package is cut short)")


def inspect(source: ReadAt, *, unpacked: bool = True) -> Package:
    """What can be read of the package without a key. Raises `PackageError` when it cannot be followed.

    With `unpacked` off, no NCZ is opened for its size once decompressed (a read for each of its sections, dear over a
    network): the installed size of a package that holds one is then left at 0."""
    reader = _Reader(source, unpacked=unpacked)
    size = source.size
    if size < _PFS0.size:
        raise PackageError("the file is too short to be a package")
    magic = reader.exact(0, 4, "the header")
    if magic == b"PFS0":
        entries = _container(reader, 0, size, b"PFS0", "")
        package = Package("nsz" if any(e.kind == "ncz" for e in entries) else "nsp", size, entries)
        _protect(reader, entries)
        _outside(package, entries, size)
        _tickets(reader, package)
        _installed(reader, package)
        return package
    if magic == b"HFS0":
        entries = _container(reader, 0, size, b"HFS0", "")
        package = Package("xcz", size, entries)
        return _partitions(reader, package, 0, size)
    # only now: byte 0x100 is the cartridge's magic when the file starts with neither container (never in an NCA)
    if _is_cartridge(reader):
        reader.protect(*_CART_PROTECTED)
        return _cartridge(reader)
    raise PackageError("not a NSP, NSZ, XCI or XCZ (no PFS0, HFS0 or cartridge header)")


def _is_cartridge(reader: _Reader) -> bool:
    if reader.size < _CART_CLEAR[1]:
        return False
    return reader.source.read_at(_CART_MAGIC_AT, 4) == b"HEAD"  # the magic is plain: the guard has nothing to say


def _cartridge(reader: _Reader) -> Package:
    clear = reader.exact(_CART_CLEAR[0], _CART_CLEAR[1] - _CART_CLEAR[0], "the cartridge header")
    (valid_end,) = struct.unpack_from("<I", clear, 0x118 - 0x100)
    root, header_size = struct.unpack_from("<QQ", clear, 0x130 - 0x100)
    size = reader.size
    if root < 0x200 or root >= size or header_size > HEADER_LIMIT or root + header_size > size:
        raise PackageError("the cartridge's root partition is outside the file")
    end = (valid_end + 1) * _MEDIA_UNIT
    entries = _container(reader, root, size - root, b"HFS0", "")
    package = Package("xci", size, entries, declared_end=end, trimmed=size <= end)
    if size < end:
        package.problems.append("the file is shorter than the cartridge's declared data (it is cut short)")
    # the header's other fields stay unread: they are encrypted or hashes the reader does not need
    return _partitions(reader, package, root, size - root)


def _partitions(reader: _Reader, package: Package, root: int, limit: int) -> Package:
    """Replace the partitions of the root HFS0 (`package.entries`) by the files they hold."""
    roots = package.entries
    if len(roots) > MAX_PARTITIONS:
        raise PackageError("a cartridge has at most four partitions; this one has more")
    files: list[Entry] = []
    for part in roots:
        package.partitions.append(part.name)
        if part.offset + part.size > root + limit:
            package.problems.append(f"the partition {part.name} goes past the end of the file (cut short)")
            continue
        if part.size < _PFS0.size:
            continue
        inner = _container(reader, part.offset, part.size, b"HFS0", part.name)
        files.extend(Entry(f"{part.name}/{e.name}", e.offset, e.size, part.name) for e in inner)
    package.entries = files
    _protect(reader, files)
    if any(e.kind == "ncz" for e in files):
        package.kind = "xcz"
    _outside(package, files, reader.size)
    _tickets(reader, package)
    _installed(reader, package)
    return package


def _decompressed(reader: _Reader, entry: Entry) -> int | None:
    """The size of a NCZ once decompressed (where its last section ends), None when its header cannot be read."""
    try:
        if entry.size < _NCZ_SECTIONS:
            return None
        magic, count = reader.ncz_words(entry, _NCZ_HEADER)
        if magic != int.from_bytes(b"NCZSECTN", "little") or not 0 < count <= _NCZ_MAX_SECTIONS:
            return None
        if entry.size < _NCZ_SECTIONS + count * _NCZ_RECORD:
            return None
        end = 0
        for number in range(count):
            offset, size = reader.ncz_words(entry, _NCZ_SECTIONS + number * _NCZ_RECORD)
            if offset > _LIMIT or size > _LIMIT:
                return None
            end = max(end, offset + size)
        return end if end >= _NCZ_HEADER else None
    except PackageError:
        return None


def _installed(reader: _Reader, package: Package) -> None:
    """What the package takes once installed: its NCA, and the NCZ as they are once decompressed. A cartridge only
    installs its `secure` partition (the update and the logo are not part of the game)."""
    total, exact = 0, True
    if not reader.unpacked and package.of_kind("ncz"):
        package.installed_exact = False
        return
    for entry in package.entries:
        if package.partitions and entry.partition != "secure":
            continue
        if entry.kind in {"nca", "cnmt.nca"}:
            total += entry.size
        elif entry.kind == "ncz":
            size = _decompressed(reader, entry)
            if size is None:
                package.problems.append(f"{entry.name}: the sections of this NCZ cannot be read")
                total, exact = total + entry.size, False
            else:
                total += size
    package.installed_size, package.installed_exact = total, exact


def _tickets(reader: _Reader, package: Package) -> None:
    """The rights id and key generation of each `.tik`, read around the key block, never in it."""
    for entry in package.of_kind("tik"):
        if entry.offset + entry.size > reader.size:
            continue
        try:
            (kind,) = struct.unpack("<I", reader.exact(entry.offset, 4, "a ticket"))
            if kind not in _TICKET_SIGNATURES:
                package.problems.append(f"{entry.name}: an unknown signature type")
                continue
            length, padding = _TICKET_SIGNATURES[kind]
            body = entry.offset + 4 + length + padding
            if entry.size < body - entry.offset + _TICKET_FIELDS[1]:
                package.problems.append(f"{entry.name}: the ticket is too short")
                continue
            reader.protect(body + _TICKET_KEY_BLOCK[0], body + _TICKET_KEY_BLOCK[1])
            fields = reader.exact(body + _TICKET_FIELDS[0], _TICKET_FIELDS[1] - _TICKET_FIELDS[0], "a ticket")
        except PackageError as error:
            package.problems.append(f"{entry.name}: {error}")
            continue
        rights = fields[0x160 - _TICKET_FIELDS[0] : 0x170 - _TICKET_FIELDS[0]]
        generation = rights[15]
        known = generation < len(SYSTEM_VERSION_OF_GENERATION)
        package.tickets.append(
            Ticket(
                entry.name,
                rights.hex().upper(),
                rights[:8].hex().upper(),
                generation,
                SYSTEM_VERSION_OF_GENERATION[generation] if known else None,
            )
        )


def read_member(source: ReadAt, package: Package, entry: Entry, limit: int = MEMBER_LIMIT) -> bytes:
    """The bytes of a member that is not encrypted (an XML, an icon). Refuses an encrypted one (NCA, NCZ)."""
    if entry.encrypted:
        raise PackageError(f"{entry.name} is encrypted: it is never read")
    if entry.size > min(limit, MEMBER_LIMIT) or entry.offset + entry.size > package.size:
        raise PackageError(f"{entry.name} is too large or cut short to be read")
    reader = _Reader(source)
    for other in package.entries:
        if other.encrypted:
            reader.protect(other.offset, other.offset + other.size)
    return reader.exact(entry.offset, entry.size, entry.name)


_XML_FIELDS = {
    "type": re.compile(r"<Type>\s*([A-Za-z]{1,32})\s*</Type>"),
    "id": re.compile(r"<Id>\s*0x([0-9A-Fa-f]{16})\s*</Id>"),
    "version": re.compile(r"<Version>\s*(\d{1,10})\s*</Version>"),
    "required_system_version": re.compile(
        r"<RequiredDownloadSystemVersion>\s*(\d{1,10})\s*</RequiredDownloadSystemVersion>"
    ),
    "required_system": re.compile(r"<RequiredSystemVersion>\s*(\d{1,10})\s*</RequiredSystemVersion>"),
}


def cnmt_facts(xml: bytes) -> dict[str, str]:
    """The id, type, version and required system version a `*.cnmt.xml` states, by plain patterns (no XML parser:
    a hostile document cannot expand entities here). A field that is absent or malformed is left out."""
    text = xml.decode("utf-8", errors="replace")
    found: dict[str, str] = {}
    for key, pattern in _XML_FIELDS.items():
        if (match := pattern.search(text)) is not None:
            found[key] = match.group(1).upper() if key == "id" else match.group(1)
    return found


def system_version_name(value: int) -> str | None:
    """A system version number of a content meta (major in its top 6 bits, minor in the next 6, micro in the next 4,
    the low 16 bits a build counter) as people write it (``18.1.0``); None for 0 (nothing asked) or a number out of
    the 32 bits."""
    if not 0 < value < 2**32:
        return None
    return f"{value >> 26}.{(value >> 20) & 0x3F}.{(value >> 16) & 0xF}"


def required_system(found: dict[str, str]) -> int:
    """The system version, as a number, that a `cnmt_facts` result asks of the console: the version the game needs to
    run, else the one it needs to be downloaded; 0 when it states none."""
    best = 0
    for key in ("required_system", "required_system_version"):
        if key in found:
            best = max(best, int(found[key]))
    return best


#: At most this many titles (one per language) and supported languages of a `*.nacp.xml` are read.
_NACP_TITLES = 16
_NACP_LANGUAGES = 16
#: The longest name, publisher or display version kept.
_NACP_TEXT = 200
_TITLE_BLOCK = re.compile(r"<Title>(.{0,2048}?)</Title>", re.DOTALL)
_LANGUAGE = re.compile(r"<Language>\s*([A-Za-z]{1,32})\s*</Language>")
_NAME = re.compile(r"<Name>(.{0,512}?)</Name>", re.DOTALL)
_PUBLISHER = re.compile(r"<Publisher>(.{0,512}?)</Publisher>", re.DOTALL)
_SUPPORTED = re.compile(r"<SupportedLanguage>\s*([A-Za-z]{1,32})\s*</SupportedLanguage>")
_DISPLAY_VERSION = re.compile(r"<DisplayVersion>(.{0,64}?)</DisplayVersion>", re.DOTALL)
_ENTITIES = (("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&apos;", "'"), ("&amp;", "&"))


def _plain(text: str) -> str:
    """Text of an XML element as people read it: the five entities decoded, controls removed, at most
    `_NACP_TEXT` characters. Nothing else is decoded (no entity can expand)."""
    for entity, char in _ENTITIES:
        text = text.replace(entity, char)
    return "".join(c for c in text if c.isprintable()).strip()[:_NACP_TEXT]


def nacp_facts(xml: bytes) -> dict[str, object]:
    """What a ``*.nacp.xml`` (the application control data that some tools write out of a game) says: the display
    version, one ``{language, name, publisher}`` per title and the supported languages. By plain patterns, as
    `cnmt_facts`; a field that is absent or empty is left out."""
    text = xml.decode("utf-8", errors="replace")
    found: dict[str, object] = {}
    if (match := _DISPLAY_VERSION.search(text)) is not None and (version := _plain(match.group(1))):
        found["display_version"] = version
    titles: list[dict[str, str]] = []
    for block in _TITLE_BLOCK.finditer(text):
        body = block.group(1)
        language, name, publisher = _LANGUAGE.search(body), _NAME.search(body), _PUBLISHER.search(body)
        entry = {
            "language": language.group(1) if language else "",
            "name": _plain(name.group(1)) if name else "",
            "publisher": _plain(publisher.group(1)) if publisher else "",
        }
        if entry["name"]:
            titles.append(entry)
        if len(titles) >= _NACP_TITLES:
            break
    if titles:
        found["titles"] = titles
    languages = list(dict.fromkeys(m.group(1) for m in _SUPPORTED.finditer(text)))[:_NACP_LANGUAGES]
    if languages:
        found["languages"] = languages
    return found
