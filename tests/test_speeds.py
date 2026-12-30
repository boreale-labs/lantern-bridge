# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""How fast the consoles say they download, and what is concluded from it: for their person, and for the operator."""

from __future__ import annotations

import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.models import TelemetryTransferGroup as Group
from lantern.models import TelemetryTransfers as Section
from lantern.telemetry import week_of

from lantern_bridge import speeds
from lantern_bridge.admin import presets
from lantern_bridge.config import TelemetryPlan
from lantern_bridge.fleet import Counts
from lantern_bridge.network import _PUT, DAY, Span
from lantern_bridge.speeds import ADVICE, FINDINGS, SIDES, Speed, Told, add_up, often_full, read
from lantern_bridge.traffic import Client
from test_account_pages import _bridge, _browser, _console, _operator, _pair, _post, _signed
from test_admin import PASSWORD, _colleague

API = "/api/lantern/v1/telemetry"
SHELF = "org.example.shelf"
MB = 1_000_000


def _group(count: int = 9, rate: int = 3 * MB, link: str | None = "wifi", **more: Any) -> Group:
    slowed = more.pop("slowed", {"network": count})
    return Group(link=link, storage=more.pop("storage", "card"), downloads=count, rate=rate, slowed_by=slowed, **more)


def _speed(*groups: Group, model: str | None = None) -> Speed:
    return read(Section(first_week="2026-W49", last_week="2026-W52", groups=list(groups)), model)


@pytest.mark.parametrize(
    ("group", "model", "key"),
    [
        (_group(), None, "wifi"),
        (_group(bars=1), None, "signal"),
        (_group(bars=3), None, "wifi"),
        (_group(rate=8 * MB), "switch-oled", "usual"),
        (_group(rate=8 * MB), "switch-2", "wifi"),
        (_group(rate=25 * MB), "switch-2", "usual"),
        (_group(rate=11 * MB, link="wired"), None, "hundred"),
        (_group(rate=15 * MB, link="wired"), None, "wired"),
        (_group(rate=35 * MB, link="wired"), None, "usual_wired"),
        (_group(link=None), None, "network"),
        (_group(slowed={"storage": 8}), None, "card"),
        (_group(slowed={"storage": 8}, storage="internal"), None, "internal"),
        (_group(slowed={"storage": 8}, storage=None), None, "storage"),
        (_group(slowed={"processing": 5, "network": 2}), None, "processing"),
        (_group(slowed={"limited": 9}), None, "limited"),
        (_group(slowed={"busy": 4, "cold": 4}), None, "nothing"),  # none has most of them
        (_group(slowed={}), None, "nothing"),
        (_group(count=2), None, "early"),  # two downloads say nothing
    ],
)
def test_what_slows_a_console_is_said_in_one_word(group: Group, model: str | None, key: str) -> None:
    speed = _speed(group, model=model)
    assert speed.key == key and speed.finding == FINDINGS[key]
    assert speed.says is (key != "early")


def test_no_download_is_not_a_slow_one() -> None:
    speed = _speed()
    assert (speed.key, speed.downloads, speed.advice, speed.says) == ("none", 0, None, False)


def test_the_groups_of_a_console_are_added_up() -> None:
    speed = _speed(_group(2, 9 * MB, "wired", slowed={"storage": 2}), _group(4, slowed={"storage": 3}))
    assert (speed.key, speed.downloads, speed.main.downloads) == ("card", 6, 4)
    assert _speed(_group(2, slowed={"storage": 2}), _group(2, bars=1, link="wifi")).key == "nothing"


def test_a_switch_2_is_not_told_to_take_a_cable_nor_another_card() -> None:
    assert _speed(_group(rate=25 * MB), model="switch-2").advice is None
    assert _speed(_group(rate=8 * MB)).advice == ADVICE["usual"]


def test_every_word_has_its_text() -> None:
    assert set(ADVICE) <= set(FINDINGS)
    assert set(SIDES.values()) == {"console", "place", "way", "bridge"}


def test_a_console_silent_for_weeks_says_nothing_of_now() -> None:
    speed = _speed(_group())
    monday = speed.last
    assert monday is not None
    assert (
        speed.fresh(monday)
        and speed.fresh(monday + timedelta(days=27))
        and not speed.fresh(monday + timedelta(days=28))
    )


