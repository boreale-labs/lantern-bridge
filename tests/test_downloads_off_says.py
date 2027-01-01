# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the pages say before kept games go, and on a source that is not read."""

from __future__ import annotations

from pathlib import Path

import pytest

from neighbourhood import Bridge, Net, net, sha
from test_mirrors import Pair as Mirrored
from test_service_switches_links import _off, _operator

__all__ = ["net"]


def test_the_switches_say_how_many_mirror_copies_go_too(
    net: Net, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pair = Mirrored(net, tmp_path, monkeypatch)
    pair.home.take("Zoe")
    pair.accept()
    pair.full(pair.zoe)
    said = "1 file kept here as a mirror of another bridge is deleted too"
    assert pair.far.app.state.cache.whole(sha(pair.zoe)) and pair.far.runtime.keeper.mirrored_here() == 1
    services = _operator(pair.far).get("/admin/config/services").text
    assert services.count(said) == 2  # the switch of Downloads and that of the kept games
    assert _operator(pair.far).get("/admin/config/cache").text.count(said) == 2  # the switch, and the folder
    assert said not in _operator(pair.home).get("/admin/config/services").text


def test_a_source_that_is_not_read_says_why(net: Net, tmp_path: Path) -> None:
    far = Bridge(net, tmp_path, "far")
    near = Bridge(net, tmp_path, "near", friends=("far",))
    near.join(far)
    why = "Not read while Linked bridges is off"
    assert why not in _operator(near).get("/admin/sources").text
    _off(near, "bridges")
    assert why in _operator(near).get("/admin/sources").text
