# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What a person follows: the pages where they say it, what tells them of it, and a big arrival told once."""

from __future__ import annotations

import io
import json
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest
from lantern.models import RatingCap

from hidden import Hidden
from lantern_bridge.atlas import Atlas
from lantern_bridge.follows import GAME, SERIES, Follow, matching, named, part_of
from lantern_bridge.notices import APP, NoticeStore, Reader
from test_account_pages import _bridge, _browser, _pair, _post, _signed
from test_notices import _Channel, _person, _told, _want

MOSS, GALE, MAZE, TIDE = (f"0100ABCD000{n}0000" for n in (2, 3, 4, 5))
WOODS, WINDS = "Q900001", "Q900002"
ATLAS = {
    MOSS: ("Moss Garden", [[WOODS, "Moss"]]),
    MAZE: ("Moss Maze", [[WOODS, "Moss"], ["boo", "Not a series"]]),
    TIDE: ("Tide Letters", [[WINDS, "Coast"]]),
}


def _app(tmp_path: Path) -> Any:
    """A bridge whose library was read once (Moss Garden is in it), with a copy of Atlas that knows two series."""
    app = _bridge(tmp_path)
    games = {i: {"name": name, "series": series} for i, (name, series) in ATLAS.items()}
    copy = tmp_path / "series" / "atlas.json"
    copy.parent.mkdir()
    copy.write_text(json.dumps({"schema": 1, "fetched": time.time(), "atlas": {"schema": 1, "games": games}}), "utf-8")
    runtime = app.state.runtime
    runtime.atlas = runtime.projection.atlas = Atlas(copy)
    runtime.cycle(batch=50)
    runtime.cycle(batch=50)
    return app


def _add(app: Any, tmp_path: Path, *files: str) -> None:
    for name in files:
        (tmp_path / "games" / f"{name}.nsp").write_bytes(name.encode() * 50)
    app.state.runtime.cycle(batch=500)
    app.state.runtime.cycle(batch=500)


def _follow(app: Any, who: Reader, what: str, ident: str) -> None:
    assert app.state.notices.wait_for(who, Follow(what, ident, "x", time.time()), 200)


def _facts(app: Any, who: Reader) -> list[tuple[str, int, str]]:
    return [(x.subject, x.count, x.facts.get("came", "")) for x in app.state.notices.store.lines(who)]


# -- what is told ----------------------------------------------------------------------------------------------------


def test_what_came_says_which_game_and_what() -> None:
    assert part_of(MOSS, True) == (MOSS, "base") and part_of(MOSS, False) == (MOSS, "update")
    assert part_of("0100ABCD00020800", True) == part_of("0100ABCD00020800", False) == (MOSS, "update")
    assert part_of("0100ABCD00021001", True) == (MOSS, "dlc") and part_of("0100ABCD00021001", False) is None
    facts = {
        "games": f"{MOSS}\n{GALE}\n{MAZE}\n{TIDE}",
        "came": f"{MOSS} update\n{MOSS} dlc\n{GALE} base\n{GALE} update",
    }
    names = {MOSS: "Moss", GALE: "Gale", TIDE: "Tide"}
    said = named(facts, names.get, lambda text, **fields: text.format(**fields))
    assert said == ["Moss: update, DLC", "Gale: new game", "Tide"]  # the one that may not be named is not


def test_a_name_is_found_by_all_its_words() -> None:
    names = [("a", "The Moss Garden"), ("b", "Moss Maze"), ("c", "Gale Riders")]
    assert matching("moss", names) == ["b", "a"] and matching(" garden  MOSS ", names) == ["a"]
    assert matching(" ", names) == [] == matching("moss gale", names)


