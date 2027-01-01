# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The maintenance: the consoles wait and nothing else does, it ends by itself, and a restart changes nothing of it."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import math
import os
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient

from lantern_bridge import maintenance, service_status
from lantern_bridge.__main__ import main
from lantern_bridge.admin import presets
from lantern_bridge.alerts import HOLD
from lantern_bridge.api import BASE
from lantern_bridge.api.rights import BRIDGE_RIGHTS, MEMBER_RIGHTS, TEMPLATES
from lantern_bridge.app import make_app
from lantern_bridge.config import ApiPlan, load, save
from lantern_bridge.history import Event, History
from lantern_bridge.maintenance import (
    FILE,
    LONGEST,
    MARGIN,
    WIDEST,
    Keeper,
    MaintenanceError,
    MaintenanceOff,
    spread,
)
from lantern_bridge.metrics import render
from lantern_bridge.notify import Notifier
from test_account_pages import _bridge, _console, _operator, _pair, _signed
from test_alerts import TOM, Bench
from test_api_reading import _bearer, _client, _member
from test_api_writing import _do, _journal
from test_problems import NAS

T = 1_800_000_000.0
HOUR = 3600.0
FULL = presets.PRESETS["full"]
LIBRARY = "/api/lantern/v1/apps"


class Clock:
    def __init__(self, now: float = T) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class Bridge:
    """A keeper on a clock of its own, with what it writes in the journal and what the consoles are told."""

    def __init__(self, folder: Path, now: float = T) -> None:
        self.clock = Clock(now)
        self.keeper = Keeper(folder, clock=self.clock)
        self.lines: list[tuple[str, str, str]] = []
        self.heard: list[tuple[bool, int]] = []
        self.keeper.tell = lambda kind, subject="", detail="", *, actor="": self.lines.append((kind, detail, actor))
        self.keeper.door.listen(self.hears)
        self.keeper.turn()

    def hears(self, active: bool, over: int) -> None:
        self.heard.append((active, over))

    def at(self, now: float) -> Keeper:
        self.clock.now = now
        self.keeper.turn()
        return self.keeper

    @property
    def kinds(self) -> list[str]:
        return [kind.removeprefix("maintenance_") for kind, *_ in self.lines]


# -- when it begins and ends ---------------------------------------------------------------------------------


def test_one_planned_begins_and_ends_at_its_hours_each_said_once(tmp_path: Path) -> None:
    bridge = Bridge(tmp_path)
    keeper = bridge.keeper
    keeper.plan(T + HOUR, T + 2 * HOUR, text="A larger disk.", by="boss")
    assert not keeper.active and bridge.lines == [("maintenance_planned", "for 2027-01-15 09:00 UTC", "boss")]
    assert not bridge.at(T + HOUR - 1).active
    for later in (0, 2, 4, 600):
        assert bridge.at(T + HOUR + later).active and keeper.door.active
    assert keeper.door.document() is not None
    assert not bridge.at(T + 2 * HOUR).active and not keeper.door.active and keeper.window is None
    bridge.at(T + 2 * HOUR + 2)
    assert bridge.kinds == ["planned", "started", "ended"] and bridge.lines[-1] == ("maintenance_ended", "", "")
    assert [active for active, _ in bridge.heard] == [False, True, False]


def test_a_restart_neither_ends_it_nor_makes_it_longer(tmp_path: Path) -> None:
    first = Bridge(tmp_path)
    first.keeper.plan(lasts=HOUR, text={"en": "Back soon.", "fr": "Retour bientôt."}, grace=60)
    first.keeper.close()
    again = Bridge(tmp_path, T + HOUR / 2)
    window = again.keeper.window
    assert again.keeper.active and window is not None and window.over == T + HOUR and window.grace == 60
    assert window.text == {"en": "Back soon.", "fr": "Retour bientôt."} and again.lines == []
    again.keeper.close()
    late = Bridge(tmp_path, T + 5 * HOUR)  # stopped when its hour came
    assert not late.keeper.active and late.kinds == ["ended"]
    assert late.keeper.covers(T + 1) and not late.keeper.covers(T + HOUR + 1)


def test_one_whose_hours_passed_while_the_bridge_was_stopped_never_took_place(tmp_path: Path) -> None:
    first = Bridge(tmp_path)
    first.keeper.plan(T + HOUR, T + 2 * HOUR)
    first.keeper.close()
    late = Bridge(tmp_path, T + 9 * HOUR)
    assert late.keeper.window is None and late.lines == [] and not late.keeper.covers(T + HOUR + 1)


