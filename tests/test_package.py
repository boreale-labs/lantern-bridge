"""The keyless reader of game packages: what it gives, what it never reads, and hostile headers."""

from __future__ import annotations

import contextlib
import json
import random
import struct
from pathlib import Path

import pytest

from lantern_bridge import package as pkg
from lantern_bridge.__main__ import main

TITLE = bytes.fromhex("0100ABCD00010000")


class Memory:
    """A package in memory that records every read."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.size = len(data)
        self.reads: list[tuple[int, int]] = []

    def read_at(self, offset: int, length: int) -> bytes:
        self.reads.append((offset, length))
        return self.data[offset : offset + length]


def _table(files: list[tuple[str, bytes]], entry: struct.Struct, hfs0: bool) -> tuple[bytes, bytes]:
    names = b"".join(name.encode() + b"\0" for name, _ in files)
    names += b"\0" * (-len(names) % 0x20 or 0x20)
    entries, offset, at = b"", 0, 0
    for name, body in files:
        if hfs0:
            entries += struct.pack("<QQII8x32x", offset, len(body), at, 0)
        else:
            entries += struct.pack("<QQII", offset, len(body), at, 0)
        offset += len(body)
        at += len(name.encode()) + 1
    magic = b"HFS0" if hfs0 else b"PFS0"
    head = struct.pack("<4sIII", magic, len(files), len(names), 0)
    return head + entries + names, b"".join(body for _, body in files)


def pfs0(files: list[tuple[str, bytes]]) -> bytes:
    head, body = _table(files, pkg._PFS0_ENTRY, False)
    return head + body


def hfs0(files: list[tuple[str, bytes]]) -> bytes:
    head, body = _table(files, pkg._HFS0_ENTRY, True)
    return head + body


KEY_BLOCK = b"\xee" * 0x100
NCA = b"\xaa" * 300


def ticket(rights: bytes, signature: int = 0x10004) -> bytes:
    length, padding = pkg._TICKET_SIGNATURES[signature]
    body = bytearray(0x2C0)
    body[0x40:0x140] = KEY_BLOCK
    body[0x160:0x170] = rights
    return struct.pack("<I", signature) + b"\x00" * length + b"\x00" * padding + bytes(body)


def rights(generation: int) -> bytes:
    return TITLE + b"\x00" * 7 + bytes([generation])


NSP_FILES = [
    ("0123456789abcdef0123456789abcdef.nca", NCA),
    ("fedcba9876543210fedcba9876543210.cnmt.nca", NCA),
    ("0100abcd00010000000000000000000b.tik", ticket(rights(15))),
    ("0100abcd00010000000000000000000b.cert", b"cert"),
    (
        "fedcba9876543210fedcba9876543210.cnmt.xml",
        b"<ContentMeta><Type>Application</Type><Id>0x0100abcd00010000</Id><Version>65536</Version></ContentMeta>",
    ),
]


def cartridge(partitions: list[tuple[str, list[tuple[str, bytes]]]], valid_end_units: int | None = None) -> bytes:
    root_files = [(name, hfs0(files)) for name, files in partitions]
    root = hfs0(root_files)
    header = bytearray(0x200)
    header[0x100:0x104] = b"HEAD"
    header[0x140:0x200] = b"\xdd" * 0xC0  # the hashes and the encrypted part: never read
    root += b"\0" * (-len(root) % 0x200)  # a cartridge's data is whole media units
    total = 0x200 + len(root)
    struct.pack_into("<I", header, 0x118, (total // 0x200 - 1) if valid_end_units is None else valid_end_units)
    _, count, strings, _ = struct.unpack_from("<4sIII", root)
    struct.pack_into("<QQ", header, 0x130, 0x200, 0x10 + count * 0x40 + strings)  # the header only, not the data
    return bytes(header) + root


def test_nsp_names_ticket_and_xml() -> None:
    data = Memory(pfs0(NSP_FILES))
    package = pkg.inspect(data)
    assert package.kind == "nsp"
    assert [e.kind for e in package.entries] == ["nca", "cnmt.nca", "tik", "cert", "cnmt.xml"]
    assert package.nca_count == 2
    assert package.problems == []
    (found,) = package.tickets
    assert (found.title_id, found.key_generation, found.min_system) == ("0100ABCD00010000", 15, "15.0.0")
    entry = package.find("fedcba9876543210fedcba9876543210.cnmt.xml")
    assert entry is not None
    facts = pkg.cnmt_facts(pkg.read_member(data, package, entry))
    assert facts == {"type": "Application", "id": "0100ABCD00010000", "version": "65536"}


def test_never_reads_encrypted_content_nor_the_key_block() -> None:
    data = Memory(pfs0(NSP_FILES))
    package = pkg.inspect(data)
    for entry in package.of_kind("nca", "cnmt.nca"):
        assert not any(o < entry.offset + entry.size and o + n > entry.offset for o, n in data.reads), entry.name
    tik = package.of_kind("tik")[0]
    body = tik.offset + 4 + 0x100 + 0x3C
    assert not any(o < body + 0x140 and o + n > body + 0x40 for o, n in data.reads)
    with pytest.raises(pkg.PackageError, match="encrypted"):
        pkg.read_member(data, package, package.of_kind("nca")[0])


def test_the_guard_trips_on_a_read_of_a_protected_zone() -> None:
    reader = pkg._Reader(Memory(b"\x00" * 100))
    reader.protect(10, 20)
    with pytest.raises(pkg.PackageError, match="encrypted zone"):
        reader.read(15, 2)
    assert reader.read(20, 2) == b"\x00\x00"


def test_a_ncz_makes_a_nsz_and_the_table_is_all_it_reads() -> None:
    data = Memory(pfs0([("a.ncz", b"\xbb" * 500), ("a.tik", ticket(rights(99), 0x10001))]))
    package = pkg.inspect(data)
    assert package.kind == "nsz"
    assert package.tickets[0].min_system is None  # a generation above the table
    ncz = package.entries[0]
    assert not any(o < ncz.offset + ncz.size and o + n > ncz.offset for o, n in data.reads)


@pytest.mark.parametrize("signature", sorted(pkg._TICKET_SIGNATURES))
def test_every_signature_type_finds_the_rights_id(signature: int) -> None:
    package = pkg.inspect(Memory(pfs0([("x.tik", ticket(rights(3), signature))])))
    assert package.tickets[0].rights_id == rights(3).hex().upper()


def test_xci_partitions_and_trim() -> None:
    parts = [("update", [("u.nca", NCA)]), ("normal", []), ("secure", [("s.nca", NCA), ("s.tik", ticket(rights(8)))])]
    raw = cartridge(parts)
    package = pkg.inspect(Memory(raw))
    assert package.kind == "xci"
    assert package.partitions == ["update", "normal", "secure"]
    assert [e.name for e in package.entries] == ["update/u.nca", "secure/s.nca", "secure/s.tik"]
    assert package.trimmed is True and package.declared_end == len(raw)
    padded = pkg.inspect(Memory(raw + b"\xff" * 1000))
    assert padded.trimmed is False
    short = pkg.inspect(Memory(raw[: len(raw) - 10]))
    assert any("cut short" in p for p in short.problems)


def test_xci_never_reads_the_encrypted_header_nor_the_nca() -> None:
    raw = cartridge([("secure", [("s.nca", NCA)])])
    data = Memory(raw)
    package = pkg.inspect(data)
    assert not any(o < 0x200 and o + n > 0x140 for o, n in data.reads)
    nca = package.entries[0]
    assert not any(o < nca.offset + nca.size and o + n > nca.offset for o, n in data.reads)


def test_xcz_is_a_hfs0_from_the_first_byte() -> None:
    raw = hfs0([("secure", hfs0([("s.ncz", b"\xbb" * 50)]))])
    package = pkg.inspect(Memory(raw))
    assert package.kind == "xcz"
    assert [e.name for e in package.entries] == ["secure/s.ncz"]


def test_a_package_cut_short_is_read_with_the_fact() -> None:
    raw = pfs0(NSP_FILES)
    package = pkg.inspect(Memory(raw[:-100]))
    assert package.problems
    assert "cut short" in package.problems[0]


def _header(count: int = 1, strings: int = 32, extra: bytes = b"") -> bytes:
    return struct.pack("<4sIII", b"PFS0", count, strings, 0) + extra


def _entry(offset: int = 0, size: int = 0, name_at: int = 0) -> bytes:
    return struct.pack("<QQII", offset, size, name_at, 0)


def _named(name: bytes, entry: bytes | None = None) -> bytes:
    return _header(1, 32, (entry or _entry()) + name.ljust(32, b"\0"))


@pytest.mark.parametrize(
    ("data", "why"),
    [
        (b"", "too short"),
        (b"PFS0", "too short"),
        (b"NOPE" + b"\0" * 100, "not a NSP"),
        (_header(2**31, 0), "larger than the reader accepts"),
        (_header(1, 2**31), "larger than the reader accepts"),
        (_header(1, 32), "past the end"),
        (_header(5000, 0, b"\0" * 64), "past the end"),
        (_named(b"../evil.nca"), "separator"),
        (_named(b"a/b.nca"), "separator"),
        (_named(b"a\\b.nca"), "separator"),
        (_named(b"a\x01b.nca"), "separator"),
        (_named(b"\xff\xfe.nca"), "UTF-8"),
        (_named(b""), "empty"),
        (_named(b"x" * 256), "no end|too long"),
        (_named(b"a.nca", _entry(name_at=500)), "outside the table"),
        (_named(b"a.nca", _entry(offset=2**63)), "cannot be real"),
        (_named(b"a.nca", _entry(size=2**64 - 1)), "cannot be real"),
        (_header(2, 32, _entry() + _entry(name_at=6) + b"a.nca\0a.nca\0".ljust(32, b"\0")), "two files"),
    ],
)
def test_hostile_headers_are_refused(data: bytes, why: str) -> None:
    with pytest.raises(pkg.PackageError, match=why):
        pkg.inspect(Memory(data))


def test_a_huge_size_in_range_is_a_problem_not_an_allocation() -> None:
    package = pkg.inspect(Memory(_named(b"a.nca", _entry(size=2**50))))
    assert package.problems


@pytest.mark.parametrize(
    "mutate",
    [
        lambda raw: raw[:0x120] + b"\xff\xff\xff\xff" + raw[0x124:],  # a valid end far beyond the file
        lambda raw: raw[:0x130] + struct.pack("<QQ", 0x10, 8) + raw[0x140:],  # a root inside the header
        lambda raw: raw[:0x130] + struct.pack("<QQ", 2**62, 8) + raw[0x140:],
        lambda raw: raw[:0x130] + struct.pack("<QQ", 0x200, 2**40) + raw[0x140:],
    ],
)
def test_hostile_cartridge_headers(mutate: object) -> None:
    raw = cartridge([("secure", [("s.nca", NCA)])])
    try:
        package = pkg.inspect(Memory(mutate(raw)))  # type: ignore[operator]
    except pkg.PackageError:
        return
    assert package.kind in {"xci", "xcz"}


def test_more_than_eight_partitions_is_not_a_cartridge() -> None:
    raw = cartridge([(f"p{i}", []) for i in range(9)])
    with pytest.raises(pkg.PackageError, match="at most four"):
        pkg.inspect(Memory(raw))


def test_no_mutation_of_a_real_header_raises_anything_but_package_error() -> None:
    rng = random.Random(1)
    seeds = [
        pfs0(NSP_FILES),
        cartridge([("secure", [("s.nca", NCA), ("s.tik", ticket(rights(8)))])]),
        hfs0([("a", b"")]),
    ]
    for raw in seeds:
        for _ in range(400):
            data = bytearray(raw)
            for _ in range(rng.randint(1, 6)):
                data[rng.randrange(min(len(data), 0x400))] = rng.randrange(256)
            if rng.random() < 0.2:
                del data[rng.randrange(len(data)) :]
            with contextlib.suppress(pkg.PackageError):
                pkg.inspect(Memory(bytes(data)))


def test_cnmt_facts_ignores_entities_and_bad_fields() -> None:
    bomb = b'<!DOCTYPE x [<!ENTITY a "aaaa">]><Id>0xZZ</Id><Version>&a;</Version><Type>Patch</Type>'
    assert pkg.cnmt_facts(bomb) == {"type": "Patch"}


def test_a_cut_package_is_read_across_its_parts(tmp_path: Path) -> None:
    raw = pfs0(NSP_FILES)
    for i, at in enumerate(range(0, len(raw), 200)):
        (tmp_path / f"Game [0100ABCD00010000][v0].nsp.{i:02d}").write_bytes(raw[at : at + 200])
    source = pkg.open_path(tmp_path / "Game [0100ABCD00010000][v0].nsp.00")
    assert pkg.inspect(source).nca_count == 2
    with pytest.raises(pkg.PackageError, match="first part"):
        pkg.open_path(tmp_path / "Game [0100ABCD00010000][v0].nsp.01")
    (tmp_path / "Game [0100ABCD00010000][v0].nsp.01").unlink()
    with pytest.raises(pkg.PackageError, match="not all there"):
        pkg.open_path(tmp_path / "Game [0100ABCD00010000][v0].nsp.00")


def test_a_package_in_a_part_folder(tmp_path: Path) -> None:
    raw = pfs0(NSP_FILES)
    folder = tmp_path / "Game [0100ABCD00010000][v0].nsp"
    folder.mkdir()
    for i, at in enumerate(range(0, len(raw), 300)):
        (folder / f"{i:02d}").write_bytes(raw[at : at + 300])
    assert pkg.inspect(pkg.open_path(folder / "00")).kind == "nsp"


def test_inspect_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    file = tmp_path / "game.nsp"
    file.write_bytes(pfs0(NSP_FILES))
    assert main(["inspect", str(file)]) == 0
    out = capsys.readouterr().out
    assert "key generation 15 (system 15.0.0 or later)" in out
    assert "not read: the NCA" in out
    assert main(["inspect", "--json", str(file)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["format"] == "nsp" and report["nca"] == 2 and report["tickets"][0]["title_id"] == "0100ABCD00010000"
    assert report["cnmt_xml"][0]["facts"]["version"] == "65536"


def test_inspect_command_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    junk = tmp_path / "junk.nsp"
    junk.write_bytes(b"x" * 100)
    assert main(["inspect", str(junk)]) == 1
    assert "not a NSP" in capsys.readouterr().err
    assert main(["inspect", str(tmp_path / "missing.nsp")]) == 1
    assert "cannot be read" in capsys.readouterr().err
