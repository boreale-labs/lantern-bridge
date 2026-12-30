# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""*For you*, on a person's home page: what it proposes, what it never names, and how it is put away."""

from __future__ import annotations

import json
import time
from datetime import date
from pathlib import Path
from typing import Any

from lantern.server.accounts import utc
from lantern.server.activity import StoredActivity

from lantern_bridge.account import picks
from lantern_bridge.admin import presets
from lantern_bridge.atlas import Atlas
from lantern_bridge.catalog import FileInfo, TitleInfo
from lantern_bridge.follows import GAME, Follow
from lantern_bridge.notice_events import reader_of
from test_account_pages import _bridge, _console, _pair, _post, _signed

MOSS, MAZE, TIDE, GALE = "0100ABCD00020000", "0100ABCD00040000", "0100ABCD00060000", "0100ABCD00080000"
NAMES = {MOSS: "Moss Garden", MAZE: "Moss Maze", TIDE: "Tide Letters", GALE: "Gale Post"}
FOR_YOU = 'id="for-you"'
TODAY = date(2027, 1, 4)


def _info(title_id: str, kind: str = "base") -> TitleInfo:
    file = FileInfo("games", "a.nsp", "a.nsp", 1, "0" * 64, kind, 0, title_id, "nsp", True)
    return TitleInfo(title_id, NAMES[title_id], files=[file])


def _choose(
    similar: dict[str, list[tuple[str, int]]], facts: dict[str, picks.Facts] | None = None, **kwargs: Any
) -> list[tuple[str, str, str]]:
    shelf = {i: _info(i) for i in NAMES}
    known = {i: picks.Facts(name) for i, name in NAMES.items()} | (facts or {})
    found = picks.choose(shelf, known.get, lambda i: similar.get(i, []), lambda i: i, today=TODAY, **kwargs)
    return [(x.title.title_id, x.why, x.label) for x in found]


def test_it_proposes_what_is_like_their_games_and_says_why() -> None:
    similar = {MOSS: [(MAZE, 40), (TIDE, 30)], GALE: [(TIDE, 80)]}
    # Tide Letters is like both, so it comes first; its reason is the one it is the closest to
    assert _choose(similar, owned=[MOSS, GALE]) == [
        (TIDE, picks.ALIKE, "Gale Post"),
        (MAZE, picks.ALIKE, "Moss Garden"),
    ]


def test_it_never_proposes_what_they_have_or_put_aside_and_less_of_what_is_like_it() -> None:
    similar = {MOSS: [(MOSS, 100), (MAZE, 90), (TIDE, 50)]}
    assert [x[0] for x in _choose(similar, owned=[MOSS, MAZE])] == [TIDE]
    assert _choose(similar, owned=[MOSS], has={MAZE, TIDE}) == []
    # Gale Post put aside: never proposed, and Moss Maze, much like it, is no longer worth saying
    near = similar | {GALE: [(MAZE, 90)]}
    assert [x[0] for x in _choose(near, owned=[MOSS], unwanted={GALE})] == [TIDE]
    assert _choose(similar) == []  # nothing of theirs: nothing, not a filling


def test_a_game_the_reader_cannot_see_is_neither_proposed_nor_a_reason() -> None:
    shelf = {MAZE: _info(MAZE), TIDE: _info(TIDE, "dlc")}
    similar = {MOSS: [(MAZE, 90)], MAZE: [(TIDE, 90)]}
    facts = {MAZE: picks.Facts("Moss Maze"), TIDE: picks.Facts("Tide Letters")}

    def ask(known: dict[str, picks.Facts], owned: list[str]) -> list[picks.Pick]:
        return picks.choose(shelf, known.get, lambda i: similar.get(i, []), lambda i: i, owned=owned, today=TODAY)

    assert ask(facts, [MOSS]) == []  # hidden from them: it says nothing
    assert ask(facts, [MAZE]) == []  # Tide Letters has no base game here
    # one the server lacks, and they may be told of, says their taste
    assert [x.label for x in ask(facts | {MOSS: picks.Facts("Moss Garden")}, [MOSS])] == ["Moss Garden"]


