# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What an administrator writes in place of what the sources say of a game: it goes first, field by field, the sources
never write over it, it leaves with one gesture, and it is in the backup. The games are made up."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.uid import new_uid

from lantern_bridge import sheet_edits
from lantern_bridge.app import make_app
from lantern_bridge.config import Config, FolderSource
from lantern_bridge.sheet_edits import EditError, Store, parse, written
from test_admin import _admin, _as, _colleague, _csrf

GAME = "0100ABCD00010000"
PAGE = f"/admin/library/{GAME}/sheet"


def test_a_value_is_checked_and_written_back_as_it_was_read() -> None:
    assert parse("name", "  Moss\n Garden ") == "Moss Garden"
    assert parse("description", "One.\r\n\r\nTwo.") == "One.\n\nTwo."
    assert parse("release", "2026-03-21") == "2026-03-21"
    assert parse("genres", "rpg, puzzle") == ("rpg", "puzzle")
    assert parse("tags", "cosy, cosy, ,rain") == ("cosy", "rain")
    assert parse("players", "4") == (4, 4) and parse("players", "1 - 4") == (1, 4)
    assert written("players", (1, 4)) == "1-4" and written("players", (2, 2)) == "2"
    assert parse("summary", "   ") is None


@pytest.mark.parametrize(
    ("field", "text"),
    [
        ("name", "é" * 257),
        ("summary", "x" * 4097),
        ("release", "2026-02-30"),
        ("release", "21/03/2026"),
        ("genres", "cooking"),
        ("tags", ",".join(str(n) for n in range(33))),
        ("languages", "french"),
        ("players", "0"),
        ("players", "4-1"),
        ("players", "1-1000"),
        ("icon", "x"),
    ],
)
def test_a_value_a_sheet_cannot_carry_is_refused(field: str, text: str) -> None:
    with pytest.raises(EditError) as refused:
        parse(field, text)
    assert refused.value.field == field


def test_the_file_keeps_what_this_version_does_not_know(tmp_path: Path) -> None:
    path = tmp_path / sheet_edits.FILE
    path.write_text(json.dumps({"schema": 1, "made_by": "later", "titles": {GAME: {"name": "A", "colour": "red"}}}))
    store = Store(path)
    assert store.get(GAME) == {"name": "A"}
    assert store.put(GAME, {"summary": "Rain."}) == ["name", "summary"]
    kept = json.loads(path.read_text())
    assert kept["made_by"] == "later" and kept["titles"][GAME] == {"colour": "red", "summary": "Rain."}
    assert store.put(GAME, {"summary": "Rain."}) == []


@pytest.mark.parametrize("text", [json.dumps({"schema": 2, "titles": {}}), "{", json.dumps({"titles": {}})])
def test_a_file_that_cannot_be_used_is_never_written_over(tmp_path: Path, text: str) -> None:
    path = tmp_path / sheet_edits.FILE
    path.write_text(text)
    store = Store(path)
    assert store.locked and store.get(GAME) == {}
    with pytest.raises(OSError, match="left as it is"):
        store.put(GAME, {"name": "B"})
    assert path.read_text() == text


def test_no_file_is_nothing_written(tmp_path: Path) -> None:
    store = Store(tmp_path / sheet_edits.FILE)
    assert store.locked is None and store.get(GAME) == {}


def _served(tmp_path: Path) -> tuple[Any, TestClient]:
    """A bridge with one game, named by its file, and its administrator."""
    games = tmp_path / "games"
    games.mkdir()
    (games / f"Moss [{GAME}][v0].nsp").write_bytes(b"made up")
    config = Config(uid=new_uid(), sources=[FolderSource("games", games)], atlas=False, update_check=False)
    app = make_app(config, tmp_path / "state")
    app.state.runtime.cycle()
    return app, _admin(TestClient(app, client=("127.0.0.1", 50000), follow_redirects=False))


def test_what_is_written_is_served_first_and_leaves_with_one_gesture(tmp_path: Path) -> None:
    app, client = _served(tmp_path)
    runtime = app.state.runtime
    before = runtime.projection.title(GAME)
    assert before is not None
    token = _csrf(client.get(PAGE).text)

    edition = runtime.projection.edition
    saved = client.post(
        PAGE,
        data={
            "csrf": token,
            "name": "Moss Garden",
            "summary": "A garden.",
            "genre_puzzle": "on",
            "players": "1-2",
            "release": "2026-03-21",
        },
    )
    assert saved.status_code == 303 and saved.headers["location"] == f"/admin/library/{GAME}?m=sheet_saved"
    sheet = runtime.projection.title(GAME)
    assert (sheet.name, sheet.summary, sheet.genres, sheet.release) == (
        "Moss Garden",
        "A garden.",
        ["puzzle"],
        "2026-03-21",
    )
    assert (sheet.players.min, sheet.players.max) == (1, 2)
    assert runtime.projection.provenance[GAME]["name"] == "custom"
    assert runtime.projection.edition > edition

    runtime.cycle()  # the sources are read again: nothing written is lost
    assert runtime.projection.title(GAME).name == "Moss Garden"
    page = client.get(f"/admin/library/{GAME}").text
    assert "Moss Garden" in page and "Written here" in page
    assert "Moss Garden" in client.get("/admin/library").text

    client.post(PAGE, data={"csrf": token, "name": "Moss Garden", "summary": "A garden.", "revert": "name"})
    sheet = runtime.projection.title(GAME)
    assert sheet.name == before.name and sheet.summary == "A garden."
    client.post(PAGE, data={"csrf": token, "summary": "A garden.", "revert": "*"})
    assert runtime.projection.title(GAME).summary == before.summary
    assert runtime.sheet_edits.get(GAME) == {}
    assert "sheet_edited" in [e.kind for e in runtime.history.events()]


def test_a_wrong_value_saves_nothing_and_keeps_what_was_typed(tmp_path: Path) -> None:
    app, client = _served(tmp_path)
    token = _csrf(client.get(PAGE).text)
    refused = client.post(PAGE, data={"csrf": token, "name": "Moss Garden", "release": "soon"})
    assert refused.status_code == 400 and "Moss Garden" in refused.text and "soon" in refused.text
    assert app.state.runtime.sheet_edits.get(GAME) == {}
    assert client.post(PAGE, data={"name": "Moss Garden"}).status_code == 403  # no token of the form


def test_only_a_role_that_holds_the_right_changes_a_sheet(tmp_path: Path) -> None:
    app, client = _served(tmp_path)
    _colleague(client, "maya", "manager")
    manager = _as(client, "maya")
    assert manager.get(PAGE).status_code == 403
    assert manager.post(PAGE, data={"name": "Mine"}).status_code == 403
    assert "/sheet" not in manager.get(f"/admin/library/{GAME}").text
    assert app.state.runtime.sheet_edits.get(GAME) == {}
