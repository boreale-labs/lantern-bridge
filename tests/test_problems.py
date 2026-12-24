# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What needs attention, over time: one line for a problem, from its beginning to its end, and nobody's name."""

from __future__ import annotations

import ast
import logging
import os
import re
import shutil
import sqlite3
import stat
from pathlib import Path

import pytest
from lantern.server.title_requests import StoredRequest

from lantern_bridge import health
from lantern_bridge.admin import attention, watching
from lantern_bridge.admin.i18n import FR
from lantern_bridge.feeds import content, routes
from lantern_bridge.problems import AGAIN, FILE, KEEP, SCHEMA, SETTLED, ProblemsOff, Seen, Watch
from lantern_bridge.runtime import SourceState
from test_admin import _admin, _client
from test_attention import _pairings, _runtime

NAS = Seen("source:nas", "bad", "The source {name} does not answer", "/admin/sources", "nas")
ASKED = Seen("requests", "info", "Game requests wait for an answer", "/admin/requests", count=2, private=True)
T = 1_800_000_000.0


@pytest.fixture
def watch(tmp_path: Path) -> Watch:
    return Watch(tmp_path / FILE)


def _states(watch: Watch) -> list[tuple[str, float, float | None]]:
    return [(p.seen.key, p.began, p.ended) for p in watch.listed()]


def test_a_problem_is_told_when_it_begins_and_when_it_is_over(watch: Watch) -> None:
    (began,) = watch.look([NAS], set(), T)
    assert (began.seen, began.began, began.ended) == (NAS, T, None)
    for later in range(60, 3600, 60):
        assert watch.look([NAS], set(), T + later) == []
    assert watch.look([], set(), T + 3600) == []  # it may only flicker
    assert watch.look([], set(), T + 3600 + SETTLED - 1) == []
    (over,) = watch.look([], set(), T + 3600 + SETTLED)
    assert over.id == began.id and over.ended == T + 3600  # when it went, not when that was sure
    assert watch.look([], set(), T + 9000) == [] and _states(watch) == [("source:nas", T, T + 3600)]


def test_one_that_flickers_stays_one_line(watch: Watch) -> None:
    told = []
    for n in range(100):  # there for a minute, gone for a minute
        told += watch.look([NAS] if n % 2 == 0 else [], set(), T + n * 60)
    assert len(told) == 1 and _states(watch) == [("source:nas", T, None)]


def test_one_that_comes_back_soon_is_the_same_and_later_another(watch: Watch) -> None:
    (first,) = watch.look([NAS], set(), T)
    watch.look([], set(), T + 60)
    watch.look([], set(), T + 60 + SETTLED)
    (again,) = watch.look([NAS], set(), T + 60 + AGAIN)
    assert again.id == first.id and again.ended is None and again.changed == T + 60 + AGAIN
    gone = T + 120 + AGAIN
    watch.look([], set(), gone)
    watch.look([], set(), gone + SETTLED)
    (other,) = watch.look([NAS], set(), gone + AGAIN + 1)
    assert other.id != first.id and len(watch.listed()) == 2


def test_a_number_that_moves_is_kept_and_told_to_nobody(watch: Watch) -> None:
    watch.look([ASKED], set(), T)
    more = Seen(ASKED.key, ASKED.level, ASKED.text, ASKED.page, count=250, private=True)
    assert watch.look([more], set(), T + 60) == []
    (one,) = watch.listed()
    assert one.seen.count == 250 and one.changed == T


def test_one_that_turns_into_something_else_is_told_in_the_same_line(watch: Watch) -> None:
    (began,) = watch.look([NAS], set(), T)
    slow = Seen(NAS.key, "wait", "The source {name} is slow or unstable", NAS.page, "nas")
    (changed,) = watch.look([slow], set(), T + 60)
    assert changed.id == began.id and changed.seen == slow and changed.changed == T + 60


def test_what_cannot_be_told_yet_stands(tmp_path: Path) -> None:
    watch = Watch(tmp_path / FILE)
    watch.look([NAS], set(), T)
    watch.close()
    watch = Watch(tmp_path / FILE)  # the bridge started again, and nobody read the source since
    assert watch.look([], {"source:nas"}, T + 5000) == [] == watch.look([], {"source:nas"}, T + 9000)
    assert _states(watch) == [("source:nas", T, None)]


