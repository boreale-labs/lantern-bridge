# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The games still to come: what `dates.json` announces, filed by month, wished for with one press."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from lantern.models import RatingCap

from lantern_bridge import wish_list
from lantern_bridge.account import upcoming
from test_account_pages import _post, _signed
from test_notices import _person
from test_wish_releases import GAME, OTHER, _app, _entry, _ymd

LATER = "0400ABCD000B0000"
EDITION = "0400ABCD000C0001"


def test_what_is_to_come_is_filed_by_month_and_the_vague_dates_after() -> None:
    today = date(2027, 1, 10)
    games: dict[str, Any] = {
        GAME: _entry(20270301, "Brass"),
        OTHER: _entry(20270110, "Amber"),
        LATER: {"name": "Cove", "expected": [20270101, "quarter"]},
        "0100ABCD000D0000": {"name": "Dune", "expected": [20270301, "month"]},
        "0100ABCD000E0000": _entry(20270109, "Gone"),
        "0100ABCD000F0000": {"name": "Past", "expected": [20261001, "quarter"]},
        EDITION: _entry(20270201, "Edition"),
    }
    found = upcoming.coming(games, "en", today, lambda _: False)
    assert [(g.name, g.month, g.days) for g in found] == [
        ("Amber", "2027-01", 0),
        ("Brass", "2027-03", 50),
        ("Dune", "2027-03", None),
        ("Cove", "", None),
    ]
    assert [m for m, _ in upcoming.months(found)] == ["2027-01", "2027-03", ""]
    assert [g.name for g in upcoming.narrowed(found, "", "switch2")] == ["Cove"]
    assert [g.name for g in upcoming.narrowed(found, "bra", "")] == ["Brass"]
    assert [g.name for g in upcoming.coming(games, "en", today, lambda i: i == GAME)][:2] == ["Amber", "Dune"]


def test_the_last_day_of_a_year_still_counts() -> None:
    games = {GAME: {"name": "Cove", "expected": [20270101, "year"]}}
    assert upcoming.coming(games, "en", date(2027, 12, 31), lambda _: False)
    assert not upcoming.coming(games, "en", date(2028, 1, 1), lambda _: False)


def test_a_coming_game_is_wished_for_from_the_page(tmp_path: Path) -> None:
    app = _app(tmp_path, {GAME: _entry(_ymd(3)), LATER: _entry(_ymd(40), "Cove of Lanterns")})
    _person(app)
    browser = _signed(app)
    page = browser.get("/account/upcoming").text
    assert "Amber Isles" in page and "Cove of Lanterns" in page and "In 3 days" in page
    assert 'href="/account/upcoming"' in browser.get("/account/wishes").text
    done = _post(browser, "/account/upcoming/wish", id=LATER, wished="yes", console="switch2")
    assert done.headers["location"] == f"/account/upcoming?console=switch2&m=wish_added#game-{LATER}"
    assert [w.title_id for w in wish_list.wishes(app.state.accounts.sync, "lea")] == [LATER]
    after = browser.get("/account/upcoming").text
    assert "In my wishes" in after and "Amber Isles" in after
    # a game whose date is all Atlas has keeps its name in the wishes
    assert "Cove of Lanterns" in browser.get("/account/wishes").text
    _post(browser, "/account/upcoming/wish", id=LATER, wished="no")
    assert not wish_list.wishes(app.state.accounts.sync, "lea")


def test_the_page_is_clean_while_the_file_is_missing(tmp_path: Path) -> None:
    app = _app(tmp_path, None)
    browser = _signed(app)
    answer = browser.get("/account/upcoming")
    assert answer.status_code == 200 and "There is no coming game to show yet." in answer.text
    assert "See the coming games" not in browser.get("/account/wishes").text


def test_an_account_with_a_limit_of_age_does_not_see_what_has_no_rating(tmp_path: Path) -> None:
    app = _app(tmp_path, {GAME: _entry(_ymd(3))})
    browser = _signed(app)
    app.state.accounts.update_user("lea", rating_cap=RatingCap(age=7, unrated="hide"))
    assert "Amber Isles" not in browser.get("/account/upcoming").text
    assert browser.get(f"/account/upcoming/{GAME}/cover").status_code == 404
    assert _post(browser, "/account/upcoming/wish", id=GAME, wished="yes").status_code != 303
    assert not wish_list.wishes(app.state.accounts.sync, "lea")
