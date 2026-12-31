# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the consoles say of themselves: when it is taken, who sees it, and what erases it."""

from __future__ import annotations

import io
import json
import logging
import os
import re
import sqlite3
import time
import zipfile
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.models import Telemetry
from lantern.server.telemetry import StoredTelemetry
from lantern.uid import new_uid

from lantern_bridge.admin import presets
from lantern_bridge.admin.permissions import may
from lantern_bridge.app import make_app
from lantern_bridge.config import Config, ConfigError, TelemetryPlan, load, parse_telemetry, parse_text
from lantern_bridge.telemetry import FILE, Sheet, sheet
from lantern_bridge.traffic import ONLINE
from test_account_pages import _bridge, _console, _operator, _pair, _post, _signed

API = "/api/lantern/v1/telemetry"
GUARD, SHELF = "org.example.guard", "org.example.shelf"
CONSOLE = "Q7rT2mXv9KpLw4ZsB1nYcE"
QUEST, KART = "0100ABCD00010000", "0100ABCD00020000"
SYSTEM: dict[str, Any] = {
    "model": "switch-oled",
    "version": "23.0.1",
    "custom": {"name": "atmosphere", "version": "1.12.0"},
    "modules": [{"name": "Example agent", "version": "0.4.0"}],
}
APPS: list[dict[str, Any]] = [
    {"title_id": QUEST, "app_id": QUEST, "type": "base", "version_code": 0},
    {"title_id": QUEST, "app_id": "0100ABCD00010800", "type": "update", "version_code": 65536, "version_name": "1.1.0"},
    {"title_id": QUEST, "app_id": "0100ABCD00011001", "type": "dlc", "version_code": 0},
]
PLAY: dict[str, Any] = {
    "first_week": "2026-W47",
    "last_week": "2026-W52",
    "partial": ["2026-W52"],
    "titles": [
        {"title_id": QUEST, "weeks": {"2026-W47": 1000, "2026-W51": 340, "2026-W52": 95}},
        {"title_id": KART, "weeks": {"2026-W50": 30}},
    ],
}
HOMEBREW: list[dict[str, Any]] = [{"name": "Pocket Radio <b>", "version": "0.6.0", "source": "manual"}]


def _document(**sections: Any) -> dict[str, Any]:
    return {
        "schema": 1,
        "consent": "Zk3vQ0s1T9bXhR7mWc2LpA",
        "uses": ["view"],
        "refused": [],
        "app": {"name": "ExampleShelf", "version": "2.7.0"},
        **sections,
    }


def _send(console: TestClient, sender: str = SHELF, **sections: Any) -> Any:
    return console.put(f"{API}/{CONSOLE}/{sender}?platform=switch", json=_document(**sections))


def _full(app: Any, user: str = "lea", name: str = "Switch") -> TestClient:
    return _console(app, _pair(app, user, name, presets.PRESETS["full"]))


def _offer(console: TestClient) -> tuple[int, Any]:
    doc = console.get("/.well-known/lantern").json()
    return doc["features"].get("telemetry", 0), doc.get("telemetry")


def _kept(console: TestClient) -> list[tuple[str, list[str]]]:
    return [(e["homebrew"], e["sections"]) for e in console.get(API).json()["items"]]


def _again(tmp_path: Path, plan: TelemetryPlan) -> Any:
    """The same bridge, its settings changed."""
    return make_app(
        Config(uid=new_uid(), name="Test shelf", atlas=False, telemetry=plan), tmp_path / "state", run=False
    )


# -- the settings ---------------------------------------------------------------


def test_the_settings_have_bounds_and_keep_what_they_do_not_know() -> None:
    assert parse_telemetry(None) == TelemetryPlan() == parse_text("").telemetry
    found = parse_telemetry({"enabled": False, "sections": ["play", "system"], "days": 30, "later": "x"})
    assert (found.enabled, found.sections, found.days) == (False, ("system", "play"), 30)
    assert found.table()["later"] == "x"


@pytest.mark.parametrize(
    "raw",
    [
        "yes",
        {"enabled": 1},
        {"sections": []},
        {"sections": ["address"]},
        {"sections": "system"},
        {"days": 29},
        {"days": 367},
        {"days": True},
        {"sections": [["system"]]},
    ],
)
def test_a_setting_out_of_bounds_is_refused(raw: object) -> None:
    with pytest.raises(ConfigError):
        parse_telemetry(raw)


