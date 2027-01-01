# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Shared play time (spec § 28): off until the owner turns it on, never required, and erased with the switch."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from lantern_bridge import services as registry
from lantern_bridge import shared_time
from lantern_bridge.config import ConfigError, parse_text
from test_account_pages import _bridge, _operator, _post

PAGE = "/admin/config/services"


def _offered(app: Any) -> bool:
    return bool(app.state.admin_pages.lantern.offered("groups"))


def _set(browser: Any, choice: str, **more: str) -> None:
    answer = _post(browser, PAGE, "/admin/config", service_play_time=choice, **more)
    assert answer.status_code in (200, 303), answer.text


def test_a_bridge_updated_keeps_it_off_and_writes_nothing() -> None:
    config = parse_text("")
    assert not registry.on(config, "play_time") and "play_time" not in config.to_toml()
    kept = parse_text('[play_time]\nenabled = true\nlevel = "proposed"\nlater = 1\n')
    assert registry.on(kept, "play_time") and parse_text(kept.to_toml()).play_time == kept.play_time


def test_it_is_never_required() -> None:
    with pytest.raises(ConfigError):
        parse_text('[play_time]\nlevel = "required"\n')


def test_the_page_turns_it_on_proposes_it_and_the_server_says_so(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser = _operator(app)
    page = browser.get(PAGE).text
    assert 'name="service_play_time" value="proposed"' in page
    assert 'name="service_play_time" value="required"' not in page
    assert not (tmp_path / shared_time.FILE).exists()
    _set(browser, "proposed")
    assert registry.on(app.state.runtime.config, "play_time")
    assert _offered(app)
    assert "groups" in app.state.admin_pages.lantern.asks()["services"]["proposed"]
    _set(browser, "off")
    assert not _offered(app)


def test_turning_the_household_off_keeps_its_own_choice(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser = _operator(app)
    _set(browser, "optional")
    _post(browser, PAGE, "/admin/config", has_household="1")
    config = app.state.runtime.config
    assert config.play_time.enabled and not registry.on(config, "play_time")
    assert not _offered(app)


def test_the_right_is_offered_to_the_accounts_that_lack_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    accounts = app.state.accounts
    held = accounts.user("lea")
    accounts.update_user("lea", scopes=tuple(s for s in held.scopes if s != "groups"))
    browser = _operator(app)
    assert 'id="rights"' not in browser.get(PAGE).text
    _set(browser, "optional")
    assert 'name="give.lea"' in browser.get(PAGE).text
    answer = _post(browser, f"{PAGE}/rights", "/admin/config", **{"give.lea": "on"})
    assert answer.status_code in (200, 303), answer.text
    assert "groups" in accounts.user("lea").scopes
