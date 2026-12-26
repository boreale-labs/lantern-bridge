# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What a console was given before the bridge started again still answers after it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lantern_bridge.app import make_app
from lantern_bridge.sealing import Sealer
from neighbourhood import Bridge, Net, net

__all__ = ["net"]

API = "/api/lantern/v1"
GAMES = {"Calm Tide": "0100ABCD00010000", "Lamp Post": "0100ABCD00020000", "Moss Town": "0100ABCD00030000"}


@pytest.fixture
def home(net: Net, tmp_path: Path) -> Bridge:
    bridge = Bridge(net, tmp_path, "home", public=True)
    for name, title_id in GAMES.items():
        bridge.put(name, title_id)
    bridge.runtime.cycle()
    return bridge


def again(bridge: Bridge) -> TestClient:
    """The same bridge, started again over the same state."""
    app = make_app(bridge.runtime.config, bridge.folder / "state", run=False)
    app.state.runtime.cycle()
    return TestClient(app, base_url="https://home")


def page(client: TestClient, **query: Any) -> Any:
    answer = client.get(f"{API}/apps", params={"platform": "switch", "page_size": 1, **query})
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_a_download_goes_on_at_the_same_address(home: Bridge) -> None:
    url = page(home.client)["items"][0]["file"]
    before = home.client.get(url)
    assert before.status_code == 200
    after = again(home).get(url, headers={"Range": "bytes=1000000-"})
    assert after.status_code == 206 and after.content == before.content[1000000:]


def test_a_list_read_page_by_page_goes_on(home: Bridge) -> None:
    first = page(home.client)
    after = again(home)
    second = page(after, cursor=first["next"])
    third = page(after, cursor=second["next"])
    assert [p["items"][0]["name"] for p in (first, second, third)] == list(GAMES) and third["next"] is None


def test_a_mark_of_before_is_too_old_rather_than_unknown(home: Bridge) -> None:
    since = home.client.get(f"{API}/changes", params={"platform": "switch"}).json()["since"]
    answer = again(home).get(f"{API}/changes", params={"platform": "switch", "since": since})
    assert (answer.status_code, answer.json()["code"]) == (410, "gone")


def test_a_list_is_not_said_empty_before_the_sources_that_rate_the_games_are_read(net: Net, tmp_path: Path) -> None:
    far = Bridge(net, tmp_path, "far", public=True)
    far.put("Calm Tide", GAMES["Calm Tide"])
    far.runtime.cycle()
    home = Bridge(net, tmp_path, "home", reads=("far",))
    home.join(far)
    home.look()
    assert home.take("Calm Tide").status_code == 200
    console = {"Authorization": "Bearer console-token"}
    home.client.headers.update(console)
    assert page(home.client)["total"] == 1
    app = make_app(home.runtime.config, home.folder / "state", run=False)
    runtime, after = app.state.runtime, TestClient(app, base_url="https://home", headers=console)
    runtime.fill()
    for path in ("apps", f"titles/{GAMES['Calm Tide']}", "sections"):
        early = after.get(f"{API}/{path}", params={"platform": "switch"})
        assert (early.status_code, early.headers.get("retry-after")) == (503, "3"), path
    assert after.get("/.well-known/lantern").status_code == 200
    runtime.cycle()
    assert page(after)["total"] == 1


def test_another_bridge_has_other_addresses(home: Bridge, net: Net, tmp_path: Path) -> None:
    other = Bridge(net, tmp_path, "cabin", public=True)
    other.put("Calm Tide", GAMES["Calm Tide"])
    other.runtime.cycle()
    ours, theirs = (page(b.client)["items"][0] for b in (home, other))
    assert ours["sha256"] == theirs["sha256"] and ours["file"] != theirs["file"]


def test_a_key_that_cannot_be_read_gives_secrets_for_this_run_only(tmp_path: Path) -> None:
    (tmp_path / "seal.key").write_text("not a key")
    assert Sealer(tmp_path).derive("files") != Sealer(tmp_path).derive("files")
    assert (tmp_path / "seal.key").read_text() == "not a key"
    (tmp_path / "seal.key").unlink()
    assert Sealer(tmp_path).derive("files") == Sealer(tmp_path).derive("files") != Sealer(tmp_path).derive("marks")
