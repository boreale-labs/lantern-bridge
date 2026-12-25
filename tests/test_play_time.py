# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The time played by week, by game and by console: who is in it, and what is not known never read as nothing."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from lantern.telemetry import week_of

from lantern_bridge.admin.permissions import may
from lantern_bridge.fleet import View, listing, play_weeks, read_view, units
from lantern_bridge.play_time import PlayTime, known_from, minutes, periods, played, span
from test_account_pages import _bridge, _operator, _post, _signed
from test_fleet import BOTH, _people, _records
from test_telemetry import CONSOLE, GUARD, KART, QUEST, SHELF, _full, _send

NOW = datetime.now(UTC)
TODAY = NOW.date()
WEEKS = play_weeks(TODAY)  # the last one is under way


def _play(first: int, last: int, games: dict[str, dict[int, int]], partial: tuple[int, ...] = ()) -> dict[str, Any]:
    """Weeks by how long ago they are: 0 is the one under way."""

    def week(back: int) -> str:
        return week_of(WEEKS[-1] - timedelta(weeks=back))

    return {
        "first_week": week(first),
        "last_week": week(last),
        "partial": [week(back) for back in partial],
        "titles": [{"title_id": t, "weeks": {week(b): n for b, n in weeks.items()}} for t, weeks in games.items()],
    }


def _all(app: Any, **asked: str) -> PlayTime:
    records = _records(app)
    view = read_view(asked, TODAY)
    assert not view.odd
    counted, seen = (units(records, use, NOW, histories=True) for use in ("statistics", "view"))
    return played(view, counted, seen, NOW)


# -- the weeks ---------------------------------------------------------------------------


def test_a_few_weeks_are_over_and_twelve_end_with_the_one_under_way() -> None:
    tuesday = date(2026, 12, 22)
    assert span(read_view({"weeks": "1"}, tuesday), tuesday) == [date(2026, 12, 14)]
    four = span(read_view({}, tuesday), tuesday)
    assert (four[0], four[-1], len(four)) == (date(2026, 11, 23), date(2026, 12, 14), 4)
    twelve = span(read_view({"weeks": "12"}, tuesday), tuesday)
    assert (twelve[0], twelve[-1], len(twelve)) == (date(2026, 10, 5), date(2026, 12, 21), 12)
    chosen = read_view({"week_from": "2026-W01", "week_to": "2026-W42"}, tuesday)
    weeks = span(chosen, tuesday)
    assert (weeks[0], weeks[-1]) == (date(2025, 12, 29), date(2026, 10, 12)), "a history can go that far"
    compared = span(read_view({"weeks": "12", "compare": "1"}, tuesday), tuesday)
    assert (compared[0], compared[-1], len(compared)) == (date(2026, 9, 28), date(2026, 12, 14), 12), "all are over"
    year = span(read_view({"weeks": "52"}, tuesday), tuesday)
    assert (year[0], year[-1], len(year)) == (date(2025, 12, 22), date(2026, 12, 14), 52)
    january = date(2027, 1, 5)  # 2026 has 53 weeks
    assert [week_of(day) for day in span(read_view({"weeks": "4"}, january), january)][-2:] == ["2026-W52", "2026-W53"]


def test_the_weeks_are_in_the_address_beside_the_days() -> None:
    for asked in ({"weeks": "12", "days": "7"}, {"week_from": week_of(WEEKS[3]), "week_to": week_of(WEEKS[5])}):
        view = read_view(asked, TODAY)
        assert {k: str(v) for k, v in view.asked().items()} == asked
    chosen = read_view({"week_from": week_of(WEEKS[3]), "week_to": week_of(WEEKS[5])}, TODAY)
    assert chosen.query(weeks=1) == "?weeks=1" and View(TODAY, TODAY).weeks == 4


@pytest.mark.parametrize(
    "asked",
    [
        {"weeks": "3"},
        {"weeks": ""},
        {"week_from": "2026-W50"},
        {"week_from": "2026-W99", "week_to": "2026-W50"},
        {"week_from": week_of(WEEKS[5]), "week_to": week_of(WEEKS[3])},
        {"week_from": "2001-W01", "week_to": "2001-W05"},
        {"week_from": "2990-W01", "week_to": "2990-W05"},
    ],
)
def test_weeks_that_cannot_be_read_give_the_usual_view(asked: dict[str, str]) -> None:
    view = read_view(asked, TODAY)
    assert view.odd and view.query() == ""


