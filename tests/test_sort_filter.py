# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The library sorted and narrowed by what Atlas says: the press, how well known, the trend of the week, the theme."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from lantern_bridge.atlas import Atlas
from lantern_bridge.catalog import search
from test_account_pages import _bridge, _operator, _signed

ALPHA, BETA, GAMMA = "0100AAAA00000000", "0100BBBB00000000", "0100CCCC00000000"
NAMES = {ALPHA: "Alpha Reef", BETA: "Beta Comet", GAMMA: "Gamma Fen"}


def _app(tmp_path: Path) -> Any:
    """Three games: Atlas says much of Alpha and Beta, and nothing of Gamma beyond its name."""
    games = tmp_path / "games"
    games.mkdir()
    for title_id, name in NAMES.items():
        (games / f"{name} [{title_id}][v0].nsp").write_bytes(name.encode())
    app = _bridge(tmp_path)
    (games / "Moss Garden [0100ABCD00020000][v0].nsp").unlink()
    listed = {
        "games": {
            ALPHA: {"name": NAMES[ALPHA], "themes": [["1", "Horror"]], "critics": [72, 9, "OpenCritic"]},
            BETA: {"name": NAMES[BETA], "themes": [["2", "Fantasy"]], "critics": [91, 30, "OpenCritic"]},
            GAMMA: {"name": NAMES[GAMMA]},
        },
        "popular": {ALPHA: [80, 3], BETA: [20, 60]},
    }
    for kind, found in listed.items():
        copy = tmp_path / ("atlas.json" if kind == "games" else f"atlas-{kind}.json")
        document = {"schema": 1, "games": found}
        copy.write_text(json.dumps({"schema": 1, "fetched": time.time(), "atlas": document}), "utf-8")
    runtime = app.state.runtime
    runtime.atlas = runtime.projection.atlas = Atlas(tmp_path / "atlas.json")
    runtime.cycle(batch=50)
    runtime.projection.refresh()
    runtime.browser.forget()
    return app


def _order(page: str) -> list[str]:
    body = page[page.index("<main") :]
    return [name for _, name in sorted((body.index(name), name) for name in NAMES.values() if name in body)]


def test_a_game_without_the_figure_comes_last_either_way(tmp_path: Path) -> None:
    catalog = _app(tmp_path).state.runtime.browser.catalog()

    def names(**asked: Any) -> list[str]:
        return [t.name.split()[0] for t in search(catalog, **asked).titles]

    assert names(sort="press") == ["Beta", "Alpha", "Gamma"]
    assert names(sort="press", descending=False) == ["Alpha", "Beta", "Gamma"]
    assert names(sort="popular") == ["Alpha", "Beta", "Gamma"]
    assert names(sort="trend") == ["Beta", "Alpha", "Gamma"]
    assert names(press="80") == ["Beta"] and names(press="70") == ["Alpha", "Beta"]
    assert names(buzz="known") == ["Alpha"] and names(buzz="rising") == ["Beta"]
    assert names(theme="Horror") == ["Alpha"] and names(theme="Horror", press="90") == []
    assert names(press="5", buzz="nonsense") == ["Alpha", "Beta", "Gamma"]  # an unknown value is no filter
    assert catalog.themes() == ["Fantasy", "Horror"]


def test_the_pages_of_an_account_sort_and_narrow(tmp_path: Path) -> None:
    lea = _signed(_app(tmp_path))
    page = lea.get("/account/games?sort=press").text
    assert _order(page) == ["Beta Comet", "Alpha Reef", "Gamma Fen"]
    assert "Press 91" in page and "Games without this figure come last." in page
    assert _order(lea.get("/account/games?theme=Horror").text) == ["Alpha Reef"]
    assert _order(lea.get("/account/games?buzz=rising&press=90").text) == ["Beta Comet"]


def test_the_library_of_an_operator_sorts_narrows_and_exports(tmp_path: Path) -> None:
    boss = _operator(_app(tmp_path))
    for view in ("grid", "list"):
        page = boss.get(f"/admin/library?sort=popular&view={view}").text
        assert _order(page) == ["Alpha Reef", "Beta Comet", "Gamma Fen"] and "Popularity 80" in page
    page = boss.get("/admin/library?theme=Fantasy").text
    assert _order(page) == ["Beta Comet"] and "theme=Fantasy" in page  # the chips and the export keep it
    exported = boss.get("/admin/library/export?format=csv&press=80").text
    assert "Beta Comet" in exported and "Alpha Reef" not in exported
