# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The switches of `[services]`: wishes and follows, cheats, homebrew and its parts, the household and its families.
What is off is not offered to a console, leaves the menus and reads nothing; what people set stays."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from lantern_bridge import people
from lantern_bridge.config import SWITCHED, ConfigError, parse_text
from lantern_bridge.services import on
from test_account_pages import _bridge, _operator, _post, _signed
from test_game_saves import _full

API = "/api/lantern/v1"


def _features(console: Any) -> Any:
    return console.get("/.well-known/lantern").json()["features"]


def _turn(browser: Any, key: str, wanted: bool) -> None:
    fields = {f"has_{key}": "1", **({f"on_{key}": "on"} if wanted else {})}
    answer = _post(browser, "/admin/config/services", "/admin/config", **fields)
    assert answer.status_code in (200, 303), answer.text


def test_a_bridge_updated_keeps_every_service_on() -> None:
    config = parse_text("")
    assert config.switches == {} and all(on(config, key) for key in SWITCHED)
    assert "[services]" not in config.to_toml()


def test_the_file_keeps_what_is_off_and_what_it_does_not_know() -> None:
    config = parse_text("[services]\nwishes = false\nlater = 3\n")
    assert not on(config, "wishes") and on(config, "cheats")
    assert parse_text(config.to_toml()).switches == {"wishes": False, "later": 3}
    config.switch("wishes", True)
    assert config.switches == {"later": 3}


def test_a_switch_that_is_not_a_yes_or_a_no_is_refused() -> None:
    with pytest.raises(ConfigError):
        parse_text('[services]\ncheats = "no"\n')


@pytest.mark.parametrize("key", SWITCHED)
def test_the_page_turns_each_off_and_on_again(tmp_path: Path, key: str) -> None:
    app = _bridge(tmp_path)
    browser = _operator(app)
    assert f'name="on_{key}" aria-label' in browser.get("/admin/config/services").text or (
        f'name="on_{key}" checked' in browser.get("/admin/config/services").text
    )
    _turn(browser, key, False)
    assert not on(app.state.runtime.config, key)
    _turn(browser, key, True)
    assert on(app.state.runtime.config, key)


def test_wishes_off_are_not_synced_and_are_there_again_after(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console = _full(app)
    member = _signed(app, "lea")
    assert _features(console)["sync"] == 1 and 'href="/account/wishes"' in member.get("/account/games").text
    _post(member, "/account/upcoming/wish", "/account/me", id="0100ABCD00020000", wished="yes")
    browser = _operator(app)
    _turn(browser, "wishes", False)
    assert _features(console)["sync"] == 0 and console.get(f"{API}/sync").status_code == 404
    page = member.get("/account/games").text
    assert 'href="/account/wishes"' not in page and 'href="/account/follows"' not in page
    _turn(browser, "wishes", True)
    assert _features(console)["sync"] == 1


def test_cheats_off_are_not_offered(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console = _full(app)
    assert _features(console)["cheats"] == 1
    _turn(_operator(app), "cheats", False)
    assert _features(console)["cheats"] == 0
    assert console.get(f"{API}/cheats?platform=switch&title_id=0100ABCD00020000").status_code == 404


def test_homebrew_off_is_not_offered_and_reads_nothing(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console = _full(app)
    browser = _operator(app)
    assert _features(console)["homebrew"] == 1 and 'href="/admin/homebrew"' in browser.get("/admin/library").text
    _turn(browser, "homebrew", False)
    assert _features(console)["homebrew"] == 0 and console.get(f"{API}/homebrew?platform=switch").status_code == 404
    assert 'href="/admin/homebrew"' not in browser.get("/admin/library").text
    sources = app.state.runtime.homebrew_sources
    assert sources is not None and not any(shelf.config.enabled for shelf in sources.shelves.values())
    assert browser.get("/admin/homebrew").status_code == 200  # its address still answers
    # the parts are greyed with the reason, and keep their own switch for when it comes back
    page = browser.get("/admin/config/services").text
    assert 'name="has_github"' not in page and "Needs: Homebrew" in page


def test_the_lists_alone_off_leave_the_settings_of_each_source(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _turn(_operator(app), "homebrew-lists", False)
    runtime = app.state.runtime
    assert all(source.enabled for source in runtime.config.homebrew_sources)
    assert not any(shelf.config.enabled for shelf in runtime.homebrew_sources.shelves.values())


@pytest.mark.parametrize("key", ["family", "household"])
def test_families_off_leave_the_pages_and_keep_who_looks_after_whom(tmp_path: Path, key: str) -> None:
    app = _bridge(tmp_path)
    accounts = app.state.accounts
    accounts.create_user("kid", {"library"})
    people.look_after(app.state.runtime, accounts.user("kid"), accounts.user("lea"), role="admin")
    parent = _signed(app, "lea")
    assert 'href="/account/family"' in parent.get("/account/me").text
    browser = _operator(app)
    assert 'id="family"' in browser.get("/admin/accounts/kid/access").text
    _turn(browser, key, False)
    assert 'href="/account/family"' not in parent.get("/account/me").text
    assert parent.get("/account/family").status_code == 404 and parent.get("/account/family/kid").status_code == 404
    assert 'id="family"' not in browser.get("/admin/accounts/kid/access").text
    _turn(browser, key, True)
    assert parent.get("/account/family/kid").status_code == 200
