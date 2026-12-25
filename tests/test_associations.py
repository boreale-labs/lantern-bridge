# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""An ignored file a person says the game of: served like the others, for as long as it is the same file and does not
say otherwise itself. The packages are made up."""

from __future__ import annotations

import json
import os
import zipfile
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from lantern.server import MemoryLibrary
from lantern.uid import new_uid

from fake_romm import FakeRomm
from lantern_bridge import backup
from lantern_bridge.app import make_app
from lantern_bridge.associations import Association, ChoiceError, Store, candidates, choice, query_of
from lantern_bridge.config import Config, FolderSource, load, save
from lantern_bridge.runtime import Runtime
from test_admin import _admin, _csrf
from test_package import cartridge, pfs0
from test_shop_headers import BODY, GAME, META, OTHER, UPDATE, _bridge, _pass, tik, xml

DLC = "0100ABCD00011001"
DUMP = "roms/switch/Frost Garden (World).xci"
SILENT = cartridge([("update", [META]), ("secure", [BODY, META])])


# The choice itself.


def test_a_choice_gives_the_id_of_the_file() -> None:
    assert choice("base", GAME.lower()) == (GAME, 0)
    assert choice("base", f"0x{GAME}", "65536") == (GAME, 65536)
    assert choice("update", GAME, "v65536") == (UPDATE, 65536)
    assert choice("update", UPDATE, "131072") == (UPDATE, 131072)
    assert choice("dlc", GAME, "", "1") == (DLC, 0)
    assert choice("dlc", GAME, "65536", DLC.lower()) == (DLC, 65536)
    assert choice("dlc", DLC) == (DLC, 0)


@pytest.mark.parametrize(
    ("form", "why"),
    [
        (("base", ""), "Choose a game"),
        (("base", "Frost Garden"), "not the id"),
        (("base", "DEADBEEF00010000"), "not the id"),
        (("", GAME), "Say what the file is"),
        (("base", UPDATE), "that of an update"),
        (("update", DLC, "1"), "that of a DLC"),
        (("update", GAME), "Type the version"),
        (("update", GAME, "0"), "Type the version"),
        (("update", GAME, "1.0.2"), "whole number"),
        (("update", GAME, "4294967296"), "whole number"),
        (("dlc", GAME), "which DLC"),
        (("dlc", GAME, "", "0"), "which DLC"),
        (("dlc", GAME, "", "2048"), "which DLC"),  # its id would be an update's
        (("dlc", GAME, "", "0100ABCD00031001"), "which DLC"),  # of another game
    ],
)
def test_a_choice_that_says_too_little_or_nonsense_is_refused(form: tuple[str, ...], why: str) -> None:
    with pytest.raises(ChoiceError, match=why):
        choice(*form)


def test_the_name_of_a_file_suggests_games_and_a_search_finds_them() -> None:
    names = [
        (GAME, "Frost Garden"),
        (OTHER, "Frost Garden 2: Émbers"),
        ("0100AAAA00000000", "Kite Race"),
        ("0100BBBB00000000", "The Garden of Night Harbor and Other Stories"),
    ]
    assert query_of("a/b/Frost_Garden [v0] (World).xci") == "Frost Garden"
    assert [c.title_id for c in candidates("Frost Garden", names)] == [GAME, OTHER]
    assert candidates("frost garden eur trimmed", names)[0].title_id == GAME
    assert [c.title_id for c in candidates("embers", names)] == [OTHER]
    assert [c.title_id for c in candidates("fro gar", names)] == [GAME, OTHER]  # as it is being typed
    assert candidates("", names) == [] and candidates("dump 0001", names) == []
    assert len(candidates("garden", names, limit=1)) == 1


# The file.


def _one(**change: object) -> Association:
    return Association(**{"source": "s", "path": "a.xci", "size": 1, "mtime_ns": 2, "app_id": GAME, **change})  # type: ignore[arg-type]


def test_the_choices_are_kept_with_what_this_version_does_not_know(tmp_path: Path) -> None:
    path = tmp_path / "associations.json"
    Store(path).put(_one())
    assert os.name == "nt" or path.stat().st_mode & 0o777 == 0o600
    document = json.loads(path.read_text())
    assert document["schema"] == 1
    document["later"] = {"a": 1}
    document["files"][0]["note"] = "mine"
    document["files"] += [{"source": "s"}, "x", {**document["files"][0], "path": "b.xci", "app_id": "nope"}]
    path.write_text(json.dumps(document))
    store = Store(path)
    assert store.all() == [_one()]
    store.put(_one(version=65536))
    kept = json.loads(path.read_text())
    assert kept["later"] == {"a": 1} and kept["files"][0]["note"] == "mine" and kept["files"][0]["version"] == 65536


@pytest.mark.parametrize("text", ['{"schema": 2, "files": []}', "{", "[]", '{"schema": true, "files": []}'])
def test_a_newer_or_damaged_file_is_absent_and_never_written_over(tmp_path: Path, text: str) -> None:
    path = tmp_path / "associations.json"
    path.write_text(text)
    store = Store(path)
    assert store.locked and store.all() == []
    with pytest.raises(OSError, match="left as it is"):
        store.put(_one())
    assert path.read_text() == text and store.all() == []


def test_a_choice_changed_meanwhile_is_not_undone_by_a_pass(tmp_path: Path) -> None:
    store = Store(tmp_path / "associations.json")
    old, new = _one(), _one(app_id=OTHER)
    store.put(old)
    store.put(new)
    assert not store.swap(old, None) and store.get("s", "a.xci") == new
    assert store.swap(new, None) and store.all() == []


def test_the_choices_are_in_the_backup(tmp_path: Path) -> None:
    config, state = tmp_path / "c.toml", tmp_path / "state"
    state.mkdir()
    save(config, Config(uid=new_uid()))
    assert "associations.json" not in backup.make(state, config, tmp_path / "none.zip")
    Store(state / "associations.json").put(_one())
    assert "associations.json" in backup.make(state, config, tmp_path / "b.zip")
    assert "associations.json" in backup.verify(tmp_path / "b.zip")
    assert "associations.json" in zipfile.ZipFile(tmp_path / "b.zip").namelist()
    (state / "associations.json").unlink()
    backup.restore(tmp_path / "b.zip", state, config)
    assert Store(state / "associations.json").all() == [_one()]


# In the bridge, for a shop.


def _hash(bridge: Runtime) -> None:
    while bridge.hash_remote("romm"):
        pass
    bridge.cycle()


def _choose(bridge: Runtime, source: str, path: str, app_id: str, version: int = 0, name: str = "Frost Garden") -> None:
    file = bridge.ignored_file(source, path)
    assert file is not None and bridge.says(file, app_id, version) == ""
    bridge.associate(file, app_id, version, name, "boss")


def _kinds(bridge: Runtime) -> list[str]:
    return [e.kind for e in bridge.history.events() if e.kind.startswith("associat")]


def test_a_cartridge_of_a_romm_is_served_as_the_game_chosen(tmp_path: Path) -> None:
    fake = FakeRomm({DUMP: SILENT})
    bridge = _bridge(tmp_path, fake)
    _pass(bridge)
    bridge.read_headers("romm")
    _pass(bridge)
    assert [(x.path, x.why, x.key) for x in bridge.stats.left_out["romm"]] == [(DUMP, "silent", DUMP)]
    _choose(bridge, "romm", DUMP, GAME)
    assert bridge.stats.left_out["romm"] == [] and "romm" in bridge._changed
    _pass(bridge)
    assert bridge.chosen_files()[0][1] == "waiting"
    _hash(bridge)
    assert bridge.projection.served() == (1, 1) and bridge.chosen_files()[0][1] == "served"
    title = bridge.projection.title(GAME)
    assert title is not None and title.name == "Frost Garden"
    file = bridge.browser.catalog().titles[GAME].files[0]
    assert file.by_hand and (file.type, file.version, file.format) == ("base", 0, "xci")
    _pass(bridge)
    assert bridge.associations.all()[0].sha256 == file.sha256

    again = _bridge(tmp_path, fake)  # the bridge starts again
    _pass(again)
    _pass(again)
    assert again.projection.served() == (1, 1) and again.stats.left_out["romm"] == []

    _choose(again, "romm", DUMP, OTHER, name="")  # changed: the same bytes, another game
    again.cycle()
    assert again.projection.served() == (1, 1) and again.projection.title(GAME) is None
    assert again.projection.title(OTHER) is not None

    assert again.dissociate("romm", DUMP, "boss") and not again.dissociate("romm", DUMP)
    _pass(again)
    assert again.projection.served() == (0, 0) and again.stats.left_out["romm"][0].why == "silent"
    assert _kinds(again) == ["association_removed", "associated", "associated"]
    last = again.history.events()
    assert all(DUMP not in e.detail and "Frost" not in e.detail for e in last)  # no path, no title in the journal


def test_a_file_replaced_loses_its_choice(tmp_path: Path) -> None:
    fake = FakeRomm({DUMP: SILENT})
    bridge = _bridge(tmp_path, fake)
    _pass(bridge)
    bridge.read_headers("romm")
    _choose(bridge, "romm", DUMP, GAME)
    _pass(bridge)
    _hash(bridge)
    fake.files = {}
    _pass(bridge)
    assert bridge.chosen_files()[0][1] == "away" and bridge.ignored_file("romm", DUMP) is None  # kept: it may be back
    fake.files = {DUMP: SILENT}
    _pass(bridge)
    _hash(bridge)
    assert bridge.projection.served() == (1, 1)
    fake.files[DUMP] = SILENT + b"\0" * 512
    _pass(bridge)
    assert bridge.associations.all() == [] and bridge.projection.served() == (0, 0)
    assert _kinds(bridge)[0] == "association_lost"
    assert [x.path for x in bridge.stats.left_out["romm"]] == [DUMP]


def test_other_bytes_of_the_same_size_and_date_are_another_file_once_hashed(tmp_path: Path) -> None:
    fake = FakeRomm({DUMP: SILENT})
    bridge = _bridge(tmp_path, fake)
    _pass(bridge)
    bridge.read_headers("romm")
    _choose(bridge, "romm", DUMP, GAME)
    _pass(bridge)
    _hash(bridge)
    _pass(bridge)
    fake.files[DUMP] = SILENT[:-1] + b"\x01"
    bridge.rehash([("romm", DUMP)])
    _pass(bridge)
    assert bridge.associations.all()  # nothing says it yet
    _hash(bridge)
    _pass(bridge)
    assert bridge.associations.all() == [] and bridge.projection.served() == (0, 0)


def test_a_header_read_later_that_says_another_game_wins_and_is_told(tmp_path: Path) -> None:
    fake = FakeRomm({DUMP: pfs0([BODY, META, tik(OTHER)]), "roms/switch/b.nsp": pfs0([BODY, META, tik(GAME)])})
    bridge = _bridge(tmp_path, fake)
    _pass(bridge)
    _choose(bridge, "romm", DUMP, GAME)  # before its header was read
    _choose(bridge, "romm", "roms/switch/b.nsp", GAME)
    _pass(bridge)
    assert bridge.read_headers("romm") == 2  # read all the same
    for _ in range(3):
        _pass(bridge)
    states = {one.path: state for one, state in bridge.chosen_files()}
    assert states == {DUMP: "against", "roms/switch/b.nsp": "waiting"}
    assert {r.path: r.sha256 for r in bridge.index.rows()}.keys() == {DUMP, "roms/switch/b.nsp"}
    assert set(bridge.browser.catalog().titles) == {GAME, OTHER}
    assert _kinds(bridge).count("association_conflict") == 1  # told once, not at each pass
    file = bridge.ignored_file("romm", DUMP)
    assert file is not None and bridge.says(file, GAME, 0) == OTHER and bridge.says(file, OTHER, 0) == ""


def test_a_header_that_only_hints_at_another_game_stops_the_choice(tmp_path: Path) -> None:
    """A ticket that is not proof enough to serve the file still tells that the choice is wrong."""
    fake = FakeRomm({DUMP: pfs0([BODY, META, tik(UPDATE)])})  # an update that does not say its version
    bridge = _bridge(tmp_path, fake)
    _pass(bridge)
    _choose(bridge, "romm", DUMP, OTHER)
    _pass(bridge)
    bridge.read_headers("romm")
    _pass(bridge)
    assert bridge.chosen_files()[0][1] == "against" and bridge.stats.left_out["romm"][0].why == "version"
    _choose(bridge, "romm", DUMP, UPDATE, 65536)
    _pass(bridge)
    assert [(f.type, f.version) for f in bridge.browser.catalog().titles[GAME].files] == [("update", 65536)]


# In the bridge, for a folder.


def _folder(tmp_path: Path, files: dict[str, bytes]) -> tuple[Runtime, Path]:
    games = tmp_path / "games"
    for name, data in files.items():
        (games / name).parent.mkdir(parents=True, exist_ok=True)
        (games / name).write_bytes(data)
    config = Config(uid=new_uid(), sources=[FolderSource("games", games)], atlas=False)
    return Runtime(config, tmp_path / "state", MemoryLibrary()), games


def test_a_file_of_a_folder_is_chosen_changed_and_replaced_too(tmp_path: Path) -> None:
    bridge, games = _folder(tmp_path, {"Frost.xci": SILENT, "secret.txt": b"x"})
    bridge.cycle()
    assert bridge.ignored_file("games", "secret.txt") is None and bridge.ignored_file("games", "../c.xci") is None
    assert bridge.ignored_file("nowhere", "Frost.xci") is None
    _choose(bridge, "games", "Frost.xci", GAME)
    bridge.cycle()
    bridge.cycle()
    assert bridge.projection.served() == (1, 1) and bridge.stats.ignored["games"] == []
    (games / "Frost.xci").unlink()
    bridge.cycle()
    assert bridge.chosen_files()[0][1] == "away"
    (games / "Frost.xci").write_bytes(pfs0([BODY, META, xml(OTHER)]))  # another file, that says what it is
    bridge.cycle()
    assert bridge.associations.all() == [] and set(bridge.browser.catalog().titles) == {OTHER}


def test_a_cut_package_is_chosen_as_a_whole(tmp_path: Path) -> None:
    half = len(SILENT) // 2
    parts = {"Frost.nsp.00": SILENT[:half], "Frost.nsp.01": SILENT[half:], "Gap.nsp.01": b"x"}
    bridge, _ = _folder(tmp_path, parts)
    bridge.cycle()
    assert bridge.ignored_file("games", "Gap.nsp.01") is None
    _choose(bridge, "games", "Frost.nsp.00", GAME)
    bridge.cycle()
    bridge.cycle()
    file = bridge.browser.catalog().titles[GAME].files[0]
    assert (file.size, file.format, file.by_hand) == (len(SILENT), "nsp", True) and bridge.projection.served() == (1, 1)


# The pages.


def _pages(tmp_path: Path, names: tuple[str, ...] = ("Frost Garden (World).xci",)) -> tuple[TestClient, Runtime]:
    games = tmp_path / "games"
    games.mkdir()
    for n, name in enumerate(names):
        (games / name).write_bytes(SILENT + bytes([n]))
    (games / f"Frost Garden Two [{OTHER}][v0].nsp").write_bytes(b"x" * 50)
    path = tmp_path / "c.toml"
    save(path, Config(uid=new_uid(), sources=[FolderSource("games", games)], atlas=False))
    app = make_app(load(path), tmp_path / "state", run=False, config_path=path)
    client = _admin(TestClient(app, client=("127.0.0.1", 50000), follow_redirects=False))
    app.state.runtime.cycle()
    return client, app.state.runtime


def _form(page: str, **more: str) -> dict[str, str]:
    seen = page.split('name="seen" value="')[1].split('"', maxsplit=1)[0]
    return {"csrf": _csrf(page), "source": "games", "path": "Frost Garden (World).xci", "seen": seen, **more}


FILE = "/admin/library/ignored/file"
ASK = f"{FILE}?" + urlencode({"source": "games", "path": "Frost Garden (World).xci"})


def test_the_pages_from_the_ignored_file_to_the_game_and_back(tmp_path: Path) -> None:
    client, bridge = _pages(tmp_path)
    assert "Choose the game" in client.get("/admin/library/ignored").text
    page = client.get(ASK).text
    assert OTHER in page and 'value="Frost Garden"' in page  # suggested, from the library
    assert page.count("checked") == 1 and 'value="base" checked' in page  # not picked
    refused = client.post(FILE, data=_form(page, kind="base"))
    assert refused.status_code == 400 and "Choose a game" in refused.text and bridge.associations.all() == []
    saved = client.post(FILE, data=_form(page, kind="update", game=OTHER, version="v65536"))
    assert saved.status_code == 303
    bridge.cycle()
    bridge.cycle()
    listed = client.get(saved.headers["location"]).text
    assert "Associated: the file joins" in listed and "v65536" in listed and "Choose the game" not in listed
    assert "chosen by hand" in client.get(f"/admin/library/{OTHER}").text
    assert "1 file chosen by hand" in client.get("/admin/library").text
    again = client.get(ASK).text
    assert 'value="update" checked' in again and 'value="65536"' in again and f'value="{OTHER}" checked' in again
    gone = client.post("/admin/library/ignored/forget", data=_form(again))
    assert gone.status_code == 303 and bridge.associations.all() == []
    assert client.post("/admin/library/ignored/forget", data=_form(again)).status_code == 404
    event = bridge.history.events()[0]
    assert event.kind == "association_removed" and event.actor
    assert "Choice of a game removed" in client.get("/admin/activity").text


def test_a_file_that_changed_under_the_page_is_asked_again(tmp_path: Path) -> None:
    client, bridge = _pages(tmp_path)
    page = client.get(ASK).text
    (tmp_path / "games" / "Frost Garden (World).xci").write_bytes(SILENT + b"other")
    answer = client.post(FILE, data=_form(page, kind="base", other=GAME))
    assert answer.status_code == 400 and "changed since this page" in answer.text and bridge.associations.all() == []
    assert f'value="{GAME}"' in answer.text  # what was typed is still there
    assert client.post(FILE, data=_form(answer.text, kind="base", other=GAME)).status_code == 303


def test_a_choice_the_header_contradicts_is_refused_with_the_reason(tmp_path: Path) -> None:
    client, bridge = _pages(tmp_path)
    (tmp_path / "games" / "Two.nsp").write_bytes(pfs0([BODY, META, tik(GAME), tik(UPDATE)]))
    bridge.cycle()
    page = client.get(f"{FILE}?source=games&path=Two.nsp").text
    assert "named by its header" in page and GAME in page
    form = {**_form(page, kind="base"), "path": "Two.nsp"}
    answer = client.post(FILE, data={**form, "game": OTHER})
    assert answer.status_code == 400 and "The header of this file says it is" in answer.text
    assert client.post(FILE, data={**form, "game": GAME}).status_code == 303


def test_a_contradiction_is_put_before_the_administrator(tmp_path: Path) -> None:
    client, bridge = _pages(tmp_path)
    _choose(bridge, "games", "Frost Garden (World).xci", GAME)
    one = bridge.associations.all()[0]
    bridge.associations.put(replace(one, against=OTHER))
    assert "Files that say they are another game than the one chosen by hand: 1" in client.get("/admin/").text
    page = client.get("/admin/library/ignored").text
    assert f"The file now says it is {OTHER}" in page and "contradicted" in page


def test_only_an_administrator_with_the_form_may_choose(tmp_path: Path) -> None:
    client, bridge = _pages(tmp_path)
    page = client.get(ASK).text
    assert client.post(FILE, data={**_form(page, kind="base", other=GAME), "csrf": "no"}).status_code == 403
    assert client.get(f"{FILE}?source=games&path=../c.toml").status_code == 404
    assert client.post(FILE, data={**_form(page), "path": "nope.xci"}).status_code == 404
    from lantern_bridge.admin.permissions import may

    for role in ("observer", "manager"):
        assert may(role, "GET", "/admin/library/ignored")
        assert not may(role, "GET", FILE) and not may(role, "POST", FILE)
        assert not may(role, "POST", "/admin/library/ignored/forget")
    assert may("admin", "POST", FILE) and bridge.associations.all() == []


def test_a_locked_file_of_choices_is_said_and_offers_nothing(tmp_path: Path) -> None:
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "associations.json").write_text('{"schema": 9}')
    client, _ = _pages(tmp_path)
    page = client.get("/admin/library/ignored").text
    assert "cannot be used" in page and "Choose the game" not in page
    answer = client.post(FILE, data=_form(client.get(ASK).text, kind="base", other=GAME))
    assert answer.status_code == 400 and "could not be written" in answer.text


def test_nobody_chooses_the_game_of_a_nup(tmp_path: Path) -> None:
    romm = FakeRomm({"roms/switch/Frost Garden/unread.nup": b"x" * 4096, "roms/switch/Frost Garden/dump.xci": SILENT})
    bridge = _bridge(tmp_path, romm)
    for read in (False, True):  # its header still to be read, then read: it is not a valid one
        if read:
            bridge.read_headers("romm")
        _pass(bridge)
        keys = {x.path.rsplit("/", 1)[-1]: x.key for x in bridge.stats.left_out["romm"]}
        assert keys["unread.nup"] == "" and keys["dump.xci"].endswith("dump.xci")
        [path] = [e for e in bridge._unnamed_files["romm"] if e.endswith(".nup")]
        assert bridge.ignored_file("romm", path) is None
