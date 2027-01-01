# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the home page shows under the list: the state of the bridge, what people take, what came lately."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from lantern_bridge.account.diary import Download
from lantern_bridge.admin import home
from lantern_bridge.downloads import Taken
from lantern_bridge.runtime import Runtime, SourceState
from test_admin import _admin, _client

NOW = datetime(2026, 12, 20, 12, tzinfo=UTC)


def _state(runtime: Runtime, **changed: Any) -> dict[str, home.Line]:
    state = {"pending": 0, "hashed": 0, "total": 0, "pending_bytes": 0, "eta": None, "titles": 4, **changed}
    return {line.name: line for line in home.lines(runtime, state, "1.0.0", lambda n: f"{n:.0f} B", lambda n: f"{n} s")}


def _bridge(tmp_path: Path) -> Runtime:
    client = _admin(_client(tmp_path, sources=True))
    runtime: Runtime = client.app.state.runtime  # type: ignore[attr-defined]
    runtime.cycle(batch=1)
    return runtime


def test_a_bridge_that_works_says_so_line_by_line(tmp_path: Path) -> None:
    lines = _state(_bridge(tmp_path))
    assert list(lines) == ["Sources", "Games", "Disk", "Backup", "Access", "Version"]
    assert lines["Sources"].level == home.OK and lines["Sources"].at
    assert lines["Games"].text == "{count}, all verified" and lines["Games"].fields == {"count": 4}
    assert lines["Backup"].level == home.OFF and lines["Access"].text == "paired consoles only"


def test_the_sources_line_names_the_worst_first(tmp_path: Path) -> None:
    runtime = _bridge(tmp_path)
    runtime.stats.sources["games"] = SourceState(reachable=False, error="gone")
    line = _state(runtime)["Sources"]
    assert (line.level, line.fields) == (home.BAD, {"names": "games"})
    runtime.stats.sources.clear()
    line = _state(runtime)["Sources"]
    assert (line.level, line.text) == (home.WAIT, "not read yet: {names}")
    runtime.config.sources = []
    assert _state(runtime)["Sources"].href == "/admin/start"


def test_the_games_line_shows_how_far_the_verification_is(tmp_path: Path) -> None:
    runtime = _bridge(tmp_path)
    line = _state(runtime, pending=3, hashed=7, total=10, pending_bytes=900, eta=60)["Games"]
    assert (line.done, line.total, line.more) == (7, 10, "{size} to go, about {time}")
    assert _state(runtime, pending=3, hashed=7, total=10)["Games"].more == "{size} to go"
    assert _state(runtime, titles=0)["Games"].text == "no game yet"


def test_a_disk_nobody_can_read_and_an_open_access_are_said(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = _bridge(tmp_path)
    runtime.config.public = True
    assert _state(runtime)["Access"].level == home.INFO

    def gone(_path: object) -> None:
        raise OSError

    monkeypatch.setattr("lantern_bridge.health.run", lambda _r: [])
    monkeypatch.setattr(shutil, "disk_usage", gone)
    assert _state(runtime)["Disk"].text == "it cannot be read"


def _unit(*took: tuple[str, float]) -> Any:
    """A console that downloaded these things so many days ago."""
    lines = tuple(Download(what, (NOW - timedelta(days=ago)).isoformat(), ()) for what, ago in took)
    return SimpleNamespace(taken=Taken(lines, None))


def test_the_most_taken_games_come_from_the_consoles_that_share_and_from_this_week() -> None:
    names = {"A": "Alder", "B": "Birch", "C": "Cedar", "D": "Dune"}
    shelf: Any = SimpleNamespace(homebrew={"hb": SimpleNamespace(name="Lamp")}, title=names.get)
    units: list[Any] = [
        _unit(("B", 1), ("B", 2), ("A", 9), ("gone", 1)),
        _unit(("B", 1), ("hb", 3), ("D", 1)),
        _unit(("C", 1)),
        SimpleNamespace(taken=None),  # it shares nothing: it is not counted
    ]
    picks, sharing = home.most_taken(units, shelf, NOW)
    assert sharing == 3
    assert [(p.name, p.count) for p in picks] == [("Birch", 2), ("Cedar", 1), ("Dune", 1)]
    assert home.most_taken([_unit(("gone", 1))], shelf, NOW) == ([], 0)  # taken, but nobody can name it
    assert home.most_taken([_unit(("A", 9))], shelf, NOW) == ([], 1)
    assert home.most_taken([SimpleNamespace(taken=None)], shelf, NOW) == ([], 0)  # type: ignore[list-item]


def test_without_a_console_that_shares_the_page_has_no_such_block(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    client.app.state.runtime.cycle(batch=1)  # type: ignore[attr-defined]
    assert "Most downloaded this week" not in client.get("/admin/").text


def test_a_new_game_is_shown_once_with_its_link(tmp_path: Path) -> None:
    client = _client(tmp_path, sources=True)
    (tmp_path / "games" / "Frost Garden [0100ABCD00010000][v0].nsp").write_bytes(b"x" * 64)
    _admin(client)
    client.app.state.runtime.cycle()  # type: ignore[attr-defined]
    page = client.get("/admin/").text
    assert "New in the library" in page
    assert page.count('href="/admin/library/0100ABCD00010000"') == 1


def test_a_game_without_a_name_is_not_shown_as_new(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bare, named = "0100ABCD00010000", "0100ABCD00020000"
    came = [
        SimpleNamespace(id=i, name=n, code=0, version="1.0.0", at=NOW, source="")
        for i, n in ((bare, bare), (named, "Alder"))
    ]
    monkeypatch.setattr("lantern_bridge.arrivals.Arrivals.latest", lambda *_a, **_k: came)
    assert [p.name for p in home.lately(_bridge(tmp_path), NOW)] == ["Alder"]
