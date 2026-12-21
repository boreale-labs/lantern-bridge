"""Packages cut in parts: read as one file, in the library as in the index."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lantern_bridge.app import make_app
from lantern_bridge.hashing import scan_packages
from lantern_bridge.identify import identify
from lantern_bridge.split import classify, logical, parts_of, read_range, sha256_of, stat_of
from test_app import _config

NAME = "Frost Garden [0100ABCD00010000][v0]"
WHOLE = b"0123456789abcdefghij"  # 20 bytes, cut at 8: 8 + 8 + 4


def _cut(folder: Path, names: list[str], data: bytes = WHOLE, size: int = 8) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, at in zip(names, range(0, len(data), size), strict=False):
        (folder / name).write_bytes(data[at : at + size])


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (f"{NAME}.nsp.00", (f"{NAME}.nsp", 0)),
        (f"a/{NAME}.XCI.07", (f"a/{NAME}.XCI", 7)),
        (f"{NAME}.xc1", (f"{NAME}.xci", 1)),
        (f"{NAME}.ns0", (f"{NAME}.nsp", 0)),
        (f"{NAME}.nsp/02", (f"{NAME}.nsp", 2)),
        (f"{NAME}.nsp", None),
        ("notes.txt.00", None),
        ("games/00", None),
        (f"{NAME}.nup.001", None),
    ],
)
def test_which_paths_are_parts(path: str, expected: tuple[str, int] | None) -> None:
    assert classify(path) == expected


def test_a_cut_package_is_named_as_the_whole() -> None:
    assert logical(f"x/{NAME}.nsp.01") == f"x/{NAME}.nsp"
    for path in (f"{NAME}.nsp.00", f"{NAME}.xc0", f"{NAME}.nsp/00"):
        who = identify(path)
        assert who is not None and (who.title_id, who.name) == ("0100ABCD00010000", "Frost Garden")
    assert (identify(f"{NAME}.xc0") or identify("")).format == "xci"  # type: ignore[union-attr]


def test_parts_are_read_end_to_end(tmp_path: Path) -> None:
    _cut(tmp_path, [f"{NAME}.nsp.00", f"{NAME}.nsp.01", f"{NAME}.nsp.02"])
    parts = parts_of(tmp_path, f"{NAME}.nsp.00")
    assert parts is not None and [p.size for p in parts] == [8, 8, 4]
    assert stat_of(tmp_path, f"{NAME}.nsp.00")[0] == 20
    assert sha256_of(tmp_path, f"{NAME}.nsp.00") == hashlib.sha256(WHOLE).hexdigest()
    for first, length in ((0, 20), (5, 6), (8, 8), (15, 5), (19, 1), (3, 100)):
        assert b"".join(read_range(tmp_path, parts, first, length)) == WHOLE[first : first + length]


def test_a_set_with_a_gap_is_not_a_package(tmp_path: Path) -> None:
    _cut(tmp_path, [f"{NAME}.nsp.00", f"{NAME}.nsp.02", f"{NAME}.nsp.03"])
    assert parts_of(tmp_path, f"{NAME}.nsp.00") is None
    ignored: list[tuple[str, int]] = []
    assert list(scan_packages(tmp_path, ignored)) == []
    assert ignored and ignored[0][1] == 20


def test_the_scan_lists_a_set_once_with_the_total(tmp_path: Path) -> None:
    _cut(tmp_path, [f"{NAME}.nsp.00", f"{NAME}.nsp.01", f"{NAME}.nsp.02"])
    _cut(tmp_path / "dir" / "Moss [0100ABCD00020000][v0].nsp", ["00", "01", "02"])
    (tmp_path / "Zebra [0100BBBB00000000][v0].nsp").write_bytes(b"zebra")
    rows = {e.path: e for e in scan_packages(tmp_path)}
    assert sorted(rows) == [
        f"{NAME}.nsp.00",
        "Zebra [0100BBBB00000000][v0].nsp",
        "dir/Moss [0100ABCD00020000][v0].nsp/00",
    ]
    assert rows[f"{NAME}.nsp.00"].size == 20 and rows["dir/Moss [0100ABCD00020000][v0].nsp/00"].size == 20


def test_a_cut_package_is_listed_and_served_as_one_file(tmp_path: Path) -> None:
    root = tmp_path / "games"
    _cut(root, [f"{NAME}.nsp.00", f"{NAME}.nsp.01", f"{NAME}.nsp.02"])
    other = WHOLE[::-1]  # the same bytes under two names are one app: this one differs
    _cut(root / "Moss [0100ABCD00020000][v0].xci", ["00", "01", "02"], other)
    app = make_app(_config(root), tmp_path / "state", run=False)
    with TestClient(app) as client:
        assert app.state.runtime.cycle() == 2
        items = client.get("/api/lantern/v1/apps?platform=switch").json()["items"]
        assert sorted(i["name"] for i in items) == ["Frost Garden", "Moss"]
        assert {i["format"] for i in items} == {"nsp", "xci"}
        for item in items:
            data = WHOLE if item["name"] == "Frost Garden" else other
            assert item["size"] == 20 and item["sha256"] == hashlib.sha256(data).hexdigest()
            assert client.get(item["file"]).content == data
            part = client.get(item["file"], headers={"Range": "bytes=6-17"})
            assert part.status_code == 206 and part.content == data[6:18]


def test_a_part_that_goes_away_removes_the_package(tmp_path: Path) -> None:
    root = tmp_path / "games"
    _cut(root, [f"{NAME}.nsp.00", f"{NAME}.nsp.01", f"{NAME}.nsp.02"])
    app = make_app(_config(root), tmp_path / "state", run=False)
    with TestClient(app) as client:
        app.state.runtime.cycle()
        assert len(client.get("/api/lantern/v1/apps?platform=switch").json()["items"]) == 1
        (root / f"{NAME}.nsp.01").unlink()
        app.state.runtime.cycle()
        assert client.get("/api/lantern/v1/apps?platform=switch").json()["items"] == []
