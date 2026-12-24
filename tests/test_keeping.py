# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Which games are kept here before anybody asks: the pins, the new updates, and what is said of it."""

from __future__ import annotations

import json
import os
import shutil
import stat
import time
from math import inf
from pathlib import Path
from typing import Any

import pytest

from lantern_bridge import backup, game_cache, metrics
from lantern_bridge.actions import Refused, fill, pin
from lantern_bridge.admin import presets
from lantern_bridge.api import BASE
from lantern_bridge.api.rights import MEMBER_RIGHTS
from lantern_bridge.config import ApiPlan, CachePlan, FolderSource, load, parse_text
from lantern_bridge.keeping import FILE, MOST, Pins
from test_account_pages import _bridge, _operator
from test_api_reading import _bearer, _client, _member
from test_api_writing import _do, _journal
from test_game_cache import _disk
from test_game_cache_ahead import until
from test_telemetry import _full, _send

MOSS, TIDE = "0100ABCD00020000", "0100CCCC00000000"
UPDATE = "0100ABCD00020800"
ANY = CachePlan(ahead_from=0, ahead_to=0)


@pytest.fixture(autouse=True)
def tiny(monkeypatch: pytest.MonkeyPatch) -> None:
    """A disk with room, and games of a few bytes that count as taken."""
    _disk(monkeypatch, 1 << 40, 1 << 39)
    monkeypatch.setattr(game_cache, "TAKES", 1)


def _nas(tmp_path: Path, **settings: Any) -> Any:
    """A bridge whose games are in a slow folder, but one."""
    far, near = tmp_path / "nas", tmp_path / "games"
    for folder in (far, near):
        folder.mkdir(exist_ok=True)
    (far / f"Moss Garden [{MOSS}][v0].nsp").write_bytes(b"moss" * 100)
    (far / "Moss Garden DLC [0100ABCD00021001][v0].nsp").write_bytes(b"addon")
    (far / f"Calm Tide [{TIDE}][v0].nsp").write_bytes(b"tide" * 50)
    app = _bridge(
        tmp_path,
        sources=[FolderSource("nas", far, slow=True), FolderSource("games", near)],
        **{"cache": ANY, "remote_rate": 0.0, "api": ApiPlan(True, True, tuple(MEMBER_RIGHTS))} | settings,
    )
    (near / f"Moss Garden [{MOSS}][v0].nsp").unlink()
    (near / "Quick Kite [0100DDDD00000000][v0].nsp").write_bytes(b"kite")
    _look(app)
    return app


def _fill(app: Any, files: int = 1) -> None:
    """The cache reads so many files ahead, and checks them whole, as it does by itself."""
    cache = app.state.cache
    for _ in range(files):  # one at a time from a folder
        cache.fill()
        until(lambda: not cache._active)
    cache.prove()


def _look(app: Any) -> None:
    """The bridge reads its folders again."""
    app.state.runtime._scanned_at = None
    app.state.runtime.cycle(batch=50)


def _arrives(app: Any, tmp_path: Path, version: int = 65536) -> None:
    (tmp_path / "nas" / f"Moss Garden [{UPDATE}][v{version}].nsp").write_bytes(b"update %d" % version)
    _look(app)


def _wanted(app: Any) -> list[tuple[str, int, float]]:
    """What the cache is told to have: the file, its version, what it is worth."""
    runtime = app.state.runtime
    far = runtime.projection.far
    return [
        (far[o.remote.sha256][0].app_id, far[o.remote.sha256][0].version_code, round(o.worth, 1))
        for o in runtime.keeper.orders(app.state.cache)
    ]


def _asked(app: Any, title_id: str, consoles: int) -> None:
    """So many consoles took the game itself lately."""
    for sha256, (identity, _) in app.state.runtime.projection.far.items():
        if identity.app_id == title_id:
            for n in range(consoles):
                app.state.cache._ask(sha256, f"console {n}", time.time())


# -- a slow folder -------------------------------------------------------------------------------------------


def test_a_slow_folder_is_read_once_and_its_games_stay_without_it(tmp_path: Path) -> None:
    app = _nas(tmp_path)
    try:
        client = _client(app)
        console = _full(app)
        listed = console.get("/api/lantern/v1/apps?platform=switch").json()["items"]
        urls = {one["title_id"]: str(one["file"]) for one in listed if one["type"] == "base"}
        assert console.get(urls[MOSS]).content == b"moss" * 100
        app.state.cache.prove()
        assert app.state.cache.standing().games == 1  # the nearby folder's never are
        assert console.get(urls["0100DDDD00000000"]).content == b"kite"
        assert app.state.cache.standing().games == 1
        shutil.rmtree(tmp_path / "nas")  # the NAS is off
        assert console.get(urls[MOSS]).content == b"moss" * 100
        assert console.get(urls[TIDE]).status_code == 502
        assert client.get("/healthz").status_code in (200, 503)
    finally:
        app.state.cache.close()


