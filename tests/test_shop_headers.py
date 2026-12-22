# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The files of a shop whose name says no title id: what their header says, what it takes to read it, and every case
where the bridge must not guess. The packages are made up."""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from lantern.server import MemoryLibrary
from lantern.uid import new_uid

from fake_romm import TOKEN, FakeRomm
from lantern_bridge import package as pkg
from lantern_bridge import package_facts, runtime, shop_headers
from lantern_bridge.app import make_app
from lantern_bridge.config import Config, RommSource, TinfoilSource, load, save
from lantern_bridge.runtime import Runtime
from lantern_bridge.shop_headers import MAX_BYTES, MAX_READS, ShopFile
from lantern_bridge.sources.romm import Romm
from lantern_bridge.sources.tinfoil import Shop, UpstreamError
from test_admin import _admin, _csrf
from test_package import NCA, cartridge, hfs0, pfs0, ticket
from test_package_identity import ncz

BASE = "http://romm.test/"
GAME, UPDATE, OTHER = "0100ABCD00010000", "0100ABCD00010800", "0100ABCD00020000"
NAMELESS = "roms/switch/Frost Garden.nsp"
META = ("fedcba9876543210fedcba9876543210.cnmt.nca", NCA)
BODY = ("0123456789abcdef0123456789abcdef.nca", NCA)


def tik(app_id: str, *, name: str | None = None, middle: bytes = b"\0" * 7) -> tuple[str, bytes]:
    rights = bytes.fromhex(app_id) + middle + b"\x05"
    return (name or rights.hex()) + ".tik", ticket(rights)


def xml(app_id: str, kind: str = "Application", version: int = 0) -> tuple[str, bytes]:
    text = f"<ContentMeta><Type>{kind}</Type><Id>0x{app_id.lower()}</Id><Version>{version}</Version></ContentMeta>"
    return f"{app_id.lower()}.cnmt.xml", text.encode()


def _tinfoil(files: dict[str, bytes], *, ranges: bool = True) -> tuple[Shop, list[str]]:
    """A Tinfoil shop of these files, and the ranges it was asked for."""
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        name = request.url.path.lstrip("/")
        if not name:
            return httpx.Response(200, json={"files": [{"url": f"/{n}", "size": len(d)} for n, d in files.items()]})
        wanted, data = request.headers.get("range"), files[name]
        if wanted is None or not ranges:
            return httpx.Response(200, content=data)
        asked.append(wanted)
        first, last = (int(n) for n in wanted.removeprefix("bytes=").split("-"))
        headers = {"content-range": f"bytes {first}-{last}/{len(data)}"}
        return httpx.Response(206, content=data[first : last + 1], headers=headers)

    return Shop("http://shop.test/", client=httpx.Client(transport=httpx.MockTransport(handler))), asked


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> package_facts.Store:
    made = package_facts.Store(tmp_path / "packages.sqlite3")
    monkeypatch.setattr(package_facts, "STORE", made)
    return made


def _read(data: bytes, name: str = "Frost Garden.nsp") -> tuple[str | None, str, list[str]]:
    """The id found, else why there is none, and the ranges asked for."""
    shop, asked = _tinfoil({name: data})
    found = shop_headers.read("s", shop, name, len(data), 0)
    assert shop_headers.identity_of("s", name, len(data), 0) == found  # the kept answer is the one just given
    return found.app_id if found else None, shop_headers.why("s", name, len(data), 0), asked


# What is known.


def test_a_ticket_or_an_xml_names_the_game_in_a_few_small_reads(store: package_facts.Store) -> None:
    big = ("0" * 32 + ".nca", b"\xee" * 300_000)
    by_ticket, _, asked = _read(pfs0([big, META, tik(GAME)]))
    assert by_ticket == GAME and len(asked) == 4
    assert sum(int(b) - int(a) + 1 for a, b in (r[6:].split("-") for r in asked)) < 500
    by_xml, _, asked = _read(pfs0([big, META, xml(GAME)]))
    assert by_xml == GAME and len(asked) == 3


def test_an_update_is_known_with_its_version_only(store: package_facts.Store) -> None:
    alone = pfs0([BODY, META, tik(UPDATE)])
    assert _read(alone)[:2] == (None, "version")
    assert _read(alone, "Frost Garden [v65536].nsp")[0] == UPDATE
    stated = pfs0([BODY, META, tik(UPDATE), xml(UPDATE, "Patch", 131072)])
    assert _read(stated)[0] == UPDATE
    found = shop_headers.identity_of("s", "Frost Garden.nsp", len(stated), 0)
    assert found is not None and (found.version_code, found.title_id, found.type) == (131072, GAME, "update")


def test_the_encrypted_parts_are_never_asked_for(store: package_facts.Store) -> None:
    files = [("0" * 32 + ".ncz", ncz([(0x4000, 5000)])), BODY, META, tik(GAME)]
    data = pfs0(files)
    found, _, asked = _read(data, "Frost Garden.nsz")
    assert found == GAME
    closed = [(e.offset, e.offset + e.size) for e in pkg.inspect(_Bytes(data)).entries if e.encrypted]
    ticket_at = next(e.offset for e in pkg.inspect(_Bytes(data)).entries if e.kind == "tik") + 0x140
    closed.append((ticket_at + 0x40, ticket_at + 0x140))
    for first, last in ((int(a), int(b)) for a, b in (r[6:].split("-") for r in asked)):
        assert all(last < start or first >= end for start, end in closed)


class _Bytes:
    def __init__(self, data: bytes) -> None:
        self.data, self.size = data, len(data)

    def read_at(self, offset: int, length: int) -> bytes:
        return self.data[offset : offset + length]


# What is not, and must not be guessed.


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (pfs0([BODY, META]), "silent"),  # a NSP whose ticket was removed
        (cartridge([("update", [META]), ("secure", [BODY, META])]), "silent"),  # a cartridge as it was dumped
        (pfs0([BODY, META, tik(GAME), tik(OTHER)]), "several"),
        (pfs0([BODY, META, ("1" * 32 + ".cnmt.nca", NCA), tik(UPDATE)]), "several"),  # a game and its update
        (pfs0([BODY, META, tik(GAME), xml(OTHER)]), "several"),  # two proofs that disagree
        (pfs0([BODY, tik(GAME)]), "odd"),  # nothing a console could install
        (pfs0([BODY, META, tik(GAME, name="0" * 32)]), "odd"),  # a ticket under another's name
        (pfs0([BODY, META, tik(GAME, middle=b"\1" * 7)]), "odd"),
        (pfs0([BODY, META, tik("DEADBEEF00010000")]), "odd"),
        (pfs0([BODY, META, xml(GAME, "Patch", 65536)]), "odd"),  # the id of a game, the type of an update
        (pfs0([BODY, META, tik(GAME), ("9" * 32 + ".nca", NCA)])[:-20], "odd"),  # cut short
        (b"not a package at all" * 40, "odd"),
        (pfs0([BODY, META])[:12], "odd"),
        (hfs0([]), "silent"),
    ],
)
def test_a_doubtful_file_is_left_out_with_the_reason(store: package_facts.Store, data: bytes, reason: str) -> None:
    assert _read(data)[:2] == (None, reason)


def test_a_header_that_asks_for_too_much_is_dropped(store: package_facts.Store) -> None:
    many = pfs0([META, *(tik(f"0100ABCD{n:04X}0000") for n in range(1, 60))])
    found, reason, asked = _read(many)
    assert found is None and reason == "several" and len(asked) == MAX_READS
    shop, _ = _tinfoil({"a.nsp": many})
    with pytest.raises(pkg.PackageError, match="more reads"):
        ShopFile(shop, "a.nsp", MAX_BYTES * 2).read_at(0, MAX_BYTES + 1)


def test_a_failed_read_is_not_an_answer(store: package_facts.Store) -> None:
    data = pfs0([BODY, META, tik(GAME)])
    shop, _ = _tinfoil({"a.nsp": data}, ranges=False)  # the start can be had, no other part
    with pytest.raises(UpstreamError):
        shop_headers.read("s", shop, "a.nsp", len(data), 0)
    assert shop_headers.why("s", "a.nsp", len(data), 0) == "unread"

    def shifted(_: httpx.Request) -> httpx.Response:
        return httpx.Response(206, content=data[8:24], headers={"content-range": f"bytes 8-23/{len(data)}"})

    wrong = Shop("http://shop.test/", client=httpx.Client(transport=httpx.MockTransport(shifted)))
    with pytest.raises(UpstreamError, match="another part"):
        shop_headers.read("s", wrong, "a.nsp", len(data), 0)


# In the bridge.


def _bridge(tmp_path: Path, fake: FakeRomm) -> Runtime:
    config = Config(uid=new_uid(), sources=[RommSource("romm", BASE, token_env="ROMM_TOKEN")], atlas=False)
    made = Runtime(config, tmp_path / "state", MemoryLibrary())
    known = made.shops["romm"].known
    made.shops["romm"] = Romm(BASE, token=TOKEN, client=fake.client())
    made.shops["romm"].known = known
    return made


def _pass(bridge: Runtime) -> None:
    bridge._shop_scanned.clear()
    bridge.cycle()


def _headers(fake: FakeRomm) -> int:
    return sum("range" in r.headers for r in fake.requests)


def test_a_nameless_file_of_a_romm_joins_the_library_with_its_sheet(tmp_path: Path) -> None:
    fake = FakeRomm({NAMELESS: pfs0([BODY, META, tik(GAME)]), "roms/switch/Dump.xci": cartridge([("secure", [META])])})
    fake.said[NAMELESS] = {"name": "Frost Garden: Winter Edition", "is_identified": True}
    bridge = _bridge(tmp_path, fake)
    _pass(bridge)
    assert {(x.path, x.why) for x in bridge.stats.left_out["romm"]} == {
        (NAMELESS, "unread"),
        ("roms/switch/Dump.xci", "unread"),
    }
    assert bridge.read_headers("romm") == 1
    _pass(bridge)
    assert [(x.path, x.why) for x in bridge.stats.left_out["romm"]] == [("roms/switch/Dump.xci", "silent")]
    while bridge.hash_remote("romm"):
        pass
    bridge.cycle()
    title = bridge.projection.title(GAME)
    assert title is not None and title.name == "Frost Garden: Winter Edition"

    asked = _headers(fake)
    again = _bridge(tmp_path, fake)  # the bridge starts again: what was read is kept
    _pass(again)
    assert again.projection.served() == (1, 1) and again.read_headers("romm") == 0 and _headers(fake) == asked

    fake.files[NAMELESS] = pfs0([META, tik(OTHER)])  # replaced
    _pass(again)
    assert again.projection.served() == (0, 0)  # another file until its own header is read
    assert again.read_headers("romm") == 1
    assert shop_headers.identity_of("romm", NAMELESS, 1, 0) is None
    _pass(again)
    assert [r.path for r in again.index.rows()] == [NAMELESS]

    fake.files = {}
    _pass(again)
    assert package_facts.STORE is not None and package_facts.STORE.names("shop:romm/") == []


def test_what_a_header_says_shows_soon_after(tmp_path: Path) -> None:
    fake = FakeRomm({NAMELESS: pfs0([BODY, META, tik(GAME)])})
    bridge = _bridge(tmp_path, fake)
    _pass(bridge)
    assert bridge._idle() == runtime.IDLE
    bridge.read_headers("romm")
    bridge.cycle()  # too soon after the last list to ask for it again
    assert bridge._idle() == runtime.CHANGED_EVERY
    bridge.stats.sources["romm"].failures = 1  # a shop that stopped answering keeps its own pace
    assert bridge._idle() == runtime.IDLE


def test_hashing_again_reads_the_header_again(tmp_path: Path) -> None:
    fake = FakeRomm({NAMELESS: pfs0([BODY, META, tik(GAME)])})
    bridge = _bridge(tmp_path, fake)
    _pass(bridge)
    bridge.read_headers("romm")
    _pass(bridge)
    bridge.rehash([("romm", NAMELESS)])
    _pass(bridge)
    assert bridge.stats.left_out["romm"][0].why == "unread" and bridge.read_headers("romm") == 1


def test_a_failing_shop_is_left_alone_and_holds_nobody_back(tmp_path: Path) -> None:
    good, bad = pfs0([BODY, META, tik(GAME)]), {f"Game {n}.nsp": b"x" * 500 for n in range(9)}
    config = Config(
        uid=new_uid(),
        sources=[TinfoilSource("slow", "http://slow.test/"), TinfoilSource("quick", "http://shop.test/")],
        atlas=False,
    )
    bridge = Runtime(config, tmp_path / "state", MemoryLibrary())
    tries, stuck = [], threading.Event()

    def slow(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, json={"files": [{"url": f"/{n}", "size": 500} for n in bad]})
        tries.append(request)
        stuck.wait(20)
        return httpx.Response(503)

    for source, shop in (
        ("slow", Shop("http://slow.test/", client=httpx.Client(transport=httpx.MockTransport(slow)))),
        ("quick", _tinfoil({"Frost.nsp": good})[0]),
    ):
        shop.known = bridge.shops[source].known
        bridge.shops[source] = shop
    _pass(bridge)
    thread = threading.Thread(target=bridge.read_headers, args=("slow",), daemon=True)
    thread.start()
    assert bridge.read_headers("quick") == 1  # while the other one keeps its reader waiting
    _pass(bridge)
    assert thread.is_alive() and [r.path for r in bridge.index.rows("quick")] == ["Frost.nsp#Frost.nsp"]
    stuck.set()
    thread.join(10)
    assert len(tries) == runtime.HEADERS_FAILURES
    _pass(bridge)
    assert len(bridge._unread["slow"]) == len(bad) - len(tries)  # those that failed wait their turn


def test_reading_headers_stops_after_a_while(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeRomm({f"roms/switch/Game {n}.nsp": pfs0([META, tik(f"0100ABCD000{n}0000")]) for n in range(1, 6)})
    bridge = _bridge(tmp_path, fake)
    _pass(bridge)
    clock = iter(range(0, 10_000, 25))
    monkeypatch.setattr(time, "monotonic", lambda: float(next(clock)))
    bridge.read_headers("romm")
    assert 0 < len(bridge._unread["romm"]) < 5


# The page.


def _pages(tmp_path: Path) -> TestClient:
    path = tmp_path / "c.toml"
    config = Config(uid=new_uid(), sources=[RommSource("romm", BASE, token_env="ROMM_TOKEN")])
    save(path, config)
    return _admin(
        TestClient(
            make_app(config, tmp_path / "state", run=False, config_path=path),
            client=("127.0.0.1", 50000),
            follow_redirects=False,
        )
    )


def test_a_romm_can_be_turned_to_its_sheets_only_and_back(tmp_path: Path) -> None:
    client = _pages(tmp_path)
    for take, files, offered in (
        ("0", False, "Take the games too"),
        ("1", True, "Take only the sheets and the covers"),
    ):
        page = client.get("/admin/sources").text
        done = client.post(
            "/admin/config/sources/romm/files", data={"csrf": _csrf(page), "take": take, "back": "sources"}
        )
        assert done.status_code == 303
        source = load(tmp_path / "c.toml").sources[0]
        assert isinstance(source, RommSource) and source.files is files
        assert offered in re.sub(r"\s+", " ", client.get("/admin/sources").text)
