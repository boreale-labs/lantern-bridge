# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The history of a console: who has one, what it says and does not say, how long it lasts, and what erases it."""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.models import RatingCap

from lantern_bridge.config import ConfigError, TelemetryPlan, load, parse_telemetry
from lantern_bridge.console_history import History, Row, read
from lantern_bridge.telemetry import Sheet
from test_account_pages import _bridge, _operator, _post, _signed
from test_telemetry import API, APPS, CONSOLE, GUARD, KART, PLAY, QUEST, SHELF, SYSTEM, _again, _full

START = datetime(2026, 10, 5, 9, 30, tzinfo=UTC)
BASE, UPDATE, ADDON = APPS


class Bridge:
    """A bridge whose telemetry is received on the days the test says."""

    def __init__(self, tmp_path: Path) -> None:
        self.app = _bridge(tmp_path)
        self.records = self.app.state.admin_pages.lantern.telemetry
        self.console = _full(self.app)
        self.at(0)

    def at(self, days: int) -> None:
        self.records.now = lambda: START + timedelta(days=days)

    def send(
        self, days: int, sender: str = SHELF, *, console: TestClient | None = None, kept: int | None = 365, **parts: Any
    ) -> None:
        self.at(days)
        document = {
            "schema": 1,
            "consent": "Zk3vQ0s1T9bXhR7mWc2LpA",
            "uses": ["view", "history"],
            "history_days": kept,
            "refused": [],
            "app": {"name": "ExampleShelf" if sender == SHELF else "ExampleGuard", "version": "2.7.0"},
            **parts,
        }
        document = {k: v for k, v in document.items() if v != "-"}
        answer = (console or self.console).put(f"{API}/{CONSOLE}/{sender}?platform=switch", json=document)
        assert answer.status_code in (200, 201), answer.text

    def history(self, **more: Any) -> History:
        found = read(self.records, self.app.state.runtime.projection, self.records.entries("lea"), **more)
        assert found is not None
        return found

    def rows(self) -> list[tuple[Any, ...]]:
        return [_said(r) for r in self.history().rows]


def _said(r: Row) -> tuple[Any, ...]:
    if r.kind in ("first", "known"):
        return r.day[5:], r.kind, r.name, r.system, r.games, r.homebrew
    return r.day[5:], r.kind, r.name, r.before.text if r.before else None, r.after.text if r.after else None


@pytest.fixture
def bridge(tmp_path: Path) -> Bridge:
    return Bridge(tmp_path)


def _system(version: str, custom: str = "1.12.0") -> dict[str, Any]:
    return {**SYSTEM, "version": version, "custom": {"name": "atmosphere", "version": custom}}


# -- the settings ----------------------------------------------------------------------


def _where(bridge: Bridge) -> str:
    """The page of the console, as the lists give it."""
    return Sheet(bridge.records.entries("lea")).page


@pytest.mark.parametrize("raw", [{"history": 1}, {"history_days": 89}, {"history_days": 731}, {"history_days": True}])
def test_a_duration_out_of_bounds_is_refused(raw: dict[str, Any]) -> None:
    with pytest.raises(ConfigError):
        parse_telemetry(raw)


def test_a_file_that_says_nothing_of_it_keeps_twelve_months() -> None:
    assert (parse_telemetry({"days": 90}).history, parse_telemetry({"days": 90}).history_days) == (True, 365)
    assert parse_telemetry({"history": False, "history_days": 0}).table()["history_days"] == 0


@pytest.mark.parametrize(
    ("plan", "uses", "days"),
    [
        (TelemetryPlan(), ["view", "statistics", "messages", "rankings", "downloads", "history"], 365),
        (
            TelemetryPlan(history_days=0),
            ["view", "statistics", "messages", "rankings", "downloads", "history"],
            None,
        ),  # absent is without an end (L-5.10-35)
        (TelemetryPlan(history=False), ["view", "statistics", "messages", "rankings", "downloads"], None),
        (TelemetryPlan(enabled=False), None, None),
    ],
)
def test_the_apps_are_told_what_is_offered(tmp_path: Path, plan: TelemetryPlan, uses: Any, days: Any) -> None:
    _bridge(tmp_path)
    said = _full(_again(tmp_path, plan)).get("/.well-known/lantern").json()
    assert said.get("telemetry", {}).get("uses") == uses and said["limits"].get("telemetry_history_days") == days


