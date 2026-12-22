# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The NUP files: recognised, described and identified by what they say of themselves."""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path

import pytest

from lantern_bridge.hashing import scan_packages
from lantern_bridge.nup import MAX_PACKAGES, MAX_TOC, NupError, read_nup


def make_nup(
    packages: list[tuple[int, int, int]], *, name: str = "Test Game", version: str = "1.0.0", flags: int = 0
) -> bytes:
    """A minimal valid NUP: packages as (title_id, kind, version); the first (or the base) holds the metadata."""
    toc_len = 0x30 + 0x40 * len(packages)
    blob = b"".join(
        struct.pack("<HHI", t, 0, len(v)) + v
        for t, v in ((0x0005, name.encode()), (0x0004, version.encode()), (0x0006, b"Acme"))
    )
    blob_offset = (0x80 + toc_len + 15) // 16 * 16
    records = b""
    for n, (title_id, kind, ver) in enumerate(packages):
        has_meta = n == 0 or kind == 0
        records += struct.pack(
            "<QIIIIBBHIQI20s",
            title_id,
            0,
            0xFFFFFFFF,
            0xFFFFFFFF,
            ver,
            kind,
            0,
            0,
            0,
            blob_offset if has_meta else 0,
            len(blob) if has_meta else 0,
            b"",
        )
    toc = struct.pack("<4sIQQQQQ", b"TOC\x01", len(packages), 0, 0, 0, 0, 0) + records
    file_size = blob_offset + len(blob)
    head = struct.pack(
        "<4sHHQQ32sQQII16s32s",
        b"NUP\x01",
        0x80,
        1,
        0x80,
        len(toc),
        hashlib.sha256(toc).digest(),
        blob_offset,
        file_size,
        len(packages),
        flags,
        b"\0" * 16,
        b"\0" * 32,
    )
    return head + toc + b"\0" * (blob_offset - 0x80 - len(toc)) + blob


def test_a_switch_2_game_is_read_from_its_header(tmp_path: Path) -> None:
    file = tmp_path / "g.nup"
    file.write_bytes(make_nup([(0x0400AAAA00000000, 0, 0x10000), (0x0400AAAA00003001, 2, 0)]))
    info = read_nup(file)
    assert (info.title_id, info.name, info.display_version, info.publisher) == (
        "0400AAAA00000000",
        "Test Game",
        "1.0.0",
        "Acme",
    )
    assert [p.kind for p in info.packages] == ["base", "addon"] and info.switch2


def test_a_switch_1_game_is_told_apart(tmp_path: Path) -> None:
    file = tmp_path / "g.nup"
    file.write_bytes(make_nup([(0x0100AAAA00000000, 0, 0)]))
    assert not read_nup(file).switch2


def test_an_update_only_dump_uses_the_first_package(tmp_path: Path) -> None:
    file = tmp_path / "g.nup"
    file.write_bytes(make_nup([(0x0100AAAA00000800, 1, 65536)]))
    info = read_nup(file)
    assert info.packages[0].kind == "update" and info.name == "Test Game"


@pytest.mark.parametrize("damage", ["magic", "toc", "flags", "truncated", "empty"])
def test_a_broken_file_is_refused(tmp_path: Path, damage: str) -> None:
    data = bytearray(make_nup([(0x0100AAAA00000000, 0, 0)]))
    if damage == "magic":
        data[0] = ord("X")
    elif damage == "toc":
        data[0x80 + 0x30] ^= 1  # the table of contents no longer matches its hash
    elif damage == "flags":
        data = bytearray(make_nup([(0x0100AAAA00000000, 0, 0)], flags=1))
    elif damage == "truncated":
        data = data[:-5]
    else:
        data = bytearray()
    file = tmp_path / "g.nup"
    file.write_bytes(bytes(data))
    with pytest.raises(NupError):
        read_nup(file)


def test_a_huge_table_of_contents_is_not_read(tmp_path: Path) -> None:
    data = bytearray(make_nup([(0x0100AAAA00000000, 0, 0)]))
    struct.pack_into("<Q", data, 0x10, MAX_TOC + 1)
    file = tmp_path / "g.nup"
    file.write_bytes(bytes(data))
    with pytest.raises(NupError):
        read_nup(file)


def test_a_file_of_too_many_packages_is_refused(tmp_path: Path) -> None:
    file = tmp_path / "g.nup"
    file.write_bytes(make_nup([(0x0100AAAA00000000, 0, 0)] + [(0x0100AAAA00001001, 2, 0)] * MAX_PACKAGES))
    with pytest.raises(NupError):
        read_nup(file)