def test_without_an_end_it_lasts_a_day(tmp_path: Path) -> None:
    bridge = Bridge(tmp_path)
    assert bridge.keeper.plan().over == T + LONGEST
    said = bridge.keeper.door.document()
    assert said is not None and "end" not in said
    assert bridge.at(T + LONGEST - 1).active and not bridge.at(T + LONGEST).active


def test_one_that_does_not_resume_goes_on_past_its_end_and_never_opens_in_between(tmp_path: Path) -> None:
    bridge = Bridge(tmp_path)
    keeper = bridge.keeper
    keeper.plan(end=T + HOUR, resume=False)
    said = keeper.door.document()
    assert said is not None and "end" in said
    for second in range(-20, 20):
        assert bridge.at(T + HOUR + second).door.active, second
    said = keeper.door.document()
    assert said is not None and "end" not in said  # an end that is past is never sent
    assert all(active for active, _ in bridge.heard)
    assert bridge.at(T + HOUR + LONGEST - 1).active and not bridge.at(T + HOUR + LONGEST).active
    assert bridge.kinds == ["started", "ended"]


def test_it_is_changed_ended_or_called_off_by_somebody(tmp_path: Path) -> None:
    bridge = Bridge(tmp_path)
    keeper = bridge.keeper
    keeper.plan(T + HOUR, by="boss")
    keeper.plan(T + 2 * HOUR, by="tom")
    keeper.plan(T + 2 * HOUR, by="tom")  # the same again: nothing
    assert keeper.stop("boss") is not None and keeper.stop("boss") is None
    assert bridge.kinds == ["planned", "changed", "cancelled"] and [who for *_, who in bridge.lines][1] == "tom"
    keeper.plan(lasts=HOUR, by="boss")
    bridge.at(T + 1800)
    longer = keeper.plan(lasts=HOUR, by="tom")  # from now, since it is under way
    assert longer.start == T and longer.end == T + 1800 + HOUR
    assert keeper.stop("tom") is not None and not keeper.door.active and not keeper.active
    assert bridge.kinds[3:] == ["started", "changed", "ended"]


@pytest.mark.parametrize(
    ("asked", "why"),
    [
        ({"start": T - HOUR}, "past"),
        ({"start": T + 400 * 86400}, "a year"),
        ({"end": T - 1}, "still to come"),
        ({"start": T + HOUR, "end": T + HOUR}, "after the start"),
        ({"end": T + WIDEST + 1}, "seven days"),
        ({"grace": -1}, "24 hours"),
        ({"text": "é" * 257}, "512 bytes"),
        ({"text": "bell \x07"}, "control"),
        ({"text": {"pl": "Zaraz"}}, "no language"),
    ],
)
def test_what_cannot_be_planned_is_refused_and_changes_nothing(tmp_path: Path, asked: dict[str, Any], why: str) -> None:
    bridge = Bridge(tmp_path)
    with pytest.raises(MaintenanceError, match=why):
        bridge.keeper.plan(**asked)
    assert bridge.keeper.window is None and bridge.lines == [] and bridge.heard == []


def test_one_under_way_keeps_its_start_and_empty_words_are_none(tmp_path: Path) -> None:
    bridge = Bridge(tmp_path)
    window = bridge.keeper.plan(T - 30, text="  \n ")  # the minute that was just typed
    assert window.start == T and window.text is None
    bridge.at(T + 60)
    with pytest.raises(MaintenanceError, match="under way"):
        bridge.keeper.plan(T + HOUR)
    assert bridge.keeper.active


def test_a_thousand_consoles_come_back_over_more_time_than_a_few(tmp_path: Path) -> None:
    assert [spread(n) for n in (0, 600, 610, 1000, 100_000)] == [60, 60, 61, 100, 3600]
    bridge = Bridge(tmp_path)
    paired = 5
    bridge.keeper.consoles = lambda: paired
    bridge.keeper.plan(T + HOUR)
    paired = 1000  # counted again just before it starts
    bridge.at(T + HOUR - MARGIN + 1)
    bridge.at(T + HOUR + 1)
    assert bridge.heard[-1] == (True, 100)


# -- its file ------------------------------------------------------------------------------------------------


