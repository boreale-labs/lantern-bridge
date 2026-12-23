# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The statistics since a version, and what the consoles downloaded: in the address, on the pages, and for whom."""

from __future__ import annotations

import html
import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from lantern.server.activity import StoredActivity, new_activity_id

from lantern_bridge.arrivals import Arrival, Arrivals
from lantern_bridge.conditions import RuleError, dumps, loads
from lantern_bridge.downloads import Downloads
from lantern_bridge.fleet import FIELDS, View, listing, paths, play_weeks, read_view, shelves, typed, units
from lantern_bridge.play_time import played, span
from lantern_bridge.telemetry import Shelf
from test_account_pages import _bridge, _operator, _post, _signed
from test_fleet import _people, _records
from test_telemetry import CONSOLE, KART, SHELF, _full, _send

NOW = datetime.now(UTC).replace(microsecond=0)
TODAY = NOW.date()
MOSS = KART  # what the bridge of the tests has a file of
ALL = ["view", "statistics", "downloads"]
HAS = [{"title_id": MOSS, "app_id": MOSS, "type": "base", "version_code": 0}]


def _came(at: datetime, source: str = "here") -> Arrival:
    return Arrival("0100ABCD00010800", 65536, "Frostline Tales", "1.1.0", at, source)


def _read(at: datetime, today: date, **asked: str) -> View:
    came = _came(at)
    return read_view({"since": came.key, **asked}, today, {came.key: came}.get)


# -- the address ---------------------------------------------------------------------------


def test_a_period_starts_the_day_a_version_came_and_follows_today() -> None:
    at = datetime(2026, 12, 10, 14, 3, tzinfo=UTC)
    view = _read(at, date(2026, 12, 22), compare="1")
    assert (view.first, view.last, view.odd) == (date(2026, 12, 10), date(2026, 12, 22), False)
    assert view.before == (date(2026, 11, 27), date(2026, 12, 9)), "compared with the days before it came"
    assert view.window == (at, datetime(2026, 12, 23, tzinfo=UTC))
    assert view.asked() == {"since": "0100ABCD00010800:65536", "compare": 1}
    assert _read(at, date(2026, 12, 25)).last == date(2026, 12, 25)


def test_the_time_played_starts_with_the_first_whole_week_after_it() -> None:
    tuesday = date(2026, 12, 22)
    for came, first in ((10, 14), (14, 21), (13, 14)):  # a Thursday, a Monday, a Sunday
        view = _read(datetime(2026, 12, came, 9, tzinfo=UTC), tuesday)
        assert span(view, tuesday)[0] == date(2026, 12, first) and span(view, tuesday)[-1] == date(2026, 12, 21)
    assert span(_read(datetime(2026, 12, 22, 1, tzinfo=UTC), tuesday), tuesday) == [], "none has begun yet"
    long_ago = _read(datetime(2026, 2, 1, tzinfo=UTC), tuesday)
    assert played(long_ago, [], [], datetime(2026, 12, 22, tzinfo=UTC)).weeks[0].monday == play_weeks(tuesday)[0], (
        "no further back than what the consoles say"
    )
    assert long_ago.first == date(2026, 2, 1)


def test_another_period_takes_its_place_on_every_page() -> None:
    view = _read(NOW - timedelta(days=9), TODAY)
    assert view.query(days=7) == "?days=7" and view.query(weeks=1) == "?weeks=1" and view.query(days=30) == ""
    assert view.query(sort="model").startswith("?since=0100ABCD00010800%3A65536&sort=model")


@pytest.mark.parametrize("since", ["", "x", "0100ABCD00010800:1", "0100ABCD00010800"])
def test_a_version_nobody_knows_gives_the_usual_view(since: str) -> None:
    view = read_view({"since": since}, TODAY)
    assert view.odd and view.days == 30 and view.since is None


# -- the filter ------------------------------------------------------------------------------


def _form(**more: str) -> dict[str, str]:
    return {"field": f"got-game:{MOSS}", "op": "not_done", "version": "any", "when": "last", "value": "7", **more}


