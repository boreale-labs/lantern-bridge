"""The list at the top of the overview: what needs attention, most urgent first."""

from __future__ import annotations

import ast
import re
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from lantern.server.pairing import Pending

from lantern_bridge.admin import attention, home
from lantern_bridge.admin.i18n import FR
from lantern_bridge.runtime import Runtime, SourceState
from test_admin import _admin, _client
from test_observer import SEE, _with_observer


def _runtime(client: TestClient) -> Runtime:
    runtime: Runtime = client.app.state.runtime  # type: ignore[attr-defined]
    return runtime


def _pairings(count: int) -> list[Pending]:
    return [
        Pending(
            poll="p",
            id=f"pr_{n}",
            code=f"00{n}",
            device=f"Console {n}",
            scopes=("library",),
            key=None,
            until=0,
            created="2026-12-20T10:00:00Z",
            expires="2026-12-20T10:10:00Z",
            interval=5,
        )
        for n in range(count)
    ]


def test_a_quiet_bridge_has_nothing_to_deal_with(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    _runtime(client).cycle(batch=1)
    assert attention.collect(_runtime(client), [], False, paired=None) == []
    _runtime(client).config.public = True  # nobody needs to be paired
    assert attention.collect(_runtime(client), [], False, paired=0) == []
    assert "Needs your attention" not in client.get("/admin/").text


def test_the_most_urgent_comes_first_and_a_source_has_its_button(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    runtime = _runtime(client)
    runtime.cycle(batch=1)
    runtime.stats.sources["games"] = SourceState(reachable=False, error="gone")
    items = attention.collect(runtime, _pairings(2), True)
    assert [i.level for i in items] == sorted((i.level for i in items), key=attention._ORDER.get)  # type: ignore[arg-type]
    assert items[0].level == attention.BAD and items[0].scan == "games" and "gone" in items[0].detail
    page = client.get("/admin/").text
    assert "Needs your attention" in page and "The source games does not answer" in page
    assert re.search(r'name="source" value="games"', page) and "Read again" in page
    texts = {i.text for i in items}
    assert "{device} asks to connect" in texts and any("was not applied" in t for t in texts)


def test_every_kind_of_check_has_its_item(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _admin(_client(tmp_path, sources=False))
    runtime = _runtime(client)
    assert attention.collect(runtime, [], False)[0].text == "No source configured yet."
    client = _admin(_client(tmp_path / "other", sources=True))
    runtime = _runtime(client)
    runtime.cycle(batch=1)
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: shutil._ntuple_diskusage(100, 100, 1 << 20))
    runtime.stats.sources["games"].scanned = 1.0
    texts = {i.text for i in attention.collect(runtime, [], False)}
    assert {"The disk of the bridge is nearly full", "The source {name} has not been read for a while"} <= texts


def test_a_check_the_page_does_not_know_still_shows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from lantern_bridge import health

    client = _admin(_client(tmp_path, sources=True))
    runtime = _runtime(client)
    monkeypatch.setattr(
        health,
        "run",
        lambda _r: [
            health.Check("odd", health.WARN, "hm"),
            health.Check("index", health.FAIL, "bad"),
            health.Check("atlas", health.WARN, "old"),
        ],
    )
    texts = [i.text for i in attention.collect(runtime, [], False)]
    assert texts[0] == "The index of hashes is broken" and {
        "A check needs a look",
        "Atlas data is missing or old",
    } <= set(texts)


def test_every_text_has_its_french() -> None:
    """The page translates what these two modules say in English, out of the sight of the test of the templates."""
    texts: set[str] = set()
    for module, name, places in ((attention, "Item", (1,)), (home, "Line", (0, 2))):
        tree = ast.parse(Path(str(module.__file__)).read_text(encoding="utf-8"))
        said: list[ast.expr] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") in ("text", "more"):
                said.append(node.value)
            elif isinstance(node, ast.Call) and getattr(node.func, "id", "") == name:
                said += [node.args[n] for n in places]
                said += [k.value for k in node.keywords if k.arg in ("note", "link", "more")]
        for one in said:
            branches = [one.body, one.orelse] if isinstance(one, ast.IfExp) else [one]
            texts |= {c.value for c in branches if isinstance(c, ast.Constant) and isinstance(c.value, str)}
    texts -= {"", "{version}"}
    assert len(texts) > 50 and [t for t in sorted(texts) if t not in FR] == []


def test_the_observer_sees_the_list_but_not_the_buttons(tmp_path: Path) -> None:
    boss, eye = _with_observer(tmp_path)
    _runtime(boss).cycle(batch=1)
    _runtime(boss).stats.sources["games"] = SourceState(reachable=False, error="gone")
    page = eye.get("/admin/").text
    assert "The source games does not answer" in page and "Read again" not in page and SEE not in page
    assert "Read again" in boss.get("/admin/").text


def test_the_overview_blocks_come_alone_to_follow_the_server(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    runtime = _runtime(client)
    runtime.cycle(batch=1)
    runtime.config.public = True  # nobody needs to be paired
    page = client.get("/admin/").text
    assert 'data-live="/admin/?fragment=todo"' in page and 'data-live="/admin/?fragment=state"' in page
    quiet = client.get("/admin/?fragment=todo")
    assert quiet.status_code == 200 and "<html" not in quiet.text and "Needs your attention" not in quiet.text
    runtime.stats.sources["games"] = SourceState(reachable=False, error="gone")
    todo = client.get("/admin/?fragment=todo").text
    assert "The source games does not answer" in todo and "<html" not in todo
    state = client.get("/admin/?fragment=state").text
    assert "no answer from games" in state and "<html" not in state and 'class="state"' in state
    sources = client.get("/admin/sources?fragment=state").text
    assert "gone" in sources and "<html" not in sources and 'class="sources"' in sources
    assert "<html" in client.get("/admin/?fragment=nothing").text  # an unknown block is the whole page


def test_the_observer_may_follow_the_blocks_too(tmp_path: Path) -> None:
    boss, eye = _with_observer(tmp_path)
    _runtime(boss).cycle(batch=1)
    reply = eye.get("/admin/?fragment=state")
    assert reply.status_code == 200 and "1 source" not in reply.text and "Sources" in reply.text


def test_each_console_that_waits_has_a_line_and_one_more_counts_the_others(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path, sources=True))
    runtime = _runtime(client)
    runtime.cycle(batch=1)
    items = attention.collect(runtime, _pairings(5), False)
    assert [i.fields.get("device") for i in items] == ["Console 0", "Console 1", "Console 2", None]
    assert items[0].fields["code"] == "000" and items[-1].fields == {"count": 2}
    assert all(i.private and i.at for i in items[:3]) and items[-1].private


def test_a_console_that_waits_is_named_only_to_who_may_let_it_in(tmp_path: Path) -> None:
    boss, eye = _with_observer(tmp_path)
    _runtime(boss).cycle(batch=1)
    asked = {"schema": 1, "device": "Kitchen <b>Switch</b>", "scopes": ["library"]}
    assert boss.post("/api/lantern/v1/pairing", json=asked).status_code < 300
    page = boss.get("/admin/").text
    assert "Kitchen &lt;b&gt;Switch&lt;/b&gt; asks to connect" in page and "Check the code" in page
    assert "Everything works." in page and "Nothing is waiting for you." not in page
    for path in ("/admin/", "/admin/?fragment=todo"):
        page = eye.get(path).text
        assert "Kitchen" not in page and "Nothing is waiting for you." in page


def test_what_is_new_is_told_to_who_can_settle_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    boss, eye = _with_observer(tmp_path)
    _runtime(boss).cycle(batch=1)
    one = SimpleNamespace(id="x", text="New: a thing.", href="/admin/config", link="Settings")
    monkeypatch.setattr(_runtime(boss).news, "waiting", lambda _config: [one])
    assert "New: a thing." in boss.get("/admin/").text and "New: a thing." not in eye.get("/admin/").text
