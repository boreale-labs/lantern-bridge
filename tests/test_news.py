# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What an update brought: told once to the people who run the bridge, and never to a bridge that is new itself."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from lantern_bridge.admin.permissions import may
from lantern_bridge.app import make_app
from lantern_bridge.config import BIVOUAC, AppBackups, Config, HomebrewSource, Messages, TelemetryPlan
from lantern_bridge.news import FILE, NEWS, News
from test_account_pages import _bridge, _operator, _post

TEXT = "can keep encrypted backups here"


def _again(tmp_path: Path, config: Config) -> Any:
    return make_app(config, tmp_path / "state", run=False)


def test_a_new_bridge_has_nothing_new_to_say(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    assert app.state.runtime.news.waiting(app.state.runtime.config) == []
    assert TEXT not in _operator(app).get("/admin/").text
    written = tmp_path / "state" / FILE
    assert json.loads(written.read_text()) == {"schema": 1, "settled": [n.id for n in NEWS]}
    assert os.name == "nt" or written.stat().st_mode & 0o777 == 0o600  # Windows has no such modes


def test_an_updated_bridge_says_it_until_somebody_settles_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    config = app.state.runtime.config
    (tmp_path / "state" / FILE).unlink()
    app = _again(tmp_path, config)
    boss = _operator(app)
    page = boss.get("/admin/").text
    assert TEXT in page and 'href="/admin/app-backups"' in page and 'value="app_backups"' in page
    dots = app.state.admin_pages.badges()
    assert _post(boss, "/admin/news", "/admin/", id="app_backups").status_code == 303
    assert TEXT not in boss.get("/admin/").text
    assert app.state.admin_pages.badges() == dots  # it was for information: it put no dot on the menu
    assert _again(tmp_path, config).state.runtime.news.waiting(config) == [
        one for one in NEWS[1:] if one.on(config)
    ]  # nor after a restart


def test_what_is_turned_off_is_not_news(tmp_path: Path) -> None:
    news = News(tmp_path, first=False)
    config = Config(
        uid="0" * 32,
        name="x",
        app_backups=AppBackups(enabled=False),
        telemetry=TelemetryPlan(enabled=False),
        messages=Messages(rich=False, views=False),
        homebrew_sources=[HomebrewSource(BIVOUAC, enabled=False)],
    )
    assert news.waiting(config) == []
    config.app_backups.enabled = True
    assert [n.id for n in news.waiting(config)] == ["app_backups"]


@pytest.mark.parametrize("text", ['{"schema": 2, "settled": []}', "{", "[]"])
def test_a_file_of_another_version_is_left_alone(tmp_path: Path, text: str) -> None:
    (tmp_path / FILE).write_text(text)
    for first in (True, False):
        news = News(tmp_path, first=first)
        news.settle(["app_backups"])
        assert news.waiting(Config(uid="0" * 32, name="x")) == [] and (tmp_path / FILE).read_text() == text


def test_what_it_does_not_know_is_kept_and_never_added(tmp_path: Path) -> None:
    (tmp_path / FILE).write_text('{"schema": 1, "settled": ["later"], "more": 1}')
    news = News(tmp_path, first=False)
    news.settle(["app_backups", "app_backups", "<b>"])
    assert json.loads((tmp_path / FILE).read_text()) == {"schema": 1, "settled": ["later", "app_backups"], "more": 1}


def test_who_may_settle_it() -> None:
    assert may("manager", "POST", "/admin/news") and not may("observer", "POST", "/admin/news")
