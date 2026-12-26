# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The first page of the statistics: who downloads what, when, from where, and what is missing."""

from __future__ import annotations

import re
import time
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from lantern.server.title_requests import StoredRequest

from lantern_bridge.admin import answers
from lantern_bridge.admin.answers import Bar, scale
from lantern_bridge.admin.permissions import may
from lantern_bridge.conditions import dumps
from lantern_bridge.config import TelemetryPlan
from lantern_bridge.fleet import View, read_view, with_condition
from lantern_bridge.history import Delta, History
from lantern_bridge.network import _PUT, DAY, HOUR, MINUTE, Network, Span
from lantern_bridge.shares import Share
from test_account_pages import _bridge, _operator
from test_fleet import _people
from test_since import ALL, HAS, _took, _whole
from test_telemetry import QUEST, _again, _full, _send

GB = 1 << 30
NOW = datetime.now(UTC)
TODAY = NOW.date()


def _at(day: date, hour: int = 0) -> int:
    return int(datetime(day.year, day.month, day.day, hour, tzinfo=UTC).timestamp())


def _line(net: Network, step: int, at: int, sent: int, kind: str = "all", key: str = "") -> None:
    net._write((_PUT, [(step, at, kind, key, *Span(sent=sent).row())]))


def _left(
    app: Any, back: int, sent: int, *, hour: int = 12, net: str = "192.168.1.0/24", source: str = "games"
) -> None:
    """So many bytes left the server so many days ago, in one hour."""
    day = TODAY - timedelta(days=back)
    for step, at in ((DAY, _at(day)), (HOUR, _at(day, hour))):
        for kind, key in (("all", ""), ("net", net), ("source", source)):
            _line(app.state.runtime.network, step, at, sent, kind, key)


def _console_took(app: Any, key: str, back: int, sent: int) -> None:
    day = TODAY - timedelta(days=back)
    app.state.runtime.history.add([Delta(key, "Switch", "", "", 0.0, 0.0, 1, sent, 0)], day.isoformat())


def _view(**asked: str) -> View:
    return read_view(asked, TODAY, lambda key: None)


def _answer(app: Any, view: View, units: list[Any] | None = None) -> answers.Answers:
    accounts = app.state.accounts
    named = {d.id: (d.device, d.user) for d in accounts.devices()}.get
    shelf: Any = SimpleNamespace(homebrew={}, title=lambda id_: None)
    return answers.answer(view, app.state.runtime, units or [], shelf, named=named, today=TODAY)


def _text(page: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page))


# -- what the files say --------------------------------------------------------------------


@pytest.fixture
def network(tmp_path: Path) -> Iterator[Network]:
    kept = Network(tmp_path)
    yield kept
    kept.close()


def test_the_days_are_read_first_and_what_is_not_added_up_yet_after(network: Network) -> None:
    first, second = _at(TODAY - timedelta(days=2)), _at(TODAY - timedelta(days=1))
    assert network.began() is None and network.sent_at(DAY, first, second + DAY) == {}
    _line(network, DAY, first, 100)
    _line(network, HOUR, first + 3 * HOUR, 100)  # the same bytes, said once more by the hour
    _line(network, HOUR, second, 20)
    _line(network, MINUTE, second + 30 * MINUTE, 20)
    _line(network, MINUTE, second + HOUR, 3)
    assert network.sent_at(DAY, first, second + DAY) == {first: 100, second: 23}
    assert network.sent_at(HOUR, first, second + DAY) == {first + 3 * HOUR: 100, second: 20, second + HOUR: 3}
    assert network.sent_at(DAY, first, first + DAY) == {first: 100}
    assert network.began() == first


def test_a_network_is_added_up_over_every_length_of_line(network: Network) -> None:
    first, second = _at(TODAY - timedelta(days=2)), _at(TODAY - timedelta(days=1))
    for step, at, key, sent in ((DAY, first, "a", 5), (HOUR, second, "a", 7), (HOUR, second, "b", 1)):
        _line(network, step, at, sent, "net", key)
    assert network.sent_by("net", first, second + DAY) == {"a": 12, "b": 1}
    assert network.sent_by("source", first, second + DAY) == {}