def test_those_that_go_on_come_first_and_old_ones_go(watch: Watch) -> None:
    watch.look([NAS], set(), T)
    watch.look([ASKED], set(), T + 60)
    watch.look([ASKED], set(), T + 60 + SETTLED)
    assert [key for key, _, _ in _states(watch)] == ["requests", "source:nas"]
    watch.look([ASKED, Seen("disk", "wait", "The disk of the bridge is nearly full", "/admin")], set(), T + KEEP + 9000)
    assert {key for key, _, _ in _states(watch)} == {"requests", "disk"}


def test_the_file_is_private_and_a_newer_one_is_left_alone(tmp_path: Path) -> None:
    Watch(tmp_path / FILE).close()
    assert os.name == "nt" or stat.S_IMODE((tmp_path / FILE).stat().st_mode) == 0o600  # Windows has no such modes
    with sqlite3.connect(tmp_path / FILE) as db:
        db.execute(f"PRAGMA user_version = {SCHEMA + 1}")
    db.close()
    before = (tmp_path / FILE).read_bytes()
    watch = Watch(tmp_path / FILE)
    assert watch.locked is not None
    with pytest.raises(ProblemsOff):
        watch.look([NAS], set(), T)
    with pytest.raises(ProblemsOff):
        watch.listed()
    watch.close()
    assert (tmp_path / FILE).read_bytes() == before


# -- what the bridge finds -------------------------------------------------------------------


def test_what_the_home_page_shows_is_followed_without_its_details(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _runtime(_admin(_client(tmp_path, sources=True)))
    assert watching.now(runtime, [], False) == ([], {"source:games", "scan:games"})  # nobody read it yet
    runtime.cycle(batch=1)
    assert watching.now(runtime, [], False) == ([], set())
    runtime.stats.sources["games"] = SourceState(reachable=False, error="http://nas.lan/secret refused")
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: shutil._ntuple_diskusage(100, 100, 1 << 20))
    found = {seen.key: seen for seen in watching.now(runtime, _pairings(40), True)[0]}
    assert found["source:games"].name == "games" and found["source:games"].level == attention.BAD
    assert found["pairings"].count == 40 and found["pairings"].private and "disk" in found and "restart" in found
    assert "Console 1" not in repr(found) and "secret" not in repr(found) and str(tmp_path) not in repr(found)


def test_a_thousand_requests_are_one_problem(tmp_path: Path) -> None:
    runtime = _runtime(_admin(_client(tmp_path, sources=True)))
    assert runtime.asks is not None
    for n in range(1000):
        title = f"0100ABCD{n % 300:04X}0000"
        runtime.asks.add(StoredRequest(f"r{n}", f"p{n}", "switch", title, "open", "2026-12-20T10:00:00Z"))
    waiting = [s for s in watching.now(runtime, [], False)[0] if s.key == "requests"]
    assert [s.count for s in waiting] == [300]


def test_each_pass_looks_and_a_failure_stops_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    runtime = _runtime(_admin(_client(tmp_path, sources=True)))
    runtime.cycle(batch=1)
    assert runtime.problems.listed() == []
    monkeypatch.setattr(
        health, "run", lambda _r: [health.Check("odd", health.WARN, "hm"), health.Check("index", health.FAIL, "bad")]
    )
    runtime.cycle(batch=1)
    assert {p.seen.key for p in runtime.problems.listed()} == {"odd", "index"}
    monkeypatch.setattr(watching, "now", lambda *_a: 1 / 0)
    with caplog.at_level(logging.ERROR):
        runtime.cycle(batch=1)
    assert "what needs attention could not be followed" in caplog.text
    runtime.close()


def test_every_text_has_its_french() -> None:
    """Whoever tells of a problem translates it, out of the sight of the test of the templates."""
    texts: set[str] = set()
    for module in (watching, content, routes):
        tree = ast.parse(Path(str(module.__file__)).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "t" and node.args:
                texts |= {a.value for a in node.args[:1] if isinstance(a, ast.Constant) and isinstance(a.value, str)}
            if module is watching and isinstance(node, ast.Tuple | ast.Assign | ast.Call):  # the lines of `now`
                inner = node.elts if isinstance(node, ast.Tuple) else node.args if isinstance(node, ast.Call) else ()
                said = [node.value, *inner] if isinstance(node, ast.Assign) else inner
                texts |= {
                    a.value
                    for a in said
                    if isinstance(a, ast.Constant) and isinstance(a.value, str) and re.match(r"[A-Z].* ", a.value)
                }
    assert "Consoles ask to connect" in texts and "Version {name} of the bridge is out" in texts and len(texts) > 20
    assert sorted(text for text in texts if text not in FR) == []
