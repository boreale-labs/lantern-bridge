# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The eShop's description and screenshots, read at Nlib game by game when the operator turned that on, and the
first lines of Wikipedia that Atlas publishes. No test touches the network."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from lantern_bridge import nlib as store
from lantern_bridge.atlas import SUMMARY_LICENSE, parse_summaries
from lantern_bridge.config import Config, ConfigError, load, save
from lantern_bridge.nlib import AGENT, HOST, MAX_SHOTS, Nlib, discard
from lantern_bridge.sources.sheets import Picture, Sheet
from test_admin import _admin, _client
from test_atlas import QUEST
from test_atlas_images import jpeg
from test_atlas_sides import FILES, SHEETS, _atlas

OTHER = "0100BBBB00000000"
TALE = "Cross the frozen valley with Mila and her lantern.\r\n\r\n\r\n\r\nEvery night the aurora shows a new path."
WIKI = "https://en.wikipedia.org/wiki/Aurora_Quest"


def sheet_of(title_id: str, shots: int = 2, **more: Any) -> dict[str, Any]:
    return {
        "id": title_id,
        "name": "Aurora Quest™",
        "description": TALE,
        "intro": "A lantern against the long night",
        "screens": {"count": shots, "screenshots": [f"http://evil.example.org/{n}" for n in range(shots)]},
        **more,
    }


