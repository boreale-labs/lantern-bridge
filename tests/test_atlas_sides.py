"""Atlas's small files (names, versions, editions): read defensively, kept, and used by the sheets and the pages."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import httpx
from fastapi.testclient import TestClient
from lantern._generated.models import TitleScores

from lantern_bridge.atlas import (
    Atlas,
    parse_also,
    parse_editions,
    parse_names,
    parse_popular,
    parse_similar,
    parse_versions,
)
from lantern_bridge.library import _credits
from lantern_bridge.runtime import Runtime
from lantern_bridge.sources.sheets import Sheet
from test_admin import _admin, _client
from test_atlas import DOC, QUEST
from test_atlas_images import _images

BARE = "0100DDDD00000000"  # a game Atlas's games file does not list
EDITION = "0100EEEE00000000"  # the same game as QUEST, under another id
FILES: dict[str, object] = {
    "games": DOC,
    "names": {"schema": 1, "games": {BARE: "Bare Quest™", QUEST: "Titledb Quest", "bad": "x", EDITION: ""}},
    "versions": {
        "schema": 1,
        "games": {
            QUEST: {
                "versions": [[65536, 20180101], [131072, 20190202]],
                "langs": ["en", "fr", "zh-Hans", "x y"],
                "players": 4,
            },
            BARE: {"versions": [[0, 20200101]], "langs": ["ja"], "players": 2},
            "junk": {"versions": []},
        },
    },
    "editions": {"schema": 1, "games": {EDITION: QUEST, "0100FFFF00000000": "nope"}},
}


SHEETS: dict[str, object] = {
    "games": {
        **DOC,
        "games": {
            **cast("dict[str, Any]", DOC["games"]),
            QUEST: {**cast("dict[str, Any]", DOC["games"])[QUEST], "critics": [84, 27, "OpenCritic"]},
        },
    },
    "similar": {"schema": 1, "games": {QUEST: [[BARE, 90]]}},
    "popular": {"schema": 1, "games": {QUEST: [70, 40, 84]}},
    "also": {"schema": 1, "games": {QUEST: {"steam": ["7"]}}},
}


def _atlas(tmp_path: Path, files: dict[str, object] | None = None, *, status: int = 200) -> Atlas:
    served = files or FILES

    def answer(request: httpx.Request) -> httpx.Response:
        kind = request.url.path.rsplit("/", 1)[-1].removesuffix(".json")
        if kind not in served or status != 200:
            return httpx.Response(status if status != 200 else 404)
        return httpx.Response(200, content=json.dumps(served[kind]).encode(), headers={"etag": f'"{kind}"'})

    return Atlas(
        tmp_path / "atlas.json",
        "https://atlas.example.org/games.json",
        client=httpx.Client(transport=httpx.MockTransport(answer)),
    )


def test_the_files_are_read_defensively() -> None:
    assert parse_names({"schema": 2, "games": {}}) is None and parse_names([]) is None
    assert parse_names(FILES["names"]) == {BARE: "Bare Quest™", QUEST: "Titledb Quest"}
    assert parse_editions(FILES["editions"]) == {EDITION: QUEST}
    assert parse_editions({"schema": 1, "games": {EDITION: 5}}) == {}
    assert set(parse_versions(FILES["versions"]) or {}) == {QUEST, BARE}
    assert parse_versions({"schema": 1, "games": "no"}) is None


def test_the_answers_come_from_the_files_and_skip_what_is_not_valid(tmp_path: Path) -> None:
    atlas = _atlas(tmp_path)
    assert atlas.refresh()
    latest = atlas.latest(QUEST.lower())
    assert latest is not None and (latest.version, latest.day, latest.count) == (131072, "2019-02-02", 2)
    assert atlas.languages(QUEST) == ("en", "fr", "zh-Hans") and atlas.player_count(QUEST) == 4
    assert atlas.title_name(BARE) == "Bare Quest™" and atlas.title_name("0100000000000000") is None
    assert atlas.edition_of(EDITION) == QUEST and atlas.edition_of(QUEST) is None
    # an edition has the facts and the Atlas entry of its game
    assert atlas.get(EDITION) is not None and atlas.latest(EDITION) == latest
    assert atlas.latest("0100000000000000") is None


def test_a_missing_file_changes_nothing_and_a_copy_survives_a_restart(tmp_path: Path) -> None:
    atlas = _atlas(tmp_path, {"games": DOC})  # the small files answer 404
    assert atlas.refresh() and atlas.latest(QUEST) is None and atlas.title_name(BARE) is None
    # every one says so, but those Atlas may not publish yet (tests/test_nlib.py, test_wish_releases.py)
    assert all(side.error for kind, side in atlas.sides.items() if kind not in ("summaries", "dates"))
    atlas = _atlas(tmp_path)
    atlas.refresh()
    again = _atlas(tmp_path, {}, status=500)  # a new process: the copies on disk
    assert again.latest(QUEST) is not None and again.title_name(BARE) == "Bare Quest™" and again.edition_of(EDITION)


def test_a_newer_schema_or_a_copy_of_another_version_is_not_read(tmp_path: Path) -> None:
    newer: dict[str, object] = {**FILES, "versions": {"schema": 9, "games": {}}}
    atlas = _atlas(tmp_path, newer)
    atlas.refresh()
    assert atlas.latest(QUEST) is None and atlas.sides["versions"].error
    (tmp_path / "atlas-names.json").write_text(json.dumps({"schema": 99, "atlas": FILES["names"]}))
    assert _atlas(tmp_path, {}, status=500).title_name(BARE) is None


def _shelf(tmp_path: Path, version: int = 0) -> tuple[TestClient, Runtime]:
    client = _admin(_client(tmp_path, sources=True))
    (tmp_path / "games" / f"Bare Quest [{BARE}][v{version}].nsp").write_bytes(b"base")
    runtime: Runtime = client.app.state.runtime  # type: ignore[attr-defined]
    runtime.atlas = runtime.projection.atlas = _atlas(tmp_path)
    runtime.atlas.refresh()
    runtime.cycle(batch=5)
    return client, runtime


def test_a_game_atlas_does_not_list_gets_its_name_languages_and_players_from_titledb(tmp_path: Path) -> None:
    _, runtime = _shelf(tmp_path)
    sheet = runtime.projection.title(BARE)
    assert sheet is not None and sheet.name == "Bare Quest™"
    assert sheet.languages == ["ja"] and sheet.players is not None and sheet.players.max == 2
    assert runtime.projection.provenance[BARE]["name"] == "titledb"


def test_the_library_says_an_update_exists_and_the_pages_show_it(tmp_path: Path) -> None:
    client, runtime = _shelf(tmp_path, version=0)
    # titledb's newest is v0 for this game: nothing is newer than the file the library holds
    assert not runtime.browser.catalog().titles[BARE].update_exists
    assert runtime.atlas is not None
    runtime.atlas.sides["versions"].data[BARE] = {"versions": [[0, 20200101], [65536, 20210101]]}
    runtime.browser.forget()
    title = runtime.browser.catalog().titles[BARE]
    assert title.update_exists and title.known is not None and title.known.version == 65536
    page = client.get(f"/admin/library/{BARE}").text
    assert "Newest version known" in page and "update 1" in page and "2021-01-01" in page
    assert "update out" in client.get("/admin/library").text
    home = client.get("/admin/?fragment=state").text
    assert "Newer versions" in home and "missing here: 1" in home
    from lantern_bridge import selfcheck

    assert any(
        s.what == "Newest version known" and "a newer one exists" in s.detail for s in selfcheck.check(runtime, BARE)
    )


def test_the_games_like_one_its_renown_and_its_stores_are_read_and_kept_small(tmp_path: Path) -> None:
    close = [[BARE, 90], ["nope", 3], [QUEST, 2], *([[f"0100ABCD{n:04X}0000", 1] for n in range(20)])]
    assert parse_similar({"schema": 1, "games": {QUEST: close, BARE: "no"}}) == {
        QUEST: bytes.fromhex("".join([BARE + "5A", QUEST + "02", *(f"0100ABCD{n:04X}000001" for n in range(10))]))
    }
    assert parse_popular({"schema": 1, "games": {QUEST: [70, 5000, 80], BARE: [0, 1], EDITION: ["x", 1]}}) == {
        QUEST: (70, 999)
    }
    assert parse_also({"schema": 1, "games": {QUEST: {"epic": ["a"], "steam": ["1"], "new": ["2"]}, BARE: {}}}) == {
        QUEST: (("steam", "1"), ("epic", "a"))
    }
    assert parse_also({"schema": 1, "games": {QUEST: {"gog": ["a/b", 7, "ok_1"], "ps": ["../x"]}}}) == {
        QUEST: (("ps", ""), ("gog", "ok_1"))
    }
    atlas = _atlas(tmp_path, {**FILES, **SHEETS})
    atlas.refresh()
    assert atlas.similar(EDITION) == [BARE] and atlas.popularity(EDITION) == (70, 40)
    assert atlas.stores(QUEST) == ("Steam",) and atlas.similar(BARE) == [] and atlas.stores(BARE) == ()
    entry = atlas.get(QUEST)
    assert entry is not None and (entry.critics, entry.critics_count, entry.critics_source) == (84, 27, "OpenCritic")


def test_the_pages_of_a_game_show_what_atlas_adds(tmp_path: Path) -> None:
    client, runtime = _shelf(tmp_path)
    runtime.atlas = runtime.projection.atlas = _atlas(tmp_path, {**FILES, **SHEETS})
    runtime.atlas.refresh()
    runtime.atlas.sides["similar"].data[BARE] = bytes.fromhex(QUEST + "5A")
    page = client.get(f"/admin/library/{BARE}").text
    assert "日本語" in page and "Games like it, here" not in page  # QUEST is not in this library
    runtime.atlas.sides["similar"].data[BARE] = bytes.fromhex(BARE + "5A")  # itself is never one
    assert "Games like it, here" not in client.get(f"/admin/library/{BARE}").text


def test_titledb_says_how_many_when_the_modes_only_say_several(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    (tmp_path / "games" / f"Aurora Quest [{QUEST}][v0].nsp").write_bytes(b"base")
    runtime: Runtime = client.app.state.runtime  # type: ignore[attr-defined]
    runtime.atlas = runtime.projection.atlas = _atlas(tmp_path)
    runtime.atlas.refresh()
    runtime.cycle(batch=5)
    sheet = runtime.projection.title(QUEST)
    assert sheet is not None and sheet.players is not None
    assert (sheet.players.max, sheet.players.online) == (4, True)


def test_the_sheet_a_console_reads_says_what_atlas_adds(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    (tmp_path / "games" / f"Aurora Quest [{QUEST}][v0].nsp").write_bytes(b"base")
    runtime: Runtime = client.app.state.runtime  # type: ignore[attr-defined]
    runtime.atlas = runtime.projection.atlas = _atlas(tmp_path, {**FILES, **SHEETS})
    runtime.atlas_images = runtime.projection.atlas_images = _images(tmp_path)
    runtime.atlas.refresh()
    runtime.cycle(batch=5)
    runtime.cycle(batch=5)  # the cover comes with the second pass
    sheet = runtime.projection.title(QUEST)
    assert sheet is not None and sheet.scores is not None and sheet.popularity is not None
    assert [(s.source, s.by, s.score, s.count) for s in sheet.scores] == [
        ("OpenCritic", "critics", 84, 27),
        ("IGDB", "players", 89, 1915),
        ("Steam", "players", 90, 100),
    ]
    assert (sheet.popularity.score, sheet.popularity.trend) == (70, 40)
    assert sheet.similar == [BARE]  # the toolkit keeps of them what it serves to the caller
    assert [(s.store, s.name, s.url) for s in sheet.also_on or ()] == [
        ("steam", "Steam", "https://store.steampowered.com/app/7")
    ]
    assert [(c.about, c.source) for c in sheet.credits or ()] == [
        ("icon", "IGDB"),
        ("scores", "OpenCritic"),
        ("scores", "IGDB"),
        ("scores", "Steam"),
    ]
    # A figure that moves every day changes the sheet where it is, and sends no console to read the library again.
    changes: list[object] = []
    runtime.projection.library.subscribe(changes.append)
    runtime.atlas.sides["popular"].data[QUEST] = (71, -3)
    runtime.cycle(batch=5)
    moved = runtime.projection.title(QUEST)
    assert moved is sheet, "another object"
    assert (sheet.popularity.score, sheet.popularity.trend) == (71, -3)
    assert not changes, changes
    runtime.atlas.sides["also"].data[QUEST] = (("steam", "7"), ("gog", ""))
    runtime.cycle(batch=5)
    again = runtime.projection.title(QUEST)
    assert again is not None and again is not sheet and changes
    assert [(s.store, s.url) for s in again.also_on or ()] == [
        ("steam", "https://store.steampowered.com/app/7"),
        ("gog", None),
    ]


def test_a_text_keeps_the_credit_its_source_gave_it() -> None:
    told = Sheet(
        QUEST,
        summary="A quest at dawn.",
        credits=(
            ("summary", "Example Encyclopedia", "https://encyclopedia.example.org/quest", "CC-BY-SA-4.0"),
            ("description", "Example Store", None, None),
            ("scores", "Example Press", None, None),
        ),
    )
    scores = [TitleScores(source="Example Press", by="critics", score=82)]
    credits = _credits(
        scores, {"summary": "source:near", "description": "source:other", "icon": "atlas"}, {"source:near": told}
    )
    assert [(c.about, c.source, c.url, c.license) for c in credits] == [
        ("summary", "Example Encyclopedia", "https://encyclopedia.example.org/quest", "CC-BY-SA-4.0"),
        ("icon", "IGDB", None, None),
        ("scores", "Example Press", None, None),
    ]
    assert _credits([], {"summary": "source:other"}, {"source:near": told}) == []
