"""A package says who it is before its file name does: ticket and cnmt.xml, the size installed, the findings."""

from __future__ import annotations

import struct
from dataclasses import replace
from pathlib import Path

import pytest

from lantern_bridge import package as pkg
from lantern_bridge import package_facts as facts
from lantern_bridge.identify import build
from lantern_bridge.library import _min_system
from lantern_bridge.rows import identify_row
from test_package import NCA, TITLE, Memory, pfs0, rights, ticket

APP = "0100ABCD00010000"
XML = (
    b"<ContentMeta><Type>Application</Type><Id>0x0100abcd00010000</Id><Version>%d</Version>"
    b"<RequiredDownloadSystemVersion>0</RequiredDownloadSystemVersion></ContentMeta>"
)
TRAP = b"\xcc"


def ncz(sections: list[tuple[int, int]], payload: int = 100) -> bytes:
    """A NCZ: 0x4000 bytes of header, the magic, the count, then a record of 0x40 bytes per section whose key and
    counter (the last 32 bytes) are booby-trapped, then the compressed stream."""
    body = bytearray(TRAP * 0x4000)
    body += b"NCZSECTN" + struct.pack("<Q", len(sections))
    for offset, size in sections:
        body += struct.pack("<QQQQ", offset, size, 3, 0) + TRAP * 32
    return bytes(body) + b"\x11" * payload


def trapped_ranges(data: bytes, entry: pkg.Entry) -> list[tuple[int, int]]:
    """Where inside a NCZ the reader must never go: everything but the magic, the count and the offset and size of each
    section."""
    count = struct.unpack_from("<Q", data, entry.offset + 0x4008)[0]
    allowed = [(0x4000, 0x4010)] + [(0x4010 + n * 0x40, 0x4020 + n * 0x40) for n in range(count)]
    out, at = [], 0
    for start, end in allowed:
        if start > at:
            out.append((entry.offset + at, entry.offset + start))
        at = end
    out.append((entry.offset + at, entry.offset + entry.size))
    return out


def test_a_ncz_gives_its_installed_size_and_the_key_is_never_read() -> None:
    data = pfs0([("aa.ncz", ncz([(0x4000, 0x10000), (0x14000, 0x8000)])), ("bb.cnmt.nca", NCA)])
    source = Memory(data)
    package = pkg.inspect(source)
    assert package.kind == "nsz"
    assert package.installed_exact and package.installed_size == 0x1C000 + len(NCA)
    entry = package.find("aa.ncz")
    assert entry is not None
    for start, end in trapped_ranges(data, entry):
        for offset, length in source.reads:
            assert offset + length <= start or offset >= end, (offset, length, start, end)
    assert pkg._NCZ_HEADER == 0x4000


def test_a_ncz_that_cannot_be_read_is_estimated_and_said() -> None:
    data = pfs0([("aa.ncz", b"\x00" * 0x4100), ("bb.nca", NCA)])
    package = pkg.inspect(Memory(data))
    assert not package.installed_exact and package.installed_size == 0x4100 + len(NCA)
    assert any("cannot be read" in p for p in package.problems)


@pytest.mark.parametrize("count", [0, 65, 2**40])
def test_a_ncz_with_a_hostile_count_is_not_followed(count: int) -> None:
    head = bytearray(TRAP * 0x4000) + b"NCZSECTN" + struct.pack("<Q", count) + b"\x00" * 0x100
    package = pkg.inspect(Memory(pfs0([("aa.ncz", bytes(head))])))
    assert not package.installed_exact


def test_a_cartridge_only_installs_its_secure_partition() -> None:
    from test_package import cartridge

    data = cartridge([("update", [("up.nca", NCA * 5)]), ("secure", [("aa.nca", NCA), ("bb.cnmt.nca", NCA)])])
    assert pkg.inspect(Memory(data)).installed_size == 2 * len(NCA)


def write(tmp_path: Path, name: str, files: list[tuple[str, bytes]]) -> Path:
    path = tmp_path / name
    path.write_bytes(pfs0(files))
    return path


def identity(path: Path, *, hashed: bool = True):  # type: ignore[no-untyped-def]
    """What the library knows of the file; a named one is read when it is hashed (`hashed`), a nameless one at once."""
    stat = path.stat()
    if hashed:
        facts.facts_of(path.parent, path.name, stat.st_size, stat.st_mtime_ns, read_now=True)
    return identify_row(path.parent, path.name, stat.st_size, stat.st_mtime_ns)


@pytest.fixture(autouse=True)
def store(tmp_path: Path):  # type: ignore[no-untyped-def]
    facts.STORE = facts.Store(tmp_path / "packages.sqlite3")
    yield facts.STORE
    facts.STORE.close()
    facts.STORE = None