def test_a_game_tells_of_its_updates_and_a_series_of_its_games(tmp_path: Path) -> None:
    app = _app(tmp_path)
    lea, zoe = _person(app), _person(app, "zoe")
    _follow(app, lea, GAME, MOSS)
    _follow(app, zoe, SERIES, WOODS)
    _add(
        app,
        tmp_path,
        "Moss Garden [0100ABCD00020800][v131072]",
        "Moss Maze [0100ABCD00040000][v0]",
        "G [0100ABCD00030000][v0]",
    )
    assert _facts(app, lea) == [("followed", 1, f"{MOSS} update")]
    assert _facts(app, zoe) == [("followed", 1, f"{MAZE} base")]  # the update of a game of the series is not said
    _add(app, tmp_path, "Moss Garden [0100ABCD00020800][v65536]")
    assert _facts(app, lea) == [("followed", 1, f"{MOSS} update")]  # older than the one that is here
    page = _signed(app).get("/account/notifications").text
    assert "There is something new for a game you follow." in page and "Moss Garden: update" in page


def test_a_wished_game_is_told_once_it_is_here(tmp_path: Path) -> None:
    app = _app(tmp_path)
    lea, browser = _person(app), _signed(app)
    done = _post(browser, "/account/game/wish", platform="switch", ids=GALE, id=GALE, wished="yes")
    assert done.status_code == 303
    _add(app, tmp_path, "Gale Riders [0100ABCD00030000][v0]")
    assert _told(app, lea) == []  # nothing is told before it is chosen
    app.state.notices.store.clear(lea)
    _want(app, lea, "followed")
    _add(app, tmp_path, "Gale Riders [0100ABCD00030800][v65536]")
    assert _told(app, lea) == []  # a wish tells of the game, not of its updates
    _post(browser, "/account/game/wish", platform="switch", ids=TIDE, id=TIDE, wished="yes")
    _add(app, tmp_path, "Tide Letters [0100ABCD00050000][v0]")
    assert _facts(app, lea) == [("followed", 1, f"{TIDE} base")]


def test_a_new_game_is_told_once_unless_the_two_go_to_different_places(tmp_path: Path) -> None:
    app = _app(tmp_path)
    app.state.notices.register(_Channel())
    lea = _person(app)
    _want(app, lea, "games", "followed")
    _follow(app, lea, SERIES, WOODS)
    _add(app, tmp_path, "Moss Maze [0100ABCD00040000][v0]", "Gale Riders [0100ABCD00030000][v0]")
    assert sorted(_told(app, lea)) == [("followed", 1), ("games", 1)]
    app.state.notices.store.clear(lea)
    app.state.notices.set(lea, "games", "push", True)
    _follow(app, lea, SERIES, WINDS)
    _add(app, tmp_path, "Tide Letters [0100ABCD00050000][v0]")
    assert sorted(_told(app, lea)) == [("followed", 1), ("games", 1)]  # a device is told of the new games only


def test_the_strictest_age_limit_holds(tmp_path: Path) -> None:
    app = _app(tmp_path)
    lea, accounts, events = _person(app), app.state.accounts, app.state.admin_pages.events
    _follow(app, lea, GAME, MOSS)
    _pair(app, "lea", "Kids Switch", ("library",))
    accounts.update_device(accounts.devices("lea")[0].id, rating_cap=RatingCap(age=7))
    events.limit = lambda user: Hidden(
        app.state.accounts.strictest_cap(user) is not None
    )  # nothing here has a rating a child may see
    _add(app, tmp_path, "Moss Garden [0100ABCD00020800][v131072]")
    assert _told(app, lea) == []
    browser = _signed(app)
    page = browser.get("/account/follows?q=moss").text
    assert "Nothing here has this name." in page and "Game, not on this server" in page
    for ident in (f"game:{MAZE}", f"series:{WOODS}"):
        assert _post(browser, "/account/follows", do=f"yes:{ident}").status_code == 403


# -- a big arrival ---------------------------------------------------------------------------------------------------