def test_another_process_plans_and_ends_it(tmp_path: Path) -> None:
    bridge, other = Bridge(tmp_path), Bridge(tmp_path)
    other.keeper.plan(lasts=HOUR)
    assert not bridge.keeper.active
    assert bridge.at(T + 2).active and bridge.keeper.door.active
    other.clock.now = T + 4
    other.keeper.stop()
    ended = bridge.at(T + 4)
    assert not ended.active and not ended.door.active
    assert bridge.lines == [] and other.kinds == ["started", "ended"]  # each line is written once


def test_a_file_of_a_newer_version_is_left_alone(tmp_path: Path) -> None:
    with sqlite3.connect(tmp_path / FILE) as db:
        db.execute("PRAGMA user_version = 9")
    db.close()
    before = (tmp_path / FILE).read_bytes()
    bridge = Bridge(tmp_path)
    assert bridge.keeper.window is None and not bridge.keeper.active
    for act in (bridge.keeper.plan, bridge.keeper.stop):
        with pytest.raises(MaintenanceOff, match="schema 9"):
            act()
    assert (tmp_path / FILE).read_bytes() == before


def test_a_file_that_stops_answering_leaves_things_as_they_are(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge = Bridge(tmp_path)
    bridge.keeper.plan(lasts=HOUR)

    def broken() -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(bridge.keeper.store, "current", broken)
    assert bridge.at(T + 60).active and bridge.keeper.door.active
    assert not bridge.at(T + HOUR).active and not bridge.keeper.door.active  # its hour comes all the same


@pytest.mark.skipif(os.name == "nt", reason="Windows has no such modes")
def test_the_file_is_for_the_bridge_alone(tmp_path: Path) -> None:
    Bridge(tmp_path)
    assert (tmp_path / FILE).stat().st_mode & 0o777 == 0o600


# -- what waits, and what does not ---------------------------------------------------------------------------


def _hall(tmp_path: Path) -> tuple[Any, TestClient, TestClient]:
    """A bridge, a console and one of the scope admin."""
    app = _bridge(tmp_path, api=ApiPlan(True, True, tuple(MEMBER_RIGHTS)))
    app.state.runtime.cycle(batch=5)
    app.state.accounts.create_user("boss", (*FULL, "admin"))
    return (
        app,
        _console(app, _pair(app, "lea", "Kitchen", FULL)),
        _console(app, _pair(app, "boss", "Desk", (*FULL, "admin"))),
    )


def test_the_consoles_wait_and_the_pages_do_not(tmp_path: Path) -> None:
    app, console, admin = _hall(tmp_path)
    boss, lea = _operator(app, "chief"), _signed(app)
    before = console.get("/.well-known/lantern").json()
    app.state.maintenance.plan(lasts=HOUR, text={"en": "A larger disk.", "fr": "Un plus grand disque."})

    said = console.get("/.well-known/lantern", headers={"accept-language": "fr"}).json()
    assert said["maintenance"]["active"] and said["maintenance"]["text"] == "Un plus grand disque."
    assert said["maintenance"]["open"] == ["events"] and said["features"] == before["features"]
    refused = console.get(LIBRARY)
    assert refused.status_code == 503 and refused.json()["code"] == "maintenance"
    assert int(refused.headers["retry-after"]) == refused.json()["maintenance"]["retry"]
    assert refused.json()["detail"] == "A larger disk."  # what an older client shows
    assert _console(app, "et_nobody").get(LIBRARY).status_code == 401
    stranger = _client(app).get("/.well-known/lantern").text
    assert "larger disk" not in stranger
    assert admin.get(LIBRARY).status_code == 200  # who runs the server looks before the others come back

    assert _client(app).get("/healthz").status_code == 200
    for browser, pages in (
        (boss, ("/admin", "/admin/status", "/admin/activity", "/admin/accounts")),
        (lea, ("/account", "/account/status", "/account/messages", "/account/requests", "/account/wishes")),
    ):
        for page in pages:
            assert browser.get(page).status_code == 200, page
    assert _do(app, "GET", "/status")["status"] in ("ok", "warn")
    assert "lantern_bridge_maintenance 1" in render(app.state.runtime)
    assert app.state.runtime.traffic.totals.errors == 0

    app.state.maintenance.stop()
    assert console.get(LIBRARY).status_code == 200
    assert "maintenance" not in console.get("/.well-known/lantern").json()
    assert "lantern_bridge_maintenance 0" in render(app.state.runtime)


def test_a_file_begun_before_goes_on_for_a_while(tmp_path: Path) -> None:
    app, console, _ = _hall(tmp_path)
    (one,) = console.get(LIBRARY).json()["items"]
    url = one["file"]
    assert console.get(url, headers={"range": "bytes=0-9"}).status_code == 206
    other = _console(app, _pair(app, "zoe", "Attic", ("library",)))
    keeper = app.state.maintenance
    clock = keeper.clock = keeper.door._clock = Clock(time.time() + 1)
    start = clock.now
    keeper.plan(lasts=HOUR, grace=600)

    assert console.get(url, headers={"range": "bytes=10-19"}).status_code == 206
    assert other.get(url, headers={"range": "bytes=0-9"}).status_code == 503  # not one of its own
    assert console.get(url, headers={"range": "bytes=20-29"}).status_code == 206
    clock.now = start + 601
    assert console.get(url, headers={"range": "bytes=30-39"}).status_code == 503
    assert app.state.network.now().state not in ("bridge", "disk")
    assert app.state.network.total.server == 0  # nothing failed


def test_settings_changed_meanwhile_do_not_end_it(tmp_path: Path) -> None:
    app, console, admin = _hall(tmp_path)
    path = app.state.admin_pages.config_path
    keeper, before = app.state.maintenance, app.state.runtime
    keeper.plan(lasts=HOUR)
    save(path, before.config)
    config = load(path)
    config.name = "Another name"
    save(path, config)
    asyncio.run(app.reload())
    app.state.runtime.cycle(batch=5)
    assert app.state.runtime is not before and app.state.maintenance is keeper and keeper.active
    said = console.get("/.well-known/lantern").json()
    assert said["name"] == "Another name" and said["maintenance"]["active"]
    assert console.get(LIBRARY).status_code == 503 and admin.get(LIBRARY).status_code == 200


def test_a_download_goes_on_when_the_settings_change_meanwhile(tmp_path: Path) -> None:
    app, console, _ = _hall(tmp_path)
    (one,) = console.get(LIBRARY).json()["items"]
    whole = console.get(one["file"]).content
    keeper = app.state.maintenance
    clock = keeper.clock = keeper.door._clock = Clock(time.time() + 1)
    keeper.plan(lasts=HOUR, grace=600)
    path = app.state.admin_pages.config_path
    config = app.state.runtime.config
    config.name = "Another name"
    save(path, config)
    app.state.runtime.config = dataclasses.replace(config, name="Before")
    asyncio.run(app.reload())
    assert app.state.runtime.config.name == "Another name"

    early = console.get(one["file"], headers={"range": "bytes=10-19"})  # the library is not read again yet
    assert early.status_code == 503 and early.json()["code"] == "unavailable" and early.headers["retry-after"] == "3"
    app.state.runtime.cycle(batch=5)
    later = console.get(one["file"], headers={"range": "bytes=10-19"})
    assert later.status_code == 206 and later.content == whole[10:20]
    assert console.get(LIBRARY).status_code == 503
    assert console.get("/api/lantern/v1/files/f_nothing").status_code == 404
    clock.now += 601
    assert console.get(one["file"], headers={"range": "bytes=20-29"}).status_code == 503


def test_the_streams_of_the_server_in_place_hear_of_it(tmp_path: Path) -> None:
    app, *_ = _hall(tmp_path)
    lantern = app.state.admin_pages.lantern
    app.state.maintenance.plan(time.time() + HOUR)
    app.state.maintenance.plan()
    app.state.maintenance.stop()
    said = [e.data for e in lantern.hub.after(0) if e.event == "maintenance"]
    assert [one["active"] for one in said] == [False, True, False] and all(one["spread"] == 60 for one in said)


def test_a_bridge_that_starts_again_is_still_in_maintenance(tmp_path: Path) -> None:
    app, console, _ = _hall(tmp_path)
    app.state.maintenance.plan(lasts=HOUR)
    app._close(app.current)
    app.state.maintenance.close()
    again = make_app(app.state.runtime.config, tmp_path / "state", run=False)
    refused = httpx.Headers(console.headers)
    answer = _client(again).get(LIBRARY, headers={"authorization": refused["authorization"]})
    assert answer.status_code == 503 and answer.json()["code"] == "maintenance"


# -- who is told of what goes wrong --------------------------------------------------------------------------


def test_the_operators_hear_of_a_problem_only_if_it_outlives_the_maintenance(tmp_path: Path) -> None:
    bench = Bench(tmp_path)
    bench.notices.set(TOM, "source_down", "push", True)
    opened = math.inf
    bench.alerts.opened = lambda: opened
    bench.pass_by(2 * HOUR, NAS)
    assert bench.told == []
    opened = bench.now
    bench.pass_by(HOLD - 60, NAS)
    assert bench.told == []
    bench.pass_by(180, NAS)
    assert len(bench.told) == 1


def test_a_source_that_stops_meanwhile_is_told_after_if_it_did_not_come_back() -> None:
    sent: list[bytes] = []

    def taken(request: httpx.Request) -> httpx.Response:
        sent.append(request.content)
        return httpx.Response(200)

    notifier = Notifier("https://ntfy.example.org/x", "Shelf", httpx.Client(transport=httpx.MockTransport(taken)))
    waits = True
    notifier.waits = lambda: waits
    for kind, source in (("source_down", "nas"), ("source_down", "usb"), ("source_up", "usb")):
        notifier.on_event(Event(T, kind, source, "", ""))
    notifier.turn()
    assert sent == []
    waits = False
    notifier.turn()
    notifier.turn()
    assert len(sent) == 1 and b"nas" in sent[0]
    notifier.on_event(Event(T, "source_up", "nas", "", ""))
    assert len(sent) == 2


def test_the_status_page_counts_no_incident_for_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    runtime = app.state.runtime
    runtime.cycle(batch=5)
    now = time.time()
    runtime.maintenance = SimpleNamespace(covers=lambda at: now + 60 <= at < now + HOUR)
    board = runtime.services
    board.refresh(now)
    seen = runtime.stats.sources["games"]
    seen.reachable, seen.error = False, "gone"
    for minute in range(1, 60):
        if not 20 < minute < 40:  # and the bridge itself is stopped for a while
            board.refresh(now + minute * 60)
    assert board.refresh(now + HOUR - 1).incidents == ()
    after = board.refresh(now + HOUR + 600)
    board.refresh(now + HOUR + 900)
    last = board.refresh(now + HOUR + 1200)
    assert after.incidents == () and {i.key for i in last.incidents} >= {"source:games"}
    assert service_status.BRIDGE not in {i.key for i in last.incidents}


# -- the API -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "right"), [("GET", "status.read"), ("PUT", "maintenance.write"), ("DELETE", "maintenance.write")]
)
def test_the_api_asks_for_its_right_and_is_closed_to_members(tmp_path: Path, method: str, right: str) -> None:
    app, *_ = _hall(tmp_path)
    client = _client(app)
    body: dict[str, Any] | None = {} if method == "PUT" else None

    def ask(headers: dict[str, str]) -> httpx2.Response:
        answer: httpx2.Response = client.request(method, f"{BASE}/maintenance", headers=headers, json=body)
        return answer

    assert ask({}).status_code == 401
    refused = ask(_bearer(app, *(r for r in BRIDGE_RIGHTS if r != right)))
    assert refused.status_code == 403 and right in refused.json()["detail"]
    assert ask(_member(app)).status_code == 403 and not app.state.maintenance.active
    assert ask(_bearer(app, right)).status_code == 200
    assert not any("maintenance.write" in rights for rights in TEMPLATES.values())