def test_the_scan_lists_nups_and_keeps_the_valid_ones(tmp_path: Path) -> None:
    (tmp_path / "Game [0100AAAA00000000][v0].nsp").write_bytes(b"x")
    (tmp_path / "Other.NUP").write_bytes(make_nup([(0x0400AAAA00000000, 0, 0)]))
    nups: list[tuple[str, int, int]] = []
    found = [e.path for e in scan_packages(tmp_path, None, nups)]
    assert found == ["Game [0100AAAA00000000][v0].nsp", "Other.NUP"]
    assert [n[0] for n in nups] == ["Other.NUP"]


def test_the_identity_of_a_nup_comes_from_the_file(tmp_path: Path) -> None:
    from lantern_bridge.rows import identify_row

    path = tmp_path / "whatever.nup"
    path.write_bytes(
        make_nup([(0x0100AAAA00000800, 1, 0x20000), (0x0100AAAA00000000, 0, 0x10000), (0x0100AAAA00001001, 2, 0)])
    )
    stat = path.stat()
    found = identify_row(tmp_path, "whatever.nup", stat.st_size, stat.st_mtime_ns)
    assert found is not None
    assert (found.format, found.type, found.app_id, found.title_id, found.version_code) == (
        "nup",
        "base",
        "0100AAAA00000000",
        "0100AAAA00000000",
        0x10000,
    )
    assert found.requires == ("sd-launcher",) and found.name == "Test Game"
    assert found.includes == (("0100AAAA00000800", 0x20000), ("0100AAAA00001001", 0))
    assert identify_row(None, "whatever.nup", stat.st_size, stat.st_mtime_ns) is None  # no folder to read it from


def test_an_addon_alone_is_a_dlc_and_includes_are_capped(tmp_path: Path) -> None:
    from lantern_bridge.nup import INCLUDES_MAX
    from lantern_bridge.rows import identify_row

    path = tmp_path / "a.nup"
    path.write_bytes(make_nup([(0x0100AAAA00002001, 2, 0)]))
    stat = path.stat()
    dlc = identify_row(tmp_path, "a.nup", stat.st_size, stat.st_mtime_ns)
    assert dlc is not None and (dlc.type, dlc.app_id, dlc.title_id) == ("dlc", "0100AAAA00002001", "0100AAAA00001000")
    many = tmp_path / "m.nup"
    many.write_bytes(
        make_nup([(0x0100AAAA00000000, 0, 0)] + [(0x0100AAAA00001001 + 0x1000 * n, 2, 0) for n in range(20)])
    )
    stat = many.stat()
    found = identify_row(tmp_path, "m.nup", stat.st_size, stat.st_mtime_ns)
    assert found is not None and len(found.includes) == INCLUDES_MAX


def _split(path: Path, data: bytes, cut: int) -> list[Path]:
    """Write `data` as `path.001`, `path.002`… of `cut` bytes at most."""
    parts = []
    for n, at in enumerate(range(0, len(data), cut), 1):
        part = path.with_name(f"{path.name}.{n:03d}")
        part.write_bytes(data[at : at + cut])
        parts.append(part)
    return parts


def test_a_split_nup_is_one_file_of_the_library(tmp_path: Path) -> None:
    from lantern_bridge.nup import part_files, read_parts, sha256_of, stat_of
    from lantern_bridge.rows import identify_row

    data = make_nup([(0x0400AAAA00000000, 0, 0x10000)])
    # The header says the file's size: the NUP is complete only when all the parts are there.
    whole = tmp_path / "whole.nup"
    whole.write_bytes(data)
    parts = _split(tmp_path / "Game.nup", data, 100)
    assert len(parts) > 2 and [p.name for p in part_files(parts[0])] == [p.name for p in parts]
    assert stat_of(parts[0])[0] == len(data)
    assert sha256_of(parts[0]) == hashlib.sha256(data).hexdigest() == sha256_of(whole)
    assert read_nup(parts[0]).title_id == "0400AAAA00000000"
    assert b"".join(read_parts(parts, 95, 210)) == data[95:305]
    assert b"".join(read_parts(parts, len(data) - 5, 99)) == data[-5:]
    found = list(scan_packages(tmp_path))
    split = next(e for e in found if e.path == "Game.nup.001")
    assert split.size == len(data)
    assert [e.path for e in found if e.path.startswith("Game.nup.0") and e.path != "Game.nup.001"] == []
    identity = identify_row(tmp_path, "Game.nup.001", split.size, split.mtime_ns)
    assert identity is not None and identity.format == "nup"


def test_a_split_nup_with_a_missing_part_waits(tmp_path: Path) -> None:
    from lantern_bridge.rows import identify_row

    data = make_nup([(0x0100AAAA00000000, 0, 0)])
    parts = _split(tmp_path / "Game.nup", data, 100)
    assert len(parts) > 2
    parts[-1].unlink()
    nups: list[tuple[str, int, int]] = []
    assert [e.path for e in scan_packages(tmp_path, None, nups)] == []
    assert [n[0] for n in nups] == ["Game.nup.001"]
    assert identify_row(tmp_path, "Game.nup.001", 0, 0) is None
