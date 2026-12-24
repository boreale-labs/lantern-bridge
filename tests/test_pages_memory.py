# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the pages keep of the consoles between two visits: made once, and never shown once it is not so any more."""

from __future__ import annotations

import asyncio
import threading
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from lantern_bridge import admin, fleet, telemetry
from lantern_bridge.admin import presets
from lantern_bridge.telemetry import BridgeTelemetry, Shelf
from test_account_pages import _bridge, _operator
from test_telemetry import API, APPS, _full, _send

BOTH = ["view", "statistics"]


def _records(app: Any) -> Any:
    return app.state.admin_pages.lantern.telemetry


def _said(app: Any) -> list[str | None]:
    found = telemetry.consoles(_records(app), app.state.runtime.projection, "view")
    return [sheet.version for sheet in found]


@pytest.fixture
def read(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """How many documents were read, one item for each."""
    seen: list[int] = []
    plain = telemetry._read

    def counting(document: Any) -> Any:
        seen.append(1)
        return plain(document)

    monkeypatch.setattr(telemetry, "_read", counting)
    return seen


def test_a_console_is_read_once_until_it_says_something_else(tmp_path: Path, read: list[int]) -> None:
    app = _bridge(tmp_path)
    console = _full(app)
    _send(console, uses=BOTH, system={"version": "23.0.1"}, apps=APPS)
    assert _said(app) == _said(app) == ["23.0.1"] and len(read) == 1
    fleet.units(_records(app), "statistics", datetime.now(UTC))
    assert len(read) == 1, "the statistics read the same document"
    _send(console, uses=BOTH, system={"version": "24.0.0"}, apps=APPS)
    assert _said(app) == ["24.0.0"] and len(read) == 2


def test_an_agreement_taken_back_and_an_account_gone_are_so_at_once(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console = _full(app)
    _send(console, uses=BOTH, system={"version": "23.0.1"})
    now, store = datetime.now(UTC), _records(app).store
    assert _said(app) == ["23.0.1"] and len(fleet.units(_records(app), "statistics", now)) == 1
    _send(console, uses=["statistics"], system={"version": "23.0.1"})
    assert _said(app) == [] and len(fleet.units(_records(app), "statistics", now)) == 1
    assert isinstance(store, BridgeTelemetry) and store._made
    assert console.delete(API).status_code < 300
    assert fleet.units(_records(app), "statistics", now) == [] and not store._made, "nothing of it stays in memory"

    app.state.accounts.create_user("tom", presets.PRESETS["full"])
    _send(_full(app, "tom"), uses=BOTH, system={"version": "23.0.1"})
    assert _said(app) == ["23.0.1"] and store._made
    app.state.admin_pages.lantern.delete_account("tom")
    assert _said(app) == [] and not store._made


def test_what_is_kept_is_let_go_every_hour(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _send(_full(app), uses=BOTH, system={"version": "23.0.1"})
    assert _said(app) and _records(app).store._made
    telemetry.sweeper(_records(app))()
    assert not _records(app).store._made


def test_the_shelf_is_the_same_until_the_library_or_atlas_changes(tmp_path: Path) -> None:
    projection = _bridge(tmp_path).state.runtime.projection
    first = Shelf.of(projection)
    assert Shelf.of(projection) is first
    projection._changed(None)  # what the library calls
    second = Shelf.of(projection)
    assert second is not first
    side = SimpleNamespace(data=object())
    projection.atlas = SimpleNamespace(sides={"switch": side})
    third = Shelf.of(projection)
    assert third is not second and Shelf.of(projection) is third
    side.data = object()  # another day of Atlas
    assert Shelf.of(projection) is not third


def test_a_page_about_every_console_is_made_out_of_the_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def where() -> str:
        return await admin.apart(lambda: threading.current_thread().name)

    assert asyncio.run(where()).startswith("pages")
    app = _bridge(tmp_path)
    boss, seen = _operator(app), set()
    plain = telemetry.consoles

    def noting(*args: Any, **how: Any) -> Any:
        seen.add(threading.current_thread().name.split("_")[0])
        return plain(*args, **how)

    monkeypatch.setattr(telemetry, "consoles", noting)
    for path in ("devices", "telemetry", ""):
        assert boss.get(f"/admin/{path}").status_code == 200
    assert seen == {"pages"}