def test_the_api_begins_changes_and_ends_it(tmp_path: Path) -> None:
    app, console, _ = _hall(tmp_path)
    assert _do(app, "GET", "/maintenance") == {"schema": 1, "state": "none", "downloads": 0}
    said = _do(app, "PUT", "/maintenance", {"minutes": 90, "text": {"en": "Back soon."}, "grace_minutes": 0})
    assert said["state"] == "active" and said["over"] == said["end"] and said["grace_minutes"] == 0
    assert console.get(LIBRARY).status_code == 503
    longer = _do(app, "PUT", "/maintenance", {"minutes": 120, "resume": False})
    assert longer["start"] == said["start"] and "text" not in longer and longer["over"] > longer["end"]
    assert _do(app, "GET", "/maintenance") == longer
    assert _do(app, "DELETE", "/maintenance")["state"] == _do(app, "DELETE", "/maintenance")["state"] == "none"
    assert console.get(LIBRARY).status_code == 200
    assert [len(_journal(app, f"maintenance_{k}")) for k in ("started", "changed", "ended")] == [1, 1, 1]
    assert all(by for k in ("started", "changed", "ended") for *_, by in _journal(app, f"maintenance_{k}"))
    lines = _do(app, "GET", "/journal?family=bridge")["items"]
    assert {"maintenance_started", "maintenance_changed", "maintenance_ended"} <= {line["kind"] for line in lines}


