# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The game saves a bridge keeps itself: nothing lost by an update, both sides of a game that went two ways, what each
account sees and erases, and the room it has."""

from __future__ import annotations

import dataclasses
import json
import logging
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern import e2e
from lantern.digest import format_digest, sha256_hex
from lantern.models import Save
from lantern.server import FileSaveStore
from lantern.uid import new_uid

from lantern_bridge.__main__ import main
from lantern_bridge.admin import presets
from lantern_bridge.app import make_app
from lantern_bridge.config import Config, ConfigError, FolderSource, GameSaves, load, parse_saves, parse_text
from lantern_bridge.config import save as write_config
from lantern_bridge.game_saves import FOLDER, BridgeGameSaves, diverged, open_game_saves
from test_account_pages import _bridge, _console, _operator, _pair, _post, _signed

API = "/api/lantern/v1"
GAME = "0100ABCD00020000"
KEY_ID = "0a1b2c3d4e5f6071"
ZIP = b"PK\x05\x06" + bytes(18)


def _zip(mark: str) -> bytes:
    return ZIP + mark.encode()


def _send(console: TestClient, data: bytes, parents: str | None = None, encrypted: bool = False) -> Any:
    headers = {"Content-Type": "application/octet-stream", "Content-Digest": format_digest(sha256_hex(data))}
    if parents is not None:
        headers["Lantern-Save-Parents"] = parents
    if encrypted:
        headers["Lantern-Save-Encryption"] = f"{e2e.SCHEME}; key_id={KEY_ID}"
    return console.post(f"{API}/saves/{GAME}?platform=switch", content=data, headers=headers)


def _sealed(mark: str) -> bytes:
    return e2e.MAGIC + bytes.fromhex(KEY_ID) + mark.encode()


def _full(app: Any, user: str = "lea", name: str = "Switch") -> TestClient:
    return _console(app, _pair(app, user, name, presets.PRESETS["full"]))


def _ids(console: TestClient) -> set[str]:
    return {item["save_id"] for item in console.get(f"{API}/saves").json()["saves"]}


def _old(save_id: str, size: int) -> Save:
    return Save(
        platform="switch", title_id=GAME, save_id=save_id, created="2026-11-02T10:00:00Z", size=size,
        sha256=sha256_hex(_zip(save_id)),
    )  # fmt: skip


def test_a_bridge_without_aerofoil_keeps_saves_and_says_what_it_keeps(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console = _full(app)
    doc = console.get("/.well-known/lantern").json()
    assert doc["features"]["saves"] == 1
    limits = doc["limits"]
    assert limits["save_lineage"] is True and limits["saves_total_size"] == 2 << 30
    assert doc["features"]["encrypted_saves"] == 1
    sent = _send(console, _zip("a"), "none")
    assert sent.status_code == 201, sent.text
    assert sent.json()["parents"] == [] and _ids(console) == {sent.json()["save_id"]}


def test_an_update_keeps_what_was_there(tmp_path: Path) -> None:
    """The folder an AeroFoil's bridge filled before, read by a bridge that keeps saves on its own."""
    before = FileSaveStore(tmp_path / "state" / FOLDER)
    before.keep("lea", _old("s_before", len(_zip("s_before"))), _zip("s_before"))
    app = _bridge(tmp_path)
    console = _full(app)
    assert _ids(console) == {"s_before"}
    assert console.get(f"{API}/saves/{GAME}/s_before?platform=switch").content == _zip("s_before")


def test_two_sides_of_a_game_both_stay_and_the_page_says_so(tmp_path: Path) -> None:
    app = _bridge(tmp_path, saves=GameSaves(kept=1))
    lite, dock = _full(app, name="Lite"), _full(app, name="Dock")
    first = _send(lite, _sealed("first"), "none", encrypted=True).json()["save_id"]
    one = _send(lite, _sealed("lite"), first, encrypted=True).json()["save_id"]
    two = _send(dock, _sealed("dock"), first, encrypted=True).json()["save_id"]
    assert _ids(lite) == {one, two}  # one kept per game, but neither side is ever dropped
    page = _signed(app).get("/account/game-saves").text
    assert "went separate ways" in page and page.count("Went another way") == 2
    both = _send(dock, _sealed("chosen"), f"{one}, {two}", encrypted=True).json()["save_id"]
    page = _signed(app, "zoe").get("/account/game-saves").text
    assert "Nothing yet" in page and both not in page
    assert _ids(lite) >= {both}


def test_a_backup_that_says_nothing_is_never_counted_apart() -> None:
    a, b = _old("s_a", 1), _old("s_b", 1)
    assert diverged([a, b]) == set()
    head = dataclasses.replace(_old("s_c", 1), parents=[])
    assert diverged([a, head]) == set() and diverged([head, dataclasses.replace(a, parents=[])]) == {"s_a", "s_c"}


