# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The page Health: what is wrong, since when, what to do and what else happened then; the same failure in the words of
the players; the state of a bridge nobody has set up yet; and the search box of a person."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.models import RatingCap

from lantern_bridge import service_status as status
from lantern_bridge.admin import compiled
from lantern_bridge.admin.permissions import may
from lantern_bridge.runtime import SourceState
from test_account_pages import _browser, _operator, _signed
from test_admin import _admin, _client
from test_places import HERE, _shelf
from test_roles import _team

DAY = 86400.0


def _down(app: Any, source: str = "more", error: str = "the shop answered 503") -> None:
    """The source stops answering, as a pass would notice it."""
    app.state.runtime._reach(source, app.state.runtime.stats.sources.setdefault(source, SourceState()), OSError(error))


def test_a_source_that_goes_down_shows_at_once_without_waiting_for_the_next_look(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    board = app.state.runtime.services
    assert board.look().state == "ok"
    seen = board.look()
    assert board.look() is seen  # nothing turned: the same look serves everybody
    _down(app)
    assert {s.key: s.state for s in board.look().services}["source:more"] == "down"


def test_the_thread_of_the_board_ends_as_soon_as_the_bridge_stops(tmp_path: Path) -> None:
    board, stop = _shelf(tmp_path).state.runtime.services, threading.Event()
    worker = threading.Thread(target=board.run, args=(stop,))
    worker.start()
    stop.set()
    board.wake()
    worker.join(5)
    assert not worker.is_alive()


def test_the_last_thirty_days_are_drawn_a_day_at_a_time(tmp_path: Path) -> None:
    now = 1_800_000_000.0
    book = status.Book(tmp_path / status.FILE, now)
    assert book._db is not None
    for state, began, ended in (("ok", 10, 4), ("down", 4, 3.5), ("ok", 3.5, 2.002), ("part", 2.002, 2), ("ok", 2, 0)):
        book._db.execute(
            "INSERT INTO spells (service, state, began, ended) VALUES ('disk', ?, ?, ?)",
            (state, now - began * DAY, now - ended * DAY if ended else None),
        )
    past = book.past(now)["disk"]
    assert past.days == ("",) * 20 + ("ok",) * 6 + ("down",) + ("ok",) * 3  # less than five minutes is not told
    assert past.works == 0.95  # half a day of the ten that are known
    assert book.past(now + 60 * DAY).get("downloads") is None


def test_a_share_is_never_rounded_up_to_all_of_it() -> None:
    wrong = [status.Incident("disk", "down", 0, 400)]
    assert status._past([(0, 30 * DAY)], wrong, 0, 30 * DAY).works == 0.999
    assert status._past([], wrong, 0, 30 * DAY).works == 0  # the bridge looked at nothing but the trouble


def test_health_says_what_is_wrong_since_when_what_to_do_and_what_happened_then(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    boss = _operator(app)
    assert "What happened around then" not in boss.get("/admin/status").text
    app.state.runtime.history.event("settings", "boss", "limits", actor="boss", now=time.time() - 60)
    _down(app)
    logging.getLogger("lantern_bridge.runtime").warning("source more cannot be read")
    logging.getLogger("lantern_bridge.runtime").warning("source games is somebody else")
    page = boss.get("/admin/status").text
    trouble = page.split('id="troubles-title"', 1)[1].split("</section>", 1)[0]
    assert "The source more does not answer" in trouble and "Check that its machine is on" in trouble
    for said in ("Source down", "Settings saved", "source more cannot be read"):
        assert said in trouble, said
    assert "somebody else" not in trouble  # what is about another source explains nothing
    assert 'href="/admin/logs?level=WARNING&amp;q=more"' in trouble
    assert 'value="more"' in boss.get("/admin/logs?level=WARNING&q=more").text


def test_health_is_followed_and_shows_each_role_what_it_may_read(tmp_path: Path) -> None:
    team = _team(tmp_path)
    app = team["owner"].app
    app.state.runtime.cycle()  # type: ignore[attr-defined]
    _down(app, "games")
    logging.getLogger("lantern_bridge.runtime").warning("source games cannot be read")
    for role, client in team.items():
        assert 'data-live="/admin/status?fragment=board"' in client.get("/admin/status").text
        board = client.get("/admin/status?fragment=board").text
        assert "<html" not in board and "does not answer" in board
        assert ("source games cannot be read" in board) == (client.get("/admin/logs").status_code == 200), role
        assert ('value="scan"' in board) == may(role, "POST", "/admin/scan"), role


def test_a_shop_that_fails_says_when_it_is_read_again(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    run = app.state.runtime
    assert run.next_try("more") is None  # a folder is looked at on every pass
    run.shops["more"] = object()
    run.stats.sources["more"] = SourceState(reachable=False, failures=3)
    run._shop_scanned["more"], run._shop_delay["more"] = time.monotonic(), 90.0
    assert run.next_try("more") == pytest.approx(time.time() + 90, abs=2)


def test_the_players_read_the_same_words_wherever_they_look_for_a_game(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    lea = _signed(app)
    said = "Some games may not download, or only slowly."
    game = f"/account/game?platform=switch&title_id={HERE}"
    for path in ("/account", "/account/games", game):
        assert said not in lea.get(path).text, path
    _down(app)
    for path in ("/account", "/account/games", game, "/account/status"):
        text = lea.get(path).text
        assert said in text and "answered 503" not in text and "What happened around then" not in text, path
    assert lea.get("/account").text.count('href="/account/status"') == 1
    fragment = lea.get("/account/status?fragment=board").text
    assert "<html" not in fragment and said in fragment


def test_a_status_page_kept_for_the_operators_is_linked_nowhere(tmp_path: Path) -> None:
    app = _shelf(tmp_path, status_page="admins")
    lea = _signed(app)
    _down(app)
    for path in ("/account", "/account/games"):
        text = lea.get(path).text
        assert "/account/status" not in text and "Some games may not download" in text, path


def test_the_rare_gestures_of_a_source_wait_under_manage(tmp_path: Path) -> None:
    page = _operator(_shelf(tmp_path)).get("/admin/sources").text
    card = page.split('id="source-more"', 1)[1].split("</li>", 1)[0]
    seen, folded = card.split('<details class="more rare" id="manage-more">', 1)
    assert "/more/test" in seen and 'value="scan"' in seen and "/remove" not in seen
    for gesture in ("/more/remove", "/more/up", "/more/slow", 'value="rehash"'):
        assert gesture in folded, gesture


def test_a_bridge_nobody_set_up_asks_nothing_of_its_empty_lists(tmp_path: Path) -> None:
    client: TestClient = _admin(_client(tmp_path))
    home = client.get("/admin/").text
    assert "Let the bridge read them" in home and "Nothing is waiting for you" not in home
    library = client.get("/admin/library").text
    assert 'class="chips"' not in library and "filters-bar" not in library and 'href="/admin/start"' in library
    assert "viewbar" not in client.get("/admin/statistics").text


# -- the search box ---------------------------------------------------------------------------------------------------


def _found(client: TestClient, path: str, q: str) -> dict[str, list[str]]:
    answer = client.get(path, params={"q": q})
    assert answer.status_code == 200
    return {g["icon"]: [line["label"] for line in g["lines"]] for g in answer.json()}


def test_a_person_finds_their_games_and_their_consoles_and_nothing_of_the_others(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    accounts = app.state.accounts
    lea = _signed(app)
    for user, name in (("lea", "Moss room"), ("zoe", "Moss attic")):
        accounts.issue(user, name, ("library",))
    assert _found(lea, "/account/find", "MOSS") == {"library": ["Moss Garden"], "consoles": ["Moss room"]}
    assert _found(lea, "/account/find", "  ") == {}
    page = lea.get("/account").text
    assert 'data-finder="/account/find"' in page and "data-palette-open" in page


def test_the_search_of_a_person_never_tells_of_a_game_their_age_limit_hides(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    lea = _signed(app)
    app.state.accounts.update_user("lea", rating_cap=RatingCap(age=7, unrated="hide"))
    assert _found(lea, "/account/find", "moss") == {}


def test_a_stranger_finds_nothing(tmp_path: Path) -> None:
    assert _browser(_shelf(tmp_path)).get("/account/find?q=moss").status_code == 401


def test_the_operators_find_a_source_by_its_name(tmp_path: Path) -> None:
    team = _team(tmp_path)
    for role, client in team.items():
        found = _found(client, "/admin/find", "games")
        assert ("sources" in found) == (client.get("/admin/sources").status_code == 200), role
    assert _found(team["owner"], "/admin/find", "games")["sources"] == ["games"]


# -- the templates ----------------------------------------------------------------------------------------------------


def test_the_templates_are_compiled_once_for_every_bridge_of_the_program(tmp_path: Path) -> None:
    pages = _shelf(tmp_path).state.admin_pages
    compiled.warm(pages.env, wait=lambda _: None)
    compiled.warm(pages.space.env, wait=lambda _: None)
    source, path, _ = pages.env.loader.get_source(pages.env, "logs.html")
    assert compiled.KEPT.get_bucket(pages.env, "logs.html", path, source).code is not None
    assert (
        compiled.KEPT.get_bucket(pages.env, "logs.html", path, source + " ").code is None
    )  # another text, another code