def test_a_file_without_an_id_in_its_name_is_known_by_its_ticket(tmp_path: Path) -> None:
    path = write(tmp_path, "my game.nsp", [("a.nca", NCA), ("t.tik", ticket(rights(15)))])
    found = identity(path)
    assert found is not None and found.app_id == APP and found.type == "base"
    assert found.confidence == "package" and found.name == "my game" and not found.problem


def test_the_xml_gives_the_version_and_a_name_that_agrees_is_sure(tmp_path: Path) -> None:
    path = write(tmp_path, "Game [0100ABCD00010000].nsp", [("a.cnmt.xml", XML % 131072), ("x.nca", NCA)])
    found = identity(path)
    assert found is not None and found.confidence == "sure" and found.version_code == 131072


def test_a_name_that_says_another_id_loses_to_the_package(tmp_path: Path) -> None:
    path = write(tmp_path, "Game [0100FFFF00010000][v1].nsp", [("a.cnmt.xml", XML % 1), ("x.nca", NCA)])
    found = identity(path)
    assert found is not None and found.app_id == APP and found.confidence == "conflict"
    assert "0100FFFF00010000" in found.problem and APP in found.problem


def test_a_name_with_another_version_is_a_conflict_too(tmp_path: Path) -> None:
    path = write(tmp_path, "Game [0100ABCD00010000][v65536].nsp", [("a.cnmt.xml", XML % 131072), ("x.nca", NCA)])
    found = identity(path)
    assert found is not None and found.version_code == 131072 and "65536" in found.problem


def test_a_plain_package_keeps_its_name_and_its_installed_size(tmp_path: Path) -> None:
    path = write(tmp_path, "Game [0100ABCD00010000][v0].nsp", [("a.nca", NCA), ("b.cnmt.nca", NCA)])
    before = identity(path, hashed=False)  # not read yet: the name alone
    assert before is not None and before.confidence == "name" and before.installed_size is None
    found = identity(path)
    assert found is not None and found.installed_size == 2 * len(NCA) and found.installed_exact


def test_a_file_that_is_not_a_package_stays_unidentified_and_is_not_read_again(tmp_path: Path) -> None:
    path = tmp_path / "broken.nsp"
    path.write_bytes(b"not a package at all, but long enough")
    assert identity(path) is None
    stat = path.stat()
    assert facts.STORE is not None and facts.STORE.get(str(path), stat.st_size, stat.st_mtime_ns) == (True, None)


def test_the_facts_are_kept_between_runs_and_a_changed_file_is_read_again(tmp_path: Path) -> None:
    path = write(tmp_path, "g [0100ABCD00010000].nsp", [("a.cnmt.xml", XML % 5), ("x.nca", NCA)])
    stat = path.stat()
    found = facts.facts_of(path.parent, path.name, stat.st_size, stat.st_mtime_ns, read_now=True)
    assert found is not None
    facts.STORE.close()  # type: ignore[union-attr]
    facts.STORE = facts.Store(tmp_path / "packages.sqlite3")
    known, again = facts.STORE.get(str(path), stat.st_size, stat.st_mtime_ns)
    assert known and again == found
    assert facts.STORE.get(str(path), stat.st_size + 1, stat.st_mtime_ns) == (False, None)


def test_a_newer_schema_is_read_as_absent_and_never_written_over(tmp_path: Path) -> None:
    import sqlite3

    file = tmp_path / "newer.sqlite3"
    db = sqlite3.connect(file)
    db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    db.execute("INSERT INTO meta VALUES ('schema', '9')")
    db.execute("CREATE TABLE facts (file TEXT PRIMARY KEY, size INTEGER, mtime_ns INTEGER, body TEXT)")
    db.execute("INSERT INTO facts VALUES ('/x', 1, 1, 'future')")
    db.commit()
    db.close()
    store = facts.Store(file)
    assert store.readonly and store.get("/x", 1, 1) == (False, None)
    store.put("/y", 2, 2, facts.Facts())
    store.close()
    db = sqlite3.connect(file)
    assert db.execute("SELECT file FROM facts").fetchall() == [("/x",)]
    assert db.execute("SELECT value FROM meta").fetchone() == ("9",)


def test_a_hostile_unknown_field_in_the_kept_facts_is_ignored() -> None:
    assert facts.Facts.load("{not json") is None
    assert facts.Facts.load('{"tickets": [], "xml": [], "installed_size": 3, "installed_exact": true, "future": 1}')


def test_two_tickets_that_do_not_include_the_name_leave_the_name(tmp_path: Path) -> None:
    other = TITLE[:6] + b"\x11\x11"
    files = [("a.nca", NCA), ("a.tik", ticket(rights(1))), ("b.tik", ticket(other + b"\x00" * 7 + b"\x01"))]
    path = write(tmp_path, "Game [0100ABCD00010000].nsp", files)
    found = identity(path)
    assert found is not None and found.app_id == APP  # one of the two tickets is the name's: sure, no conflict
    assert found.confidence in {"sure", "name"} and not found.problem