def test_a_big_arrival_is_one_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _app(tmp_path)
    lea, events, store = _person(app), app.state.admin_pages.events, app.state.notices.store
    _want(app, lea, "games")
    runtime, waiting = app.state.runtime, [object()]
    monkeypatch.setattr(runtime.index, "pending", lambda *_a, **_k: waiting)
    sheet = runtime.projection.title(MOSS)
    monkeypatch.setattr(runtime.projection, "title", lambda _id: sheet)
    ids = [f"0100AB{n:06X}0000" for n in range(0, 600, 2)]
    for n in range(0, 300, 20):  # fifteen passes
        runtime.came = dict.fromkeys(ids[n : n + 20], True)
        events.games()
    assert _told(app, lea) == [] and len(store.came()[0]) == 300
    waiting.clear()
    events.games()
    assert _told(app, lea) == [("games", 300)] and store.came() == ({}, 0.0, 0.0)
    events.games()
    assert _told(app, lea) == [("games", 300)]


def test_a_file_that_is_never_read_holds_nothing_for_long(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _app(tmp_path)
    lea, events, store = _person(app), app.state.admin_pages.events, app.state.notices.store
    _want(app, lea, "games")
    monkeypatch.setattr(app.state.runtime.index, "pending", lambda *_a, **_k: [object()])
    now = time.time()
    store.keep_came([(MOSS, "base")], now - 300)
    events.games()
    assert _told(app, lea) == []
    store.came_told()
    store.keep_came([(MOSS, "base")], now - 700)  # nothing came since
    events.games()
    assert _told(app, lea) == [("games", 1)]
    store.keep_came([(MAZE, "base")], now - 7 * 3600)
    store.keep_came([(MOSS, "update")], now)  # it never stops
    events.games()
    assert store.came()[0] == {}


def test_a_game_that_comes_with_its_update_a_moment_later_counts_once(tmp_path: Path) -> None:
    app = _app(tmp_path)
    lea = _person(app)
    _follow(app, lea, SERIES, WOODS)
    _follow(app, lea, GAME, MAZE)
    _add(app, tmp_path, "Moss Maze [0100ABCD00040000][v0]")
    _add(app, tmp_path, "Moss Maze [0100ABCD00040800][v65536]")
    assert _facts(app, lea) == [("followed", 1, f"{MAZE} update\n{MAZE} base")]


def test_what_came_outlives_a_stop(tmp_path: Path) -> None:
    store = NoticeStore(tmp_path / "notices.sqlite3")
    store.keep_came([(MOSS, "base"), (MOSS, "dlc")], 5.0)
    store.keep_came([(MOSS, "base"), (GALE, "base")], 9.0)
    store.close()
    again = NoticeStore(tmp_path / "notices.sqlite3")
    assert again.came() == ({MOSS: ["base", "dlc"], GALE: ["base"]}, 5.0, 9.0)
    again.close()


# -- the pages -------------------------------------------------------------------------------------------------------


def test_a_person_searches_follows_and_stops(tmp_path: Path) -> None:
    app = _app(tmp_path)
    lea, who = _signed(app), _person(app)
    page = lea.get("/account/follows").text
    assert "You follow nothing yet." in page and 'aria-current="page">What I follow' in page
    page = lea.get("/account/follows?q=garden").text
    assert f'value="yes:game:{MOSS}"' in page and f'value="yes:series:{WOODS}"' in page  # the series of what it finds
    assert "Series, 1 game here" in page and "Not a series" not in page
    done = _post(lea, "/account/follows", do=f"yes:series:{WOODS}", q="garden")
    assert done.headers["location"] == "/account/follows?q=garden&m=followed#content"
    assert _post(lea, "/account/follows", do=f"yes:game:{MOSS}").status_code == 303
    assert app.state.notices.store.choices(who) == {("followed", APP)}  # told on the page, from the first one on
    page = lea.get("/account/follows").text
    assert f'value="no:game:{MOSS}"' in page and f'value="no:series:{WOODS}"' in page
    app.state.notices.set(who, "followed", APP, False)
    assert "You are told nothing for now" in lea.get("/account/follows").text
    for ident in (f"game:{MOSS}", f"series:{WOODS}"):
        assert _post(lea, "/account/follows", do=f"no:{ident}").headers["location"].endswith("m=unfollowed#content")
    assert app.state.notices.store.follows(who) == []


def test_the_page_of_a_game_follows_it_and_its_series(tmp_path: Path) -> None:
    app = _app(tmp_path)
    lea, who = _signed(app), _person(app)
    for title_id, words in ((MOSS, "Updates and DLC of this game"), (MAZE, "This game, once it is here")):
        path = f"/account/game?platform=switch&title_id={title_id}"
        page = lea.get(path).text
        assert (
            words in page
            and "New games of the series Moss" in page
            and 'aria-pressed="true"' not in page.split("<main", 1)[1].split("</main>", 1)[0]
        )
        fields = {"platform": "switch", "ids": title_id}
        done = _post(lea, "/account/game/follow", do=f"yes:game:{title_id}", **fields)
        assert done.headers["location"].endswith("&m=followed#content")
        assert f'value="no:game:{title_id}"' in lea.get(path).text
        for wrong in (f"yes:game:{GALE}", f"yes:series:{WINDS}", "yes:boo", ""):
            assert _post(lea, "/account/game/follow", do=wrong, **fields).status_code == 403
    _post(lea, "/account/game/follow", do=f"yes:series:{WOODS}", platform="switch", ids=MOSS)
    assert {(f.what, f.id, f.label) for f in app.state.notices.store.follows(who)} == {
        (GAME, MOSS, "Moss Garden"),
        (GAME, MAZE, "Moss Maze"),
        (SERIES, WOODS, "Moss"),
    }


def test_who_may_not_follow_and_a_list_that_is_full(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _app(tmp_path)
    lea = _signed(app)
    assert _browser(app).get("/account/follows").headers["location"] == "/account/login"
    assert lea.post("/account/follows", data={"do": f"yes:game:{MOSS}"}).status_code == 403
    for wrong in ("yes:game:0100ABCD00020800", "yes:game:boo", f"yes:series:{WINDS}", "yes:boo:1", ""):
        answer = _post(lea, "/account/follows", do=wrong)
        assert answer.status_code == 403 or (wrong == "" and answer.status_code == 303)
    monkeypatch.setattr("lantern_bridge.account.pages.MOST", 1)
    assert _post(lea, "/account/follows", do=f"yes:game:{MOSS}").status_code == 303
    assert _post(lea, "/account/follows", do=f"yes:game:{MOSS}").status_code == 303  # the same one again
    full = _post(lea, "/account/follows", do=f"yes:series:{WOODS}")
    assert full.status_code == 409 and "stop following some first" in full.text
    app.state.accounts.update_user("lea", state="frozen")
    page = lea.get("/account/follows").text
    assert "Your account is frozen" in page and 'type="search"' not in page
    assert _post(lea, "/account/follows", do=f"no:game:{MOSS}").status_code == 303


def test_the_copy_says_it_and_a_deleted_account_leaves_nothing(tmp_path: Path) -> None:
    app = _app(tmp_path)
    lea, who = _signed(app), _person(app)
    _post(lea, "/account/follows", do=f"yes:game:{MOSS}")
    with zipfile.ZipFile(io.BytesIO(lea.get("/account/export").content)) as archive:
        name = next(n for n in archive.namelist() if n.endswith(".json"))
        (kept,) = json.loads(archive.read(name))["notifications"]["follows"]
    assert kept.pop("since") and kept == {"kind": "game", "id": MOSS, "name": "Moss Garden"}
    app.state.accounts.delete_user("lea")
    assert app.state.notices.store.follows(who) == [] and app.state.notices.store.followers() == {}
