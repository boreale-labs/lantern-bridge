# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A wished game that comes out: what `dates.json` says, who is told, once, and what the pages show."""

from __future__ import annotations

import json
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from lantern.models import RatingCap

from lantern_bridge import wish_releases
from lantern_bridge.atlas import Atlas, parse_dates
from lantern_bridge.notices import APP, Reader
from test_account_pages import _bridge, _post, _signed
from test_notices import _person

GAME, OTHER = "0100ABCD00090000", "0100ABCD000A0000"


def _ymd(offset: int = 0) -> int:
    day = datetime.now(UTC).date() + timedelta(days=offset)
    return int(f"{day:%Y%m%d}")


def _iso(offset: int = 0) -> str:
    return (datetime.now(UTC).date() + timedelta(days=offset)).isoformat()


def _entry(day: int, name: str = "Amber Isles", **more: Any) -> dict[str, Any]:
    return {"name": name, "eshop": {"US": [day, "70010000000001"], "GB": [day, "70010000000002"]}, **more}


def _app(tmp_path: Path, dates: dict[str, Any] | None) -> Any:
    """A bridge with a copy of Atlas; `dates` is its file of releases, None when it is not published yet."""
    app = _bridge(tmp_path)
    copies = tmp_path / "atlas"
    copies.mkdir()
    games = {GAME: {"name": "Amber Isles"}, OTHER: {"name": "Brass Comet"}}
    body = {"schema": 1, "fetched": time.time(), "atlas": {"schema": 1, "games": games}}
    (copies / "atlas.json").write_text(json.dumps(body), "utf-8")
    if dates is not None:
        body = {"schema": 1, "fetched": time.time(), "atlas": {"schema": 1, "games": dates}}
        (copies / "atlas-dates.json").write_text(json.dumps(body), "utf-8")
    runtime = app.state.runtime
    runtime.atlas = runtime.projection.atlas = Atlas(copies / "atlas.json")
    runtime.cycle(batch=50)
    return app


def _out(app: Any, dates: dict[str, Any]) -> None:
    app.state.runtime.atlas.sides["dates"].data = parse_dates({"schema": 1, "games": dates})


def _wish(browser: Any, ident: str, wished: str = "yes") -> None:
    done = _post(browser, "/account/game/wish", platform="switch", ids=ident, id=ident, wished=wished)
    assert done.status_code == 303


def _look(app: Any) -> None:
    app.state.runtime.desk_left.__self__.releases()


def _told(app: Any, who: Reader) -> list[tuple[str, str]]:
    lines = app.state.notices.store.lines(who)
    return [(x.subject, row[0]) for x in lines if x.subject == "wish_out" for row in wish_releases.lines(x.facts)]


def test_the_day_is_that_of_the_region_and_only_a_day_is_announced() -> None:
    raw = {"eshop": {"US": [20270105, "1"], "GB": [20270106, "2"], "JP": [20270104, "3"]}}
    french = wish_releases.release(raw, "fr")
    assert french == wish_releases.Release(day="2027-01-06", url="https://ec.nintendo.com/FR/fr/titles/2")
    assert wish_releases.release(raw, "ja").day == "2027-01-04"  # type: ignore[union-attr]
    assert wish_releases.release(raw, "ko").url == "https://ec.nintendo.com/US/en/titles/1"  # type: ignore[union-attr]
    # no page in their region: the day and the page of another one
    american = wish_releases.release({"eshop": {"US": [20270105, "1"]}}, "de")
    assert american == wish_releases.Release(day="2027-01-05", url="https://ec.nintendo.com/US/en/titles/1")
    # a store's placeholder is no day
    assert wish_releases.release({"eshop": {"US": [0, "1"]}}, "en").day is None  # type: ignore[union-attr]
    for precision in ("year", "month", "quarter"):
        vague = wish_releases.release({"expected": [20270401, precision]}, "en")
        assert vague is not None and vague.day is None and vague.precision == precision
        assert (vague.year, vague.month, vague.quarter) == ("2027", "2027-04", 2)
    assert wish_releases.release({"expected": [20270501, "day"]}, "en").day == "2027-05-01"  # type: ignore[union-attr]
    assert wish_releases.release({"eshop": "?", "expected": [1, "soon"]}, "en") is None
    assert wish_releases.release(None, "en") is None


def test_a_newer_file_of_releases_is_as_none() -> None:
    assert parse_dates({"schema": 2, "games": {GAME: _entry(_ymd())}}) is None
    # a game with no title id yet, and a field this version does not know, are skipped
    games = {"Q900001": _entry(_ymd()), GAME: _entry(_ymd(), later=True)}
    assert list(parse_dates({"schema": 1, "games": games}) or {}) == [GAME]


def test_a_wished_game_is_told_once_on_the_day_it_comes_out(tmp_path: Path) -> None:
    app = _app(tmp_path, {GAME: _entry(_ymd(3))})
    lea, browser = _person(app), _signed(app)
    _wish(browser, GAME)
    _look(app)
    assert _told(app, lea) == [] and app.state.notices.store.choices(lea) == {("wish_out", APP)}
    _out(app, {GAME: _entry(_ymd())})
    _look(app)
    _look(app)
    assert _told(app, lea) == [("wish_out", GAME)]
    page = browser.get("/account/notifications").text
    assert "A game you wished for is out." in page and "Amber Isles" in page
    assert 'href="https://ec.nintendo.com/US/en/titles/70010000000001" rel="noreferrer"' in page
    # the date moves: it was said already
    app.state.notices.store.clear(lea)
    _out(app, {GAME: _entry(_ymd(9))})
    _look(app)
    _out(app, {GAME: _entry(_ymd())})
    _look(app)
    assert _told(app, lea) == []