def _kept(
    app: Any, console: Any, *sent: tuple[int, dict[str, Any]], uses: Any = (*BOTH, "history"), **more: Any
) -> None:
    """What a console with a history sent, each document so many weeks ago."""
    for ago, play in sent:
        _records(app).now = lambda ago=ago: NOW - timedelta(weeks=ago)
        _send(console, uses=list(uses), history_days=365, play=play, **more)
    _records(app).now = lambda: datetime.now(UTC)


def test_a_history_goes_beyond_the_twelve_weeks_a_console_sends(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _people(app, "tom")
    assert periods(View(TODAY, TODAY), known_from([], TODAY), TODAY) == [1, 4, 12], "nobody has one"
    old, new = (
        _play(23, 12, {QUEST: {20: 100, 13: 50}}, (12,)),
        _play(11, 0, {QUEST: {11: 30, 1: 200}, KART: {0: 9}}, (0,)),
    )
    _kept(app, _full(app), (12, old), (0, new))
    _send(_full(app, "tom"), uses=BOTH, play=_play(11, 0, {QUEST: {1: 60}}, (0,)))
    counted = units(_records(app), "statistics", NOW, histories=True)
    known = known_from(counted, TODAY)
    assert known == WEEKS[-1] - timedelta(weeks=23) and periods(View(TODAY, TODAY), known, TODAY) == [1, 4, 12, 26]
    half = _all(app, weeks="26")
    assert [w.minutes for w in half.weeks[:4]] == [None, None, None, 0] and half.gaps, "before its history, not known"
    assert half.weeks[-20].minutes == 100 and half.weeks[-12].minutes is None, "the week it was in part, then"
    assert half.minutes == 100 + 50 + 30 + 200 + 60 and half.weeks[-1].consoles == 2
    lea, _tom = half.consoles
    assert (lea.minutes, lea.weeks) == (380, 22)
    far = _all(app, week_from=week_of(WEEKS[-1] - timedelta(weeks=60)), week_to=week_of(WEEKS[-1]))
    assert len(far.weeks) == 24, "none is from before anybody can say"
    lost = _all(
        app, week_from=week_of(WEEKS[-1] - timedelta(weeks=60)), week_to=week_of(WEEKS[-1] - timedelta(weeks=58))
    )
    assert len(lost.weeks) == 3 and lost.counted == 0
    page = _operator(app).get("/admin/statistics/play?weeks=26").text
    assert "only those that have a history are known" in page and ">26 weeks<" in page and ">52 weeks<" not in page


@pytest.mark.parametrize("whole", [False, True])
def test_twelve_weeks_are_compared_with_the_twelve_before_by_the_histories(tmp_path: Path, whole: bool) -> None:
    app = _bridge(tmp_path)
    _people(app, "tom")
    old, now = _play(24, 13, {QUEST: {24: 40, 13: 60}}), _play(11, 0, {QUEST: {1: 300, 0: 999}}, (0,))
    between = [(5, _play(16, 5, {QUEST: {12: 20, 13: 60}}, (5,)))] if whole else []
    _kept(app, _full(app), (13, old), *between, (0, now))
    _send(_full(app, "tom"), uses=BOTH, play=_play(11, 0, {QUEST: {1: 60}}, (0,)))
    plain = _all(app, weeks="12")
    assert plain.weeks[-1].now and plain.minutes == 300 + 999 + 60
    assert plain.comparable == whole, "a week nobody said whole is in one of the periods"
    both = _all(app, weeks="12", compare="1")
    assert both.compared == whole and both.weeks[-1].now != whole
    if whole:
        assert (both.minutes, both.before, both.counted) == (320, 100, 1)


def test_a_history_is_read_for_what_its_person_agreed_to_and_goes_with_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    old, now = _play(23, 12, {QUEST: {20: 100}}, (12,)), _play(11, 0, {QUEST: {1: 5}}, (0,))
    _kept(app, _full(app), (12, old), (0, now), uses=["statistics", "history"])
    asked = {"week_from": week_of(WEEKS[-1] - timedelta(weeks=20)), "week_to": week_of(WEEKS[-1])}
    found = _all(app, **asked)
    assert found.minutes == 105 and not found.consoles and found.unlisted == 1
    _records(app).stop_choice("lea", CONSOLE, SHELF, "history")
    assert _all(app, **asked).minutes == 5


# -- the figures -------------------------------------------------------------------------


def test_the_time_is_added_up_by_week_by_game_and_by_console(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _people(app, "tom")
    _send(_full(app), uses=BOTH, play=_play(11, 0, {QUEST: {0: 999, 1: 60, 2: 30, 5: 500}, KART: {1: 200}}, (0,)))
    _send(_full(app, "tom"), uses=BOTH, play=_play(11, 0, {QUEST: {4: 70}}, (0,)))
    found = _all(app)
    assert [w.minutes for w in found.weeks] == [70, 0, 30, 260] and not found.gaps, "covered and not listed is 0"
    assert (found.minutes, found.counted, found.mean) == (360, 2, 45)
    assert found.games == [(KART, 200), (QUEST, 160)]
    assert [(c.unit.sheet.user, c.minutes, c.weeks) for c in found.consoles] == [("lea", 290, 4), ("tom", 70, 4)]
    assert (found.silent, found.away, found.partial, found.unlisted) == (0, 0, 0, 0)
    twelve = _all(app, weeks="12")
    assert twelve.weeks[-1].now and twelve.weeks[-1].minutes == 999 and twelve.partial == 0
    assert twelve.mean == round((360 + 500) / 22), "the week under way says nothing of a usual week"


def test_what_is_not_known_is_not_nothing(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _people(app, "tom", "mia", "ugo")
    _send(_full(app), uses=BOTH, play=_play(3, 2, {QUEST: {3: 100, 2: 10}}, (2,)))  # and no news since
    _send(_full(app, "tom"), uses=BOTH, play=_play(11, 6, {QUEST: {6: 700}}))
    _send(_full(app, "mia"), uses=BOTH)
    _send(_full(app, "ugo"), uses=BOTH, refused=["play"])
    found = _all(app)
    assert [w.minutes for w in found.weeks] == [None, 100, 10, None] and found.gaps
    assert [w.consoles for w in found.weeks] == [0, 1, 1, 0]
    assert (found.counted, found.away, found.silent, found.partial) == (1, 1, 2, 1)
    assert found.mean == 100, "a week covered in part would make it lower than it is"
    (console,) = found.consoles
    assert (console.minutes, console.weeks) == (110, 2)
    page = _operator(app).get("/admin/statistics/play").text
    assert 'class="gap"' in page and "2 of 4 weeks" in page and "without news of this period: 1" in page
    assert "do not share the time played: 2" in page and "covered in part: 1" in page


def test_a_comparison_is_between_the_same_consoles(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _people(app, "tom", "mia")
    _send(_full(app), uses=BOTH, play=_play(11, 0, {QUEST: {1: 150, 5: 100}}, (0, 11)))
    _send(_full(app, "tom"), uses=BOTH, play=_play(4, 0, {QUEST: {1: 900}}, (0,)))  # new here
    _send(_full(app, "mia"), uses=BOTH, play=_play(11, 1, {QUEST: {1: 900, 5: 1}}, (1,)))  # silent since last week
    plain = _all(app)
    assert (plain.minutes, plain.counted, plain.comparable, plain.compared) == (1950, 3, 1, False)
    found = _all(app, compare="1")
    assert (found.minutes, found.before, found.change, found.counted) == (150, 100, 50, 1)
    assert [w.before for w in found.weeks] == [0, 0, 0, 100]
    assert [c.unit.sheet.user for c in found.consoles] == ["lea"] and found.games == [(QUEST, 150)]
    assert found.away == 0
    twelve = _all(app, weeks="12", compare="1")
    assert twelve.comparable == 0 and not twelve.compared, "no console sends 24 weeks"
    boss = _operator(app)
    assert "no console covers this period" in boss.get("/admin/statistics/play?weeks=12&compare=1").text
    assert "+50%" in boss.get("/admin/statistics/play?compare=1").text


def test_nothing_played_before_is_no_percentage(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _send(_full(app), uses=BOTH, play=_play(11, 0, {QUEST: {1: 60}}, (0,)))
    assert _all(app, compare="1").change is None
    assert _operator(app).get("/admin/statistics/play?compare=1").status_code == 200


# -- who is in it ------------------------------------------------------------------------


def test_only_who_agreed_is_counted_and_only_who_may_be_seen_is_named(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _people(app, "tom", "mia", "ugo")
    play = _play(11, 0, {QUEST: {1: 60}}, (0,))
    _send(_full(app), uses=["view"], play=play)
    _send(_full(app, "tom"), uses=["statistics"], play=play)
    _send(_full(app, "mia"), uses=BOTH, play=play)
    ugo = _full(app, "ugo")  # seen by one app, and the time only counted by the other
    _send(ugo, SHELF, uses=["view"])
    _send(ugo, GUARD, uses=["statistics"], play=play)
    found = _all(app)
    assert (found.minutes, found.counted, found.unlisted) == (180, 3, 2)
    assert [c.unit.sheet.user for c in found.consoles] == ["mia"]
    page = _operator(app).get("/admin/statistics/play").text
    assert "mia ·" in page and not any(f"{name} ·" in page for name in ("lea", "tom", "ugo"))
    assert "2 more are counted but not shown" in page
    rows = listing(_records(app), read_view({}, TODAY), NOW).units
    assert {u.sheet.user: minutes(u, WEEKS) for u in rows} == {"mia": 60, "ugo": None}


def test_what_a_person_stops_leaves_the_figures_at_once(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _send(_full(app), uses=BOTH, play=_play(11, 0, {QUEST: {1: 60}}, (0,)))
    assert _all(app).minutes == 60
    where = "/account/telemetry"
    _post(_signed(app), f"{where}/stop", where, console=CONSOLE, homebrew=SHELF, section="play")
    found = _all(app)
    assert (found.minutes, found.counted, found.silent) == (0, 0, 1)
    assert "No console says what was played" in _operator(app).get("/admin/statistics/play").text


def test_the_filters_narrow_it_and_the_list_is_sorted_by_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _people(app, "tom", "mia")
    for name, model, count in (("lea", "switch", 60), ("tom", "switch-oled", 90)):
        play = _play(11, 0, {QUEST: {1: count}}, (0,))
        _send(_full(app, name), uses=BOTH, system={"model": model, "version": "23.0.1"}, play=play)
    _send(_full(app, "mia"), uses=BOTH)
    boss = _operator(app)
    boss.follow_redirects = True
    page = boss.get("/admin/statistics/play?weeks=1&field=model&op=eq&value=Switch").text
    assert "1 of 3 consoles" in page and "lea ·" in page and "tom ·" not in page and "1 did not say" in page
    assert "/admin/statistics/consoles?weeks=1&amp;filter=" in page, "the weeks and the filter follow to the list"
    assert "No console answers these filters." in boss.get("/admin/statistics/play?field=firmware&op=gt&value=99").text

    def order(way: str) -> list[str]:
        view = read_view({"sort": "played", "dir": way}, TODAY)
        found = listing(_records(app), view, NOW, played=lambda u: minutes(u, span(view, TODAY)))
        return [u.sheet.user for u in found.units]

    assert order("desc") == ["tom", "lea", "mia"] and order("asc") == ["lea", "tom", "mia"]
    page = boss.get("/admin/statistics/consoles?sort=played").text
    assert 'aria-sort="descending"' in page and "1\u00a0h 30\u00a0min" in page


def test_the_page(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    assert "No console is counted yet" in boss.get("/admin/statistics/play").text
    _send(_full(app, name="Bedroom <b>"), uses=BOTH, play=_play(11, 0, {QUEST: {1: 60}}, (0,)))
    chosen = f"week_from={week_of(WEEKS[-2])}&week_to={week_of(WEEKS[-1])}"
    for query in ("", "?weeks=1", "?weeks=12", "?compare=1", f"?{chosen}"):
        page = boss.get(f"/admin/statistics/play{query}").text
        assert "Bedroom &lt;b&gt;" in page and "<b>" not in page and "usual view" not in page, query
    assert "here is the usual view" in boss.get("/admin/statistics/play?weeks=nine").text
    assert may("manager", "GET", "/admin/statistics/play") and not may("observer", "GET", "/admin/statistics/play")