def test_the_findings_list_a_name_that_contradicts_its_package(tmp_path: Path) -> None:
    from test_admin import _admin, _client

    client = _admin(_client(tmp_path, sources=True))
    games = tmp_path / "games"
    write(games, "Wrong [0100FFFF00010000][v1].nsp", [("a.cnmt.xml", XML % 1), ("x.nca", NCA)])
    client.app.state.runtime.cycle(batch=30)  # type: ignore[attr-defined]
    catalog = client.app.state.runtime.browser.catalog()  # type: ignore[attr-defined]
    issues = [i for i in catalog.issues() if i.kind == "name_conflict"]
    assert len(issues) == 1 and issues[0].title_id == APP
    assert "The name says another file than the package" in client.get("/admin/library/checks").text


def test_a_file_hashed_before_its_facts_were_kept_is_read_at_a_later_pass(tmp_path: Path) -> None:
    from test_admin import _admin, _client

    client = _admin(_client(tmp_path, sources=True))
    games = tmp_path / "games"
    write(games, "Old [0100FFFF00010000][v1].nsp", [("a.cnmt.xml", XML % 1), ("x.nca", NCA)])
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    runtime.cycle(batch=30)
    assert facts.STORE is not None
    facts.STORE.forget([str(games / "Old [0100FFFF00010000][v1].nsp")])  # as a bridge from before this version
    runtime.cycle(batch=30, scan=False)
    runtime.browser.forget()
    assert [i.kind for i in runtime.browser.catalog().issues()] == ["name_conflict"]


NACP = (
    b"<Application><Title><Language>AmericanEnglish</Language><Name>Harbor &amp; Co</Name>"
    b"<Publisher>Fjord Works</Publisher></Title><Title><Language>French</Language><Name>Port</Name>"
    b"<Publisher/></Title><SupportedLanguage>AmericanEnglish</SupportedLanguage>"
    b"<SupportedLanguage>French</SupportedLanguage><SupportedLanguage>French</SupportedLanguage>"
    b"<DisplayVersion>1.3.0</DisplayVersion></Application>"
)
XML_SYSTEM = (
    b"<ContentMeta><Type>Application</Type><Id>0x0100abcd00010000</Id><Version>0</Version>"
    b"<RequiredDownloadSystemVersion>0</RequiredDownloadSystemVersion>"
    b"<RequiredSystemVersion>%d</RequiredSystemVersion></ContentMeta>"
)
SYSTEM_18_1_0 = (18 << 26) | (1 << 20)


def test_a_nacp_xml_gives_the_version_people_read(tmp_path: Path) -> None:
    path = write(tmp_path, "Game [0100ABCD00010000][v0].nsp", [("a.nacp.xml", NACP), ("x.nca", NCA)])
    found = identity(path)
    assert found is not None and found.version_name == "1.3.0"


def test_a_dlc_does_not_take_a_display_version(tmp_path: Path) -> None:
    path = write(tmp_path, "Add-on [0100ABCD00011001][v0].nsp", [("a.nacp.xml", NACP), ("x.nca", NCA)])
    found = identity(path)
    assert found is not None and found.type == "dlc" and found.version_name is None


def test_the_nacp_is_kept_and_read_back(tmp_path: Path) -> None:
    path = write(tmp_path, "Game [0100ABCD00010000][v0].nsp", [("a.nacp.xml", NACP), ("x.nca", NCA)])
    got = facts.read(path)
    assert got.nacp["display_version"] == "1.3.0" and got.nacp["languages"] == ["AmericanEnglish", "French"]
    assert got.nacp["titles"][0] == {"language": "AmericanEnglish", "name": "Harbor & Co", "publisher": "Fjord Works"}
    assert facts.Facts.load(got.dump()) == got


def test_a_record_kept_before_the_nacp_existed_reads_as_empty() -> None:
    old = '{"tickets":[],"xml":[],"installed_size":5,"installed_exact":true,"min_system":null,"problems":[]}'
    loaded = facts.Facts.load(old)
    assert loaded is not None and loaded.nacp == {}


