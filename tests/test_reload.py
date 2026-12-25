# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A change of settings is applied with no restart: the server swaps itself for a new one."""

from __future__ import annotations

import asyncio
import re
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern._generated.models import Image
from lantern.server import MemoryLibrary
from lantern.server.file_index import Entry
from lantern.uid import new_uid

from lantern_bridge import reload as reload_module
from lantern_bridge import runtime as runtime_module
from lantern_bridge.app import make_app
from lantern_bridge.config import Config, FolderSource, RommSource, TinfoilSource, load, save
from lantern_bridge.runtime import Runtime
from lantern_bridge.sources.sheets import Picture, Sheet
from lantern_bridge.sources.tinfoil import Shop
from test_admin import _admin, _csrf


def _app(tmp_path: Path, *, run: bool = False) -> tuple[TestClient, Path]:
    games = tmp_path / "games"
    games.mkdir(parents=True, exist_ok=True)
    config = Config(
        uid=new_uid(), name="First name", atlas=False, update_check=False, sources=[FolderSource("games", games)]
    )
    path = tmp_path / "state" / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    save(path, config)
    app = make_app(config, tmp_path / "state", run=run, config_path=path)
    return TestClient(app, client=("127.0.0.1", 50000), follow_redirects=False), path


def _rename(path: Path, name: str) -> None:
    config = load(path)
    config.name = name
    save(path, config)


def test_a_save_from_the_pages_is_applied_with_no_restart(tmp_path: Path) -> None:
    client, _ = _app(tmp_path)
    admin = _admin(client)
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    page = admin.get("/admin/config")
    csrf = _csrf(page.text)
    assert "First name" in page.text and "was not applied" not in page.text
    reply = admin.post("/admin/config/general", data={"csrf": csrf, "name": "Second name", "rate": "0"})
    assert reply.status_code == 303, reply.text
    assert client.app.state.runtime is not runtime  # type: ignore[attr-defined]  # a new server runs
    page = admin.get("/admin/config")
    assert page.status_code == 200, "the administrator is still signed in"
    assert "Second name" in page.text and "was not applied" not in page.text
    assert client.app.state.runtime.config.name == "Second name"  # type: ignore[attr-defined]


def test_a_hand_edit_of_the_file_is_applied_when_the_server_looks(tmp_path: Path) -> None:
    client, path = _app(tmp_path)
    shell = client.app
    _rename(path, "Edited by hand")
    line = (1.0, "games", "added", "Moss Garden.nsp")
    shell.state.runtime.stats.changes.append(line)  # type: ignore[attr-defined]
    assert shell.state.runtime.config.name == "First name"  # type: ignore[attr-defined]
    assert asyncio.run(shell.reload()) is None  # type: ignore[attr-defined]
    assert shell.state.runtime.config.name == "Edited by hand"  # type: ignore[attr-defined]
    assert list(shell.state.runtime.stats.changes) == [line]  # type: ignore[attr-defined]
    assert asyncio.run(shell.reload()) is None  # type: ignore[attr-defined]  # nothing changed: nothing swapped


def test_the_pages_that_follow_the_old_server_are_told_at_once(tmp_path: Path) -> None:
    client, path = _app(tmp_path)
    shell = client.app
    _rename(path, "Second name")

    async def follow() -> None:
        with shell.state.runtime.pulse.listen() as changed:  # type: ignore[attr-defined]  # as their live stream does
            assert await shell.reload() is None  # type: ignore[attr-defined]
            await asyncio.wait_for(changed.wait(), 1)

    asyncio.run(follow())


def test_a_file_that_does_not_load_leaves_the_server_as_it_is_and_says_why(tmp_path: Path) -> None:
    client, path = _app(tmp_path)
    admin = _admin(client)
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    path.write_text("this is [not toml")
    problem = asyncio.run(client.app.reload())  # type: ignore[attr-defined]
    assert problem and client.app.state.runtime is runtime  # type: ignore[attr-defined]
    page = admin.get("/admin/config").text
    assert "was not applied" in page and "toml" in page.lower()
    _rename_back = Config(uid=runtime.config.uid, name="Mended", sources=runtime.config.sources)
    path.unlink()  # `save` keeps the keys of the file it replaces, and this one is broken
    save(path, _rename_back)
    assert asyncio.run(client.app.reload()) is None  # type: ignore[attr-defined]
    assert "was not applied" not in admin.get("/admin/config").text