def test_a_slow_folder_is_written_in_the_settings_and_comes_after_a_fast_one(tmp_path: Path) -> None:
    text = f'[[sources]]\nid = "nas"\nkind = "folder"\npath = "{(tmp_path / "nas").as_posix()}"\nslow = true\n'
    (source,) = parse_text(text).sources
    assert isinstance(source, FolderSource) and source.slow
    app = _nas(tmp_path)
    assert MOSS in {i.title_id for i, _ in app.state.runtime.projection.far.values()}
    (tmp_path / "games" / f"The same [{MOSS}][v0].nsp").write_bytes(b"moss" * 100)
    _look(app)
    assert MOSS not in {i.app_id for i, _ in app.state.runtime.projection.far.values()}, "the near copy is served"


# -- the pins ------------------------------------------------------------------------------------------------


def test_the_pins_are_written_in_order_and_read_again(tmp_path: Path) -> None:
    pins = Pins(tmp_path / FILE)
    assert pins.set(TIDE, True) and pins.set(MOSS, True) and not pins.set(MOSS, True)
    assert Pins(tmp_path / FILE).all() == [TIDE, MOSS]
    assert pins.set(TIDE, False) and not pins.set(TIDE, False) and Pins(tmp_path / FILE).all() == [MOSS]
    if os.name == "posix":
        assert stat.S_IMODE((tmp_path / FILE).stat().st_mode) == 0o600


def test_what_this_version_does_not_know_in_the_file_is_kept(tmp_path: Path) -> None:
    known = {"schema": 1, "later": {"a": 1}, "games": [{"title_id": MOSS, "note": "mine"}, {"title_id": "?"}, 3]}
    (tmp_path / FILE).write_text(json.dumps(known))
    pins = Pins(tmp_path / FILE)
    assert pins.all() == [MOSS] and pins.set(TIDE, True)
    said = json.loads((tmp_path / FILE).read_text())
    assert said["later"] == {"a": 1} and said["games"][0] == {"title_id": MOSS, "note": "mine"}


@pytest.mark.parametrize("text", ['{"schema": 2, "games": []}', "not json", "[]", '{"schema": true, "games": []}'])
def test_a_file_of_another_version_is_left_alone(tmp_path: Path, text: str) -> None:
    (tmp_path / FILE).write_text(text)
    pins = Pins(tmp_path / FILE)
    with pytest.raises(OSError, match="cannot be used"):
        pins.set(MOSS, True)
    assert pins.all() == [] and (tmp_path / FILE).read_text() == text


def test_the_pins_are_in_the_backup(tmp_path: Path) -> None:
    app = _nas(tmp_path)
    pin(app.state.runtime, MOSS, True)
    state, config, out = tmp_path / "state", tmp_path / "config.toml", tmp_path / "b.zip"
    config.write_text(f'uid = "{app.state.runtime.config.uid}"\n')
    app.state.cache.close()
    assert FILE in backup.make(state, config, out)
    fresh = tmp_path / "new"
    assert FILE in backup.restore(out, fresh, fresh / "config.toml")
    assert Pins(fresh / FILE).all() == [MOSS] and load(fresh / "config.toml")


# -- what is wanted ------------------------------------------------------------------------------------------


def test_a_pinned_game_comes_with_its_newest_update_and_its_dlc(tmp_path: Path) -> None:
    app = _nas(tmp_path)
    runtime, cache = app.state.runtime, app.state.cache
    try:
        assert _wanted(app) == []
        pin(runtime, MOSS, True)
        assert _wanted(app) == [(MOSS, 0, inf), ("0100ABCD00021001", 0, inf)]
        _arrives(app, tmp_path)
        _arrives(app, tmp_path, 131072)
        assert [w[:2] for w in _wanted(app)] == [(MOSS, 0), (UPDATE, 131072), ("0100ABCD00021001", 0)]
        _fill(app, 3)
        said = cache.standing()
        assert (said.games, said.waiting) == (3, 0) and said.early == said.read == 400 + 13 + 5
        assert runtime.stats is not None and f"lantern_bridge_kept_early_bytes_total {said.early}" in metrics.render(
            runtime
        )
    finally:
        cache.close()


