# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""*For you*, on a person's home page: what it proposes, what it never names, and how it is put away."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from lantern.server.accounts import utc
from lantern.server.activity import StoredActivity

from lantern_bridge.account import picks
from lantern_bridge.atlas import Atlas
from lantern_bridge.catalog import FileInfo, TitleInfo
from lantern_bridge.follows import GAME, Follow
from lantern_bridge.notice_events import reader_of
from test_account_pages import _bridge, _post, _signed

MOSS, MAZE, TIDE, GALE = "0100ABCD00020000", "0100ABCD00040000", "0100ABCD00060000", "0100ABCD00080000"
NAMES = {MOSS: "Moss Garden", MAZE: "Moss Maze", TIDE: "Tide Letters", GALE: "Gale Post"}
FOR_YOU = 'id="for-you"'


def _info(title_id: str, kind: str = "base") -> TitleInfo:
    file = FileInfo("games", "a.nsp", "a.nsp", 1, "0" * 64, kind, 0, title_id, "nsp", True)
    return TitleInfo(title_id, NAMES[title_id], files=[file])


def _choose(similar: dict[str, list[str]], **kwargs: Any) -> list[tuple[str, str, bool]]:
    shelf = {i: _info(i) for i in NAMES}
    kwargs.setdefault("taken", ())
    kwargs.setdefault("followed", ())
    found = picks.choose(shelf, lambda i: similar.get(i, []), lambda i: i, **kwargs)
    return [(x.title.title_id, x.because.title_id, x.followed) for x in found]


def test_it_proposes_what_is_like_their_games_and_says_why() -> None:
    similar = {MOSS: [MAZE, TIDE, "0100ABCD000A0000"], GALE: [TIDE]}
    # Tide Letters is like both, so it comes first; its reason is the one it is the closest to
    assert _choose(similar, taken=[MOSS], followed=[GALE]) == [(TIDE, GALE, True), (MAZE, MOSS, False)]


def test_it_never_proposes_what_they_have_or_put_aside() -> None:
    similar = {MOSS: [MOSS, MAZE, TIDE]}
    assert _choose(similar, taken=[MOSS, MAZE]) == [(TIDE, MOSS, False)]
    assert _choose(similar, taken=[MOSS], has={MAZE, TIDE}) == []
    assert _choose(similar) == []  # nothing to go by: nothing, not a filling


def test_a_game_the_reader_cannot_see_is_neither_proposed_nor_a_reason() -> None:
    shelf = {MAZE: _info(MAZE), TIDE: _info(TIDE, "dlc")}
    similar = {MOSS: [MAZE], MAZE: [MOSS, TIDE]}
    assert picks.choose(shelf, lambda i: similar[i], lambda i: i, taken=[MOSS], followed=[]) == []
    assert picks.choose(shelf, lambda i: similar[i], lambda i: i, taken=[MAZE], followed=[]) == []


def _library(tmp_path: Path) -> Any:
    app = _bridge(tmp_path)
    runtime = app.state.runtime
    for title_id in (MAZE, TIDE):
        (tmp_path / "games" / f"{NAMES[title_id]} [{title_id}][v0].nsp").write_bytes(NAMES[title_id].encode() * 50)
    games = {i: {"name": name} for i, name in NAMES.items()}
    sides = {"atlas": {MOSS: games[MOSS], MAZE: games[MAZE], TIDE: games[TIDE]}, "atlas-similar": {MOSS: [[MAZE, 90]]}}
    for name, found in sides.items():
        document = {"schema": 1, "fetched": time.time(), "atlas": {"schema": 1, "games": found}}
        (tmp_path / f"{name}.json").write_text(json.dumps(document), "utf-8")
    runtime.atlas = runtime.projection.atlas = Atlas(tmp_path / "atlas.json")
    runtime.cycle(batch=50)
    runtime.cycle(batch=50)
    return app


def _took(app: Any, title_id: str) -> None:
    born = app.state.accounts.user("lea").created
    line = StoredActivity(
        "l1", "lea", "download", utc(), "Den", "d1", platform="switch", title_id=title_id, name=NAMES[title_id]
    )
    assert app.state.runtime.diary.add(line, born)


def test_the_home_page_proposes_and_the_person_puts_away(tmp_path: Path) -> None:
    app = _library(tmp_path)
    lea = _signed(app)
    assert FOR_YOU not in lea.get("/account").text  # nothing to go by
    _took(app, MOSS)
    page = lea.get("/account").text
    assert FOR_YOU in page and "Because you downloaded Moss Garden" in page and f'value="hide:{MAZE}"' in page
    done = _post(lea, "/account/for-you", do=f"hide:{MAZE}")
    assert done.headers["location"] == "/account?m=pick_hidden"
    assert FOR_YOU not in lea.get("/account").text
    assert "Bring back 1 game put aside" in lea.get("/account/me").text
    _post(lea, "/account/for-you", do="again")
    assert FOR_YOU in lea.get("/account").text
    _post(lea, "/account/for-you", do="off")
    assert FOR_YOU not in lea.get("/account").text
    assert "Show them again" in lea.get("/account/me").text
    _post(lea, "/account/for-you", do="on")
    assert FOR_YOU in lea.get("/account").text
    assert _post(lea, "/account/for-you", do="hide:nothing").status_code == 400
    assert lea.post("/account/for-you", data={"do": "off"}).status_code == 403


def test_a_followed_game_is_a_reason_and_another_account_sees_nothing_of_it(tmp_path: Path) -> None:
    app = _library(tmp_path)
    lea = _signed(app)
    who = reader_of(app.state.accounts.user("lea"))
    (tmp_path / "games" / f"Moss Garden [{MOSS}][v0].nsp").touch()
    assert app.state.notices.wait_for(who, Follow(GAME, MOSS, "Moss Garden", time.time()), 200)
    assert "Because you follow Moss Garden" in lea.get("/account").text
    _took(app, MOSS)
    zoe = _signed(app, "zoe", host="203.0.113.10")
    assert FOR_YOU not in zoe.get("/account").text
