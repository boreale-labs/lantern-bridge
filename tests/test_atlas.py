"""Atlas: the copy of its games file, its refresh, and the sheets it fills in. No test touches the network."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from lantern_bridge.atlas import DEFAULT_URL, FALLBACK_URL, MAX_BYTES, Atlas, _entry, parse
from lantern_bridge.config import Config, load, save
from test_admin import _admin, _client

QUEST = "0100AAAA00000000"
DOC = {
    "schema": 1,
    "platform": "switch",
    "games": {
        QUEST: {
            "name": "Aurora Quest™",
            "series": [["Q1", "Aurora"]],
            "developers": [["Q2", "Boreal Works"]],
            "publishers": [["Q3", "Northern Lights"]],
            "genres": [["Q4", "platformer"], ["Q5", "3D"]],
            "modes": [["Q6", "single-player video game"], ["Q7", "online co-op mode"]],
            "steam": {"app": 7, "positive": 90, "negative": 10},
            "qid": "Q123456",
            "release": 20171027,
            "themes": [["1", "Action"], ["17", "Fantasy"]],
            "keywords": [["87", "dinosaurs"], ["88", "action"]],
            "perspectives": [["2", "Third person"]],
            "igdb_rating": [89, 1915],
            "igdb_cover": "co1mxf",
            "unknown_future_key": 1,
        },
        "0100BBBB00000000": {"name": "Sparse"},
        "nonsense": {"name": "x"},
        "0100CCCC00000000": {"name": ""},
    },
}


def _transport(
    document: object = DOC, *, status: int = 200, etag: str = '"v1"', seen: list[httpx.Request] | None = None
) -> httpx.MockTransport:
    def answer(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.headers.get("if-none-match") == etag and status == 200:
            return httpx.Response(304)
        body = document if isinstance(document, bytes) else json.dumps(document).encode()
        return httpx.Response(status, content=body, headers={"etag": etag})

    return httpx.MockTransport(answer)


def _atlas(tmp_path: Path, transport: httpx.MockTransport) -> Atlas:
    return Atlas(
        tmp_path / "atlas.json", "https://atlas.example.org/games.json", client=httpx.Client(transport=transport)
    )


def test_the_games_file_is_read_defensively() -> None:
    games = parse(DOC)
    assert games is not None and sorted(games) == [QUEST, "0100BBBB00000000"]  # a bad id or an empty name is skipped
    quest = _entry(games[QUEST])
    assert quest is not None and quest.name == "Aurora Quest™" and quest.genres == ("platformer", "3D")
    assert quest.rating == 90 and quest.qid == "Q123456" and quest.release == "2017-10-27"
    assert quest.themes == ("Action", "Fantasy") and quest.perspectives == ("Third person",)
    assert quest.igdb_rating == 89 and quest.igdb_votes == 1915 and quest.players == (1, None, True)
    # one list of words, once each (the keyword "action" repeats the theme "Action")
    assert quest.tags == ["platformer", "3D", "Action", "Fantasy", "Third person", "Aurora", "dinosaurs"]
    sparse = _entry(games["0100BBBB00000000"])
    assert sparse is not None and sparse.genres == () and sparse.rating is None and sparse.qid is None
    assert sparse.release is None and sparse.igdb_rating is None and sparse.players is None and sparse.tags == []
    assert parse({**DOC, "schema": 2}) is None  # a newer schema is treated as absent
    assert parse({**DOC, "schema": True}) is None and parse([]) is None and parse({"schema": 1, "games": []}) is None


def test_a_field_that_is_not_what_it_should_be_is_skipped_not_raised() -> None:
    odd = _entry(
        {
            "name": "Odd",
            "qid": "not-a-qid",
            "release": 20211340,  # no such day
            "igdb_rating": [150, 3],
            "themes": "Action",
            "keywords": [["1"], 5, ["2", ""]],
            "perspectives": None,
            "modes": [["Q1", "single-player"]],
        }
    )
    assert odd is not None and odd.qid is None and odd.release is None and odd.igdb_rating is None
    assert odd.themes == () and odd.keywords == () and odd.perspectives == () and odd.players == (1, 1, None)
    for rating in ([89], [89, -1], [True, 5], ["89", 5], [89, 0], 89):
        entry = _entry({"name": "x", "igdb_rating": rating})
        assert entry is not None and entry.igdb_rating is None
    for release in (True, "20171027", 2017.5, 0):
        entry = _entry({"name": "x", "release": release})
        assert entry is not None and entry.release is None


def test_the_entries_are_built_when_asked_not_before(tmp_path: Path) -> None:
    atlas = _atlas(tmp_path, _transport())
    atlas.refresh()
    assert len(atlas) == 2 and atlas._state[1] == {}  # nothing typed yet
    first = atlas.get(QUEST)
    assert first is not None and list(atlas._state[1]) == [QUEST]
    assert atlas.get(QUEST.lower()) is first  # built once
    assert atlas.get("0100FFFF00000000") is None
    atlas._client = httpx.Client(transport=_transport(etag='"v2"'))
    assert atlas.refresh()  # a new document: the entries built from the old one are not kept
    assert atlas._state[1] == {}
    again = _atlas(tmp_path, _transport(status=500))  # from the copy on disk, lazily too
    assert len(again) == 2 and again._state[1] == {}


def test_a_newer_schema_or_an_unknown_key_is_not_fatal(tmp_path: Path) -> None:
    newer = {**DOC, "schema": 2, "games": {QUEST: {"name": "From the future"}}}
    atlas = _atlas(tmp_path, _transport(newer))
    assert not atlas.refresh() and len(atlas) == 0 and not (tmp_path / "atlas.json").exists()  # never written back
    atlas = _atlas(tmp_path, _transport(DOC))
    atlas.refresh()
    atlas._client = httpx.Client(transport=_transport(newer, etag="new"))
    assert not atlas.refresh() and len(atlas) == 2  # the copy it has stays
    saved = json.loads((tmp_path / "atlas.json").read_text())
    assert saved["atlas"]["games"][QUEST]["unknown_future_key"] == 1  # a key it does not know is kept in the copy
    assert saved["atlas"]["games"][QUEST]["igdb_cover"] == "co1mxf"


def test_the_default_address_is_jsdelivr_with_github_as_the_fallback(tmp_path: Path) -> None:
    assert DEFAULT_URL.startswith("https://cdn.jsdelivr.net/gh/boreale-labs/Atlas@data/")
    assert FALLBACK_URL.startswith("https://raw.githubusercontent.com/boreale-labs/Atlas/data/")
    seen: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/games.json"):  # the small files beside it are tested below
            seen.append(request.url.host)
        if request.url.host == "cdn.jsdelivr.net":
            return httpx.Response(503)
        return httpx.Response(200, content=json.dumps(DOC).encode(), headers={"etag": '"gh"'})

    atlas = Atlas(tmp_path / "atlas.json", client=httpx.Client(transport=httpx.MockTransport(answer)))
    assert atlas.refresh() and seen == ["cdn.jsdelivr.net", "raw.githubusercontent.com"]
    assert atlas.error is None and atlas.source == FALLBACK_URL and len(atlas) == 2
    # the ETag belongs to the address that gave it: the next try at jsDelivr does not send GitHub's
    requests: list[httpx.Request] = []

    def refuse(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/games.json"):
            requests.append(request)
        return httpx.Response(503)

    atlas._client = httpx.Client(transport=httpx.MockTransport(refuse))
    assert not atlas.refresh()
    assert len(requests) == 2 and "if-none-match" not in requests[0].headers
    assert requests[1].headers["if-none-match"] == '"gh"'
    assert "503" in str(atlas.error) and len(atlas) == 2


def test_an_address_the_operator_chose_has_no_fallback(tmp_path: Path) -> None:
    atlas = _atlas(tmp_path, _transport(status=500))
    assert atlas.fallback is None and not atlas.refresh() and atlas.error


def test_refresh_keeps_a_copy_and_asks_again_politely(tmp_path: Path) -> None:
    everything: list[httpx.Request] = []
    atlas = _atlas(tmp_path, _transport(seen=everything))
    seen = everything[:1]
    assert atlas.due() and atlas.refresh() and len(atlas) == 2 and atlas.error is None
    entry = atlas.get(QUEST.lower())
    assert entry is not None and entry.name == "Aurora Quest™"
    assert not atlas.refresh()  # 304: nothing changed
    seen = [r for r in everything if r.url.path.endswith("/games.json")]
    assert seen[1].headers["if-none-match"] == '"v1"' and not atlas.due()
    again = _atlas(tmp_path, _transport(status=500))  # a new process starts from the copy on disk
    assert len(again) == 2 and again.get(QUEST) is not None and again.fetched is not None


def test_a_failed_fetch_keeps_the_copy_and_says_why(tmp_path: Path) -> None:
    atlas = _atlas(tmp_path, _transport())
    atlas.refresh()
    atlas._client = httpx.Client(transport=_transport(status=503, etag="x"))
    assert not atlas.refresh() and "503" in (atlas.error or "") and len(atlas) == 2
    for bad in (b"not json", json.dumps({**DOC, "schema": 9}).encode(), b"x" * (MAX_BYTES + 1)):
        atlas._client = httpx.Client(transport=_transport(bad, etag="y"))
        assert not atlas.refresh() and atlas.error and len(atlas) == 2


def test_a_copy_of_another_version_is_ignored(tmp_path: Path) -> None:
    (tmp_path / "atlas.json").write_text(json.dumps({"schema": 99, "atlas": DOC}))
    assert len(_atlas(tmp_path, _transport(status=500))) == 0
    (tmp_path / "atlas.json").write_text("garbage")
    assert len(_atlas(tmp_path, _transport(status=500))) == 0


def test_the_setting_is_on_by_default_and_kept_in_the_file(tmp_path: Path) -> None:
    assert Config(uid="0c9c2a8e-5d3a-4c7e-8b0a-6f1d2e3c4b5a").atlas is True
    path = tmp_path / "config.toml"
    save(path, Config(uid="0c9c2a8e-5d3a-4c7e-8b0a-6f1d2e3c4b5a", atlas=False))
    assert "atlas = false" in path.read_text() and load(path).atlas is False


def _shelf(tmp_path: Path) -> TestClient:
    client = _admin(_client(tmp_path, sources=True))
    (tmp_path / "games" / f"Aurora Quest [{QUEST}][v0].nsp").write_bytes(b"base")
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    runtime.atlas = runtime.projection.atlas = _atlas(tmp_path, _transport())
    runtime.atlas.refresh()
    runtime.cycle(batch=5)
    return client


def test_atlas_fills_the_sheet_of_a_title_the_sources_say_nothing_of(tmp_path: Path) -> None:
    client = _shelf(tmp_path)
    sheet = client.app.state.runtime.projection.title(QUEST)  # type: ignore[attr-defined]
    assert sheet is not None and sheet.name == "Aurora Quest™"
    assert (
        sheet.developer == "Boreal Works"
        and sheet.publisher == "Northern Lights"
        and sheet.genres == ["platformer"]
        and sheet.tags == ["platformer", "3D", "Action", "Fantasy", "Third person", "Aurora", "dinosaurs"]
    )
    assert sheet.atlas == "Q123456" and sheet.release == "2017-10-27"
    assert sheet.players is not None and (sheet.players.min, sheet.players.max, sheet.players.online) == (1, None, True)
    page = client.get(f"/admin/library/{QUEST}")
    assert "From Atlas" in page.text and "Aurora" in page.text and "90%" in page.text and "single-player" in page.text
    assert (
        "2017-10-27" in page.text and "Third person" in page.text and "89 / 100" in page.text and "Q123456" in page.text
    )


def test_with_the_setting_off_nothing_is_added(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    (tmp_path / "games" / f"Aurora Quest [{QUEST}][v0].nsp").write_bytes(b"base")
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    runtime.atlas = runtime.projection.atlas = None
    runtime.cycle(batch=5)
    sheet = runtime.projection.title(QUEST)
    assert sheet is not None and sheet.genres is None and sheet.developer is None
    assert "From Atlas" not in client.get(f"/admin/library/{QUEST}").text


def test_wikidatas_genre_labels_become_lanterns_genres() -> None:
    from lantern_bridge.atlas import genres_of

    assert genres_of(("collect-a-thon platformer", "3D platform game")) == ["platformer"]
    assert genres_of(("action-adventure game", "post-apocalyptic video game")) == ["adventure", "action"]
    assert genres_of(("farming simulator", "party video game")) == ["simulation", "party"]
    assert genres_of(("something nobody mapped",)) == []


def test_the_library_filters_by_genre_from_the_sheets(tmp_path: Path) -> None:
    client = _shelf(tmp_path)
    shelf = client.get("/admin/library")
    assert 'name="genre"' in shelf.text and "platformer" in shelf.text
    assert "Aurora Quest" in client.get("/admin/library?genre=platformer").text
    assert "Aurora Quest" not in client.get("/admin/library?genre=rpg").text
    assert 'href="/admin/library"' in client.get("/admin/").text  # the tiles of the overview lead to the shelf


def test_a_sheet_is_merged_field_by_field_and_says_where_each_field_comes_from(tmp_path: Path) -> None:
    from lantern_bridge.sources.sheets import Sheet

    client = _shelf(tmp_path)
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    where = runtime.projection.provenance[QUEST]
    assert where["name"] == "atlas" and where["publisher"] == "atlas" and where["players"] == "atlas"
    # A source that gives a summary and a developer, and no publisher: the publisher stays Atlas's.
    runtime.projection.sheets = {"games": {QUEST: Sheet(QUEST, summary="A quest.", developer="Local Studio")}}
    runtime.projection._refresh_titles()
    sheet = runtime.projection.title(QUEST)
    assert sheet is not None and sheet.summary == "A quest." and sheet.developer == "Local Studio"
    assert sheet.publisher == "Northern Lights" and sheet.name == "Aurora Quest™" and sheet.atlas == "Q123456"
    where = runtime.projection.provenance[QUEST]
    assert where["summary"] == where["developer"] == "source:games"
    assert where["publisher"] == where["name"] == where["release"] == "atlas"
    page = client.get(f"/admin/library/{QUEST}")
    assert "Where the sheet comes from" in page.text and "games" in page.text
    # With neither a source nor Atlas, the name of the file is the last resort and says so.
    runtime.projection.sheets = {}
    runtime.projection.atlas = None
    runtime.projection._titles.clear()
    runtime.projection._refresh_titles()
    assert runtime.projection.provenance[QUEST] == {"name": "filename"}


def test_a_reading_asked_for_takes_the_files_whole_and_from_github_first(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    atlas = Atlas(tmp_path / "atlas.json", client=httpx.Client(transport=_transport(seen=seen)))
    atlas.refresh()
    del seen[:]
    atlas.refresh(anew=True)
    assert str(seen[0].url) == FALLBACK_URL  # jsDelivr may hold a branch for hours
    assert all("if-none-match" not in request.headers for request in seen)
    assert atlas.source == FALLBACK_URL and len(atlas) == 2


def test_a_reading_asked_for_that_fails_keeps_what_was_there(tmp_path: Path) -> None:
    atlas = _atlas(tmp_path, _transport())
    atlas.refresh()
    copy = atlas.cache.read_bytes()
    atlas._client = httpx.Client(transport=_transport(status=500))
    assert atlas.refresh(anew=True) is False
    assert len(atlas) == 2 and atlas.cache.read_bytes() == copy
    assert next(kind for kind, _ in atlas.errors) == "games"


def test_the_background_loop_answers_a_reading_asked_for(tmp_path: Path) -> None:
    atlas = _atlas(tmp_path, _transport())
    atlas.refresh()
    stop, told = threading.Event(), threading.Event()
    atlas.ask()
    assert atlas._wanted > atlas._done
    thread = threading.Thread(target=atlas.run, args=(stop, told.set), daemon=True)
    thread.start()
    for _ in range(200):
        if not atlas.reading:
            break
        stop.wait(0.01)
    stop.set()
    atlas.wake()
    thread.join(timeout=5)
    assert not thread.is_alive() and atlas._done == atlas._wanted and atlas.answered is not None
    assert atlas.brought is False  # the same file: nothing new, and nobody was told
    assert not told.is_set()


def test_an_administrator_can_ask_for_a_reading_from_the_settings(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    page = client.get("/admin/config/atlas").text
    assert "Read Atlas again now" in page
    csrf = page.split('name="csrf" value="')[1].split('"')[0]
    assert client.post("/admin/config/atlas/read", data={}).status_code != 303
    assert not runtime.atlas.reading
    assert client.post("/admin/config/atlas/read", data={"csrf": csrf}).status_code == 303
    assert runtime.atlas.reading
    assert "Reading now" in client.get("/admin/config/atlas?fragment=state").text
    assert client.post("/admin/config/atlas/images", data={"csrf": csrf}).status_code == 303
