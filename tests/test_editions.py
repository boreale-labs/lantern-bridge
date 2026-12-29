# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A Switch 2 Edition's program (``04…001``): a `base` listed under the Switch game it upgrades (Annex A.1)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from lantern.server import MemoryLibrary
from lantern.uid import new_uid

from lantern_bridge.arrivals import game_of
from lantern_bridge.atlas import Atlas
from lantern_bridge.config import Config, FolderSource
from lantern_bridge.feeds.content import title_of
from lantern_bridge.follows import BASE, UPDATE, part_of
from lantern_bridge.identify import edition_title, identify
from lantern_bridge.runtime import Runtime
from test_nup import make_nup

GAME, EDITION = "0100AAAA00000000", "0400AAAA00000001"


@pytest.mark.parametrize("app_id", [GAME, "0400AAAA00000000", "0400AAAA00000800", "0400AAAA00001001", "nothing"])
def test_only_an_editions_program_is_one(app_id: str) -> None:
    assert edition_title(app_id) is None


def test_it_is_a_base_of_the_switch_game() -> None:
    who = identify(f"Sky Garden [{EDITION}][v0].nsp")
    assert who is not None
    assert (who.type, who.app_id, who.title_id) == ("base", EDITION, GAME)
    assert game_of(EDITION) == title_of(EDITION) == GAME
    assert part_of(EDITION, True) == (GAME, BASE)
    assert part_of(EDITION, False) == (GAME, UPDATE)


def _bridge(tmp_path: Path, files: dict[str, int]) -> tuple[Runtime, MemoryLibrary]:
    games = tmp_path / "games"
    games.mkdir()
    for name, ident in files.items():
        (games / name).write_bytes(make_nup([(ident, 0, 0)], name=name))
    library = MemoryLibrary()
    bridge = Runtime(
        Config(uid=new_uid(), sources=[FolderSource("disk", games)], atlas=False), tmp_path / "state", library
    )
    bridge.cycle()
    return bridge, library


def test_an_edition_is_served_as_a_switch_2_game(tmp_path: Path) -> None:
    bridge, library = _bridge(tmp_path, {"edition.nup": int(EDITION, 16)})
    [app] = library.apps()
    assert (app.app_id, app.title_id, app.type) == (EDITION, GAME, "base")
    catalog = bridge.browser.catalog()
    title = catalog.titles[GAME]
    assert (title.console, title.consoles) == ("switch2", ("switch2",))
    assert catalog.consoles() == {"switch1": 0, "switch2": 1}


def test_a_game_and_its_edition_are_one_title_for_both_consoles(tmp_path: Path) -> None:
    bridge, library = _bridge(tmp_path, {"game.nup": int(GAME, 16), "edition.nup": int(EDITION, 16)})
    assert sorted(a.app_id for a in library.apps()) == [GAME, EDITION]
    catalog = bridge.browser.catalog()
    title = catalog.titles[GAME]
    assert title.consoles == ("switch1", "switch2")
    assert catalog.consoles() == {"switch1": 1, "switch2": 1}


GAMES: dict[str, Any] = {
    "schema": 1,
    "games": {
        GAME: {"name": "Sky Garden", "release": 20190301, "publishers": [["Q1", "Fern Works"]]},
        EDITION: {
            "name": "Sky Garden - Nintendo Switch 2 Edition",
            "release": 20260605,
            "publishers": [["Q1", "Fern Works"]],
        },
    },
}


def _atlas(tmp_path: Path, document: object = GAMES) -> Atlas:
    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=document)))
    atlas = Atlas(tmp_path / "atlas.json", "https://atlas.example.org/games.json", client=client)
    assert atlas.refresh()
    return atlas


def _with_atlas(tmp_path: Path, files: dict[str, int], document: object = GAMES) -> tuple[Runtime, MemoryLibrary]:
    bridge, library = _bridge(tmp_path, files)
    bridge.projection.atlas = _atlas(tmp_path, document)
    bridge.cycle()
    bridge.browser.forget()
    return bridge, library


def test_an_edition_alone_takes_its_own_sheet(tmp_path: Path) -> None:
    bridge, library = _with_atlas(tmp_path, {"edition.nup": int(EDITION, 16)})
    sheet = bridge.projection.title(GAME)
    assert sheet is not None
    assert (sheet.name, sheet.release) == ("Sky Garden - Nintendo Switch 2 Edition", "2026-06-05")
    [app] = library.apps()
    assert app.name == sheet.name
    assert bridge.projection.beside(GAME) is None  # the title is the edition: nothing to say beside it


def test_beside_its_game_the_sheet_stays_and_the_edition_says_its_name_and_day(tmp_path: Path) -> None:
    bridge, library = _with_atlas(tmp_path, {"game.nup": int(GAME, 16), "edition.nup": int(EDITION, 16)})
    sheet = bridge.projection.title(GAME)
    assert sheet is not None
    assert (sheet.name, sheet.release) == ("Sky Garden", "2019-03-01")
    assert bridge.projection.beside(GAME) == ("Sky Garden - Nintendo Switch 2 Edition", "2026-06-05")
    named = {a.app_id: a.name for a in library.apps()}
    assert named[EDITION] == "Sky Garden - Nintendo Switch 2 Edition"


def test_an_edition_without_a_sheet_keeps_the_games(tmp_path: Path) -> None:
    only_the_game = {"schema": 1, "games": {GAME: GAMES["games"][GAME]}}
    bridge, _ = _with_atlas(tmp_path, {"edition.nup": int(EDITION, 16)}, only_the_game)
    assert bridge.projection.sheet_id(GAME) == GAME
    sheet = bridge.projection.title(GAME)
    assert sheet is not None and (sheet.name, sheet.release) == ("Sky Garden", "2019-03-01")