def test_a_new_update_is_read_before_the_consoles_that_took_the_game_ask(tmp_path: Path) -> None:
    app = _nas(tmp_path)
    try:
        _asked(app, MOSS, 2)
        _arrives(app, tmp_path)
        assert _wanted(app) == []  # two consoles only
        _asked(app, MOSS, 4)  # two of them for the second time today
        assert _wanted(app) == [(UPDATE, 65536, 4.0)]
        app.state.runtime.config.cache = CachePlan(ahead=False)
        assert _wanted(app) == []
    finally:
        app.state.cache.close()


def test_an_update_that_was_there_already_or_came_long_ago_is_not_new(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _nas(tmp_path)
    runtime = app.state.runtime
    try:
        _arrives(app, tmp_path)
        _asked(app, MOSS, 5)
        came = runtime.history.arrival(UPDATE, 65536)
        assert came is not None and _wanted(app) == [(UPDATE, 65536, 5.0)]
        monkeypatch.setattr(runtime.history, "arrival", lambda *_: came - game_cache.HALF_LIFE)
        assert _wanted(app) == [(UPDATE, 65536, 2.5)]  # worth half as much two weeks later
        monkeypatch.setattr(runtime.history, "arrival", lambda *_: came - 2 * game_cache.HALF_LIFE)
        assert _wanted(app) == []
        monkeypatch.setattr(runtime.history, "arrival", lambda *_: None)
        assert _wanted(app) == []
    finally:
        app.state.cache.close()


def test_the_consoles_that_say_they_are_behind_count_if_they_agreed(tmp_path: Path) -> None:
    app = _nas(tmp_path)
    try:
        held = [{"title_id": MOSS, "app_id": MOSS, "type": "base", "version_code": 0}]
        for name in ("tom", "mia", "ugo"):
            app.state.accounts.create_user(name, presets.PRESETS["full"])
        _arrives(app, tmp_path)
        for name in ("lea", "tom", "mia"):
            assert _send(_full(app, name), uses=["statistics"], apps=held).status_code < 300
        assert _send(_full(app, "ugo"), uses=["view"], apps=held).status_code < 300  # did not agree to be counted
        app.state.runtime.keeper._looked = None
        assert _wanted(app) == [(UPDATE, 65536, 3.0)]
    finally:
        app.state.cache.close()


# -- the pages -----------------------------------------------------------------------------------------------


def _csrf(page: str) -> str:
    return page.split('name="csrf" value="', 1)[1].split('"', 1)[0]


def test_the_page_says_what_is_kept_and_why_and_pins(tmp_path: Path) -> None:
    app = _nas(tmp_path, cache=CachePlan(ahead_from=1, ahead_to=1))
    runtime, cache = app.state.runtime, app.state.cache
    try:
        boss = _operator(app)
        assert "Nothing is kept yet" in boss.get("/admin/library/kept").text
        sheet = boss.get(f"/admin/library/{MOSS}").text
        assert "This game comes from far" in sheet and "Pinned: this game" not in sheet
        assert "This game comes from far" not in boss.get("/admin/library/0100DDDD00000000").text
        done = boss.post(f"/admin/library/{MOSS}/keep", data={"csrf": _csrf(sheet), "keep": "1"})
        assert done.headers["location"] == f"/admin/library/{MOSS}?m=pinned"
        assert "Pinned: this game" in boss.get(done.headers["location"]).text
        page = boss.get("/admin/library/kept").text
        assert "it always stays" in page and "not here yet" in page and "2 files are about to be read ahead" in page
        _fill(app, 2)
        _asked(app, TIDE, 1)
        cache._ask("f" * 64, "x", time.time())
        page = boss.get("/admin/library/kept?fragment=1").text
        assert "<html" not in page and "not here yet" not in page and "was read before anybody asked" in page
        assert "2 whole games" in page
        cache.trouble = "unwritable"
        assert "The bridge cannot write in" in boss.get("/admin/library/kept").text
        cache.trouble = "full"
        assert "The disk is nearly full" in boss.get("/admin/library/kept").text
        cache.trouble = ""
        assert "Moss Garden" not in boss.get("/admin/library/kept?kind=ahead").text.split('id="results"', 1)[1]
        back = boss.post(
            f"/admin/library/{MOSS}/keep", data={"csrf": _csrf(page), "keep": "0", "back": "kept", "next": "?q=moss"}
        )
        assert back.status_code == 303 and back.headers["location"].startswith("/admin/library/kept?")
        assert runtime.keeper.pins.all() == []
        kinds = [e.kind for e in runtime.history.events(10)]
        assert kinds[:2] == ["unpinned", "pinned"]
        assert "Game pinned" in boss.get("/admin/activity").text
    finally:
        cache.close()


def test_the_hours_and_the_button_that_does_not_wait_for_them(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _nas(tmp_path, cache=CachePlan())
    noon = time.struct_time((2026, 1, 1, 12, 0, 0, 3, 1, 0))
    try:
        boss = _operator(app)
        pin(app.state.runtime, TIDE, True)
        with monkeypatch.context() as patched:
            patched.setattr(time, "localtime", lambda *_: noon)
            page = boss.get("/admin/library/kept").text
            assert "1 file will be read ahead between 01:00 and 07:00" in page and "Read them now" in page
            asked = boss.post("/admin/library/kept/now", data={"csrf": _csrf(page)})
            assert asked.headers["location"].endswith("/library/kept?m=read_ahead")
            _fill(app)
            assert app.state.cache.standing().games == 1
            assert "Read them now" not in boss.get("/admin/library/kept").text
    finally:
        app.state.cache.close()


def test_a_folder_becomes_slow_and_fast_again_on_the_page(tmp_path: Path) -> None:
    from test_admin_pages import _settings

    client, path = _settings(tmp_path)
    page = client.get("/admin/library/kept").text
    assert "All your sources are fast folders" in page
    csrf = _csrf(client.get("/admin/sources").text)
    for on in (True, False):
        done = client.post("/admin/config/sources/games/slow", data={"csrf": csrf, "slow": "1" if on else "0"})
        assert done.status_code == 303
        (source,) = load(path).sources
        assert isinstance(source, FolderSource) and source.slow == on
        assert ("slow folder</span>" in client.get("/admin/sources").text) == on


def test_only_a_far_game_can_be_pinned_and_so_many(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _nas(tmp_path)
    runtime = app.state.runtime
    with pytest.raises(Refused) as refused:
        pin(runtime, "0100DDDD00000000", True)
    assert refused.value.code == "gone" and not pin(runtime, "0100DDDD00000000", False)
    monkeypatch.setattr(runtime.keeper.pins, "all", lambda: ["x"] * MOST)
    with pytest.raises(Refused, match="Too many"):
        pin(runtime, MOSS, True)
    fill(runtime)
    fill(runtime)
    assert len([e for e in runtime.history.events(10) if e.kind == "read_ahead"]) == 1


# -- the API -------------------------------------------------------------------------------------------------


def test_the_api_says_and_does_the_same(tmp_path: Path) -> None:
    app = _nas(tmp_path)
    cache = app.state.cache
    try:
        assert _do(app, "GET", "/cache", None, "status.read")["games"] == 0
        assert _do(app, "PUT", f"/cache/pins/{MOSS.lower()}", None, "library.write") == {
            "schema": 1,
            "title_id": MOSS,
            "pinned": True,
        }
        _do(app, "PUT", f"/cache/pins/{MOSS}")
        assert _journal(app, "pinned") == [(MOSS, "", True)]
        assert _do(app, "PUT", "/cache/pins/0100DDDD00000000", status=404)["code"] == "not_found"
        assert _do(app, "PUT", "/cache/pins/nothing", status=400)["code"] == "bad_request"
        assert _do(app, "GET", "/cache")["waiting"] == 2
        _do(app, "POST", "/cache/read", None, "status.run", status=202)
        _fill(app, 2)
        first = _do(app, "GET", "/cache/files?page_size=1", None, "library.read")
        assert first["total"] == 2 and first["items"][0]["title_id"] == MOSS
        rest = _do(app, "GET", f"/cache/files?page_size=1&cursor={first['next']}", None, "library.read")
        lines = first["items"] + rest["items"]
        assert {(x["type"], x["why"], x["state"], x["held"], x["source"]) for x in lines} == {
            ("base", "pinned", "whole", 400, "nas"),
            ("dlc", "pinned", "whole", 5, "nas"),
        }
        assert not _do(app, "DELETE", f"/cache/pins/{MOSS}")["pinned"]
        _do(app, "DELETE", f"/cache/pins/{MOSS}")
        assert {x["why"] for x in _do(app, "GET", "/cache/files")["items"]} == {"before"}
        assert {s["id"]: s["slow"] for s in _do(app, "GET", "/sources")["items"]} == {"nas": True, "games": False}
        for path in ("/cache", "/cache/files"):
            assert _client(app).get(BASE + path, headers=_member(app)).status_code == 403
        assert _client(app).put(f"{BASE}/cache/pins/{MOSS}", headers=_bearer(app, "library.read")).status_code == 403
        cache.configure(CachePlan(enabled=False))
        assert _do(app, "GET", "/cache")["enabled"] is False
    finally:
        cache.close()