def test_the_page_writes_the_settings(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    assert 'name="telemetry" checked' in boss.get("/admin/config/telemetry").text
    form = {"name": "Test shelf", "telemetry": "on", "telemetry_system": "on", "telemetry_days": "90"}
    assert _post(boss, "/admin/config/telemetry", "/admin/config/telemetry", **form).status_code == 303
    kept = load(tmp_path / "state" / "config.toml").telemetry
    assert (kept.enabled, kept.sections, kept.days) == (True, ("system",), 90)
    del form["telemetry_system"]
    assert _post(boss, "/admin/config/telemetry", "/admin/config/telemetry", **form).status_code == 400


# -- a console, its person and the operator --------------------------------------------


def test_only_the_use_the_bridge_makes_is_announced(tmp_path: Path) -> None:
    console = _full(_bridge(tmp_path))
    family, said = _offer(console)
    asked = {
        "sections": ["system", "apps", "homebrew", "play", "transfers"],
        "uses": ["view", "statistics", "messages", "rankings", "downloads", "history"],
    }
    assert family == 1 and said == asked
    limits = console.get("/.well-known/lantern").json()["limits"]
    assert limits["telemetry_days"] == 180 and limits["telemetry_history_days"] == 365
    console = _full(_again(tmp_path, TelemetryPlan(messages=False)))
    refused = console.put(f"{API}/{CONSOLE}/{SHELF}?platform=switch", json={**_document(), "uses": ["messages"]})
    assert refused.status_code == 403 and _kept(console) == []


def test_two_apps_of_a_console_are_one_sheet(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    app = _bridge(tmp_path)
    shelf, guard = _full(app, name="Living room"), _full(app, name="Living room, guard")
    assert _send(shelf, apps=APPS, homebrew=HOMEBREW).status_code == 201
    assert _send(guard, GUARD, system=SYSTEM, play=PLAY).status_code == 201
    boss = _operator(app)
    links = re.findall(rf'href="(/admin/devices/[^"]+\?console={CONSOLE})"', boss.get("/admin/accounts/lea").text)
    where = links[0]
    listed = boss.get("/admin/devices").text
    assert "Switch OLED" in listed and "23.0.1" in listed
    page = boss.get(where).text
    for said in (
        "1.12.0",
        "Atmosphère",
        "Example agent 0.4.0",
        "1.1.0",
        "7\u00a0h 45\u00a0min",
        "7\u00a0h 15\u00a0min",
        "30\u00a0min",
    ):
        assert said in page, said
    assert "counted so far" in page and "Pocket Radio" not in page
    brewed = boss.get(f"{where}&view=homebrew").text
    assert "Pocket Radio &lt;b&gt;" in brewed and "copied by hand" in brewed and QUEST not in brewed
    assert "Zk3vQ0s1T9bXhR7mWc2LpA" not in page
    for device in app.state.accounts.devices("lea"):
        assert (
            "7\u00a0h 45\u00a0min" in boss.get(f"/admin/devices/{device.id}").text
        )  # the page of each is the console's
    assert boss.get("/admin/telemetry").status_code == 404  # nothing answers where the list was
    assert "Pocket Radio" not in caplog.text and QUEST not in caplog.text
    if os.name == "posix":
        assert (tmp_path / "state" / FILE).stat().st_mode & 0o077 == 0


def test_a_person_sees_what_was_sent_and_stops_it_piece_by_piece(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.accounts.create_user("tom", presets.PRESETS["full"])
    lea, tom = _full(app), _full(app, "tom", "Tom's console")
    _send(lea, apps=APPS, play=PLAY)
    _send(lea, GUARD, system=SYSTEM)
    _send(tom, system=SYSTEM)
    browser, where = _signed(app), "/account/telemetry"
    page = browser.get(where).text
    assert "7\u00a0h 15\u00a0min" in page and "Switch OLED" in page and "Tom" not in page and "/admin/" not in page

    done = _post(browser, f"{where}/stop", where, console=CONSOLE, homebrew=SHELF, section="play")
    assert done.headers["location"] == f"{where}?m=telemetry_stopped"
    assert _kept(lea) == [(GUARD, ["system"]), (SHELF, ["apps"])]
    _send(lea, apps=APPS, play=PLAY)  # the console has not heard yet: it is left out
    assert dict(_kept(lea))[SHELF] == ["apps"]

    _post(browser, f"{where}/stop", where, console=CONSOLE, homebrew=SHELF, section="")
    assert _kept(lea) == [(GUARD, ["system"])] and _send(lea, apps=APPS).status_code == 410
    assert _post(browser, f"{where}/stop", where).status_code == 400  # says nothing of what to stop
    _post(browser, f"{where}/stop", where, all="1")
    assert _kept(lea) == [] and _kept(tom) == [(SHELF, ["system"])]
    assert browser.post(f"{where}/stop", data={"csrf": "no", "all": "1"}).status_code == 403


def test_the_age_limit_hides_a_game_from_the_account_not_from_the_operator(tmp_path: Path) -> None:
    from lantern.models import RatingCap

    app = _bridge(tmp_path)
    console = _full(app)
    _send(console, apps=APPS, play=PLAY)
    app.state.accounts.update_user("lea", rating_cap=RatingCap(age=12, unrated="hide"))
    browser = _signed(app)
    assert QUEST not in browser.get("/account/telemetry").text
    copy = zipfile.ZipFile(io.BytesIO(browser.get("/account/export").content)).read("account.json").decode()
    assert QUEST not in copy
    assert QUEST in _operator(app).get(Sheet(app.state.accounts.telemetry.entries("lea")).page).text


def test_the_copy_of_an_account_holds_its_own(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.accounts.create_user("tom", presets.PRESETS["full"])
    _send(_full(app), system=SYSTEM)
    _send(_full(app, "tom"), homebrew=HOMEBREW)
    found = zipfile.ZipFile(io.BytesIO(_signed(app).get("/account/export").content))
    (entry,) = json.loads(found.read("account.json"))["telemetry"]
    assert entry["homebrew"] == SHELF and entry["telemetry"]["system"] == SYSTEM and entry["uses"] == ["view"]


# -- off, unwanted, unreadable, old ------------------------------------------------------


def test_turned_off_nothing_is_taken_or_shown_and_it_can_still_be_erased(tmp_path: Path) -> None:
    _send(_full(_bridge(tmp_path)), system=SYSTEM)
    app = _again(tmp_path, TelemetryPlan(enabled=False))
    console = _console(app, _pair(app, "lea", "Second", presets.PRESETS["full"]))
    family, said = _offer(console)
    assert family == 1 and said["uses"] == []
    assert _send(console, GUARD, system=SYSTEM).status_code == 403
    boss = _operator(app)
    page = boss.get("/admin/config/telemetry").text
    assert "Erase it all now" in page and "23.0.1" not in page
    assert "takes no telemetry any more" in _signed(app).get("/account/telemetry").text
    done = _post(boss, "/admin/config/telemetry/erase", "/admin/config/telemetry")
    assert done.headers["location"].endswith("m=telemetry_erased")
    assert _offer(console)[0] == 0 and 'href="/account/telemetry"' not in _signed(app).get("/account/me").text
    # it was the server's doing, not a refusal: the agreement still holds once telemetry is back
    app = _again(tmp_path, TelemetryPlan())
    third = _console(app, _pair(app, "lea", "Third", presets.PRESETS["full"]))
    assert _send(third, system=SYSTEM).status_code == 201


def test_while_it_is_on_the_operator_does_not_erase_what_would_come_back(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console = _full(app)
    _send(console, system=SYSTEM)
    _post(_operator(app), "/admin/config/telemetry/erase", "/admin/config/telemetry")
    assert _kept(console) == [(SHELF, ["system"])]


def test_a_section_taken_out_of_the_settings_is_erased(tmp_path: Path) -> None:
    _send(_full(_bridge(tmp_path)), system=SYSTEM, homebrew=HOMEBREW)
    app = _again(tmp_path, TelemetryPlan(sections=("system",)))
    app.state.runtime.cycle()
    with sqlite3.connect(tmp_path / "state" / FILE) as db:
        ((document,),) = db.execute("SELECT document FROM telemetry").fetchall()
    assert "Pocket Radio" not in document and "23.0.1" in document


def test_a_file_of_a_newer_bridge_is_left_alone(tmp_path: Path) -> None:
    path = tmp_path / "state" / FILE
    path.parent.mkdir(parents=True)
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version = 2")
    app = _bridge(tmp_path)
    console = _full(app)
    assert _offer(console)[0] == 0 and _send(console, system=SYSTEM).status_code == 404
    assert "cannot be read" in _operator(app).get("/admin/config/telemetry").text
    app.state.admin_pages.lantern.delete_account("lea")
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (2,)


def test_a_console_without_news_is_erased_by_the_hourly_pass(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _send(_full(app), system=SYSTEM)
    app.state.admin_pages.lantern.telemetry.now = lambda: datetime.now(UTC) + timedelta(days=181)
    app.state.runtime.cycle()
    assert app.state.accounts.telemetry.entries() == []


# -- with the device and the account ------------------------------------------------------


def test_it_goes_with_the_device_and_with_the_account(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _send(_full(app, name="One"), system=SYSTEM)
    _send(_full(app, name="Two"), GUARD, system=SYSTEM)
    boss, store = _operator(app), app.state.accounts.telemetry
    one = next(d for d in app.state.accounts.devices("lea") if d.device == "One")
    _post(boss, f"/admin/devices/{one.id}/revoke", "/admin/devices")
    assert [e.homebrew for e in store.entries()] == [GUARD]
    _post(boss, "/admin/accounts/lea/delete", "/admin/accounts/lea")
    assert store.entries() == []


def test_the_command_line_erases_it_too(tmp_path: Path) -> None:
    from lantern_bridge.__main__ import main

    app = _bridge(tmp_path)
    path = tmp_path / "state" / "config.toml"
    path.write_text(app.state.runtime.config.to_toml())
    _send(_full(app, name="One"), system=SYSTEM)
    _send(_full(app, name="Two"), GUARD, system=SYSTEM)
    store = app.state.accounts.telemetry
    one = next(d for d in app.state.accounts.devices("lea") if d.device == "One")
    assert main(["device", "revoke", "--config", str(path), one.id]) == 0
    assert [e.homebrew for e in store.entries()] == [GUARD]
    assert main(["account", "delete", "--config", str(path), "lea", "--yes"]) == 0
    assert store.entries() == []


def test_who_may_see_and_erase() -> None:
    erase = "/admin/config/telemetry/erase"
    assert may("admin", "POST", erase) and not may("manager", "POST", erase) and not may("observer", "POST", erase)


def test_an_account_without_the_right_is_told(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    assert _offer(_console(app, _pair(app, "zoe", "Switch", presets.PRESETS["guest"])))[0] == 0
    assert "may not share telemetry" in _signed(app, "zoe").get("/account/telemetry").text


# -- a sheet ------------------------------------------------------------------------------


def _sheet(app: Any, *documents: dict[str, Any], refused: tuple[str, ...] = ()) -> Any:
    entry = StoredTelemetry("lea", CONSOLE, SHELF, "switch", "x" * 16, "2026-12-22T10:00:00Z", "Switch", "d")
    kept = [(replace(entry, refused=refused), Telemetry.from_json(d)) for d in documents]
    return sheet(kept, app.state.runtime.projection)


def test_not_known_is_neither_refused_nor_empty(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    found = _sheet(app, _document(homebrew=[]), refused=("play",))
    assert found.homebrew == [] and found.games is None and found.minutes is None
    assert found.refused == ["play"] and found.unknown == ["system", "apps", "transfers"]


def test_play_counts_the_last_four_weeks_the_document_covers(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    found = _sheet(app, _document(play=PLAY))
    assert (found.minutes, found.weeks, found.partial) == (465, 4, True)  # not the 1000 minutes of week 47
    assert [(g.id, g.minutes, g.version) for g in found.games] == [(QUEST, 435, None), (KART, 30, None)]
    assert found.installed is None  # not "0 games": no app listed them
    short = {**PLAY, "first_week": "2026-W51", "partial": [], "titles": []}
    found = _sheet(app, _document(play=short))
    assert (found.minutes, found.weeks, found.partial) == (0, 2, False)


def test_a_version_this_server_has_beyond_the_console_is_said(tmp_path: Path) -> None:
    from types import SimpleNamespace as Has

    game = Has(id="a_1", title_id=QUEST, app_id=QUEST, type="base", version_code=0, version_name=None)
    game.includes = [
        Has(app_id="0100ABCD00010800", version_code=131072),
        Has(app_id="0100ABCD00011001", version_code=9**9),
    ]
    library = Has(apps=lambda: [game], homebrew=lambda _: [])
    app = Has(
        state=Has(runtime=Has(projection=Has(library=library, atlas=None, title=lambda _: None, lent=lambda _: None)))
    )
    (item,) = _sheet(app, _document(apps=APPS)).games
    assert (item.version, item.newer, item.known, item.addons) == ("1.1.0", "v131072", True, 1)
    game.includes = [Has(app_id="0100ABCD00010800", version_code=65536)]
    (item,) = _sheet(app, _document(apps=APPS)).games
    assert item.newer is None and item.known
    # without the game in the library, Atlas says what is out
    library.apps = list
    atlas = Has(latest=lambda _: Has(version=196608), title_name=lambda _: None)
    app.state.runtime.projection.atlas = atlas
    (item,) = _sheet(app, _document(apps=APPS)).games
    assert (item.newer, item.elsewhere, item.known) == ("v196608", True, True)


# -- the list of the consoles ------------------------------------------------------------


def _row(page: str, name: str) -> str:
    (row,) = [r for r in page.split("<tr>") if f">{name}</a>" in r]
    return row


def test_the_consoles_list_says_who_is_online_and_what_is_outdated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _bridge(tmp_path)
    shares, silent = _full(app, name="Switch"), _full(app, "zoe", "Bedroom")
    assert _send(shares, system=SYSTEM, apps=APPS).status_code < 300
    app.state.runtime.projection.atlas = SimpleNamespace(
        sides={}, latest=lambda _: SimpleNamespace(version=196608), title_name=lambda _: None
    )
    boss = _operator(app)
    page = boss.get("/admin/devices").text
    row = _row(page, "Switch")
    assert "23.0.1" in row and "1 outdated game<" in row and ">Online<" in row
    # who did not agree is told apart from who is up to date
    row = _row(page, "Bedroom")
    assert row.count("not shared") == 2 and "outdated" not in row and ">Online<" not in row
    late = boss.get("/admin/devices?kind=late").text
    assert ">Switch</a>" in late and ">Bedroom</a>" not in late
    here = boss.get("/admin/devices?kind=online").text
    assert ">Switch</a>" in here and ">Bedroom</a>" not in here
    for key in ("firmware", "late"):  # what is not known stays last, whichever way
        for way in ("", "&dir=desc", "&dir=asc"):
            page = boss.get(f"/admin/devices?sort={key}{way}").text
            assert page.index(">Switch</a>") < page.index(">Bedroom</a>"), (key, way)
    assert silent.get("/api/lantern/v1/account").status_code < 500
    assert ">Online<" in _row(boss.get("/admin/devices").text, "Bedroom")
    now = time.time()
    monkeypatch.setattr("lantern_bridge.traffic.time.time", lambda: now + ONLINE + 1)
    assert ">Online<" not in _row(boss.get("/admin/devices").text, "Bedroom")


def test_a_working_page_is_told_from_the_ones_with_a_look_of_their_own(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _full(app)
    boss = _operator(app)
    (device,) = [d for d in app.state.accounts.devices() if d.device == "Switch"]
    for path in ("library", "statistics"):
        assert '<body class="app work" ' in boss.get(f"/admin/{path}").text, path
    for path in ("devices", "accounts", "messages"):  # the lists of people and consoles, as wide as the window
        assert '<body class="app work folk wide" ' in boss.get(f"/admin/{path}").text, path
    for path in ("sources", "config/general", "status", "logs"):  # those of the content and of the bridge itself
        assert '<body class="app work folk wide deck" ' in boss.get(f"/admin/{path}").text, path
    assert '<body class="app" ' in boss.get("/admin/").text
    assert '<body class="app folk" ' in boss.get(f"/admin/devices/{device.id}").text