# -- all of them ----------------------------------------------------------------------------------------


SLOW, FINE = _speed(_group()), _speed(_group(rate=9 * MB))
CARD, FEW = _speed(_group(slowed={"storage": 9})), _speed(_group(2))
LIMITED = _speed(_group(slowed={"limited": 9}))


def _causes(told: list[Told], *, line_full: bool = False) -> tuple[str, dict[tuple[str, str], int]]:
    fleet = add_up(told, line_full=line_full)
    return fleet.verdict, {(c.key, c.place): c.count for c in fleet.causes}


def test_nothing_is_concluded_from_two_consoles_nor_from_short_lists() -> None:
    fleet = add_up([Told(CARD), Told(CARD), Told(FEW), Told(FEW)], line_full=False)
    assert (fleet.sharing, fleet.judged, fleet.verdict, fleet.enough) == (4, 2, "few", False)
    assert not fleet.speeds  # a figure of two consoles is that of somebody
    assert add_up([], line_full=True).verdict == "few"


def test_the_side_is_said_when_most_of_what_is_slow_is_there() -> None:
    assert _causes([Told(CARD)] * 3 + [Told(LIMITED)])[0] == "console"
    assert _causes([Told(LIMITED)] * 3 + [Told(CARD)])[0] == "bridge"
    assert _causes([Told(LIMITED)] * 2 + [Told(CARD)] * 2)[0] == "mixed"
    assert _causes([Told(FINE)] * 4 + [Told(CARD)] * 2)[0] == "fine"


def test_a_place_is_to_blame_once_most_consoles_there_wait() -> None:
    club = [Told(SLOW, "Club")] * 3
    assert _causes(club) == ("place", {("place", "Club"): 3})
    assert add_up(club, line_full=False).place == "Club"
    assert _causes([Told(SLOW, "Club")] * 2 + [Told(SLOW)]) == ("way", {("way", ""): 3})  # two are not a crowd
    # One among others that do well: it is its own Wi-Fi
    assert _causes([Told(SLOW, "Club"), *[Told(FINE, "Club")] * 3])[1] == {("own", ""): 1}


def test_the_line_of_the_bridge_explains_what_every_place_has() -> None:
    club, home = [Told(SLOW, "Club")] * 3, [Told(SLOW, "Home")] * 3
    assert _causes([*club, *home], line_full=True) == ("bridge", {("line", ""): 6})
    # Another place does well over the same line: it is not the line
    assert _causes([*club, *[Told(FINE, "Home")] * 3], line_full=True)[1] == {("place", "Club"): 3}
    assert often_full({"line": 3, "consoles": 7, "quiet": 900}) and not often_full({"line": 1, "fine": 9})
    assert not often_full({"quiet": 5})


def test_a_name_is_only_given_for_who_agreed_to_be_seen() -> None:
    seen = [Told(CARD, "", f"Console {n}", f"/admin/devices/{n}") for n in range(7)]
    (cause,) = add_up([*seen, Told(CARD)], line_full=False).causes
    assert (cause.count, len(cause.named), cause.others) == (8, speeds.NAMED, 3)
    (cause,) = add_up([Told(CARD)] * 3, line_full=False).causes
    assert (cause.named, cause.others) == ((), 3)


def test_the_usual_speeds_are_those_of_three_consoles_or_more() -> None:
    told = [Told(_speed(_group(rate=n * MB, slowed={})), "Club" if n < 4 else "") for n in (1, 2, 3, 9)]
    told.append(Told(_speed(_group(rate=30 * MB, link="wired", slowed={}))))
    found = add_up(told, line_full=False).speeds
    assert [(m.what, m.name, m.consoles, m.rate) for m in found] == [
        ("wifi", "", 4, 2 * MB),
        ("place", "Club", 3, 2 * MB),
    ]


# -- the pages ------------------------------------------------------------------------------------------