def test_a_server_that_cannot_be_built_keeps_the_old_one(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    client, path = _app(tmp_path)
    shell = client.app
    runtime = shell.state.runtime  # type: ignore[attr-defined]
    real = shell._build  # type: ignore[attr-defined]

    def broken(config: Config, again: object) -> object:
        if config.name == "Broken":
            raise RuntimeError("no luck")
        return real(config, again)

    monkeypatch.setattr(shell, "_build", broken)
    _rename(path, "Broken")
    problem = asyncio.run(shell.reload())  # type: ignore[attr-defined]
    assert problem and "no luck" in problem and shell.state.runtime is runtime  # type: ignore[attr-defined]


def test_the_old_server_finishes_its_request_before_it_closes(tmp_path: Path) -> None:
    client, path = _app(tmp_path)
    shell = client.app
    old = shell.current  # type: ignore[attr-defined]
    closed: list[bool] = []
    original = shell._close_stores  # type: ignore[attr-defined]
    shell._close_stores = lambda app: (closed.append(True), original(app))  # type: ignore[attr-defined,func-returns-value]

    async def run() -> None:
        shell._busy[id(old)] = 1  # type: ignore[attr-defined]  # a download still going
        _rename(path, "Swapped")
        assert await shell.reload() is None  # type: ignore[attr-defined]
        await asyncio.sleep(0.3)
        assert not closed, "the old server is kept while it answers"
        shell._busy[id(old)] = 0  # type: ignore[attr-defined]
        await asyncio.sleep(0.5)
        assert closed, "and closed once it is done"

    asyncio.run(run())


def test_the_watcher_applies_a_hand_edit_by_itself(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(reload_module, "WATCH", 0.1)
    client, path = _app(tmp_path, run=True)
    with client:  # the lifespan starts the runtime and the watcher
        _rename(path, "Seen by the watcher")
        for _ in range(50):
            if client.app.state.runtime.config.name == "Seen by the watcher":  # type: ignore[attr-defined]
                break
            time.sleep(0.1)
        assert client.app.state.runtime.config.name == "Seen by the watcher"  # type: ignore[attr-defined]
        assert re.search(r"lantern-bridge-index", " ".join(t.name for t in __import__("threading").enumerate()))


GAME = "Calm Tide [0100CCCC00000000][v0].nsp"


def _stuck(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, Path, threading.Event]:
    """A bridge whose shop answered once, and does not any more until the event is set."""
    answers = threading.Event()
    answers.set()

    def scan(self: Shop) -> list[Entry]:
        assert answers.wait(20)
        return [Entry("games/" + GAME, 10, 0, 0)]

    monkeypatch.setattr(Shop, "scan", scan)
    monkeypatch.setattr(Shop, "stream", lambda *_: iter([b"0123456789"]))
    monkeypatch.setattr(runtime_module, "SHOP_WAIT", 1.0)
    config = Config(uid=new_uid(), name="First name", atlas=False, update_check=False)
    config.homebrew_sources = []
    config.sources = [TinfoilSource("shop", "http://shop.test/")]
    path = tmp_path / "state" / "config.toml"
    path.parent.mkdir(parents=True)
    save(path, config)
    client = TestClient(make_app(config, tmp_path / "state", run=True, config_path=path), client=("127.0.0.1", 50000))
    return client, path, answers


def _served(client: TestClient) -> int:
    return client.app.state.runtime.projection.served()[0]  # type: ignore[attr-defined,no-any-return]


def _until(done: Callable[[], bool]) -> None:
    for _ in range(200):
        if done():
            return
        time.sleep(0.05)
    raise AssertionError("it never came")


def test_the_library_stays_full_through_a_change_of_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, path, answers = _stuck(tmp_path, monkeypatch)
    with client:
        _until(lambda: _served(client) == 1)
        before = client.app.state.runtime  # type: ignore[attr-defined]
        answers.clear()
        try:
            _rename(path, "Second name")
            shell: Any = client.app
            assert client.portal is not None and client.portal.call(shell.reload) is None
            after = client.app.state.runtime  # type: ignore[attr-defined]
            assert after is not before and _served(client) == 1, "its games are there before the shop answers"
            assert after.listed and after.stats.sources["shop"].reachable, "what was seen of it still holds"
            assert [a.file for a in after.projection.library.apps()] == [
                a.file for a in before.projection.library.apps()
            ]
        finally:
            answers.set()


def test_the_library_is_full_before_the_first_read_of_a_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, path, answers = _stuck(tmp_path, monkeypatch)
    with client:
        _until(lambda: _served(client) == 1)
    answers.clear()
    again = TestClient(make_app(load(path), tmp_path / "state", run=True, config_path=path))
    try:
        with again:
            assert _served(again) == 1 and not again.app.state.runtime.listed  # type: ignore[attr-defined]
            answers.set()
    finally:
        answers.set()


def test_the_sheets_of_a_source_pass_to_the_next_library(tmp_path: Path) -> None:
    """Without them a game would lose its age rating, and a child would see it until the source is read again."""
    source = RommSource("romm", "http://romm.test/")
    uid = new_uid()

    def runtime(source: RommSource) -> Runtime:
        config = Config(uid=uid, sources=[source], atlas=False, update_check=False)
        made = Runtime(config, tmp_path / "state", MemoryLibrary())
        made.index.sync("romm", [Entry("games/" + GAME, 10, 0, 0)])
        for row in made.index.pending(1):
            made.index.set_hash(row, "ab" * 32)
        return made

    before = runtime(source)
    try:
        picture = Picture("cover", 10, 10, "1")
        before.projection.sheets["romm"] = {
            "0100CCCC00000000": Sheet("0100CCCC00000000", "Calm Tide", ratings=(("PEGI", "16"),), icon=picture)
        }
        assert before.projection.shop_images is not None
        ref = before.projection.shop_images.keep(b"\x89PNG", "png")
        name = before.projection.library.add_media(ref, "png")
        before.projection._pictures["romm", "cover"] = Image(url=f"/v1/media/{name}", sha256=ref.sha256)
        before.projection._picture_versions["romm", "cover"] = "1"
        before.projection.refresh()
        before.listed = True

        cold = runtime(source)
        cold.fill()
        assert cold.projection.served() == (0, 0), "no game is shown before its age rating can be known"
        cold.halt()
        cold.close()

        for now, pictured in ((source, True), (replace(source, url="http://moved.test/"), False)):
            after = runtime(now)
            after.fill(before)
            title = after.projection.title("0100CCCC00000000")
            assert title is not None and title.ratings and title.ratings[0].rating == "16"
            assert (title.icon is not None) is pictured, "the images of another address are asked again"
            assert (after.projection.library.media(name) is not None) is pictured
            after.halt()
            after.close()
    finally:
        before.halt()
        before.close()