def _nlib(
    tmp_path: Path,
    seen: list[httpx.Request] | None = None,
    *,
    games: dict[str, dict[str, Any]] | None = None,
    status: int = 200,
    image: bytes | None = None,
    cap_mib: int = 64,
) -> Nlib:
    known = {QUEST: sheet_of(QUEST)} if games is None else games

    def answer(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if status != 200:
            return httpx.Response(status, headers={"location": "https://elsewhere.example.org/"})
        parts = request.url.path.strip("/").split("/")
        if parts[1] not in known:
            return httpx.Response(404, json={"success": False, "error": "Game not found"})
        if len(parts) == 2:
            return httpx.Response(200, json=known[parts[1]])
        data = image if image is not None else jpeg(1280, 720, int(parts[3]))
        return httpx.Response(200, content=data, headers={"content-type": "image/jpeg"})

    client = httpx.Client(transport=httpx.MockTransport(answer), headers={"User-Agent": AGENT})
    return Nlib(tmp_path / "nlib", cap_mib=cap_mib, client=client, pause=0)


def test_a_game_is_asked_once_under_the_bridges_name_and_kept(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    nlib = _nlib(tmp_path, seen)
    assert nlib.due(QUEST) and nlib.read(QUEST)
    assert str(seen[0].url) == f"{HOST}/nx/{QUEST}" and seen[0].headers["user-agent"].startswith("lantern-bridge/")
    assert "github.com/boreale-labs/lantern-bridge" in seen[0].headers["user-agent"]
    words = nlib.words(QUEST)
    assert words is not None and words.intro == "A lantern against the long night"
    # the eShop's line ends and runs of empty lines are tidied
    assert (
        words.description
        == "Cross the frozen valley with Mila and her lantern.\n\nEvery night the aurora shows a new path."
    )
    assert not nlib.due(QUEST) and nlib.wanted(QUEST) == [1, 2] and len(nlib) == 1
    nlib.save()
    again = _nlib(tmp_path, seen)  # a restart asks nothing again
    assert again.words(QUEST) == words and not again.due(QUEST) and len(seen) == 1


def test_a_screenshot_is_taken_at_an_address_built_here_never_at_one_nlib_names(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    nlib = _nlib(tmp_path, seen)
    nlib.read(QUEST)
    stored = nlib.fetch(QUEST, 2)
    assert stored is not None and (stored.width, stored.height) == (1280, 720)
    assert [str(r.url) for r in seen] == [f"{HOST}/nx/{QUEST}", f"{HOST}/nx/{QUEST}/screen/2"]
    assert stored.path.name == f"{stored.sha256}.jpg" and nlib.wanted(QUEST) == [1]
    assert [n for n, _ in nlib.shots(QUEST)] == [2]
    assert nlib.fetch(QUEST, 3) is None and nlib.fetch(OTHER, 1) is None and len(seen) == 2  # never said: never asked
    nlib.save()
    assert [n for n, _ in _nlib(tmp_path).shots(QUEST)] == [2]


def test_only_the_base_games_of_the_switch_are_ever_asked_about(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    nlib = _nlib(tmp_path, seen)
    for title_id in ("0100AAAA00000800", "0100AAAA00001001", "0400AAAA00000001", "../../etc", QUEST.lower(), ""):
        assert not nlib.due(title_id) and not nlib.read(title_id)
    assert seen == []


def test_what_nlib_answers_is_read_defensively(tmp_path: Path) -> None:
    shouting = _nlib(tmp_path / "a", games={QUEST: sheet_of(QUEST, 99, intro="STEP INTO A WORLD", description=7)})
    assert shouting.read(QUEST) and shouting.words(QUEST) is None  # capitals are not a summary; 7 is not a text
    assert shouting.wanted(QUEST) == list(range(1, MAX_SHOTS + 1))  # never more than six a game
    another = _nlib(tmp_path / "b", games={QUEST: sheet_of(OTHER)})  # the sheet of another game
    assert not another.read(QUEST) and another.words(QUEST) is None and another.error
    long = _nlib(tmp_path / "c", games={QUEST: sheet_of(QUEST, description="word " * 5000, screens="no")})
    assert long.read(QUEST) and long.wanted(QUEST) == []
    text = long.words(QUEST)
    assert text is not None and text.description is not None and len(text.description) <= store.MAX_TEXT + 1
    assert text.description.endswith("word…")
    huge = _nlib(tmp_path / "d", games={QUEST: sheet_of(QUEST, description="x" * (300 << 10))})
    assert not huge.read(QUEST) and huge.error is not None and "larger" in huge.error


def test_a_game_nlib_does_not_know_waits_a_month_and_a_failure_a_day(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    nlib = _nlib(tmp_path, seen, games={})
    assert nlib.read(QUEST) and nlib.words(QUEST) is None and not nlib.due(QUEST) and nlib.error is None
    assert len(nlib) == 0 and nlib.asked == 1
    nlib.save()
    assert not _nlib(tmp_path, seen, games={}).due(QUEST) and len(seen) == 1  # remembered over a restart
    for status in (500, 302, 429):
        broken = _nlib(tmp_path / str(status), status=status)
        assert not broken.read(QUEST) and not broken.due(QUEST) and broken.error
        assert 0 < broken._later[QUEST] - time.time() <= 86400


def test_what_is_not_an_image_or_too_big_is_not_kept(tmp_path: Path) -> None:
    for n, body in enumerate((b"<html>no</html>", jpeg(1, 1) + b"x" * (2 << 20), b"GIF89a" + b"\0" * 20)):
        nlib = _nlib(tmp_path / str(n), image=body)
        nlib.read(QUEST)
        assert nlib.fetch(QUEST, 1) is None and nlib.wanted(QUEST) == [2]  # the first waits for its next try
        assert not list((tmp_path / str(n) / "nlib").glob("*.*"))


def test_a_full_folder_takes_no_more_and_a_game_that_left_gives_its_room_back(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    nlib = _nlib(tmp_path, seen, games={QUEST: sheet_of(QUEST), OTHER: sheet_of(OTHER)})
    nlib.read(QUEST)
    nlib.read(OTHER)
    assert nlib.fetch(QUEST, 1) is not None
    nlib.cap = nlib.total  # full
    asked = len(seen)
    assert nlib.full and nlib.wanted(QUEST) == [] and nlib.fetch(OTHER, 1) is None and len(seen) == asked
    nlib.keep({OTHER})  # the first game left the library
    assert nlib.words(QUEST) is None and nlib.shots(QUEST) == [] and len(nlib.evicted()) == 1
    assert nlib.total < nlib.cap
    assert nlib.fetch(OTHER, 1) is not None
    assert len(list((tmp_path / "nlib").glob("*.jpg"))) == 1  # the file of the game that left is gone


def test_a_folder_of_a_newer_schema_is_read_as_absent_and_never_written_over_or_removed(tmp_path: Path) -> None:
    folder = tmp_path / "nlib"
    folder.mkdir()
    (folder / "index.json").write_text(json.dumps({"schema": 9, "games": {}, "future": True}))
    seen: list[httpx.Request] = []
    nlib = _nlib(tmp_path, seen)
    assert not nlib.due(QUEST) and not nlib.read(QUEST) and seen == []
    nlib.save()
    discard(folder)
    assert json.loads((folder / "index.json").read_text())["schema"] == 9


def test_turned_off_the_folder_is_removed(tmp_path: Path) -> None:
    nlib = _nlib(tmp_path)
    nlib.read(QUEST)
    nlib.fetch(QUEST, 1)
    nlib.save()
    assert (tmp_path / "nlib" / "index.json").is_file()
    discard(tmp_path / "nlib")
    discard(tmp_path / "nlib")  # nothing there: nothing happens
    assert not (tmp_path / "nlib").exists()


def test_the_setting_is_off_by_default_kept_in_the_file_and_checked(tmp_path: Path) -> None:
    config = Config(uid="0c9c2a8e-5d3a-4c7e-8b0a-6f1d2e3c4b5a")
    assert config.nlib is False and config.nlib_mib == 1024
    path = tmp_path / "config.toml"
    save(path, Config(uid=config.uid, nlib=True, nlib_mib=64))
    loaded = load(path)
    assert loaded.nlib is True and loaded.nlib_mib == 64
    for bad in ("nlib = 3", "nlib_mib = 4", "nlib_mib = 999999", 'nlib_mib = "x"'):
        path.write_text(f'schema = 1\nuid = "{config.uid}"\n{bad}\n')
        with pytest.raises(ConfigError):
            load(path)


# -- in the library ------------------------------------------------------------------------------


def _shelf(tmp_path: Path, seen: list[httpx.Request] | None = None, **more: Any) -> TestClient:
    client = _admin(_client(tmp_path, sources=True))
    (tmp_path / "games" / f"Aurora Quest [{QUEST}][v0].nsp").write_bytes(b"base")
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    runtime.nlib = runtime.projection.nlib = _nlib(tmp_path, seen, **more)
    runtime.cycle(batch=5)
    return client


def test_with_the_setting_off_nlib_is_never_called_and_nothing_is_kept(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    (tmp_path / "games" / f"Aurora Quest [{QUEST}][v0].nsp").write_bytes(b"base")
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    runtime.cycle(batch=5)
    assert runtime.nlib is None and runtime.projection.fetch_nlib() == 0
    sheet = runtime.projection.title(QUEST)
    assert sheet.description is None and sheet.screenshots is None
    assert not (Path(runtime.state_dir) / "nlib").exists()
    assert "Nlib" not in client.get(f"/admin/library/{QUEST}").text


def test_the_eshops_words_and_screenshots_fill_the_sheet_served_from_the_bridge(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    client = _shelf(tmp_path, seen)
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    runtime.cycle(batch=5)
    sheet = runtime.projection.title(QUEST)
    assert (
        sheet.description.startswith("Cross the frozen valley") and sheet.summary == "A lantern against the long night"
    )
    assert sheet.screenshots is not None and len(sheet.screenshots) == 2
    base = runtime.projection.library.base
    assert all(shot.url.startswith(f"{base}/v1/media/") and shot.sha256 for shot in sheet.screenshots)
    assert (sheet.screenshots[0].width, sheet.screenshots[0].height) == (1280, 720)
    where = runtime.projection.provenance[QUEST]
    assert where["description"] == where["summary"] == where["screenshots"] == "nlib"
    assert {r.url.host for r in seen} == {"api.nlib.cc"} and len(seen) == 3  # the game, then its two screenshots
    runtime.cycle(batch=5)
    assert len(seen) == 3  # nothing more to ask
    page = client.get(f"/admin/library/{QUEST}")
    assert "Cross the frozen valley" in page.text and "Nlib · eShop" in page.text and "api.nlib.cc" not in page.text
    shot = client.get(f"/admin/library/{QUEST}/image/shot-1")
    assert shot.status_code == 200 and shot.content.startswith(b"\xff\xd8")


def test_a_pass_makes_a_few_requests_at_most(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    client = _shelf(tmp_path, seen, games={QUEST: sheet_of(QUEST, 6)})
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    assert seen == []  # the game is not served yet: nothing is asked of a file being read
    runtime.cycle(batch=5)
    assert len(seen) == 4  # one pass: the game and three screenshots
    assert len(runtime.projection.title(QUEST).screenshots) == 3
    runtime.cycle(batch=5)
    runtime.cycle(batch=5)
    assert len(seen) == 7 and len(runtime.projection.title(QUEST).screenshots) == 6


def test_a_game_its_source_describes_and_shows_is_never_told_to_nlib(tmp_path: Path) -> None:
    from lantern._generated.models import Image
    from lantern.server.files import FileRef

    seen: list[httpx.Request] = []
    client = _admin(_client(tmp_path, sources=True))
    (tmp_path / "games" / f"Aurora Quest [{QUEST}][v0].nsp").write_bytes(b"base")
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    projection = runtime.projection
    picture = Picture("https://shop.example.org/shot.png", 8, 8)
    projection.sheets = {"games": {QUEST: Sheet(QUEST, description="The shop's own words.", screenshots=(picture,))}}
    ref = FileRef.of_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 8, "image/png")
    name = projection.library.add_media(ref, "png")
    projection._pictures[("games", picture.address)] = Image(
        url=f"{projection.library.base}/v1/media/{name}", width=8, height=8, sha256=ref.sha256
    )
    runtime.nlib = projection.nlib = _nlib(tmp_path, seen)
    runtime.cycle(batch=5)
    assert seen == [] and projection.title(QUEST).description == "The shop's own words."
    assert projection.provenance[QUEST]["screenshots"] == "source:games"
    # a source that describes the game but shows nothing: its words stay, Nlib's screenshots are added
    projection.sheets = {"games": {QUEST: Sheet(QUEST, description="The shop's own words.")}}
    runtime.cycle(batch=5)
    runtime.cycle(batch=5)
    sheet = projection.title(QUEST)
    assert sheet.description == "The shop's own words." and len(sheet.screenshots) == 2
    assert projection.provenance[QUEST]["description"] == "source:games"


def test_nlib_out_of_reach_changes_nothing_and_says_so_on_its_page(tmp_path: Path) -> None:
    client = _shelf(tmp_path, status=503)
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    runtime.cycle(batch=5)
    sheet = runtime.projection.title(QUEST)
    assert sheet is not None and sheet.description is None and sheet.screenshots is None
    assert client.get(f"/admin/library/{QUEST}").status_code == 200
    page = client.get("/admin/config/atlas").text
    assert "What the bridge read at Nlib" in page and "answered 503" in page


def test_the_setting_is_on_the_game_details_page_and_in_the_api_off_by_default(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    page = client.get("/admin/config/atlas").text
    assert "Screenshots and description from the eShop" in page and "api.nlib.cc" in page
    assert 'name="nlib" checked' not in page and "What the bridge read at Nlib" not in page
    assert client.app.state.runtime.config.nlib is False  # type: ignore[attr-defined]


# -- Wikipedia's first lines, from Atlas ---------------------------------------------------------

SUMMARIES = {
    "schema": 1,
    "platform": "switch",
    "license": "CC-BY-SA-4.0 (Wikipedia)",
    "games": {
        QUEST: {
            "en": {"text": " Aurora Quest is a 2017 platform game. ", "url": WIKI},
            "fr": {
                "text": "Aurora Quest est un jeu de plates-formes.",
                "url": "https://fr.wikipedia.org/wiki/Aurora_Quest",
            },
            "de": {"text": "Ohne Seite.", "url": "https://example.org/wiki/x"},
            "it": {"text": "", "url": "https://it.wikipedia.org/wiki/x"},
            "ja": "no",
        },
        OTHER: {"en": {"text": "No page to credit."}},
        "junk": {"en": {"text": "x", "url": WIKI}},
    },
}


def test_a_summary_is_only_read_with_the_page_that_credits_it() -> None:
    found = parse_summaries(SUMMARIES)
    assert found is not None and set(found) == {QUEST} and set(found[QUEST]) == {"en", "fr"}
    assert found[QUEST]["en"] == ("Aurora Quest is a 2017 platform game.", WIKI)
    assert parse_summaries({"schema": 2, "games": {}}) is None and parse_summaries([]) is None


def test_a_summary_comes_in_the_language_asked_else_in_english_with_its_licence(tmp_path: Path) -> None:
    atlas = _atlas(tmp_path, {**FILES, "summaries": SUMMARIES})
    atlas.refresh()
    french = atlas.summary(QUEST, "fr-CA")
    assert french is not None and french.lang == "fr" and french.url.startswith("https://fr.wikipedia.org/wiki/")
    english = atlas.summary(QUEST.lower(), "ja")
    assert english is not None and (english.lang, english.url, english.license) == ("en", WIKI, SUMMARY_LICENSE)
    assert atlas.summary(OTHER, "en") is None and atlas.summary("0100000000000000") is None


def test_until_atlas_publishes_its_summaries_nothing_is_wrong_and_nothing_is_said(tmp_path: Path) -> None:
    atlas = _atlas(tmp_path, {**FILES, **SHEETS})  # every file but summaries.json, which answers 404
    assert atlas.refresh() and atlas.errors == [] and atlas.summary(QUEST, "en") is None
    assert not (tmp_path / "atlas-summaries.json").exists()
    # once a copy is held, a file that cannot be read again is a failure like any other, and the copy stays
    atlas = _atlas(tmp_path, {**FILES, "summaries": SUMMARIES})
    atlas.refresh()
    gone = _atlas(tmp_path, {**FILES, **SHEETS})
    gone.refresh()
    assert gone.summary(QUEST, "en") is not None and [kind for kind, _ in gone.errors] == ["summaries"]


def test_the_page_of_a_game_shows_wikipedias_lines_with_their_page_and_licence(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    (tmp_path / "games" / f"Aurora Quest [{QUEST}][v0].nsp").write_bytes(b"base")
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    runtime.atlas = runtime.projection.atlas = _atlas(tmp_path, {**FILES, "summaries": SUMMARIES})
    runtime.atlas.refresh()
    runtime.cycle(batch=5)
    page = client.get(f"/admin/library/{QUEST}").text
    assert "Aurora Quest is a 2017 platform game." in page
    assert f'<a href="{WIKI}" rel="noreferrer">Text from Wikipedia</a>' in page
    assert 'href="https://creativecommons.org/licenses/by-sa/4.0/"' in page and "CC BY-SA 4.0" in page
    # the sheet served to the consoles carries the English lines, and never without their credit
    sheet = runtime.projection.title(QUEST)
    assert sheet.summary == "Aurora Quest is a 2017 platform game." and sheet.description is None
    credits = [(c.about, c.source, c.url, c.license) for c in sheet.credits or ()]
    assert [c for c in credits if c[0] == "summary"] == [("summary", "Wikipedia", WIKI, "CC-BY-SA-4.0")]
    french = client.get(f"/admin/library/{QUEST}", headers={"Accept-Language": "fr"}).text
    assert "fr.wikipedia.org/wiki/Aurora_Quest" in french and "Aurora Quest is a 2017" not in french
    # what the eShop says, once read, takes the place: the page shows one text
    runtime.nlib = runtime.projection.nlib = _nlib(tmp_path)
    runtime.cycle(batch=5)
    page = client.get(f"/admin/library/{QUEST}").text
    assert "Cross the frozen valley" in page and "Text from Wikipedia" not in page
    assert runtime.projection.title(QUEST).description.startswith("Cross the frozen valley")
