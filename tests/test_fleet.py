# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The statistics of the consoles: who is counted, what stays of it day by day, and what an address shows."""

from __future__ import annotations

import re
import sqlite3
import stat
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from lantern_bridge.admin import presets
from lantern_bridge.admin.permissions import may
from lantern_bridge.conditions import RuleError, dumps, loads
from lantern_bridge.config import TelemetryPlan
from lantern_bridge.fleet import (
    FIELDS,
    FILE,
    KEEP_DAYS,
    PAGE,
    Counts,
    View,
    _bands,
    _parts,
    _scale,
    census,
    choose,
    counter,
    filtered,
    leads,
    listing,
    overview,
    read_view,
    typed,
    units,
    with_condition,
)
from test_account_pages import _bridge, _operator, _signed
from test_telemetry import APPS, GUARD, KART, QUEST, SHELF, SYSTEM, _again, _full, _send

TODAY = date(2026, 12, 22)
BOTH = ["view", "statistics"]
GUARDIAN = {"name": "ExampleGuard", "version": "1.4.0"}


def _day(back: int) -> date:
    return TODAY - timedelta(days=back)


def _people(app: Any, *names: str) -> None:
    for name in names:
        app.state.accounts.create_user(name, presets.PRESETS["full"])


def _records(app: Any) -> Any:
    return app.state.admin_pages.lantern.telemetry


def _system(version: str, custom: str | None = None) -> dict[str, Any]:
    return {"version": version} | ({"custom": {"name": "atmosphere", "version": custom}} if custom else {})


def _census(app: Any, now: datetime | None = None) -> Mapping[tuple[str, str, str], int]:
    return census(units(_records(app), "statistics", now or datetime.now(UTC)))


def _said(consoles: int, **versions: int) -> dict[tuple[str, str, str], int]:
    """A day: so many consoles, and how many on each system (`v23_0_1=2`)."""
    return {("consoles", "", ""): consoles, ("stale", "", ""): 0} | {
        ("firmware", "", name[1:].replace("_", ".")): n for name, n in versions.items()
    }


@pytest.fixture
def counts(tmp_path: Path) -> Any:
    kept = Counts(tmp_path / FILE)
    yield kept
    kept.close()


# -- who is counted ----------------------------------------------------------------------


def test_a_console_counts_once_however_many_apps_speak_for_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console = _full(app)
    _send(console, SHELF, uses=BOTH, system=SYSTEM, apps=APPS)
    _send(console, GUARD, uses=BOTH, system=SYSTEM, app=GUARDIAN)
    said = _census(app)
    assert said[("consoles", "", "")] == 1 and said[("firmware", "", "23.0.1")] == 1
    assert said[("app", "ExampleShelf", "2.7.0")] == said[("app", "ExampleGuard", "1.4.0")] == 1
    assert said[("module", "Example agent", "0.4.0")] == said[("custom", "Atmosphère", "1.12.0")] == 1
    assert said[("model", "Switch OLED", "")] == 1
    (unit,) = units(_records(app), "statistics", datetime.now(UTC))
    assert unit.games == 1, "an update is of the same game, and what comes with a game is not one"


