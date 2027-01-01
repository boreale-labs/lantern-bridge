# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""*Games* turned off: a server with no library (spec § 6). Its routes answer 404, nothing is read or erased, and it is
all there again when turned back on."""

from __future__ import annotations

from pathlib import Path

from lantern_bridge.services import on
from test_account_pages import _bridge, _operator, _signed
from test_game_saves import _full
from test_service_switches import API, _features, _turn


def test_games_off_make_a_server_with_no_library(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console = _full(app)
    app.state.runtime.cycle()
    apps = console.get(f"{API}/apps?platform=switch").json()["items"]
    assert apps
    link = apps[0]["file"]
    before = app.state.runtime.index.counts()
    assert console.get(link).status_code == 200

    browser = _operator(app)
    _turn(browser, "games", False)
    app.state.runtime.fill()  # what a running bridge does on a change of settings
    config = app.state.runtime.config
    stopped = ("games", "requests", "pickups", "wishes", "cheats", "bridges", "mirrors")
    assert not any(on(config, key) for key in stopped)
    assert on(config, "downloads") and on(config, "homebrew")
    features = _features(console)
    assert all(not features.get(name) for name in ("library", "titles", "changes", "sections", "pickups", "cheats"))
    for route in ("apps", "titles", "titles/changes", "sections", "changes"):
        answer = console.get(f"{API}/{route}?platform=switch")
        assert answer.status_code == 404, (route, answer.status_code)
    gone = console.get(link)
    assert gone.status_code == 404, gone.text  # the route of the files stays, for homebrew alone
    assert "library" in console.get(f"{API}/account").json()["scopes"]
    app.state.runtime.cycle()
    assert app.state.runtime.index.counts() == before and app.state.runtime.projection.served() == (0, 0)

    _turn(browser, "games", True)
    app.state.runtime.cycle()
    assert [a["id"] for a in console.get(f"{API}/apps?platform=switch").json()["items"]] == [a["id"] for a in apps]


def test_games_off_leave_the_pages(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    member = _signed(app, "lea")
    browser = _operator(app)
    assert 'href="/account/games"' in member.get("/account").text
    _turn(browser, "games", False)
    page = member.get("/account").text
    assert 'href="/account/games"' not in page and 'href="/account/wishes"' not in page
    home = browser.get("/admin/").text
    assert 'href="/admin/library"' not in home
    assert browser.get("/admin/sources").status_code == 200
    assert browser.get("/admin/library").status_code == 200


def test_the_page_says_downloads_goes_with_the_last_of_the_two(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser = _operator(app)
    page = browser.get("/admin/config/services").text
    assert 'data-last="f-on_homebrew"' in page and 'data-last="f-on_games"' in page
    assert "Downloads goes off too" in page
    _turn(browser, "games", False)
    _turn(browser, "homebrew", False)
    assert not on(app.state.runtime.config, "downloads")
    assert "data-last=" not in browser.get("/admin/config/services").text


def test_games_off_show_nothing_of_the_library(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.runtime.cycle()
    assert app.state.runtime.browser.catalog().titles
    _turn(_operator(app), "games", False)
    assert not app.state.runtime.browser.catalog().titles