def test_the_page_writes_the_duration(tmp_path: Path) -> None:
    boss = _operator(_bridge(tmp_path))
    form = {"name": "Test shelf", "telemetry": "on", "telemetry_system": "on", "telemetry_days": "90"}
    page = boss.get("/admin/config/telemetry").text
    assert 'name="telemetry_history" checked' in page and '<option value="365" selected>' in page
    path = tmp_path / "state" / "config.toml"
    form |= {"telemetry_history": "on", "telemetry_history_days": "0"}
    _post(boss, "/admin/config/telemetry", "/admin/config/telemetry", **form)
    assert (load(path).telemetry.history, load(path).telemetry.history_days) == (True, 0)
    assert '<option value="0" selected>' in boss.get("/admin/config/telemetry").text
    del form["telemetry_history"]
    _post(boss, "/admin/config/telemetry", "/admin/config/telemetry", **form)
    assert load(path).telemetry.history is False


# -- what it says ------------------------------------------------------------------------


def test_it_says_what_changed_and_when_the_server_learned_of_it(bridge: Bridge) -> None:
    bridge.send(0, system=_system("23.0.1"), apps=APPS[:2], homebrew=[{"name": "Pocket Radio", "version": "0.6.0"}])
    app = {"name": "ExampleShelf", "version": "2.8.0"}
    newer = {**UPDATE, "version_code": 131072, "version_name": "1.2.0"}
    kart = {"title_id": KART, "app_id": KART, "type": "base", "version_code": 0}
    bridge.send(3, system=_system("23.2.0"), apps=[BASE, newer, ADDON, kart], homebrew=[])
    bridge.send(4, system=_system("23.2.0"), apps=[BASE, newer, ADDON, kart], homebrew=[])  # nothing changed
    bridge.send(9, system=_system("23.2.0", "1.12.1"), apps=[BASE, ADDON], homebrew=[], app=app)
    assert bridge.rows()[::-1] == [
        ("10-05", "first", "ExampleShelf", "23.0.1", 1, 1),
        ("10-08", "changed", "Firmware", "23.0.1", "23.2.0"),
        ("10-08", "removed", "Pocket Radio", "0.6.0", None),
        ("10-08", "changed", QUEST, "1.1.0", "1.2.0"),
        ("10-08", "added", KART, None, "v0"),
        ("10-14", "changed", "ExampleShelf", "2.7.0", "2.8.0"),
        ("10-14", "changed", "Atmosphère", "1.12.0", "1.12.1"),
        ("10-14", "changed", QUEST, "1.2.0", "v0"),  # its update alone was removed
        ("10-14", "removed", KART, "v0", None),
    ]
    page = _operator(bridge.app).get(f"{_where(bridge)}&history=all").text
    assert "2026-10-08" in page and "23.2.0" in page and "First state" in page and "Kept for 12 months" in page


def test_a_part_not_known_any_more_is_neither_removed_nor_installed(bridge: Bridge) -> None:
    bridge.send(0, apps=APPS)
    bridge.send(2, apps="-")
    bridge.send(5, apps=APPS, homebrew=[{"name": "Pocket Radio", "version": "0.6.0"}])
    assert bridge.rows()[::-1] == [
        ("10-05", "first", "ExampleShelf", None, 1, None),
        ("10-07", "unknown", "apps", None, None),
        ("10-10", "known", "ExampleShelf", None, 1, 1),
    ]


def test_two_apps_of_a_console_do_not_say_the_same_thing_twice(bridge: Bridge) -> None:
    guard = _full(bridge.app, name="Living room, guard")
    bridge.send(0, system=_system("23.0.1"), apps=APPS)
    bridge.send(1, GUARD, console=guard, system=_system("23.0.1"))
    bridge.send(3, system=_system("23.2.0"), apps=APPS)
    bridge.send(4, GUARD, console=guard, system=_system("23.2.0"))
    bridge.send(6, system="-", apps=APPS)  # the other one still says it
    assert bridge.rows()[::-1] == [
        ("10-05", "first", "ExampleShelf", "23.0.1", 1, None),
        ("10-06", "first", "ExampleGuard", None, None, None),
        ("10-08", "changed", "Firmware", "23.0.1", "23.2.0"),
    ]