def test_only_a_console_whose_user_agreed_to_be_counted_is(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _people(app, "tom", "mia")
    _send(_full(app), uses=["view"], system=_system("23.0.1"))
    _send(_full(app, "tom"), uses=["statistics"], system=_system("22.1.0"))
    _send(_full(app, "mia"), uses=BOTH, system=_system("21.0.0"))
    said = _census(app)
    assert said[("consoles", "", "")] == 2 and ("firmware", "", "23.0.1") not in said
    # counted is not shown one by one: this takes the other agreement as well
    shown = listing(_records(app), View(TODAY, TODAY), datetime.now(UTC))
    assert [u.sheet.user for u in shown.units] == ["mia"] and (shown.total, shown.unlisted) == (1, 1)
    page = _operator(app).get("/admin/statistics/consoles").text
    assert "<strong>mia<" in page and "<strong>tom<" not in page and "1 more are counted but not shown" in page


def test_what_a_console_does_not_say_is_counted_as_not_known(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _send(_full(app), uses=BOTH)
    said = _census(app, datetime.now(UTC) + timedelta(days=31))
    assert said[("consoles", "", "")] == said[("firmware", "", "")] == said[("model", "", "")] == 1
    assert said[("stale", "", "")] == 1, "without news for a month: counted, and said"


# -- day by day --------------------------------------------------------------------------


def test_a_day_is_replaced_and_one_not_counted_is_absent(tmp_path: Path, counts: Counts) -> None:
    counts.write(_day(3), _said(2, v22_1_0=2))
    counts.write(_day(1), _said(2, v22_1_0=2))
    counts.write(_day(1), _said(3, v23_0_1=3))
    days = counts.read(_day(6), TODAY)
    assert set(days) == {_day(3), _day(1)} and days[_day(1)] == _said(3, v23_0_1=3)
    assert counts.since() == _day(3)
    assert stat.S_IMODE((tmp_path / FILE).stat().st_mode) == 0o600


def test_a_day_goes_after_its_time(counts: Counts) -> None:
    counts.write(_day(KEEP_DAYS), _said(1))
    counts.write(_day(KEEP_DAYS - 1), _said(1))
    counts.write(TODAY, _said(1))
    assert counts.since() == _day(KEEP_DAYS - 1)


def test_the_bridge_counts_each_hour_and_only_while_it_takes_telemetry(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _send(_full(app), uses=BOTH, system=SYSTEM)
    records, kept = _records(app), app.state.runtime.counts
    app.state.runtime.cycle()
    today = datetime.now(UTC).date()
    assert kept.read(today, today)[today][("consoles", "", "")] == 1
    count = counter(records, kept)
    count()
    app.state.accounts.telemetry.forget("lea")
    count()
    assert kept.read(today, today)[today][("consoles", "", "")] == 1, "not again within the hour"
    with sqlite3.connect(tmp_path / "state" / FILE) as db:
        db.execute("DELETE FROM counts")
    app.state.runtime.close()
    off = _again(tmp_path, TelemetryPlan(enabled=False))
    off.state.runtime.cycle()
    assert off.state.runtime.counts.since() is None
    page = _operator(off).get("/admin/statistics").text
    assert "Telemetry is off: no console is counted any more." in page


def test_the_counts_name_nobody_and_outlive_what_a_person_erases(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _send(_full(app), uses=BOTH, system=SYSTEM)
    app.state.runtime.cycle()
    person = _signed(app)
    assert f"for {KEEP_DAYS} days" in person.get("/account/telemetry").text
    app.state.accounts.telemetry.forget("lea")
    today = datetime.now(UTC).date()
    said = app.state.runtime.counts.read(today, today)[today]
    assert said[("firmware", "", "23.0.1")] == 1
    assert not any("lea" in word or word == "Switch" for key in said for word in key)


@pytest.mark.parametrize("broken", [False, True])
def test_a_file_of_a_newer_bridge_is_left_alone(tmp_path: Path, broken: bool) -> None:
    path = tmp_path / FILE
    if broken:
        path.write_bytes(b"not a database, and long enough to be read as one" * 20)
    else:
        with sqlite3.connect(path) as db:
            db.execute("PRAGMA user_version = 2")
    before = path.read_bytes()
    kept = Counts(path)
    kept.write(TODAY, _said(1))
    assert kept.read(TODAY, TODAY) == {} and kept.since() is None
    kept.close()
    assert path.read_bytes() == before


# -- what the page works out -------------------------------------------------------------


def test_the_period_before_is_compared_only_when_it_was_counted_whole(counts: Counts) -> None:
    view = read_view({"days": "7", "compare": "1"}, TODAY)
    for back in range(12, -1, -1):  # the period before begins 13 days back
        counts.write(_day(back), _said(5, v22_1_0=5) if back > 6 else _said(6, v22_1_0=2, v23_0_1=4))
    found = overview(view, counts, None)
    assert not found.comparable and found.earlier is None and found.consoles and found.consoles.change is None
    counts.write(_day(13), _said(4, v22_1_0=4))
    found = overview(view, counts, None)
    assert found.comparable and (found.day, found.earlier) == (TODAY, _day(7))
    assert found.consoles and (found.consoles.count, found.consoles.change) == (6, 1)
    assert found.newest and (found.newest.version, found.newest.count, found.newest.change) == ("23.0.1", 4, 4)
    assert {(r.version, r.count, r.change) for r in found.firmware} == {("23.0.1", 4, 4), ("22.1.0", 2, -3)}


def test_a_gap_is_drawn_as_one_and_a_long_period_by_week(counts: Counts) -> None:
    for back in (40, 5, 3):
        counts.write(_day(back), _said(2, v22_1_0=2))
    found = overview(read_view({"days": "7"}, TODAY), counts, (TODAY, _said(3, v23_0_1=3)))
    assert [bar.total if bar.parts is not None else None for bar in found.bars] == [None, 2, None, 2, None, None, 3]
    assert found.gaps and not found.weekly and found.day == TODAY
    found = overview(read_view({"days": "90"}, TODAY), counts, None)
    assert found.weekly and found.bars[-1].day == _day(3) and found.bars[-1].last == TODAY
    assert found.bars[0].first == _day(89) and found.bars[0].parts is None
    assert overview(View(_day(2), _day(1), None), counts, (TODAY, _said(3))).day is None, "today is not of this period"


def test_the_bands_add_up_to_every_console() -> None:
    day = _said(15, v23_0_1=4, v23_0_0=3, v22_1_0=5, v9_0_0=1) | {("firmware", "", ""): 2}
    bands = _bands([day])
    parts = {band.kind: n for band, n in zip(bands, _parts(bands, day), strict=True)}
    assert parts["newest"] == 4 and parts["unknown"] == 2 and sum(parts.values()) == 15
    assert [_scale(n) for n in (0, 2, 3, 9, 13, 17, 161)] == [2, 2, 4, 10, 16, 20, 200]


# -- the address, and the list -----------------------------------------------------------


def test_an_address_gives_its_view_back() -> None:
    usual = read_view({}, TODAY)
    assert (usual.first, usual.last, usual.days, usual.odd, usual.query()) == (_day(29), TODAY, 30, False, "")
    asked = {"from": "2026-11-01", "to": "2026-11-30", "compare": "1", "sort": "firmware", "dir": "asc", "page": "2"}
    view = read_view(asked, TODAY)
    assert view.before == (date(2026, 10, 2), date(2026, 10, 31)) and view.days is None
    assert view.query(page=2) == "?from=2026-11-01&to=2026-11-30&compare=1&sort=firmware&dir=asc&page=2"
    assert read_view({"from": "2020-01-01", "to": "2030-01-01"}, TODAY).first == _day(KEEP_DAYS - 1)


@pytest.mark.parametrize(
    "asked",
    [
        {"days": "12"},
        {"days": ""},
        {"from": "2026-12-01"},
        {"from": "2026-12-10", "to": "2026-12-01"},
        {"from": "2026-02-30", "to": "2026-12-01"},
        {"from": "2027-01-01", "to": "2027-02-01"},
        {"from": "2020-01-01", "to": "2020-02-01"},
        {"sort": "password"},
        {"dir": "up"},
        {"page": "0"},
    ],
)
def test_an_address_that_cannot_be_read_gives_the_usual_view_and_says_so(asked: dict[str, str]) -> None:
    view = read_view(asked, TODAY)
    assert view.odd and view.query() == ""


def test_the_list_is_sorted_by_version_with_what_is_not_known_last(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _people(app, "tom", "mia", "ugo")
    for name, system in (("lea", "9.2.0"), ("tom", "23.0.1"), ("mia", "10.0.0")):
        _send(_full(app, name), uses=BOTH, system=_system(system))
    _send(_full(app, "ugo"), uses=BOTH)
    now, records = datetime.now(UTC), _records(app)

    def order(**asked: str) -> list[str]:
        return [u.sheet.user for u in listing(records, read_view(asked, TODAY), now).units]

    assert order(sort="firmware", dir="asc") == ["lea", "mia", "tom", "ugo"]
    assert order(sort="firmware", dir="desc") == ["tom", "mia", "lea", "ugo"]
    assert order(sort="console", dir="asc") == ["lea", "mia", "tom", "ugo"]
    assert len(order(sort="app:nobody")) == 4
    assert listing(records, read_view({"page": "9"}, TODAY), now).page == 1 and PAGE == 50


# -- the filters -------------------------------------------------------------------------


def _fleet(app: Any) -> None:
    """Three consoles: lea says everything, tom a system of his own and no games, mia nothing."""
    _people(app, "tom", "mia")
    _send(_full(app), uses=BOTH, system=SYSTEM, apps=APPS)
    _send(_full(app, "tom"), GUARD, uses=BOTH, system={"model": "switch", "version": "9.2.0"}, app=GUARDIAN)
    _send(_full(app, "mia"), uses=BOTH)


@pytest.mark.parametrize(
    ("field", "op", "value", "kept", "unknown"),
    [
        ("model", "eq", "switch oled", ["lea"], 1),
        ("model", "ne", "Switch OLED", ["tom"], 1),
        ("firmware", "lt", "10.0.0", ["tom"], 1),
        ("firmware", "ge", "9.2", ["lea", "tom"], 1),
        ("custom-version:Atmosphère", "ge", "1.9", ["lea"], 2),  # no word of a modified system is not "none"
        (f"app-version:{SHELF}", "eq", "2.7.0", ["lea", "mia"], 1),  # tom's Shelf may be there, and not have spoken
        (f"app-version:{GUARD}", "present", "", ["tom"], 2),
        ("module-version:Example agent", "eq", "0.4.0", ["lea"], 2),
        (f"game-version:{QUEST}", "present", "", ["lea"], 2),
        (f"game-version:{QUEST}", "ge", "1.1.0", ["lea"], 2),
        (f"game-version:{KART}", "absent", "", ["lea"], 2),  # the others did not list their games
        (f"game-version:{KART}", "ne", "1.0", [], 2),
        ("received", "within", "1", ["lea", "mia", "tom"], 0),
        ("received", "older", "30", [], 0),
    ],
)
def test_a_filter_keeps_only_a_yes(
    tmp_path: Path, field: str, op: str, value: str, kept: list[str], unknown: int
) -> None:
    app = _bridge(tmp_path)
    _fleet(app)
    rule = with_condition(None, typed({"field": field, "op": op, "value": value}))
    now = datetime.now(UTC)
    chosen, silent = choose(rule, units(_records(app), "statistics", now), now)
    assert (sorted(u.sheet.user for u in chosen), silent) == (kept, unknown)


@pytest.mark.parametrize(
    "asked",
    [
        {"field": "password", "op": "eq", "value": "x"},
        {"field": "user", "op": "eq", "value": "lea"},
        {"field": "game:nothing", "op": "present"},
        {"field": "app:a\ud800", "op": "present"},
        {"field": "firmware", "op": "ge", "value": "the last"},
        {"field": "firmware", "op": "contains", "value": "2"},
        {"field": "received", "op": "within", "value": "4000"},
        {"field": "model", "op": "eq", "value": " "},
        {"field": ""},
    ],
)
def test_a_filter_that_cannot_be_read_is_refused(asked: dict[str, str]) -> None:
    with pytest.raises(RuleError):
        with_condition(None, typed(asked))


def test_the_filters_are_in_the_address_and_leave_it_one_by_one() -> None:
    first = with_condition(None, {"field": "model", "operator": "eq", "value": "Switch"})
    both = with_condition(first, {"field": "firmware", "operator": "lt", "value": "23.0.1"})
    assert with_condition(both, {"field": "firmware", "operator": "lt", "value": "23.0.1"}) == both, "not twice"
    view = read_view({"days": "7", "sort": "firmware", "filter": dumps(both)}, TODAY)
    assert view.rule == both and view.days == 7

    def back(query: str) -> View:
        return read_view({k: v[0] for k, v in parse_qs(urlsplit(query).query).items()}, TODAY)

    assert back(view.query()) == view
    assert back(view.without(1)).rule == first and back(view.query(rule=None)).rule is None
    assert back(back(view.without(1)).without(0)).rule is None
    for text in ("", "{", '{"schema":2,"match":"all","conditions":[]}', dumps(both).replace("model", "name")):
        odd = read_view({"days": "7", "filter": text}, TODAY)
        assert odd.odd and odd.rule is None and odd.query() == ""


def test_a_filter_is_added_to_a_choice_between_others_without_changing_it() -> None:
    either = loads(
        '{"schema":1,"match":"any","conditions":[{"field":"model","operator":"eq","value":"Switch"},'
        '{"field":"firmware","operator":"lt","value":"10.0"}]}',
        FIELDS,
    )
    rule = with_condition(either, {"field": "received", "operator": "within", "value": "7d"})
    assert rule.match.value == "all" and len(rule.conditions) == 2 and read_view({"filter": dumps(rule)}, TODAY).open
    full = loads(
        '{"schema":1,"match":"all","conditions":['
        + ",".join(f'{{"field":"firmware","operator":"ne","value":"{n}.0"}}' for n in range(20))
        + "]}",
        FIELDS,
    )
    assert not read_view({"filter": dumps(full)}, TODAY).open


def test_a_figure_leads_to_the_consoles_behind_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _fleet(app)
    now, records = datetime.now(UTC), _records(app)
    fleet = units(records, "statistics", now)
    for asked in ({}, {"filter": '{"schema":1,"match":"all","conditions":[{"field":"model","operator":"present"}]}'}):
        view = read_view(asked, now.date())
        found = filtered(view, fleet, now)
        lead = leads(view, fleet)
        for row in (*found.firmware, *found.customs, *found.models, *found.apps):
            query = parse_qs(urlsplit(lead(row)).query)
            if not (row.name or row.version):
                assert query == {}, "what is not known cannot be chosen"
                continue
            assert query, row
            there = listing(records, read_view({k: v[0] for k, v in query.items()}, now.date()), now)
            assert there.total == row.count, row


def test_with_a_filter_the_newest_is_still_that_of_every_console(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _fleet(app)
    now = datetime.now(UTC)
    view = View(TODAY, TODAY, rule=with_condition(None, {"field": "model", "operator": "eq", "value": "Switch"}))
    found = filtered(view, units(_records(app), "statistics", now), now)
    assert found.consoles and (found.consoles.count, found.total, found.unknown) == (1, 3, 1)
    assert found.newest and (found.newest.version, found.newest.count) == ("23.0.1", 0)
    assert [(r.version, r.newest) for r in found.firmware] == [("9.2.0", False)] and found.bars == []


def test_two_apps_of_the_same_name_lead_nowhere(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    for sender in (SHELF, GUARD):
        _send(_full(app), sender, uses=BOTH)
    now = datetime.now(UTC)
    fleet = units(_records(app), "statistics", now)
    found = filtered(View(TODAY, TODAY), fleet, now)
    assert [(r.name, leads(View(TODAY, TODAY), fleet)(r)) for r in found.apps if r.name] == [("ExampleShelf", "")]


def test_a_filter_tells_nothing_of_a_console_that_is_only_counted(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _people(app, "tom")
    _send(_full(app), uses=BOTH, system=_system("23.0.1"))
    # tom agreed to be seen by one app, and to have what the other says counted
    tom = _full(app, "tom")
    _send(tom, SHELF, uses=["view"])
    _send(tom, GUARD, uses=["statistics"], system=_system("23.0.1"))
    boss = _operator(app)
    boss.follow_redirects = True
    page = boss.get("/admin/statistics/consoles?field=firmware&op=eq&value=23.0.1").text
    assert "<strong>lea<" in page and "<strong>tom<" not in page


# -- the pages ---------------------------------------------------------------------------


def test_the_pages_with_filters(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _fleet(app)
    boss = _operator(app)
    boss.follow_redirects = True
    for path in ("/admin/statistics", "/admin/statistics/consoles"):
        answer = boss.get(f"{path}?days=7&field=firmware&op=lt&value=10.0", follow_redirects=False)
        assert answer.status_code == 303 and answer.headers["location"].startswith(f"{path}?days=7&filter=")
        page = boss.get(answer.headers["location"]).text
        assert "Firmware &lt; 10.0" in page and "1 of 3 consoles" in page and "1 did not say what is asked" in page
        page = boss.get(f"{path}?field=firmware&op=lt&value=%3Cb%3E").text
        assert "This filter cannot be read" in page and "<b>" not in page
        page = boss.get(f"{path}?field=firmware&op=gt&value=99").text
        assert "No console answers these filters." in page and "0 of 3 consoles" in page
        page = boss.get(f"{path}?field=model&op=contains&value=%3Cb%3E").text
        assert "&lt;b&gt;" in page and "<b>" not in page
        assert "here is the usual view" in boss.get(f"{path}?filter=%7B").text
    page = boss.get("/admin/statistics?field=firmware&op=lt&value=10.0").text
    assert "they cannot be filtered" in page and 'class="plot"' not in page
    assert not re.search(r"\b(lea|tom)\b", page), "the page of the whole names nobody"


def test_a_figure_of_another_day_leads_nowhere(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _send(_full(app), uses=BOTH, system=SYSTEM)
    day = datetime.now(UTC).date() - timedelta(days=3)
    app.state.runtime.counts.write(day, _said(1, v23_0_1=1))
    boss = _operator(app)
    boss.follow_redirects = True
    assert "consoles?filter=" in boss.get("/admin/statistics").text
    page = boss.get(f"/admin/statistics?from={day}&to={day}").text
    assert "23.0.1" in page and "consoles?from" in page and "filter=" not in page


def test_the_pages(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    for path in ("/admin/statistics", "/admin/statistics/consoles"):
        assert "No console is counted yet" in boss.get(path).text
    _send(_full(app, name="Bedroom <b>"), uses=BOTH, system=SYSTEM, app={"name": "Shelf <b>", "version": "2.7.0"})
    page = boss.get("/admin/statistics").text
    assert "23.0.1" in page and "Shelf &lt;b&gt;" in page and "<b>" not in page
    assert 'href="/admin/statistics/consoles"' in page and "nothing to compare with" in page
    assert "lea" not in page, "the page of the whole names nobody"
    page = boss.get("/admin/statistics/consoles?sort=firmware&dir=asc").text
    assert 'aria-sort="ascending"' in page and "Bedroom &lt;b&gt;" in page and "<b>" not in page
    assert "here is the usual view" in boss.get("/admin/statistics?days=nine").text
    day = datetime.now(UTC).date() - timedelta(days=60)
    assert "Nothing was counted over this period." in boss.get(f"/admin/statistics?from={day}&to={day}").text


def test_who_may_see_them() -> None:
    for path in ("/admin/statistics", "/admin/statistics/consoles"):
        assert may("manager", "GET", path) and not may("observer", "GET", path)