@pytest.mark.parametrize(
    "hostile",
    [
        b"<DisplayVersion>" + b"9" * 5000 + b"</DisplayVersion>",
        b"<Title>" * 5000,
        b"<Title><Name>" + b"\x00\x07x" * 500 + b"</Name></Title>",
        b"<!DOCTYPE a [<!ENTITY x '" + b"y" * 100 + b"'>]><DisplayVersion>&x;&x;</DisplayVersion>",
        b"\xff\xfe<DisplayVersion>\xc3\x28</DisplayVersion>",
    ],
)
def test_a_hostile_nacp_gives_bounded_plain_text(hostile: bytes) -> None:
    found = pkg.nacp_facts(hostile)
    assert len(found.get("display_version", "")) <= 200  # type: ignore[arg-type]
    assert len(found.get("titles", [])) <= 16  # type: ignore[arg-type]
    for title in found.get("titles", []):  # type: ignore[attr-defined]
        assert title["name"].isprintable() and len(title["name"]) <= 200
    assert "&x;" not in str(found) or "y" * 100 not in str(found)  # an entity is never expanded


def test_the_system_version_is_read_from_its_number() -> None:
    assert pkg.system_version_name(SYSTEM_18_1_0) == "18.1.0"
    assert pkg.system_version_name((9 << 26) | (2 << 20) | (3 << 16) | 77) == "9.2.3"
    assert pkg.system_version_name(0) is None
    assert pkg.system_version_name(2**32) is None and pkg.system_version_name(-1) is None


def test_the_xml_states_the_system_version_exactly(tmp_path: Path) -> None:
    path = write(
        tmp_path, "Game [0100ABCD00010000][v0].nsp", [("a.cnmt.xml", XML_SYSTEM % SYSTEM_18_1_0), ("x.nca", NCA)]
    )
    found = identity(path)
    assert found is not None and found.system == "18.1.0" and found.system_exact


def test_without_an_xml_a_ticket_gives_a_floor_that_is_not_exact(tmp_path: Path) -> None:
    path = write(tmp_path, "Game [0100ABCD00010000][v0].nsp", [("t.tik", ticket(rights(15))), ("x.nca", NCA)])
    found = identity(path)
    assert found is not None and found.system == pkg.SYSTEM_VERSION_OF_GENERATION[15] and not found.system_exact


def test_a_package_that_says_no_system_version_has_none(tmp_path: Path) -> None:
    path = write(tmp_path, "Game [0100ABCD00010000][v0].nsp", [("x.nca", NCA)])
    found = identity(path)
    assert found is not None and found.system is None


def test_the_system_version_is_not_served_as_a_token(tmp_path: Path) -> None:
    """`requires` stays what the spec lists (Annex A): the system version is `min_system`, never a token (L-6.1-6)."""
    path = write(
        tmp_path, "Game [0100ABCD00010000][v0].nsp", [("a.cnmt.xml", XML_SYSTEM % SYSTEM_18_1_0), ("x.nca", NCA)]
    )
    found = identity(path)
    assert found is not None and found.requires == ()


def test_a_floor_of_the_first_system_asks_for_nothing(tmp_path: Path) -> None:
    path = write(tmp_path, "Game [0100ABCD00010000][v0].nsp", [("t.tik", ticket(rights(0))), ("x.nca", NCA)])
    found = identity(path)
    assert found is not None and found.system is None


def test_the_clients_are_given_the_system_a_game_asks_for(tmp_path: Path) -> None:
    from test_admin import _admin, _client

    client = _admin(_client(tmp_path, sources=True))
    games = tmp_path / "games"
    other = bytes.fromhex("0100BBBB00000000") + b"\x00" * 7 + b"\x0f"
    write(games, "Stated [0100ABCD00010000][v0].nsp", [("a.cnmt.xml", XML_SYSTEM % SYSTEM_18_1_0), ("x.nca", NCA)])
    write(games, "Floor [0100BBBB00000000][v0].nsp", [("t.tik", ticket(other)), ("x.nca", NCA)])
    write(games, "Silent [0100CCCC00000000][v0].nsp", [("x.nca", NCA)])
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    runtime.cycle(batch=30)
    served = {app.app_id: app.to_json().get("min_system") for app in runtime.projection.library.apps()}
    floor = pkg.SYSTEM_VERSION_OF_GENERATION[15]
    assert served == {
        "0100ABCD00010000": {"version": "18.1.0", "exact": True},
        "0100BBBB00000000": {"version": floor, "exact": False},
        "0100CCCC00000000": None,
    }
    assert ">System 18.1.0 or later<" in client.get("/admin/library/0100ABCD00010000").text
    assert f">≈ System {floor} or later<" in client.get("/admin/library/0100BBBB00000000").text
    assert "or later<" not in client.get("/admin/library/0100CCCC00000000").text


@pytest.mark.parametrize("system", ["", "18", "v18.1", "18.1.0.0.0", "18.1\n", 18, "18.x"])
def test_a_malformed_system_version_never_hides_the_game(system: object) -> None:
    found = replace(build("0100ABCD00010000", 0, "Game", "nsp"), system=system, system_exact=True)  # type: ignore[arg-type]
    assert _min_system(found) is None