def test_an_app_that_lists_itself_by_its_name_is_said_once(bridge: Bridge) -> None:
    for day, version in ((0, "2.7.0"), (2, "2.8.0")):
        named = {"name": "ExampleShelf", "version": version}
        bridge.send(day, app=named, homebrew=[{**named, "source": "manual"}])
    assert bridge.rows()[0] == ("10-07", "changed", "ExampleShelf", "2.7.0", "2.8.0") and len(bridge.rows()) == 2


def test_a_silence_is_said(bridge: Bridge) -> None:
    bridge.send(0, system=_system("23.0.1"))
    bridge.send(30, system=_system("23.0.1"))  # 30 days are not a silence yet
    bridge.send(65, system=_system("23.2.0"))
    rows = bridge.history().rows
    assert [(r.day, r.kind, r.since) for r in rows[:2]] == [
        ("2026-12-09", "changed", ""),
        ("2026-12-09", "silent", "2026-11-04"),
    ]
    assert len(rows) == 3 and bridge.history(today=(START + timedelta(days=95)).date()).silent is None
    assert bridge.history(today=(START + timedelta(days=96)).date()).silent == "2026-12-09"
    (entry,) = bridge.records.entries("lea")
    kept = bridge.records.store.history(entry.key).to_json()
    assert entry.history_size == len(json.dumps(kept, ensure_ascii=False, separators=(",", ":")).encode())


def test_once_its_beginning_is_too_old_the_rest_still_reads_right(bridge: Bridge) -> None:
    kart = {"title_id": KART, "app_id": KART, "type": "base", "version_code": 0}
    bridge.send(0, system=_system("23.0.1"), apps=APPS[:2], kept=90)
    bridge.send(60, system=_system("23.2.0"), apps=APPS[:2], kept=90)
    bridge.send(80, system=_system("23.2.0"), apps=[*APPS[:2], kart], kept=90)
    bridge.send(100, system=_system("23.2.0"), apps=[BASE, kart], kept=90)
    assert [r for r in bridge.rows() if r[1] != "silent"][::-1] == [
        ("12-04", "changed", "Firmware", "23.0.1", "23.2.0"),
        ("12-24", "added", KART, None, "v0"),
        ("01-13", "changed", QUEST, "1.1.0", "v0"),
    ]
    assert bridge.history().since == "2026-10-15" and bridge.history().days == 90


def test_the_weeks_outlive_the_twelve_of_a_document_and_a_gap_is_not_zero(bridge: Bridge) -> None:
    bridge.send(0, play=PLAY)
    later = {"first_week": "2027-W02", "last_week": "2027-W03", "partial": ["2027-W03"], "titles": []}
    bridge.send(20, play=later)
    weeks = [(w.monday, w.minutes, w.games) for w in bridge.history().weeks]
    assert weeks[0] == ("2027-01-11", 0, ())
    assert weeks[1:4] == [(monday, None, ()) for monday in ("2027-01-04", "2026-12-28", "2026-12-21")]
    assert weeks[4:6] == [("2026-12-14", 340, ((QUEST, 340),)), ("2026-12-07", 30, ((KART, 30),))]
    assert weeks[-1] == ("2026-11-16", 1000, ((QUEST, 1000),)) and len(weeks) == 9


# -- who has one, and what erases it --------------------------------------------------------


def test_without_the_choice_there_is_none(bridge: Bridge) -> None:
    bridge.send(0, system=SYSTEM)
    assert "History" in _operator(bridge.app).get(_where(bridge)).text
    bridge.send(1, system=SYSTEM, uses=["view"], history_days="-")  # the choice was taken back on the console
    assert read(bridge.records, bridge.app.state.runtime.projection, bridge.records.entries("lea")) is None
    assert 'id="history"' not in _operator(bridge.app).get(_where(bridge)).text
    assert "No history of this console is kept" in _signed(bridge.app).get("/account/telemetry").text