def test_the_form_makes_a_condition_that_the_address_keeps() -> None:
    def newest(_: str) -> tuple[int, datetime | None]:
        return 65536, datetime(2026, 12, 10, 14, 3, tzinfo=UTC)

    came, field = "2026-12-10T14:03:00+00:00", f"got-game@65536:{MOSS}"
    assert typed(_form()) == {"field": f"got-game:{MOSS}", "operator": "not_done", "value": "7d"}
    assert typed(_form(when="arrived"), newest)["value"] == came
    assert typed(_form(when="arrived", version="newest"), newest) == {
        "field": field,
        "operator": "not_done",
        "value": came,
    }
    between = typed(_form(when="between", start="2026-12-10T14:03", end="2026-12-11T00:00"))
    assert between["value"] == ["2026-12-10T14:03Z", "2026-12-11T00:00Z"]
    rule = loads(json.dumps({"schema": 1, "match": "all", "conditions": [between]}), FIELDS)
    assert loads(dumps(rule), FIELDS) == rule


@pytest.mark.parametrize(
    "more",
    [
        {"value": ""},
        {"value": "401"},
        {"when": "arrived"},  # not a version of this server
        {"version": "newest"},
        {"when": "between", "start": "2026-12-11T00:00", "end": "2026-12-10T00:00"},
        {"when": "between"},
    ],
)
def test_a_time_that_cannot_be_used_is_said(more: dict[str, str]) -> None:
    with pytest.raises(RuleError) as refused:
        typed(_form(**more))
    assert refused.value.code == "window"


@pytest.mark.parametrize(
    "name", ["got-game:x", "got-game@x:" + MOSS, "got-homebrew:", "got-app:x", "got-homebrew:a\nb"]
)
def test_a_field_of_downloads_is_checked(name: str) -> None:
    assert name not in FIELDS and f"got-homebrew@3:{SHELF}" in FIELDS


# -- the pages -------------------------------------------------------------------------------


def _took(app: Any, user: str, back: timedelta, what: str = MOSS) -> None:
    """A device of this account downloaded a title so long ago."""
    device = app.state.accounts.devices(user)[-1]
    at = (NOW - back).strftime("%Y-%m-%dT%H:%M:%SZ")
    item = StoredActivity(new_activity_id(), user, "download", at, device.device, device.id, "switch", what)
    assert app.state.runtime.diary.add(item, "9999")


