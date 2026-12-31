# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A game whose age is not known yet is kept from the accounts with an age limit, and from them only."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from lantern.models import RatingCap
from lantern.uid import new_uid

from fake_romm import TOKEN, FakeRomm
from lantern_bridge import ages
from lantern_bridge.ages import Ages
from lantern_bridge.app import make_app
from lantern_bridge.config import Config, FolderSource, RommSource, Source
from lantern_bridge.sources.romm import Romm

FROST, MOSS = "0100ABCD00010000", "0100ABCD00020000"
FILES = {
    "roms/switch/Frost Garden/Frost Garden [0100ABCD00010000][v0].nsp": b"frost" * 40,
    "roms/switch/Moss Walk/Moss Walk [0100ABCD00020000][v0].nsp": b"moss" * 50,
}
#: Shown the games with no rating, as an age limit is by default.
CHILD = RatingCap(age=12)


class Bridge:
    """A bridge whose games are in a folder and whose sheets are in a RomM, which may be out."""

    def __init__(self, tmp_path: Path, *, out: bool = False, ages_out: bool = False) -> None:
        games = tmp_path / "games"
        games.mkdir(exist_ok=True)
        for path, data in FILES.items():
            (games / path.rsplit("/", 1)[-1]).write_bytes(data)
        self.out, self.ages_out = out, ages_out
        self.fake = FakeRomm(FILES)
        rated = {"igdb_metadata": {"age_ratings": [{"rating": "18", "category": "PEGI"}]}}
        self.fake.said["roms/switch/Frost Garden"] = {"name": "Frost", "metadatum": {"age_ratings": ["18"]}, **rated}
        sources: list[Source] = [
            FolderSource("games", games),
            RommSource("romm", "http://romm.test/", token_env="T", files=False),
        ]
        config = Config(uid=new_uid(), sources=sources, atlas=False, update_check=False, homebrew_sources=[])
        self.app = make_app(config, tmp_path / "state", run=False)
        self.runtime = self.app.state.runtime
        client = httpx.Client(transport=httpx.MockTransport(self._answer))
        self.runtime.shops["romm"] = Romm("http://romm.test/", token=TOKEN, files=False, client=client)
        accounts = self.app.state.accounts
        self.consoles = {}
        for name, cap in (("kid", CHILD), ("grown", None)):
            if accounts.user(name) is None:
                accounts.create_user(name, ["library", "account"])
                accounts.update_user(name, rating_cap=cap)
            token, _ = accounts.issue(name, "Switch", ["library", "account"])
            headers = {"authorization": f"Bearer {token}"}
            self.consoles[name] = TestClient(
                self.app, base_url="https://testserver", client=("203.0.113.50", 1), headers=headers
            )

    def _answer(self, request: httpx.Request) -> httpx.Response:
        if self.out or (self.ages_out and "with_provider_metadata=true" in str(request.url)):
            raise httpx.ConnectTimeout("slow")
        return self.fake.answer(request)

    def turn(self) -> None:
        self.runtime._shop_scanned.clear()
        self.runtime.cycle()
        self.runtime.cycle()

    def apps(self, name: str) -> dict[str, Any]:
        reply = self.consoles[name].get("/api/lantern/v1/apps?platform=switch")
        return {item["title_id"]: item for item in reply.json()["items"]}


def test_a_game_no_source_could_rate_yet_is_hidden_and_not_downloaded(tmp_path: Path) -> None:
    bridge = Bridge(tmp_path, out=True)
    bridge.turn()
    seen = bridge.apps("grown")
    assert set(seen) == {FROST, MOSS}, "somebody with no limit has the whole library"
    assert bridge.apps("kid") == {}
    kid = bridge.consoles["kid"]
    assert all(kid.get(app["file"]).status_code == 404 for app in seen.values())
    assert kid.get(f"/api/lantern/v1/titles/{FROST}?platform=switch").status_code == 404
    since = kid.get("/api/lantern/v1/changes?platform=switch").json()["since"]

    bridge.out = False
    bridge.turn()
    assert set(bridge.apps("kid")) == {MOSS}, "RomM rates one 18, and says it has no rating for the other"
    assert kid.get(seen[FROST]["file"]).status_code == 404 and kid.get(seen[MOSS]["file"]).status_code == 200
    told = kid.get("/api/lantern/v1/changes", params={"platform": "switch", "since": since}).json()
    assert [a["title_id"] for a in told["added"]] == [MOSS], "a console that asked before is told of it"


def test_what_was_known_before_holds_through_a_restart(tmp_path: Path) -> None:
    bridge = Bridge(tmp_path)
    bridge.turn()
    assert set(bridge.apps("kid")) == {MOSS}
    again = Bridge(tmp_path, out=True)
    again.turn()
    assert set(again.apps("kid")) == {MOSS} and set(again.apps("grown")) == {FROST, MOSS}
    new = tmp_path / "games" / "Calm Tide [0100ABCD00030000][v0].nsp"
    new.write_bytes(b"tide" * 9)
    again.runtime.rescan()
    again.turn()
    assert "0100ABCD00030000" in again.apps("grown") and "0100ABCD00030000" not in again.apps("kid")


def test_a_romm_that_lists_its_games_and_not_their_ages(tmp_path: Path) -> None:
    bridge = Bridge(tmp_path, ages_out=True)
    bridge.turn()
    assert set(bridge.apps("kid")) == {MOSS}, "only the game that has an age, not said yet, is kept"
    assert FROST not in Ages(tmp_path / "state" / ages.FILE).of("romm")


def test_a_source_that_leaves_does_not_take_the_ages_with_it(tmp_path: Path) -> None:
    bridge = Bridge(tmp_path)
    bridge.turn()
    bridge.runtime.projection.left("romm")
    bridge.runtime.projection.refresh()
    assert set(bridge.apps("kid")) == {MOSS}
    title = bridge.runtime.projection.title(FROST)
    assert title.name == "Frost Garden" and title.ratings, "its sheet went, the age stays"


def test_a_failed_read_keeps_what_was_said(tmp_path: Path) -> None:
    bridge = Bridge(tmp_path)
    bridge.turn()
    bridge.out = True
    bridge.turn()
    assert set(bridge.apps("kid")) == {MOSS}


def test_the_file_of_ages(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / ages.FILE
    said: dict[str, dict[str, ages.Ratings]] = {"romm": {FROST: (("PEGI", "18"),), MOSS: ()}}
    Ages(path).keep(said)
    assert Ages(path).of("romm") == said["romm"] and Ages(path).of("other") == {}
    document = json.loads(path.read_text())
    document["sources"]["romm"][MOSS] = "12"  # not ratings: not known, rather than none
    path.write_text(json.dumps({**document, "later": 1}))
    kept = Ages(path)
    assert set(kept.of("romm")) == {FROST}
    kept.keep({"romm": {}})
    assert json.loads(path.read_text())["later"] == 1
    path.write_text(newer := json.dumps({"schema": 2, "sources": {"romm": {FROST: []}}}))
    after = Ages(path)
    assert after.of("romm") == {}
    after.keep(said)
    assert path.read_text() == newer, "a file of a newer version is never written over"
    path.write_text("{")
    assert Ages(path).of("romm") == {} and "cannot be read" in caplog.text


def test_a_disk_that_refuses_the_file_is_no_failure(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    Ages(tmp_path / "gone" / ages.FILE).keep({"romm": {FROST: ()}})
    assert "cannot be written" in caplog.text