def test_a_person_reads_it_and_stops_it_alone(bridge: Bridge) -> None:
    bridge.send(0, system=_system("23.0.1"))
    bridge.send(2, system=_system("23.2.0"))
    browser, where = _signed(bridge.app), "/account/telemetry"
    page = browser.get(where).text
    assert "2026-10-07" in page and "First state" in page and 'value="history"' in page
    done = _post(browser, f"{where}/stop", where, console=CONSOLE, homebrew=SHELF, section="history")
    assert done.headers["location"] == f"{where}?m=telemetry_stopped"
    (entry,) = bridge.records.entries("lea")
    assert entry.since is None and entry.sections == ("system",) and entry.stopped == ("history",)
    bridge.send(3, system=_system("23.4.0"))  # a console that has not heard yet does not start it again
    assert "2026-10" not in browser.get(where).text.split("See what was sent")[1]


def test_the_copy_of_an_account_holds_it_without_what_the_age_limit_hides(bridge: Bridge) -> None:
    bridge.send(0, system=_system("23.0.1"), apps=APPS, play=PLAY)
    browser = _signed(bridge.app)

    def copy() -> Any:
        found = zipfile.ZipFile(io.BytesIO(browser.get("/account/export").content))
        return json.loads(found.read("account.json"))["telemetry"][0]["history"]

    held = copy()
    assert (held["since"], held["days"]) == ("2026-10-05", 365)
    assert held["changes"][0]["part"] == "app" and held["play"]["2026-W51"] == {QUEST: 340}
    bridge.app.state.accounts.update_user("lea", rating_cap=RatingCap(age=12, unrated="hide"))
    assert QUEST not in json.dumps(copy()) and copy()["play"]["2026-W51"] == {}
    assert (
        QUEST not in browser.get("/account/telemetry").text and QUEST in _operator(bridge.app).get(_where(bridge)).text
    )


def test_a_shorter_duration_erases_at_once_and_a_longer_one_waits_for_the_person(bridge: Bridge) -> None:
    bridge.send(0, system=_system("23.0.1"))
    bridge.send(150, system=_system("23.2.0"))
    settings = bridge.records.settings
    for days, since, kept in ((90, "2026-12-04", 90), (None, "2026-12-04", 365)):
        bridge.records.settings = type(settings)(uses=settings.uses, history_days=days)
        assert (bridge.history().since, bridge.history().days) == (since, kept)
        assert [r.kind for r in bridge.history().rows] == ["changed", "silent"]  # its first state is gone


def test_without_an_end_a_silent_console_stays(tmp_path: Path) -> None:
    _bridge(tmp_path)
    bridge = Bridge.__new__(Bridge)
    bridge.app = _again(tmp_path, TelemetryPlan(history_days=0))
    bridge.records, bridge.console = bridge.app.state.admin_pages.lantern.telemetry, _full(bridge.app)
    bridge.send(0, system=_system("23.0.1"), kept=None)
    bridge.at(900)
    bridge.app.state.runtime.cycle()
    assert bridge.history().days is None and bridge.history().since == "2026-10-05"
    page = _operator(bridge.app).get(_where(bridge)).text
    assert "Kept without an end" in page and "days pass without news" not in page
    assert "until you stop it" in _signed(bridge.app).get("/account/telemetry").text


def test_turned_off_every_history_is_erased(tmp_path: Path) -> None:
    Bridge(tmp_path).send(0, system=_system("23.0.1"))
    for plan in (TelemetryPlan(history=False), TelemetryPlan()):
        app = _again(tmp_path, plan)
        records = app.state.admin_pages.lantern.telemetry
        records.now = lambda: START + timedelta(days=1)
        (entry,) = records.entries("lea")
        assert entry.since is None and entry.sections == ("system",)


def test_a_long_history_is_cut_until_all_of_it_is_asked_for(bridge: Bridge) -> None:
    for day in range(60):
        bridge.send(day, system=_system(f"23.0.{day}"))
    boss = _operator(bridge.app)
    page = boss.get(_where(bridge)).text
    assert "First state" not in page and "history=all" in page
    whole = boss.get(f"{_where(bridge)}&history=all").text
    assert "First state" in whole and "?history=all" not in whole
