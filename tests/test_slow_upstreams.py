# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A slow or unstable shop: the other sources and the pages carry on, and the source shows as degraded, not down."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path

import httpx
import pytest
from lantern.server import MemoryLibrary

from lantern_bridge import health, metrics, mqtt
from lantern_bridge import runtime as runtime_module
from lantern_bridge.config import Config, FolderSource, Source, TinfoilSource
from lantern_bridge.runtime import Runtime, SourceState
from lantern_bridge.sources.tinfoil import Shop

BASE = "http://shop.test/"
NAME = "Calm Tide [0100CCCC00000000][v0].nsp"
GOOD = json.dumps({"files": [{"url": f"games/{NAME}", "size": 10}]}).encode()


def _ok(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200, content=GOOD, headers={"content-type": "application/json"})


def _cut(_: httpx.Request) -> httpx.Response:
    raise httpx.ReadError("the connection dropped in the middle of the answer")


def _state(runtime: Runtime, source: str = "shop") -> SourceState:
    return runtime.stats.sources[source]


def _runtime(tmp_path: Path, handler: Callable[[httpx.Request], httpx.Response], *, folder: bool = False) -> Runtime:
    sources: list[Source] = [TinfoilSource("shop", BASE)]
    if folder:
        games = tmp_path / "games"
        games.mkdir()
        (games / "Local Game [0100ABCD00030000][v0].nsp").write_bytes(b"x" * 100)
        sources.append(FolderSource("games", games))
    config = Config(uid="0c9c2a8e-5d3a-4c7e-8b0a-6f1d2e3c4b5a", sources=sources)
    runtime = Runtime(config, tmp_path / "state", MemoryLibrary())
    runtime.shops["shop"] = Shop(BASE, client=httpx.Client(transport=httpx.MockTransport(handler)))
    return runtime


def test_a_shop_that_never_answers_does_not_hold_back_the_other_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime_module, "SHOP_WAIT", 0.2)
    release = threading.Event()

    def stuck(request: httpx.Request) -> httpx.Response:
        release.wait(5)
        return _ok(request)

    runtime = _runtime(tmp_path, stuck, folder=True)
    shop = partial(_state, runtime)
    try:
        began = time.monotonic()
        runtime.cycle()
        assert time.monotonic() - began < 2.0  # the pass did not wait for the shop
        assert runtime.index.counts()["pending"] + runtime.index.counts()["hashed"] == 1  # the folder was read
        assert runtime.stats.sources["games"].reachable is True
        assert shop().reachable is None  # nothing known yet, nothing said
        release.set()
        for _ in range(50):  # the read ends in its own time and the next pass takes what it found
            runtime.cycle()
            if shop().reachable:
                break
            time.sleep(0.05)
        assert shop().reachable is True
        assert shop().latency is not None
    finally:
        release.set()
        runtime.index.close()


def test_a_shop_that_cuts_the_answer_is_degraded_before_it_is_down(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, _cut)
    shop = partial(_state, runtime)

    def kinds() -> list[str]:
        return [e.kind for e in reversed(runtime.history.events())]

    try:
        runtime.cycle()
        assert shop().degraded is True and shop().reachable is not False and "source_down" not in kinds()
        assert kinds().count("source_degraded") == 1
        for _ in range(runtime_module.DOWN_AFTER - 1):
            runtime.rescan()
            runtime.cycle()
        assert shop().reachable is False and shop().degraded is False
        assert kinds().count("source_down") == 1 and kinds().count("source_degraded") == 1
        runtime.shops["shop"] = Shop(BASE, client=httpx.Client(transport=httpx.MockTransport(_ok)))
        runtime.rescan()
        runtime.cycle()
        assert shop().reachable is True and shop().degraded is False and shop().failures == 0
        assert kinds().count("source_up") == 1
    finally:
        runtime.index.close()


def test_a_shop_that_comes_back_before_it_is_down_is_recovered_not_back(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, _cut)
    shop = partial(_state, runtime)
    try:
        runtime.cycle()
        runtime.shops["shop"] = Shop(BASE, client=httpx.Client(transport=httpx.MockTransport(_ok)))
        runtime.rescan()
        runtime.cycle()
        kinds = [e.kind for e in reversed(runtime.history.events())]
        assert shop().reachable is True and shop().degraded is False
        assert "source_recovered" in kinds and "source_up" not in kinds and "source_down" not in kinds
    finally:
        runtime.index.close()


def test_a_failing_shop_is_read_again_later_each_time_with_some_jitter(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, _cut)
    delays: list[float] = []
    try:
        for _ in range(4):
            runtime.rescan()
            runtime.cycle()
            delays.append(runtime.shop_delay("shop"))
        assert delays[0] < delays[1] < delays[2] < delays[3]
        assert delays[0] >= runtime_module.RETRY_FIRST * 0.8 and delays[0] <= runtime_module.RETRY_FIRST * 1.2
        assert all(d <= runtime_module.RETRY_MAX * 1.2 for d in delays)
    finally:
        runtime.index.close()


def test_a_shop_that_answers_slowly_is_degraded_and_its_time_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime_module, "SLOW_READ", 0.05)

    def slow(request: httpx.Request) -> httpx.Response:
        time.sleep(0.15)
        return _ok(request)

    runtime = _runtime(tmp_path, slow)
    shop = partial(_state, runtime)
    try:
        runtime.cycle()
        assert shop().reachable is True and shop().degraded is True
        assert (shop().latency or 0) >= 0.15
        assert [e.kind for e in runtime.history.events()].count("source_degraded") == 1
        runtime.shops["shop"] = Shop(BASE, client=httpx.Client(transport=httpx.MockTransport(_ok)))
        runtime.rescan()
        runtime.cycle()
        assert shop().degraded is False
    finally:
        runtime.index.close()


def test_degraded_shows_in_the_health_the_metrics_and_mqtt(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, _cut)
    shop = partial(_state, runtime)
    try:
        runtime.cycle()
        (check,) = [c for c in health.run(runtime) if c.name == "source:shop"]
        assert check.status == health.WARN and "degraded" in check.detail
        text = metrics.render(runtime)
        assert 'lantern_bridge_source_degraded{source="shop"} 1' in text
        document = mqtt.state(runtime)
        (shop,) = [s for s in document["sources"] if s["id"] == "shop"]
        assert shop["degraded"] is True and shop["up"] is False
    finally:
        runtime.index.close()