def test_an_account_downloads_and_erases_only_its_own(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console = _full(app)
    plain = _send(console, _zip("a")).json()["save_id"]
    closed = _send(console, _sealed("b"), encrypted=True).json()["save_id"]
    lea, zoe = _signed(app), _signed(app, "zoe")
    page = lea.get("/account/game-saves").text
    assert f"/account/game-saves/{plain}" in page and f"/account/game-saves/{closed}" not in page
    got = lea.get(f"/account/game-saves/{plain}")
    assert got.content == _zip("a") and "attachment" in got.headers["content-disposition"]
    assert zoe.get(f"/account/game-saves/{plain}").status_code == 404
    _post(zoe, "/account/game-saves/erase", id=plain)
    _post(lea, "/account/game-saves/erase")  # names nothing: erases nothing
    assert _ids(console) == {plain, closed}
    assert _post(lea, "/account/game-saves/erase", id=plain).status_code == 303
    assert _ids(console) == {closed}
    _send(console, _zip("c"))
    _post(lea, "/account/game-saves/erase", game=f"switch:{GAME}")
    assert _ids(console) == set()
    _send(console, _zip("d"))
    _post(lea, "/account/game-saves/erase", all="1")
    assert _ids(console) == set() and list((tmp_path / "state" / FOLDER / "archives").iterdir()) == []


def test_a_full_account_keeps_everything_and_takes_nothing_new(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    before = FileSaveStore(tmp_path / "state" / FOLDER)
    before.keep("lea", _old("s_big", (2 << 20) + 1), bytes((2 << 20) + 1))
    _bridge(tmp_path, saves=GameSaves(size_mib=1, account_mib=2))
    games: list[Any] = [FolderSource("games", tmp_path / "games")]
    config = Config(uid=new_uid(), name="Test shelf", atlas=False, update_check=False, sources=games,
                    saves=GameSaves(size_mib=1, account_mib=2))  # fmt: skip
    with caplog.at_level(logging.WARNING, "lantern_bridge.game_saves"):
        app = make_app(config, tmp_path / "state", run=False)  # the accounts are there: it is said at the start
    assert "more game saves than" in caplog.text
    console = _full(app)
    refused = _send(console, _zip("new"))
    assert refused.status_code == 413, refused.text
    assert _ids(console) == {"s_big"}
    assert "They are all kept" in _signed(app).get("/account/game-saves").text


def test_an_account_deleted_beside_the_server_stays_deleted(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console = _full(app)
    _send(console, _zip("a"))
    other = BridgeGameSaves(tmp_path / "state")  # the command line's
    other.forget("lea")
    app.state.accounts.create_user("max", presets.PRESETS["full"])
    assert _send(_full(app, "max"), _zip("z")).status_code == 201  # the server writes its index again
    assert BridgeGameSaves(tmp_path / "state").saves("lea") == []


def test_the_command_line_erases_the_saves_of_the_account_it_deletes(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _send(_full(app), _zip("a"))
    write_config(tmp_path / "state" / "config.toml", app.state.runtime.config)
    assert main(["account", "delete", "--config", str(tmp_path / "state" / "config.toml"), "lea", "--yes"]) == 0
    assert BridgeGameSaves(tmp_path / "state").saves("lea") == []


def test_an_index_of_a_newer_bridge_is_left_alone(tmp_path: Path) -> None:
    folder = tmp_path / "state" / FOLDER
    folder.mkdir(parents=True)
    newer = json.dumps({"schema": 99, "saves": [{"later": 1}], "uploads": {}})
    (folder / "index.json").write_text(newer)
    assert open_game_saves(tmp_path / "state") is None
    app = _bridge(tmp_path)
    assert app.state.runtime.unusable["saves"] == FOLDER
    assert not _full(app).get("/.well-known/lantern").json()["features"].get("saves")
    assert (folder / "index.json").read_text() == newer


def test_the_limits_have_bounds_and_a_page(tmp_path: Path) -> None:
    assert parse_saves(None) == GameSaves() == parse_text("").saves
    assert parse_saves({"kept": 3, "later": "x"}).table()["later"] == "x"
    for bad in ({"kept": 0}, {"kept": True}, {"size_mib": 20, "account_mib": 10}):
        with pytest.raises(ConfigError):
            parse_saves(bad)
    app = _bridge(tmp_path)
    boss = _operator(app)
    path = "/admin/config/saves"
    assert 'name="save_account_mib"' in boss.get(path).text
    form = {"name": "Test shelf", "save_size_mib": "64", "save_kept": "4", "save_account_mib": "512"}
    assert _post(boss, path, path, **form).status_code == 303
    kept = load(tmp_path / "state" / "config.toml").saves
    assert (kept.size_mib, kept.kept, kept.account_mib) == (64, 4, 512)
    assert _post(boss, path, path, **{**form, "save_size_mib": "600"}).status_code == 400