@pytest.mark.parametrize(
    "body",
    [
        {"minutes": 0},
        {"minutes": 20000},
        {"start": "tonight"},
        {"start": "2020-01-01T00:00:00Z"},
        {"end": "2020-01-01T00:00:00Z"},
        {"end": "2999-01-01T00:00:00Z"},
        {"end": "2027-01-01T00:00:00Z", "minutes": 5},
        {"grace_minutes": 2000},
        {"text": "x" * 513},
        {"text": {"xx": "x"}},
        {"mirrors": True},
    ],
)
def test_the_api_refuses_what_makes_no_sense(tmp_path: Path, body: dict[str, Any]) -> None:
    app, *_ = _hall(tmp_path)
    assert _do(app, "PUT", "/maintenance", body, status=400)["code"] == "bad_request"
    assert app.state.maintenance.window is None


def test_the_api_says_that_the_file_cannot_be_used(tmp_path: Path) -> None:
    app, *_ = _hall(tmp_path)
    app.state.maintenance.close()
    assert _do(app, "GET", "/maintenance")["state"] == "none"
    assert _do(app, "PUT", "/maintenance", {}, status=503)["code"] == "unavailable"


def test_the_journal_says_it_in_the_words_of_the_pages(tmp_path: Path) -> None:
    app, *_ = _hall(tmp_path)
    boss = _operator(app, "chief")
    app.state.maintenance.plan(time.time() + HOUR, by="boss")
    app.state.maintenance.stop("boss")
    boss.cookies.set("lb_lang", "fr")
    page = boss.get("/admin/activity?kind=bridge").text
    assert "Maintenance prévue" in page and "Maintenance annulée" in page


