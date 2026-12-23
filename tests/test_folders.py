# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The folders of games the setup guide offers."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from lantern_bridge import folders
from lantern_bridge.folders import Found


def _put(root: Path, *names: str) -> None:
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(b"x")


def test_it_looks_where_people_put_games_and_not_in_the_system(tmp_path: Path) -> None:
    for name in ("etc", "usr", ".hidden", "books", "games", "mnt/nas", "media/usb", "home/sam/Switch", "home/sam/Mail"):
        (tmp_path / name).mkdir(parents=True)
    found = folders.places(tmp_path, tmp_path / "home" / "sam")
    names = [p.relative_to(tmp_path).as_posix() for p in found]
    assert sorted(names) == ["books", "games", "home/sam/Switch", "media/usb", "mnt/nas"]
    assert set(names[:2]) == {"games", "home/sam/Switch"}  # the likeliest first


def test_it_offers_the_narrowest_folder_that_holds_every_package(tmp_path: Path) -> None:
    _put(tmp_path, "nas/Photos/a.jpg", "nas/Switch/Base/a.nsp", "nas/Switch/Updates/b.NSZ", "nas/#recycle/c.xci")
    _put(tmp_path, "nas/Switch/Cut/d.xci.00", "nas/Switch/Cut/d.xci.01", "nas/Switch/Cut/e.nup.001", "books/b.pdf")
    found = folders.look([tmp_path / "nas", tmp_path / "books"], tmp_path / "state")
    assert found == [Found(str(tmp_path / "nas" / "Switch"), 4)]  # a package in parts is one, the bin is not looked at


def test_an_empty_folder_counts_only_by_its_name_and_the_bridge_s_own_never(tmp_path: Path) -> None:
    for name in ("games", "disk", "state"):
        (tmp_path / name).mkdir()
    _put(tmp_path, "state/kept.nsp")
    assert folders.look([tmp_path / x for x in ("games", "disk", "state")], tmp_path / "state") == [
        Found(str(tmp_path / "games"))
    ]


@pytest.mark.skipif(not hasattr(os, "getuid") or os.getuid() == 0, reason="root opens everything")
def test_a_folder_that_cannot_be_opened_is_told_last(tmp_path: Path) -> None:
    (tmp_path / "locked").mkdir(mode=0)
    (tmp_path / "games").mkdir()
    found = folders.look([tmp_path / "locked", tmp_path / "games"], tmp_path / "state")
    assert [f.readable for f in found] == [True, False]


def test_a_look_ends_on_time_and_is_kept_for_a_moment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _put(tmp_path, "games/a.nsp")
    assert folders.look([tmp_path / "games"], tmp_path / "state", seconds=0) == []
    monkeypatch.setattr(folders, "places", lambda home=None: [tmp_path / "games"])
    finder = folders.Finder(tmp_path / "state")
    assert finder() == [Found(str(tmp_path / "games"), 1)]
    _put(tmp_path, "games/b.nsp")
    assert finder()[0].files == 1  # the same page asked twice


@pytest.mark.parametrize(
    ("where", "taken", "name"),
    [
        ("/games", [], "games"),
        ("/mnt/nas/Jeux Switch/", [], "Jeux-Switch"),
        ("/games", ["games", "games-2"], "games-3"),
        ("http://shop.lan:8465/", [], "shop-lan-8465"),
        ("/", [], "games"),
        ("/本", [], "games"),
    ],
)
def test_a_source_nobody_named_has_the_name_of_its_place(where: str, taken: list[str], name: str) -> None:
    assert folders.name_for(where, taken) == name
