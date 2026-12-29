# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A Switch 2 Edition's program (``04…001``): a `base` listed under the Switch game it upgrades (Annex A.1)."""

from __future__ import annotations

from pathlib import Path

import pytest
from lantern.server import MemoryLibrary
from lantern.uid import new_uid

from lantern_bridge.arrivals import game_of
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