def test_play_time_weighs_and_is_said_from_ten_hours() -> None:
    similar = {MOSS: [(MAZE, 60)], GALE: [(TIDE, 60)]}
    assert _choose(similar, played={GALE: 90}, owned=[MOSS]) == [
        (TIDE, picks.ALIKE, "Gale Post"),
        (MAZE, picks.ALIKE, "Moss Garden"),
    ]
    shelf = {i: _info(i) for i in NAMES}
    found = picks.choose(
        shelf,
        lambda i: picks.Facts(NAMES[i]),
        lambda i: similar.get(i, []),
        lambda i: i,
        played={MOSS: 725},
        today=TODAY,
    )
    assert [(x.why, x.label, x.hours) for x in found] == [(picks.PLAYED, "Moss Garden", 12)]


def test_series_studio_genre_and_renown_count_as_on_a_console() -> None:
    moss = picks.Facts("Moss Garden", ["puzzle"], [("Q1", "Moss")], ["Fern Works"])
    assert _choose({}, {MOSS: moss, MAZE: picks.Facts("Moss Maze", series=[("Q1", "Moss")])}, owned=[MOSS]) == [
        (MAZE, picks.IN_SERIES, "Moss")
    ]
    assert _choose({}, {MOSS: moss, TIDE: picks.Facts("Tide Letters", developers=["Fern Works"])}, owned=[MOSS]) == [
        (TIDE, picks.BY, "Fern Works")
    ]
    assert _choose({}, {MOSS: moss, GALE: picks.Facts("Gale Post", ["puzzle"])}, owned=[MOSS]) == [
        (GALE, picks.IN_GENRE, "puzzle")
    ]
    assert _choose({}, {MOSS: moss, GALE: picks.Facts("Gale Post", renown=80)}, owned=[MOSS]) == [
        (GALE, picks.POPULAR, "")
    ]


def test_one_series_does_not_fill_the_row() -> None:
    similar = {MOSS: [(MAZE, 90), (TIDE, 85), (GALE, 50)]}
    facts = {i: picks.Facts(NAMES[i], series=[("Q2", "Tides")]) for i in (MAZE, TIDE)}
    assert [x[0] for x in _choose(similar, facts, owned=[MOSS])] == [MAZE, GALE, TIDE]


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
    assert FOR_YOU in page and "Like Moss Garden" in page and f'value="hide:{MAZE}"' in page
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
    assert "Like Moss Garden" in lea.get("/account").text
    _took(app, MOSS)
    zoe = _signed(app, "zoe", host="203.0.113.10")
    assert FOR_YOU not in zoe.get("/account").text


def _plays(app: Any, uses: list[str]) -> None:
    console = _console(app, _pair(app, "lea", "Den", presets.PRESETS["full"]))
    document = {
        "schema": 1,
        "consent": "Zk3vQ0s1T9bXhR7mWc2LpA",
        "uses": uses,
        **({"rankings_accounts": 10} if "rankings" in uses else {}),
        "refused": [],
        "app": {"name": "ExampleShelf", "version": "2.7.0"},
        "play": {
            "first_week": "2026-W52",
            "last_week": "2026-W52",
            "titles": [{"title_id": MOSS, "weeks": {"2026-W52": 120}}],
        },
    }
    path = "/api/lantern/v1/telemetry/Q7rT2mXv9KpLw4ZsB1nYcE/org.example.shelf?platform=switch"
    assert console.put(path, json=document).status_code < 300


def test_what_their_consoles_say_they_play_is_gone_by_while_they_share_it(tmp_path: Path) -> None:
    app = _library(tmp_path)
    lea = _signed(app)
    _plays(app, ["view"])
    page = lea.get("/account").text
    assert "Like Moss Garden" in page and f'value="hide:{MAZE}"' in page
    where = "/account/telemetry"
    assert "serve the suggestions of your home page" in lea.get(where).text
    _post(lea, f"{where}/stop", where, all="1")
    assert FOR_YOU not in lea.get("/account").text


def test_who_only_agreed_to_the_rankings_is_read_for_nothing_else(tmp_path: Path) -> None:
    app = _library(tmp_path)
    lea = _signed(app)
    _plays(app, ["rankings"])
    assert FOR_YOU not in lea.get("/account").text