def test_what_each_machine_took_between_two_days(tmp_path: Path) -> None:
    history = History(tmp_path / "activity.sqlite3")
    for day, key, sent in (
        ("2026-12-01", "a", 5),
        ("2026-12-02", "b", 9),
        ("2026-12-02", "a", 1),
        ("2026-12-03", "c", 0),
    ):
        history.add([Delta(key, "", "", "", 0.0, 0.0, 1, sent, 0)], day)
    assert history.takers("2026-12-01", "2026-12-03") == [("b", 9), ("a", 6)], "nobody is there for nothing"
    assert history.takers("2026-12-01", "2026-12-01") == [("a", 5)]
    history.close()


@pytest.mark.parametrize(
    ("peak", "top"),
    [
        (0, 1),
        (1, 1),
        (7, 8),
        (900, 1000),
        (1001, 1024),
        (1025, 1229),
        (GB, GB),
        (21 * GB, 24 * GB),
        (900 * GB, 1000 * GB),
    ],
)
def test_the_scale_ends_close_above_the_peak(peak: int, top: int) -> None:
    assert scale(peak) == top


# -- the answers ---------------------------------------------------------------------------


def test_a_day_the_bridge_was_not_there_is_not_a_day_without_downloads(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _left(app, 3, 4 * GB)
    _left(app, 1, 0)
    found = _answer(app, _view(days="7"))
    assert found.sent == 4 * GB and [bar.sent for bar in found.bars] == [None, None, None, 4 * GB, None, 0, None]
    assert found.gaps and found.since == TODAY - timedelta(days=3)
    assert found.before is None and found.change is None, "nothing was measured then"


def test_a_long_period_is_drawn_by_weeks_that_end_today(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    for back in (0, 6, 7):
        _left(app, back, GB)
    found = _answer(app, _view(days="365"))
    assert found.weekly and len(found.bars) == 53
    assert found.bars[-1] == Bar(TODAY - timedelta(days=6), TODAY, 2 * GB)
    assert found.bars[-2].sent == GB and found.bars[0].first == TODAY - timedelta(days=364)


def test_the_period_before_is_compared_only_when_it_is_known_whole(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _left(app, 1, 3 * GB)
    _left(app, 13, 2 * GB)  # the first day of the period before: perhaps a part of one
    assert _answer(app, _view(days="7")).before is None
    _left(app, 14, GB)
    found = _answer(app, _view(days="7"))
    assert found.before == 2 * GB and found.change == 0.5


def test_who_took_the_most_and_what_is_not_a_console(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _full(app)
    (device,) = app.state.accounts.devices("lea")
    _console_took(app, f"device:{device.id}", 1, 6 * GB)
    _console_took(app, "device:d_gone", 2, 3 * GB)
    _console_took(app, "device:d_gone", 9, 50 * GB)  # before the period
    _console_took(app, "192.0.2.4", 1, GB)
    who = _answer(app, _view(days="7")).who
    assert who is not None and (who.count, who.total, who.most, who.half, who.unpaired) == (2, 9 * GB, 6 * GB, 1, GB)
    assert [(t.id, t.name, t.account, t.sent) for t in who.takers] == [
        (device.id, device.device, "lea", 6 * GB),
        ("", "", "", 3 * GB),
    ]
    assert (
        _answer(app, _view(**{"from": str(TODAY - timedelta(days=200)), "to": str(TODAY - timedelta(days=120))})).who
        is None
    )


def test_a_linked_bridge_is_no_console(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _full(app)
    accounts = app.state.accounts
    accounts.create_user("lou", ["library"])
    accounts.issue("lou", "Bridge of Lou", ["library"])
    app.state.runtime.shares.keep(Share("lou", "Lou"))
    (bridge,), (console,) = accounts.devices("lou"), accounts.devices("lea")
    _console_took(app, f"device:{bridge.id}", 1, 9 * GB)
    who = _answer(app, _view(days="7")).who
    assert who is not None and (who.count, who.takers, who.bridges) == (0, [], 9 * GB)
    _console_took(app, f"device:{console.id}", 1, 2 * GB)
    who = _answer(app, _view(days="7")).who
    assert who is not None and (who.count, who.total, who.most, who.bridges) == (1, 2 * GB, 2 * GB, 9 * GB)
    # What it asks for is not missing here
    app.state.runtime.asks.add(StoredRequest("r_1", "lou", "switch", QUEST, "open", "2026-12-24T10:00:00Z"))
    assert all(one.kind != "asked" for one in _answer(app, _view(days="7")).missing)
    _left(app, 1, 11 * GB)
    page = _text(_operator(app).get("/admin/statistics?days=7").text)
    assert "Sent to linked bridges: 9" in page and "Bridge of Lou" not in page


@pytest.mark.parametrize("cut", ["account", "device"])
def test_a_bridge_is_no_console_once_its_link_is_cut(tmp_path: Path, cut: str) -> None:
    app = _bridge(tmp_path)
    _full(app)
    accounts, runtime = app.state.accounts, app.state.runtime
    accounts.create_user("lou", ["library"])
    accounts.issue("lou", "Bridge of Lou", ["library"])
    runtime.shares.keep(Share("lou", "Lou"))
    (bridge,), (console,) = accounts.devices("lou"), accounts.devices("lea")
    _console_took(app, f"device:{bridge.id}", 1, 9 * GB)
    _console_took(app, f"device:{console.id}", 1, 2 * GB)
    if cut == "account":
        accounts.delete_user("lou")
    else:  # it is let in again with another invitation
        accounts.revoke(bridge.id)
    accounts.revoke(console.id)
    who = _answer(app, _view(days="7")).who
    assert who is not None and (who.count, who.total, who.bridges) == (1, 2 * GB, 9 * GB)
    assert [(one.id, one.sent) for one in who.takers] == [("", 2 * GB)], "a console that is gone still counts"
    app.state.runtime.history.close()
    kept = History(tmp_path / "state" / "activity.sqlite3")
    assert kept.linked() == {f"device:{bridge.id}"}, "and after a restart"
    kept.close()


def test_a_bridge_cut_by_the_command_line_was_noted_before(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    accounts, runtime = app.state.accounts, app.state.runtime
    accounts.create_user("lou", ["library"])
    accounts.issue("lou", "Bridge of Lou", ["library"])
    runtime.shares.keep(Share("lou", "Lou"))
    (bridge,) = accounts.devices("lou")
    for tidy in runtime.tidy:
        tidy()
    assert runtime.history.linked() == {f"device:{bridge.id}"}


def test_a_bridge_is_forgotten_with_the_last_day_it_took_something(tmp_path: Path) -> None:
    kept = History(tmp_path / "activity.sqlite3")
    kept.add([Delta("device:d_old", "", "", "", 0.0, 0.0, 1, GB, 0)], "2020-01-01")
    kept.add([Delta("device:d_new", "", "", "", 0.0, 0.0, 1, GB, 0)])
    kept.link(["d_old", "d_new"])
    kept.close()
    kept = History(tmp_path / "activity.sqlite3")
    assert kept.linked() == {"device:d_new"}
    kept.close()


def test_the_busiest_hours_are_those_of_the_clock_of_the_server(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    for back in range(1, 15):
        found = _answer(app, _view(days="30")).when
        assert found is None or found.weekday is None, "a few days are not every week"
        _left(app, back, GB, hour=19)
    found = _answer(app, _view(days="30")).when
    there = time.localtime(_at(TODAY - timedelta(days=1), 19)).tm_hour
    assert found is not None and found.hours is not None and found.share == 1.0
    assert (there - found.hours[0]) % 24 < answers.SPAN and (found.hours[1] - found.hours[0]) % 24 == answers.SPAN
    assert found.weekday is None, "every day took as much"
    assert sum(map(sum, found.cells)) == 14 * GB and max(map(max, found.shades)) == answers.SHADES
    _left(app, 3, 20 * GB, hour=19)
    found = _answer(app, _view(days="30")).when
    assert found is not None and found.weekday == time.localtime(_at(TODAY - timedelta(days=3), 19)).tm_wday


def test_without_a_peak_no_hour_is_named(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    for hour in range(24):
        _line(app.state.runtime.network, HOUR, _at(TODAY - timedelta(days=1), hour), GB)
    found = _answer(app, _view(days="7")).when
    assert found is not None and found.hours is None and found.weekday is None


def test_the_networks_beyond_the_first_ones_are_counted(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    for n in range(8):
        _left(app, 1, (9 - n) * GB, net=f"198.51.{n}.0/24", source=f"source{n}")
    at = _answer(app, _view(days="7")).where
    assert at is not None and at.places[0] == ("198.51.0.0/24", 9 * GB)
    assert (len(at.places), at.others, at.unnamed) == (5, 3, True) and len(at.sources) == 5
    assert at.total == sum(range(2, 10)) * GB


# -- the page ------------------------------------------------------------------------------


def test_before_any_download_there_is_no_period_to_choose(tmp_path: Path) -> None:
    page = _operator(_bridge(tmp_path)).get("/admin/statistics").text
    assert "Nothing was downloaded yet" in page and "What is missing" in page
    assert 'class="drop"' not in page and 'class="heat"' not in page


def test_the_page_answers_and_never_says_which_console_took_which_game(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.runtime.cycle(batch=5)
    _people(app, "max")
    for user, name in (("lea", "Blue Console"), ("max", "Red Console")):
        console = _full(app, user, name)
        _send(console, uses=ALL, apps=HAS)
        _console_took(app, f"device:{app.state.accounts.devices(user)[0].id}", 1, 4 * GB)
    _whole(app)
    for user in ("lea", "max"):
        _took(app, user, timedelta(days=1))
    _left(app, 1, 8 * GB)
    boss = _operator(app)
    page = boss.get("/admin/statistics").text
    said = _text(page)
    assert "8 GiB downloaded by 2 consoles" in said and "The first one took 50" in said
    assert "Blue Console" in page and "Moss Garden" in page and "Consoles: 2" in said
    assert "192.168.1.0/24" in page and "Name these networks" in page
    # The games are in a list of their own, that names nobody
    what = page[page.index('aria-labelledby="what"') :]
    what = _text(what[: what.index("</section>")])
    assert "Moss Garden" in what and not any(name in what for name in ("Blue Console", "Red Console", "lea", "max"))
    # Each drawing has the same in words: the chart a table, the hours a figure in each cell
    assert '<th scope="col">Downloaded</th>' in page and page.count('<span class="sr">') >= 7 * 12


def test_with_the_telemetry_off_the_server_still_says_what_it_knows(tmp_path: Path) -> None:
    _bridge(tmp_path)
    app = _again(tmp_path, TelemetryPlan(enabled=False))
    _left(app, 1, GB)
    page = _operator(app).get("/admin/statistics").text
    assert "1 GiB" in _text(page) and "Telemetry is off" not in page
    assert "only how much they take is known" in page and "Nobody shares it yet" not in page


def test_a_download_that_is_not_shared_is_not_counted(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _send(_full(app), uses=["view", "statistics"], apps=HAS)
    _took(app, "lea", timedelta(days=1))
    _left(app, 1, GB)
    page = _operator(app).get("/admin/statistics").text
    assert "Moss Garden" not in page and "Nobody shares it yet" in page


def test_a_game_that_is_on_a_console_and_not_here_is_missing(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    while app.state.runtime.cycle(batch=50):
        pass
    there = [*HAS, {"title_id": QUEST, "app_id": QUEST, "type": "base", "version_code": 0}]
    _send(_full(app), uses=ALL, apps=there)
    page = _text(_operator(app).get("/admin/statistics").text)
    assert "1 game is on the consoles and not here" in page


def test_the_filters_of_the_other_pages_are_kept_and_said(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _left(app, 1, GB)
    rule = dumps(with_condition(None, {"field": "model", "operator": "eq", "value": "Switch"}))
    page = _operator(app).get("/admin/statistics", params={"filter": rule}).text
    assert "The filters are for the other tabs" in page and "1 GiB" in _text(page)
    assert re.search(r'href="/admin/statistics/fleet\?[^"]*filter=', page)


def test_the_page_is_for_those_who_may_see_the_statistics() -> None:
    for path in ("/admin/statistics", "/admin/statistics/fleet"):
        assert may("manager", "GET", path) and not may("observer", "GET", path)