def _send(app: Any, console: TestClient, number: int, group: dict[str, Any] | None, **more: Any) -> None:
    today = datetime.now(UTC).date()
    groups = (
        [{"link": "wifi", "storage": "card", "downloads": 9, "rate": 3 * MB, "slowed_by": {}} | group] if group else []
    )
    document: dict[str, Any] = {
        "schema": 1,
        "consent": "Zk3vQ0s1T9bXhR7mWc2LpA",
        "uses": ["view", "statistics"],
        "refused": [],
        "app": {"name": "ExampleShelf", "version": "2.7.0"},
        "transfers": {"first_week": week_of(today - timedelta(weeks=3)), "last_week": week_of(today), "groups": groups},
        **more,
    }
    if document["transfers"] is None:
        del document["transfers"]
    reply = console.put(f"{API}/console-of-the-tests-{number:03d}/{SHELF}?platform=switch", json=document)
    assert reply.status_code < 300, reply.text


def _pair_some(app: Any, count: int) -> list[TestClient]:
    return [_console(app, _pair(app, "lea", f"Switch {n}", presets.PRESETS["full"])) for n in range(count)]


def _page(boss: TestClient) -> str:
    return str(boss.get("/admin/activity/network?fragment=1").text)


def test_the_bridge_asks_for_it_unless_told_otherwise(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    (console,) = _pair_some(app, 1)
    assert "transfers" in console.get("/.well-known/lantern").json()["telemetry"]["sections"]
    other = tmp_path / "other"
    other.mkdir()
    app = _bridge(other, telemetry=TelemetryPlan(sections=("system", "play")))
    boss = _operator(app)
    page = _page(boss)
    assert "Ask for the download speed" in page and 'href="/admin/config/telemetry#f-telemetry_sections"' in page
    assert 'name="telemetry_transfers"' in boss.get("/admin/config/telemetry").text


def test_its_person_reads_what_the_console_said_and_erases_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, (console,) = _operator(app), _pair_some(app, 1)
    _send(app, console, 0, {"bars": 1, "slowed_by": {"network": 8}})
    person = _signed(app, "lea")
    page = person.get("/account/telemetry").text
    assert FINDINGS["signal"] in page and ADVICE["signal"] in page and "Wi-Fi, signal 1 of 3" in page
    (device,) = app.state.accounts.devices("lea")
    assert FINDINGS["signal"] in boss.get(f"/admin/devices/{device.id}").text
    assert "1 console out of 1 shares its speeds with you." in _page(boss)
    fields = {"console": "console-of-the-tests-000", "homebrew": SHELF, "section": "transfers"}
    assert _post(person, "/account/telemetry/stop", "/account/telemetry", **fields).status_code == 303
    assert FINDINGS["signal"] not in person.get("/account/telemetry").text
    assert FINDINGS["signal"] not in boss.get(f"/admin/devices/{device.id}").text
    assert "No console has shared its speeds yet." in _page(boss)  # at once, whatever the page keeps


def test_the_operator_reads_whose_side_it_is_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _bridge(tmp_path)
    boss, consoles = _operator(app), _pair_some(app, 5)
    for n, console in enumerate(consoles[:2]):
        _send(app, console, n, {"slowed_by": {"storage": 9}})
    page = _page(boss)
    assert "Too few answers to conclude" in page and "2 consoles out of 5 share their speeds with you." in page
    assert "Writing to the SD card" not in page
    _send(app, consoles[2], 2, {"slowed_by": {"storage": 9}}, uses=["statistics"])
    _send(app, consoles[3], 3, None, uses=["view"])  # not to be counted
    monkeypatch.setattr(speeds, "KEPT", 0.0)
    page = _page(boss)
    assert "Mostly slowed by the consoles themselves" in page and "Writing to the SD card" in page
    assert ">Switch 0 (" in page and ">Switch 2 (" not in page.split('id="told"')[1].split('id="past"')[0]
    assert "and 1 other" in page and "refus" not in page.split('id="told"')[1].split('id="past"')[0]


def test_an_observer_does_not_see_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, (console,) = _operator(app), _pair_some(app, 1)
    _send(app, console, 0, {})
    assert 'id="told"' in _page(boss)
    _colleague(app, "watcher", "observer", PASSWORD)
    watcher = _browser(app, "http://bridge.lan", "192.168.1.9")
    assert watcher.post("/admin/login", data={"name": "watcher", "password": PASSWORD}).status_code == 303
    page = watcher.get("/admin/activity/network?fragment=1")
    assert page.status_code == 200 and 'id="told"' not in page.text


def test_the_place_is_where_the_console_was_last_seen_and_the_line_is_the_bridge_s(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _bridge(tmp_path, networks={"192.0.2.0/24": "Club"})
    boss, consoles = _operator(app), _pair_some(app, 3)
    for n, console in enumerate(consoles):
        _send(app, console, n, {"slowed_by": {"network": 9}})
    for device in app.state.accounts.devices("lea"):
        key = f"device:{device.id}"
        app.state.runtime.traffic.clients[key] = Client(key, "192.0.2.7", "", 0.0, time.time())
    assert "Mostly slowed by the network of Club" in _page(boss)
    day = int(time.time() // DAY - 1) * DAY
    app.state.runtime.network._write((_PUT, [(DAY, day, "all", "", *Span(states={"line": 9, "fine": 9}).row())]))
    monkeypatch.setattr(speeds, "KEPT", 0.0)
    page = _page(boss)
    assert "Mostly slowed by this bridge" in page and "Your connection, often full" in page


# -- week by week --------------------------------------------------------------------------------------


def test_what_is_kept_of_a_week_names_no_place_and_needs_three_consoles() -> None:
    assert speeds.counted(add_up([Told(CARD), Told(CARD), Told(FEW)], line_full=False)) == {}
    told = [Told(SLOW, "Club", "Switch (lea)", "/admin/devices/1")] * 3 + [Told(SLOW, "Den")] * 3 + [Told(FINE)]
    assert speeds.counted(add_up(told, line_full=False)) == {"place": 6, "fine": 1}


def test_a_week_without_enough_answers_is_a_gap(tmp_path: Path) -> None:
    path, monday = tmp_path / "statistics.sqlite3", speeds.this_week()
    counts = Counts(path)

    def ago(weeks: int) -> date:
        return monday - timedelta(weeks=weeks)

    counts.write_slowed(ago(3), {"card": 3})
    assert speeds.weeks(counts) == []  # one week is no evolution
    counts.write_slowed(monday, {"place": 2, "card": 1, "a word to come": 2})
    counts.write_slowed(monday, {"place": 4, "card": 1, "a word to come": 2})  # counted again: in place of the first
    first, *gap, last = speeds.weeks(counts)
    assert (first.monday, first.sides, first.main) == (ago(3), {"console": 3}, ("card", 3))
    assert [week.consoles for week in gap] == [0, 0] and gap[0].main is None
    assert last.consoles == 7 and last.sides == {"place": 4, "console": 1, "fine": 2} and last.main == ("place", 4)
    counts.write_slowed(monday, {})  # somebody stopped, and too few are left
    assert monday not in counts.slowed(ago(9))
    counts.write_slowed(ago(-60), {"card": 3})
    assert date(2000, 1, 1) < min(counts.slowed(date(2000, 1, 1))) and len(counts.slowed(date(2000, 1, 1))) == 1
    counts.close()


def test_the_operator_reads_how_it_went_week_by_week(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, consoles = _operator(app), _pair_some(app, 3)
    for n, console in enumerate(consoles):
        _send(app, console, n, {"slowed_by": {"storage": 9}})
    counts, monday = app.state.runtime.counts, speeds.this_week()
    assert "Week by week" not in _page(boss)
    counts.write_slowed(monday - timedelta(weeks=2), {"place": 4, "fine": 1})
    for tidy in app.state.runtime.tidy:
        tidy()
    assert counts.slowed(monday) == {monday: {"card": 3}}
    page = _page(boss)
    assert "Week by week" in page and "The network of their place" in page and "too few answers" in page
    for n, console in enumerate(consoles):  # what is counted stays when they stop, as their page says
        assert console.delete(f"{API}/console-of-the-tests-{n:03d}/{SHELF}").status_code == 204
    assert counts.slowed(monday) == {monday: {"card": 3}}


def test_nothing_is_counted_by_week_when_it_is_not_asked_for(tmp_path: Path) -> None:
    app = _bridge(tmp_path, telemetry=TelemetryPlan(sections=("system",)))
    app.state.runtime.counts.write_slowed = lambda *_: pytest.fail("counted")
    for tidy in app.state.runtime.tidy:
        tidy()