def test_what_is_out_already_is_not_told_at_the_first_look_nor_when_wished(tmp_path: Path) -> None:
    app = _app(tmp_path, {GAME: _entry(_ymd(-20)), OTHER: _entry(_ymd(), "Brass Comet")})
    lea, browser = _person(app), _signed(app)
    _wish(browser, GAME)
    _wish(browser, OTHER)
    _look(app)
    _look(app)
    assert _told(app, lea) == []


def test_nothing_is_wrong_while_the_file_is_missing(tmp_path: Path) -> None:
    app = _app(tmp_path, None)
    lea, browser = _person(app), _signed(app)
    _wish(browser, GAME)
    _wish(browser, OTHER)
    _look(app)
    assert _told(app, lea) == [] and "Release" not in browser.get("/account/wishes").text
    # it is published: what came out before the wish stays unsaid, what came out since is told
    _out(app, {GAME: _entry(_ymd(-5)), OTHER: _entry(_ymd(), "Brass Comet")})
    _look(app)
    assert _told(app, lea) == [("wish_out", OTHER)]


def test_a_wish_taken_off_is_forgotten_and_a_limit_of_age_holds(tmp_path: Path) -> None:
    app = _app(tmp_path, {GAME: _entry(_ymd(3)), OTHER: _entry(_ymd(3), "Brass Comet")})
    lea, browser = _person(app), _signed(app)
    _wish(browser, GAME)
    _wish(browser, OTHER)
    _look(app)
    _wish(browser, GAME, "no")
    _look(app)
    assert set(app.state.notices.store.awaited(lea)) == {"", OTHER}
    app.state.accounts.update_user("lea", rating_cap=RatingCap(age=7, unrated="hide"))
    _out(app, {OTHER: _entry(_ymd(), "Brass Comet")})
    _look(app)
    assert _told(app, lea) == []  # its age is not known: nothing is said to an account with a limit


def test_the_wishes_show_the_day_or_what_was_announced(tmp_path: Path) -> None:
    year = date.today().year + 1
    later = {"name": "Brass Comet", "expected": [int(f"{year}0101"), "year"]}
    app = _app(tmp_path, {GAME: _entry(_ymd(3)), OTHER: later})
    browser = _signed(app)
    _wish(browser, GAME)
    _wish(browser, OTHER)
    page = browser.get("/account/wishes").text
    assert "Release" in page and _iso(3) in page and f">{year}<" in page
    assert page.count('class="eshop"') == 1


def _hear(app: Any) -> list[tuple[str, dict[str, Any]]]:
    """A webhook that takes `wish.released`, and what it is told of."""
    hooks = app.state.runtime.webhooks
    hooks.store.add("Home", "https://example.org/hook", ("wish.released",))
    heard: list[tuple[str, dict[str, Any]]] = []
    hooks.tell = lambda kind, *items, count=None: heard.extend((kind, dict(item)) for item in items)
    return heard


def test_the_home_automation_hears_of_a_release_only_with_the_agreement_of_the_account(tmp_path: Path) -> None:
    app = _app(tmp_path, {GAME: _entry(_ymd(1)), OTHER: _entry(_ymd(1), "Brass Comet")})
    who, browser = _person(app), _signed(app)
    heard = _hear(app)
    _wish(browser, GAME)
    _look(app)  # first seen wished: not out yet
    _out(app, {GAME: _entry(_ymd())})
    _look(app)
    assert _told(app, who) and heard == []  # off until they say so: they are told, the home is not

    assert 'name="home"' in browser.get("/account/notifications").text
    assert _post(browser, "/account/notifications", home_asked="1", home="on").status_code == 303
    assert app.state.notices.store.at_home(who)
    _look(app)
    assert heard == []  # what came out before is not sent again

    _wish(browser, OTHER)
    _out(app, {OTHER: _entry(_ymd(1), "Brass Comet")})
    _look(app)
    _out(app, {OTHER: _entry(_ymd(), "Brass Comet")})
    _look(app)
    _look(app)
    assert heard == [
        (
            "wish.released",
            {
                "account": "lea",
                "title_id": OTHER,
                "name": "Brass Comet",
                "day": _iso(),
                "url": "https://ec.nintendo.com/US/en/titles/70010000000001",
            },
        )
    ]


def test_the_box_is_there_only_while_something_hears_and_a_form_without_it_takes_nothing_back(tmp_path: Path) -> None:
    app = _app(tmp_path, {})
    who, browser = _person(app), _signed(app)
    assert 'name="home"' not in browser.get("/account/notifications").text
    assert _post(browser, "/account/notifications", home_asked="1", home="on").status_code == 303
    assert not app.state.notices.store.at_home(who)  # nothing was asked
    _hear(app)
    _post(browser, "/account/notifications", home_asked="1", home="on")
    _post(browser, "/account/notifications")
    assert app.state.notices.store.at_home(who)
    _post(browser, "/account/notifications", home_asked="1")
    assert not app.state.notices.store.at_home(who)
    app.state.notices.store.set_at_home(who, True)
    app.state.notices.store.forget(who)
    assert not app.state.notices.store.at_home(who)
