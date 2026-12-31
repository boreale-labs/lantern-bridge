# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The services of SPEC.md § 5.12: what the owner says of each on the page Services, what the apps are told, what a
pairing has to agree to, and game saves closed to new ones."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.digest import format_digest, sha256_hex
from lantern.uid import new_uid

from lantern_bridge.config import Config, ConfigError, load, parse_app_backups, parse_saves, parse_text, save
from test_account_pages import _bridge, _operator, _post, _signed
from test_game_saves import _full, _send, _zip

PAIRING = "/api/lantern/v1/pairing"


def _anybody(app: Any) -> TestClient:
    """A console before any pairing."""
    return TestClient(app, base_url="https://testserver", client=("203.0.113.50", 1))


def _begin(console: Any, scopes: list[str], **more: Any) -> Any:
    return console.post(PAIRING, json={"schema": 1, "device": "Kitchen Switch", "scopes": scopes, **more})


def test_a_file_that_says_nothing_leaves_every_service_optional_and_on() -> None:
    config = parse_text("")
    assert (config.saves.enabled, config.saves.level, config.app_backups.level) == (True, "optional", "optional")
    assert not {"enabled", "level"} & set(config.saves.table()) and "level" not in config.app_backups.table()


def test_the_file_keeps_the_levels(tmp_path: Path) -> None:
    config = Config(
        uid=new_uid(),
        name="Test shelf",
        saves=parse_saves({"enabled": False, "level": "proposed"}),
        app_backups=parse_app_backups({"level": "required"}),
    )
    save(tmp_path / "config.toml", config)
    kept = load(tmp_path / "config.toml")
    assert (kept.saves, kept.app_backups) == (config.saves, config.app_backups)


@pytest.mark.parametrize("parse", [parse_saves, parse_app_backups])
def test_a_level_nobody_knows_is_refused(parse: Any) -> None:
    with pytest.raises(ConfigError):
        parse({"level": "forced"})


def _choose(browser: Any, **said: str) -> Any:
    return _post(
        browser, "/admin/config/services", "/admin/config", **{f"service_{name}": value for name, value in said.items()}
    )


def test_the_page_says_each_level_and_the_apps_are_told(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser = _operator(app)
    page = browser.get("/admin/config/services").text
    assert 'name="service_saves" value="optional" checked' in page
    answer = _choose(browser, app_backups="proposed", saves="required")
    assert answer.status_code in (200, 303), answer.text
    hello = _anybody(app).get("/.well-known/lantern").json()
    assert hello["asks"]["services"] == {"required": ["saves"], "proposed": ["app_backups"]}


def test_a_required_service_is_agreed_to_at_pairing_and_said_to_who_approves(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser = _operator(app)
    _choose(browser, saves="required")
    console = _anybody(app)
    refused = _begin(console, ["library", "saves"])
    assert refused.status_code == 403 and refused.json()["code"] == "agreement_required"
    assert _begin(console, ["library"]).status_code == 200  # no right of the service, nothing to agree to
    started = _begin(console, ["library", "saves"], agreed_services=["saves"])
    assert started.status_code == 200, started.text
    listed = browser.get("/admin/pairings").text
    assert "Its user agreed to use what this server requires:" in listed and "Game saves" in listed


def test_a_console_paired_before_is_not_held(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console = _full(app)
    _choose(_operator(app), saves="required")
    assert _send(console, _zip("a"), "none").status_code == 201


def test_game_saves_turned_off_take_no_new_one_and_give_back_those_kept(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console = _full(app)
    kept = _send(console, _zip("a"), "none").json()["save_id"]
    browser = _operator(app)
    _choose(browser, saves="off")
    hello = console.get("/.well-known/lantern").json()
    assert hello["limits"]["saves_new"] is False
    refused = console.post(
        "/api/lantern/v1/saves/0100ABCD00020000?platform=switch",
        content=_zip("b"),
        headers={"Content-Type": "application/octet-stream", "Content-Digest": format_digest(sha256_hex(_zip("b")))},
    )
    assert refused.status_code == 403
    assert console.get(f"/api/lantern/v1/saves/0100ABCD00020000/{kept}?platform=switch").content == _zip("a")
    member = _signed(app, "lea")
    assert "This server takes no new save." in member.get("/account/game-saves").text
    page = browser.get("/admin/config/services").text
    assert 'name="service_saves" value="off" checked' in page
    assert "1 console has sent a save here." in page


def test_a_plain_switch_is_turned_here_and_its_pages_leave_the_menu(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser = _operator(app)
    before = browser.get("/admin/config/services").text
    assert 'name="has_requests" value="1"' in before and 'href="/admin/requests"' in before
    _post(browser, "/admin/config/services", "/admin/config", has_requests="1")  # sent without `on_requests`: off
    assert 'href="/admin/requests"' not in browser.get("/admin/config/services").text
    assert app.state.runtime.asks is None
    _post(browser, "/admin/config/services", "/admin/config", has_requests="1", on_requests="on")
    assert 'href="/admin/requests"' in browser.get("/admin/config/services").text


def test_a_switch_that_was_not_drawn_keeps_what_it_holds(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser = _operator(app)
    _post(browser, "/admin/config/services", "/admin/config", has_telemetry="1")
    page = browser.get("/admin/config/services").text
    # greyed while what they need is off, with no marker: saving the page again leaves them as they were
    assert 'name="has_history"' not in page and 'name="has_rankings"' not in page
    _post(browser, "/admin/config/services", "/admin/config", has_telemetry="1", on_telemetry="on")
    page = browser.get("/admin/config/services").text
    assert 'name="on_history" checked' in page and 'name="on_rankings" checked' in page