def _whole(app: Any, days: int = 60) -> None:
    """As if the lists had begun, and the devices were paired, so long ago."""
    at = (NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    app.state.runtime.diary._db.execute("UPDATE whole SET since = ?", (at,))
    accounts = app.state.accounts
    with accounts._lock:
        accounts._db.execute("UPDATE devices SET created = ?", (at,))
        accounts._db.commit()


@pytest.fixture
def app(tmp_path: Path) -> Any:
    """Four consoles that have a game: lea's took it 3 days ago and tom's 20, mia's never, and ugo did not agree."""
    app = _bridge(tmp_path)
    app.state.runtime.cycle(batch=5)
    _people(app, "tom", "mia", "ugo")
    for user in ("lea", "tom", "mia"):
        _send(_full(app, user), uses=ALL, apps=HAS)
    _send(_full(app, "ugo"), uses=["view", "statistics"], apps=HAS)
    _whole(app)
    _took(app, "lea", timedelta(days=3))
    _took(app, "tom", timedelta(days=20))
    _took(app, "ugo", timedelta(days=3))
    return app


def _downloads(app: Any) -> Downloads:
    return Downloads(app.state.runtime.diary, app.state.accounts)


def _chosen(app: Any, **more: str) -> tuple[list[str], int]:
    row = typed(_form(**more))
    rule = json.dumps({"schema": 1, "match": "all", "conditions": [row]})
    found = listing(_records(app), read_view({"filter": rule}, TODAY), NOW, downloads=_downloads(app))
    return sorted(u.sheet.user for u in found.units), found.unknown


def test_a_download_chooses_only_consoles_whose_user_agreed(app: Any) -> None:
    assert _chosen(app, op="done") == (["lea"], 1), "ugo's is not read, whatever it did"
    assert _chosen(app) == (["mia", "tom"], 1)
    assert _chosen(app, op="done", value="30") == (["lea", "tom"], 1)
    app.state.runtime.diary.forget("mia")
    assert _chosen(app) == (["tom"], 2), "who erased the list is not said to have downloaded nothing"


def test_the_games_say_how_many_downloaded_them_and_lead_there(app: Any) -> None:
    records, shelf = _records(app), Shelf(app.state.runtime.projection)
    fleet = units(records, "statistics", NOW, shelf, _downloads(app))
    for days, count in ((7, 1), (30, 2)):
        view = read_view({"days": str(days)}, TODAY)
        found = shelves(view, fleet, shelf)
        (moss,) = found.games.rows
        assert (moss.held, moss.taken, found.sharing) == (4, count, 3)
        asked = html.unescape(paths(view, TODAY)(moss, "taken"))
        page = _operator(app).get("/admin/statistics/consoles" + asked) if days == 7 else None
        assert page is None or ("<strong>lea<" in page.text and "<strong>tom<" not in page.text)
    ago = read_view({"from": str(TODAY - timedelta(days=12)), "to": str(TODAY - timedelta(days=9))}, TODAY)
    assert shelves(ago, fleet, shelf).games.rows[0].taken == 0
    older = read_view({"from": str(TODAY - timedelta(days=80)), "to": str(TODAY - timedelta(days=70))}, TODAY)
    assert shelves(older, fleet, shelf).games.rows[0].taken is None, "before the lists: not known, not none"


def test_every_page_offers_the_versions_and_takes_one(app: Any) -> None:
    boss, key = _operator(app), f"{MOSS}:0"
    for path in ("", "/games", "/play"):
        assert f'<option value="{key}"' in boss.get(f"/admin/statistics{path}").text, path
        page = boss.get(f"/admin/statistics{path}?since={key}").text
        assert "Moss Garden v0 came to this server on" in page and "the usual view" not in page, path
        assert f'value="{key}" selected' in page, path
    assert "No whole week has begun since this version came" in boss.get(f"/admin/statistics/play?since={key}").text
    assert boss.get(f"/admin/statistics/consoles?since={key}").status_code == 200
    assert "the usual view" in boss.get("/admin/statistics?since=nothing:1").text


def test_a_version_that_was_there_before_says_that_its_date_is_its_files(app: Any) -> None:
    app.state.runtime.history._db.execute("UPDATE arrivals SET time = NULL")
    assert "is the date of its file" in _operator(app).get(f"/admin/statistics?since={MOSS}:0").text


def test_the_filter_of_the_form_is_shown_in_words(app: Any) -> None:
    boss = _operator(app)
    done = boss.get("/admin/statistics/consoles", params=_form(version="newest", when="arrived"))
    assert done.status_code == 303
    page = boss.get(done.headers["location"]).text
    assert "Moss Garden v0: not downloaded since" in page and "<strong>mia<" in page and "<strong>ugo<" not in page
    page = boss.get("/admin/statistics/games", params=_form(op="done"), follow_redirects=True).text
    assert "Moss Garden: downloaded in the last 7 days" in page and "1 of 4 consoles" in page
    refused = boss.get("/admin/statistics", params=_form(value="0"))
    assert refused.status_code == 200 and "This time cannot be used" in refused.text


def test_nothing_is_offered_while_nobody_agreed_or_no_list_is_kept(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.runtime.cycle(batch=5)
    _send(_full(app), uses=["view", "statistics"], apps=HAS)
    page = _operator(app).get("/admin/statistics/games").text
    assert "Downloaded" not in page and "got-game" not in page


def test_the_time_played_since_a_version_is_that_of_its_whole_weeks(app: Any) -> None:
    now = datetime.now(UTC)  # not that of the module: the version came during this test, perhaps after midnight
    find = Arrivals(app.state.runtime.history, app.state.runtime.projection).find
    assert played(read_view({"since": f"{MOSS}:0"}, now.date(), find), [], [], now).weeks == []


# -- for the account itself --------------------------------------------------------------------


def test_the_person_is_told_and_can_stop_it_alone(app: Any) -> None:
    lea = _signed(app)
    assert "they count what that console downloaded" in lea.get("/account/activity").text
    page = lea.get("/account/telemetry").text
    assert "what a console downloaded here is read too" in page and 'value="downloads"' in page
    asked = {"console": CONSOLE, "homebrew": SHELF, "section": "downloads"}
    done = _post(lea, "/account/telemetry/stop", "/account/telemetry", **asked)
    assert done.headers["location"].endswith("m=downloads_stopped")
    page = lea.get("/account/telemetry").text
    assert "read too" not in page and 'value="apps"' in page, "the telemetry goes on"
    assert "Moss" in lea.get("/account/activity").text or MOSS in lea.get("/account/activity").text
    assert _chosen(app, op="done", value="30") == (["tom"], 2)
