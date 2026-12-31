# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The switches of *Downloads* and *Between bridges*: what is off stops, nothing is erased, and it all comes back."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from weakref import WeakKeyDictionary

import pytest

from lantern_bridge.config import save
from lantern_bridge.mirroring import BLOBS
from lantern_bridge.services import hidden_pages, on
from lantern_bridge.shares import EVERYTHING
from neighbourhood import Bridge, Net, net, sha
from test_companions import Pair as Companions_
from test_companions import told
from test_mirrors import Pair as Mirrored
from test_service_switches import _turn
from test_shares import give
from test_standby import Duo

__all__ = ["net"]


_OPERATORS: WeakKeyDictionary[Bridge, Any] = WeakKeyDictionary()


def _operator(bridge: Bridge) -> Any:
    if bridge not in _OPERATORS:  # the first one sets the bridge up
        _OPERATORS[bridge] = bridge.operator()
    return _OPERATORS[bridge]


def _keep(bridge: Bridge) -> None:
    """What a test set on the sources, written as the pages would have: a change of settings reads the file again."""
    save(bridge.runtime.state_dir / "config.toml", bridge.runtime.config)


def _off(bridge: Bridge, key: str) -> None:
    _turn(_operator(bridge), key, False)
    assert not on(bridge.runtime.config, key)


def _back(bridge: Bridge, key: str) -> None:
    _turn(_operator(bridge), key, True)


def test_downloads_off_takes_its_parts_and_their_pages(tmp_path: Path, net: Net) -> None:
    home = Bridge(net, tmp_path, "home")
    _off(home, "downloads")
    config = home.runtime.config
    assert not any(on(config, key) for key in ("cache", "queue", "mirrors", "offline"))
    assert {"kept", "queue", "mirrors"} <= hidden_pages(config)
    assert not home.app.state.cache.plan.enabled and home.app.state.mirrors.off
    _back(home, "downloads")
    assert on(home.runtime.config, "cache") and home.app.state.cache.plan.enabled and not home.app.state.mirrors.off


def test_the_page_of_the_linked_bridges_stays_while_the_companions_need_it(tmp_path: Path, net: Net) -> None:
    home = Bridge(net, tmp_path, "home")
    _off(home, "bridges")
    assert "bridges" not in hidden_pages(home.runtime.config)
    _off(home, "companions")
    assert "bridges" in hidden_pages(home.runtime.config)


@pytest.mark.parametrize("key", ["mirrors", "downloads"])
def test_mirrors_off_send_nobody_there_and_keep_the_copies(
    net: Net,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    key: str,
) -> None:
    pair = Mirrored(net, tmp_path, monkeypatch)
    _keep(pair.far)
    pair.home.take("Zoe")
    pair.accept()
    pair.full(pair.zoe)
    _off(pair.home, "mirrors")
    assert not pair.mirrors.any() and not pair.mirrors.accepted()
    pair.turn()  # answered as by a bridge that is down: nothing is erased over there
    assert set(pair.origin.copies) == {sha(pair.zoe)} and pair.far.app.state.cache.whole(sha(pair.zoe))
    _back(pair.home, "mirrors")
    assert pair.mirrors.any() and pair.mirror.state == "on"


def test_a_mirror_turned_off_gives_nothing(
    net: Net,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pair = Mirrored(net, tmp_path, monkeypatch)
    _keep(pair.far)
    pair.home.take("Zoe")
    pair.accept()
    pair.full(pair.zoe)
    grant = pair.grant(pair.zoe)["grant"]
    assert pair.ask(pair.zoe, grant).status_code == 200
    _off(pair.far, "mirrors")
    assert pair.far.app.state.mirroring.off
    assert pair.far.client.get(BLOBS + sha(pair.zoe), headers={"Lantern-Grant": grant}).status_code == 503
    assert pair.far.app.state.cache.whole(sha(pair.zoe))


@pytest.mark.parametrize("key", ["bridges", "between"])
def test_linked_bridges_off_give_nothing_and_cut_nobody(net: Net, tmp_path: Path, key: str) -> None:
    far = Bridge(net, tmp_path, "far")
    far.put("Lamp Post", "0100ABCD00030000")
    far.runtime.cycle()
    near = Bridge(net, tmp_path, "near", friends=("far",))
    give(far, EVERYTHING)
    near.join(far)
    near.look()
    assert near.names() == ["Lamp Post"]
    _off(far, key)
    near.look()
    assert near.names() == ["Lamp Post"] and near.error("far")  # as if down: the link stays
    _back(far, key)
    link = {"Authorization": "Bearer link-token"}
    far.accounts.add_token("link-token", "neighbour", "Their bridge", ["library"])
    assert far.client.get("/api/lantern/v1/apps?platform=switch", headers=link).status_code == 200


def test_linked_bridges_off_take_their_games_out_of_the_library(net: Net, tmp_path: Path) -> None:
    far = Bridge(net, tmp_path, "far")
    far.put("Lamp Post", "0100ABCD00030000")
    far.runtime.cycle()
    near = Bridge(net, tmp_path, "near", friends=("far",))
    near.put("Paper Boat", "0100ABCD00070000")
    give(far, EVERYTHING)
    near.join(far)
    near.look()
    assert near.names() == ["Lamp Post", "Paper Boat"]
    _off(near, "bridges")
    near.look()
    assert near.names() == ["Paper Boat"]
    _back(near, "bridges")
    near.look()
    assert near.names() == ["Lamp Post", "Paper Boat"]


def test_companions_off_tell_nothing(net: Net, tmp_path: Path) -> None:
    pair = Companions_(net, tmp_path)
    _keep(pair.home)
    pair.accept()
    pair.home.accounts.create_user("lea", ("library", "saves"))
    console = pair.console("lea")
    pair.turn()
    assert told(console)
    _off(pair.home, "companions")
    assert not told(console) and not pair.companions.places
    pair.home.accounts.create_user("mia", ("library",))
    pair.turn()
    assert pair.cabin.accounts.user("mia") is None
    _back(pair.home, "companions")
    pair.turn()
    assert pair.cabin.accounts.user("mia") is not None


def test_companions_off_give_the_copied_accounts_back_to_this_bridge(net: Net, tmp_path: Path) -> None:
    pair = Companions_(net, tmp_path)
    _keep(pair.home)
    pair.home.accounts.create_user("mia", ("library",))
    pair.accept()
    assert pair.copied.holds("mia")
    _off(pair.cabin, "companions")
    assert pair.copied.holds("mia") is None and pair.cabin.accounts.user("mia") is not None
    _back(pair.cabin, "companions")
    assert pair.copied.holds("mia")


def test_standby_off_leaves_and_takes_no_copy(
    net: Net,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    duo = Duo(net, tmp_path, monkeypatch)
    duo.accept()
    kept = len(duo.deposits.copies(duo.deposit))
    assert kept
    _off(duo.attic, "standby")
    assert duo.deposits.off and len(duo.deposits.copies(duo.deposit)) == kept
    duo.turn(duo.standby)
    assert duo.standby.places["attic"].error
    _off(duo.home, "standby")
    assert not duo.standby.places
