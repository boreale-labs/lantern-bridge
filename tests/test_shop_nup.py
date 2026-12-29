# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The NUP files of a shop: read with range requests, then served, described and refused as those of a folder. The
files are made up."""

from __future__ import annotations

import hashlib
import struct
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from lantern.server import MemoryLibrary
from lantern.uid import new_uid

from fake_romm import FakeRomm
from lantern_bridge import package_facts, shop_headers
from lantern_bridge.config import Config, FolderSource
from lantern_bridge.nup import MAX_META, MAX_READ, MAX_TOC, NupInfo
from lantern_bridge.runtime import Runtime
from lantern_bridge.sources.tinfoil import UpstreamError
from test_nup import make_nup
from test_shop_headers import _bridge, _headers, _pages, _pass, _tinfoil

BASE_ID, UPDATE_ID, ADDON_ID = 0x0400ABCD00010000, 0x0400ABCD00010800, 0x0400ABCD00011001
GAME = make_nup(
    [(BASE_ID, 0, 0), (UPDATE_ID, 1, 0x20000), (ADDON_ID, 2, 0)], name="Frost Garden", version="1.2.0", update="1.4.0"
)
PATH = "roms/switch-2/Frost Garden/dump.nup"


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> package_facts.Store:
    made = package_facts.Store(tmp_path / "packages.sqlite3")
    monkeypatch.setattr(package_facts, "STORE", made)
    return made


def _served(bridge: Runtime) -> None:
    """Everything a bridge does on its own until the files of its RomM are in the library."""
    _pass(bridge)
    bridge.read_headers("romm")
    _pass(bridge)
    while bridge.hash_remote("romm"):
        pass
    bridge.cycle()


def test_a_nup_of_a_romm_is_the_same_app_as_in_a_folder(tmp_path: Path) -> None:
    folder = tmp_path / "games"
    folder.mkdir()
    (folder / "dump.nup").write_bytes(GAME)
    local = Runtime(
        Config(uid=new_uid(), sources=[FolderSource("disk", folder)], atlas=False), tmp_path / "a", MemoryLibrary()
    )
    local.cycle()
    remote = _bridge(tmp_path, FakeRomm({PATH: GAME}))
    _served(remote)

    [mine], [theirs] = local.projection.library.apps(), remote.projection.library.apps()
    assert theirs.sha256 == hashlib.sha256(GAME).hexdigest()
    assert replace(theirs, added=mine.added, file=mine.file) == mine  # the address is drawn at random
    assert (theirs.format, theirs.requires, theirs.title_id) == ("nup", ["sd-launcher"], f"{BASE_ID:016X}")
    assert theirs.version_name == "1.4.0" and len(theirs.includes or ()) == 2
    assert remote.stats.nups["romm"] == [(PATH, len(GAME), local.stats.nups["disk"][0][2])]
    assert remote.stats.left_out["romm"] == []


def test_the_name_of_a_nup_never_counts(tmp_path: Path) -> None:
    path = "roms/switch/Another Game [0100ABCD00990000][v0].nup"
    bridge = _bridge(tmp_path, FakeRomm({path: GAME}))
    _pass(bridge)
    assert [(x.path, x.why) for x in bridge.stats.left_out["romm"]] == [(path, "unread")]
    assert bridge.stats.nups["romm"] == [] and list(bridge.index.rows()) == []
    _served(bridge)
    assert bridge.projection.title(f"{BASE_ID:016X}") is not None and bridge.projection.served() == (1, 1)


def test_the_sheet_romm_has_goes_to_the_nup(tmp_path: Path) -> None:
    fake = FakeRomm({PATH: GAME})
    fake.said["roms/switch-2/Frost Garden"] = {"name": "Frost Garden: Winter Edition", "is_identified": True}
    bridge = _bridge(tmp_path, fake)
    _served(bridge)
    title = bridge.projection.title(f"{BASE_ID:016X}")
    assert title is not None and title.name == "Frost Garden: Winter Edition"


def test_what_a_nup_says_is_kept_until_it_changes(tmp_path: Path) -> None:
    fake = FakeRomm({PATH: GAME})
    _served(_bridge(tmp_path, fake))
    asked = _headers(fake)
    again = _bridge(tmp_path, fake)
    _pass(again)
    assert again.projection.served() == (1, 1) and again.read_headers("romm") == 0 and _headers(fake) == asked
    fake.files[PATH] = GAME[:-1]  # replaced by an unfinished copy
    _served(again)
    assert again.projection.served() == (0, 0)
    assert [(x.why, x.detail) for x in again.stats.left_out["romm"]] == [("nup", "sizes do not match the file")]


def test_the_nups_a_romm_cannot_give_are_listed_with_the_reason(tmp_path: Path) -> None:
    broken = bytearray(GAME)
    broken[0x80 + 0x30] ^= 1
    fake = FakeRomm(
        {
            "roms/switch/a.nup": bytes(broken),
            "roms/switch/b.NUP": b"not one" * 50,
            "roms/switch/c/c.nup.001": GAME[:200],
            "roms/switch/c/c.nup.002": GAME[200:],
            "roms/switch/d.nup": GAME,
        }
    )
    fake.missing.add("roms/switch/d.nup")
    bridge = _bridge(tmp_path, fake)
    _served(bridge)
    assert sorted((x.path, x.size, x.why, x.detail) for x in bridge.stats.left_out["romm"]) == [
        ("roms/switch/a.nup", len(GAME), "nup", "table of contents does not match its hash"),
        ("roms/switch/b.NUP", 350, "nup", "not a NUP (version 1) file"),
        ("roms/switch/c/c.nup", len(GAME), "parts", ""),
        ("roms/switch/d.nup", len(GAME), "missing", ""),
    ]
    assert [(path, says) for path, _, says in bridge.stats.nups["romm"]] == [
        ("roms/switch/a.nup", "table of contents does not match its hash"),
        ("roms/switch/b.NUP", "not a NUP (version 1) file"),
    ]
    assert list(bridge.index.rows()) == []


def test_only_the_header_is_asked_for(store: package_facts.Store) -> None:
    big = bytearray(GAME + b"\0" * 1_000_000)
    struct.pack_into("<Q", big, 0x40, len(big))  # the size the superblock says
    shop, asked = _tinfoil({"g.nup": bytes(big)})
    found = shop_headers.read("s", shop, "g.nup#g.nup", len(big), 0)
    assert found is not None and found.name == "Frost Garden"
    assert len(asked) == 4 and sum(int(b) - int(a) + 1 for a, b in (r[6:].split("-") for r in asked)) < 1000


def test_a_nup_that_says_its_table_is_huge_is_not_followed(store: package_facts.Store) -> None:
    hostile = bytearray(GAME)
    struct.pack_into("<Q", hostile, 0x10, MAX_TOC + 1)
    shop, asked = _tinfoil({"g.nup": bytes(hostile)})
    assert shop_headers.read("s", shop, "g.nup", len(hostile), 0) is None and len(asked) == 1
    assert MAX_TOC + 2 * MAX_META < MAX_READ


def test_a_failed_read_of_a_nup_is_not_an_answer(store: package_facts.Store) -> None:
    shop, _ = _tinfoil({"g.nup": GAME}, ranges=False)  # the start can be had, no other part
    with pytest.raises(UpstreamError):
        shop_headers.read("s", shop, "g.nup", len(GAME), 0)
    assert shop_headers.why("s", "g.nup", len(GAME), 0) == "unread"
    assert shop_headers.nup_of("s", "g.nup", len(GAME), 0) is None


def test_a_tinfoil_shop_gives_its_nups_too(store: package_facts.Store) -> None:
    shop, _ = _tinfoil({"g.nup": GAME})
    assert list(shop.scan()) == [] and [e.path for e in shop.unnamed] == ["g.nup#g.nup"]


@pytest.mark.parametrize(
    "record",
    [{}, {"packages": []}, {"packages": [["x", "base", 0, False]]}, {"packages": [["01", "other", 0, False]]}],
)
def test_a_damaged_record_says_nothing(record: dict[str, object]) -> None:
    texts = {"name": "", "display_version": "", "publisher": ""}
    assert NupInfo.from_record({**texts, **record}) is None


def test_the_pages_say_what_each_nup_is(tmp_path: Path) -> None:
    fake = FakeRomm({PATH: GAME, "roms/switch/broken.nup": b"x" * 300})
    client: TestClient = _pages(tmp_path)
    bridge = client.app.state.runtime  # type: ignore[attr-defined]
    known = bridge.shops["romm"].known
    bridge.shops["romm"] = _bridge(tmp_path / "other", fake).shops["romm"]
    bridge.shops["romm"].known = known
    package_facts.STORE = package_facts.Store(tmp_path / "pages.sqlite3")
    _pass(bridge)
    assert client.get("/admin/library/ignored").text.count("Its header is about to be read") == 2
    _served(bridge)
    ignored = client.get("/admin/library/ignored").text
    assert "broken.nup" in ignored and "Not a valid NUP file: not a NUP (version 1) file" in ignored
    assert PATH not in ignored
    page = client.get("/admin/library/nup").text
    assert PATH in page and "Frost Garden" in page and "Switch 2" in page and "Not a valid NUP file" in page
