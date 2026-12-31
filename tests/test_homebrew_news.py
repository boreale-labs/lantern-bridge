# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the operators hear of the homebrew followed: new versions, together, and what cannot be fetched for a day."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lantern.server.library import MemoryLibrary

from homebrew_host import SOURCE, Clock, nro, served
from lantern_bridge.config import HomebrewRepo
from lantern_bridge.open_source import folder_name
from lantern_bridge.releases import Releases
from test_homebrew_sources import _host
from test_releases import NRO, Fake, _releases

DAY = 86400.0
KEY = folder_name(SOURCE)


def _heard(releases: Releases) -> list[tuple[Any, ...]]:
    heard: list[tuple[Any, ...]] = []
    releases.event = lambda *a, **k: heard.append(a)
    return heard


def _newer(fake: Fake, tag: str) -> None:
    fake.tag, fake.etag, fake.asset_id = tag, f'"{tag}"', fake.asset_id + 1
    fake.assets = {"tool.nro": NRO + tag.encode()}


def test_the_first_release_read_is_no_news(tmp_path: Path) -> None:
    repo = HomebrewRepo("someone/tool")
    releases = _releases(tmp_path, Fake(), repo, library=MemoryLibrary())
    heard = _heard(releases)
    releases.check(repo)
    releases.announce()
    assert heard == []


def test_a_new_version_is_said_once_at_the_end_of_the_turn(tmp_path: Path) -> None:
    fake, repo = Fake(), HomebrewRepo("someone/tool")
    releases = _releases(tmp_path, fake, repo, library=MemoryLibrary())
    releases.check(repo)
    heard = _heard(releases)
    _newer(fake, "v1.1.0")
    releases.check(repo)
    assert heard == []  # with the others of the turn
    releases.announce()
    releases.check(repo, force=True)
    releases.announce()
    assert heard == [("homebrew_version", "com.github.someone.tool", "1.1.0")]


def test_a_failure_is_said_once_it_lasted_a_day_and_again_after_it_was_over(tmp_path: Path) -> None:
    fake, repo, now = Fake(), HomebrewRepo("someone/tool"), [1000.0]
    releases = _releases(tmp_path, fake, repo, library=MemoryLibrary())
    releases.clock = lambda: now[0]
    releases.check(repo)
    heard = _heard(releases)
    fake.status = 500
    for now[0] in (2000.0, 2000.0 + DAY - 1):
        releases.check(repo)
    assert heard == [] and not releases.status()[0]["lasting"]
    for now[0] in (2000.0 + DAY, 2000.0 + 2 * DAY):
        releases.check(repo)
    assert heard == [("homebrew_failing", "com.github.someone.tool")] and releases.status()[0]["lasting"]
    fake.status = 200
    releases.check(repo)
    assert not releases.status()[0]["lasting"]
    fake.status = 500
    releases.check(repo)
    assert len(heard) == 1  # a new failure waits its own day


def test_a_source_says_its_new_versions_together_and_nothing_of_the_first(tmp_path: Path) -> None:
    host, clock = _host("paper-lamp", "tide-clock"), Clock()
    service, _library = served(tmp_path, host, clock=clock)
    heard: list[tuple[Any, ...]] = []
    service.event = lambda *a, **k: heard.append(a)
    service.pass_()
    for ident in ("paper-lamp", "tide-clock"):
        service.choose(KEY, ident)
    service.pass_()
    assert heard == []
    for ident in ("paper-lamp", "tide-clock"):
        host.app(ident, nro(f"{ident} again"), version="2.0", date="2026-11-01")
    host.publish()
    clock.now += 25 * 3600
    service.pass_()
    assert sorted(heard) == [
        ("homebrew_version", "org.example.homebrew.paper-lamp", "2.0"),
        ("homebrew_version", "org.example.homebrew.tide-clock", "2.0"),
    ]


def test_a_source_file_that_cannot_be_fetched_for_a_day_is_said_once(tmp_path: Path) -> None:
    host, clock = _host("paper-lamp"), Clock()
    address = next(one for one in host.pages if "files.example.org" in one)
    host.pages[address] = b"something else"
    service, _library = served(tmp_path, host, clock=clock)
    heard: list[tuple[Any, ...]] = []
    service.event = lambda *a, **k: heard.append(a)
    service.pass_()
    service.choose(KEY, "paper-lamp")
    for _ in range(30):
        service.pass_()
        clock.now += 3600
    assert heard == [("homebrew_failing", "org.example.homebrew.paper-lamp")] and service.lasting() == 1