# -- the terminal --------------------------------------------------------------------------------------------


def _run(tmp_path: Path, capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = main(["maintenance", *argv, "--config", str(tmp_path / "config.toml")])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_the_command_begins_shows_and_ends_it(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert "no maintenance" in _run(tmp_path, capsys, "status")[1]
    code, out, _ = _run(tmp_path, capsys, "on", "--for", "1h30", "--text-in", "fr=Retour bientôt", "--grace", "0")
    assert code == 0 and "In maintenance since" in out and "ends by itself" in out
    said = json.loads(_run(tmp_path, capsys, "status", "--json")[1])
    assert said["schema"] == 1 and said["state"] == "active" and said["text"] == {"fr": "Retour bientôt"}
    assert said["grace_minutes"] == 0 and said["end"] == said["over"]
    bridge = Keeper(tmp_path)
    bridge.turn()
    window = bridge.window
    assert bridge.active and window is not None and window.end is not None
    assert window.end - window.start == pytest.approx(5400, abs=2)
    bridge.close()
    assert "is over" in _run(tmp_path, capsys, "off")[1] and "no maintenance" in _run(tmp_path, capsys, "off")[1]
    history = History(tmp_path / "activity.sqlite3")
    assert [(e.kind, e.actor) for e in history.events()] == [
        ("maintenance_ended", "(command line)"),
        ("maintenance_started", "(command line)"),
    ]
    history.close()


def test_the_command_plans_for_an_hour_of_this_machine(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = _run(tmp_path, capsys, "on", "--at", "21:00", "--stay")
    assert code == 0 and out.startswith("Planned: ") and " 21:00 (" in out and "in any case" in out
    said = json.loads(_run(tmp_path, capsys, "status", "--json")[1])
    assert said["state"] == "planned" and said["end"] is None and said["resume"] is False


@pytest.mark.parametrize(
    "argv",
    [
        ("on", "--at", "25:00"),
        ("on", "--for", "soon"),
        ("on", "--for", "0"),
        ("on", "--for", "2h", "--until", "21:00"),
        ("on", "--text-in", "hello"),
        ("on", "--text", "a", "--text-in", "fr=b"),
        ("on", "--text-in", "pl=b"),
        ("on", "--at", "2020-01-01 10:00"),
        ("on", "--for", "8d"),
    ],
)
def test_the_command_refuses_with_a_sentence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], argv: tuple[str, ...]
) -> None:
    try:
        code, _, err = _run(tmp_path, capsys, *argv)
    except SystemExit as stopped:  # argparse
        code, err = int(str(stopped.code)), capsys.readouterr().err
    assert code != 0 and err.strip() and "Traceback" not in err
    assert "no maintenance" in _run(tmp_path, capsys, "status")[1]


def test_the_looks_are_closer_than_what_they_prepare() -> None:
    assert maintenance.EVERY * 2 < MARGIN
