# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Two bridges with one identity find out about each other, and one alone never finds itself."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from lantern_bridge import health, twins
from lantern_bridge.admin import attention
from lantern_bridge.config import About, Config, MailPlan
from lantern_bridge.copies import Record
from lantern_bridge.twins import Lookout, Twin
from test_account_pages import _bridge, _browser

UID = "0c9c2a8e-5d3a-4c7e-8b0a-6f1d2e3c4b5a"
SITE = "https://shelf.example.org"


def _asking(answer: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(answer))


def _saying(said: Any, status: int = 200) -> httpx.Client:
    return _asking(lambda _: httpx.Response(status, json=said))


def _config(**more: Any) -> Config:
    return Config(uid=UID, mail=MailPlan(site=SITE), announce=False, **more)


def test_the_bridge_says_which_one_it_is(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    Record(tmp_path / "state").set(restored={"count": 2})
    said = _browser(app).get(twins.PATH)
    config = app.state.runtime.config
    assert said.json() == {
        "schema": 1,
        "uid": config.uid,
        "instance": app.state.runtime.twins.instance,
        "restored": 2,
        "closed": False,
    }
    assert said.headers["cache-control"] == "no-store"
    client = _asking(lambda _: httpx.Response(200, content=said.content))
    there = Config(uid=config.uid, mail=MailPlan(site=SITE), announce=False)
    assert twins.look(there, app.state.runtime.twins.instance, client=client) is None  # its own address: itself
    assert twins.look(there, "another", client=client) == Twin(SITE, app.state.runtime.twins.instance, 2)


@pytest.mark.parametrize(
    "said",
    [
        {"schema": 1, "uid": "another", "instance": "x"},
        {"schema": 2, "uid": UID, "instance": "x"},  # newer than this version reads
        {"schema": True, "uid": UID, "instance": "x"},
        {"uid": UID, "instance": "x"},
        {"schema": 1, "uid": UID},
        {"schema": 1, "uid": UID, "instance": "x" * 65},
        {"schema": 1, "uid": UID, "instance": "x", "later": "y" * 5000},
        ["x"],
    ],
)
def test_an_answer_that_is_no_twins_is_none(said: Any) -> None:
    assert twins.look(_config(), "me", client=_saying(said)) is None


def test_a_field_this_version_does_not_know_is_skipped_and_a_failure_is_no_twin() -> None:
    said = {"schema": 1, "uid": UID, "instance": "x", "restored": "many", "later": 1}
    assert twins.look(_config(), "me", client=_saying(said)) == Twin(SITE, "x", 0)
    assert twins.look(_config(), "me", client=_saying(said, 404)) is None

    def down(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    assert twins.look(_config(), "me", client=_asking(down)) is None


def test_the_addresses_of_the_settings_and_of_the_network_are_asked() -> None:
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(404)

    config = _config(about=About(account_url="https://people.example.org/account"))
    config.announce = True
    twins.look(config, "me", client=_asking(answer), network=lambda uid: ["https://192.0.2.7/"] if uid == UID else [])
    assert asked == [f"{base}{twins.PATH}" for base in (SITE, "https://people.example.org", "https://192.0.2.7")]
    config.announce = False
    twins.look(config, "me", client=_asking(answer), network=lambda _: ["https://192.0.2.7/"])
    assert len(asked) == 5


def test_the_operator_is_told_until_the_twin_is_gone(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    runtime = app.state.runtime
    found: list[Twin | None] = [Twin(SITE, "other", 0)]
    runtime.twins = Lookout(runtime.config, lambda *_: found[0])
    assert not [c for c in health.run(runtime) if c.name == "twin"]
    runtime.twins.check()
    assert [c.status for c in health.run(runtime) if c.name == "twin"] == [health.WARN]
    item = next(i for i in attention.collect(runtime, [], False) if "identity" in i.text)
    assert item.detail == SITE
    found[0] = None
    for left in (True, True, False):  # one lost answer proves nothing
        assert (runtime.twins.check() is not None) == left
