# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The top of the home page: its title, the downloads that cross the bridge and the houses of the consoles."""

from __future__ import annotations

import re
import time
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lantern_bridge.admin import opening
from lantern_bridge.history import History
from lantern_bridge.runtime import SourceState
from lantern_bridge.traffic import Client, Traffic, Transfer
from test_admin import _admin, _client
from test_observer import _with_observer

FILE = "/api/lantern/v1/files/abc"


def _piece(traffic: Traffic, start: int, size: int, sent: int, asked: str | None = None, path: str = FILE) -> Transfer:
    transfer = traffic.begin("192.0.2.4", "GET", path, asked)
    traffic.cross(transfer, start, size)
    traffic.sent(transfer, sent)
    return transfer


def test_a_file_asked_in_pieces_never_goes_back() -> None:
    traffic, seen = Traffic(), []
    for start in range(0, 100, 25):
        transfer = _piece(traffic, start, 100, 0, f"bytes={start}-{start + 24}")
        seen.append(traffic.crossings()[0].sent)
        traffic.sent(transfer, 25)
        traffic.end(transfer, "app")
        seen.append(traffic.crossings()[0].sent)
    assert seen == [0, 25, 25, 50, 50, 75, 75, 100]
    done = traffic.last_crossing()
    assert done is not None and done.done and len(traffic.crossings()) == 1


def test_pieces_sent_at_once_or_twice_count_each_byte_once() -> None:
    traffic = Traffic()
    _piece(traffic, 0, 100, 10)
    _piece(traffic, 50, 100, 10, "bytes=50-99")
    traffic.end(_piece(traffic, 0, 100, 30), "app")
    assert traffic.crossings()[0].sent == 40


def test_a_download_taken_up_again_starts_where_it_was_left() -> None:
    traffic = Traffic()
    _piece(traffic, 60, 100, 5, "bytes=60-")
    assert traffic.crossings()[0].sent == 65
    other = Traffic()  # the end of a file, read on its own: nothing says the rest is there
    _piece(other, 60, 100, 5, "bytes=60-99")
    assert other.crossings()[0].sent == 5


def test_only_files_cross_and_they_leave_when_nothing_follows() -> None:
    traffic = Traffic()
    _piece(traffic, 0, 100, 10, path="/api/lantern/v1/library")
    assert traffic.crossings() == []
    transfer = _piece(traffic, 0, 100, 10)
    traffic.end(transfer, "app")
    assert len(traffic.crossings()) == 1 and traffic.crossings(pause=0) == []
    assert traffic.last_crossing() is None  # it did not arrive


def test_a_file_taken_twice_starts_over() -> None:
    traffic = Traffic()
    traffic.end(_piece(traffic, 0, 100, 100), "app")
    _piece(traffic, 0, 100, 5)
    assert traffic.crossings()[0].sent == 5


def test_the_answers_of_the_library_say_which_part_of_a_file_they_are(tmp_path: Path) -> None:
    with (tmp_path / "x").open("wb") as file:
        file.write(b"0" * 100)
    from starlette.applications import Starlette
    from starlette.responses import FileResponse
    from starlette.routing import Route

    from lantern_bridge.traffic import TrafficMiddleware

    traffic = Traffic(history=History(tmp_path / "activity.sqlite3"))
    app = Starlette(routes=[Route(FILE, lambda _r: FileResponse(tmp_path / "x"))])
    client = TestClient(TrafficMiddleware(app, traffic))
    client.get(FILE, headers={"range": "bytes=0-39"})
    assert (traffic.crossings()[0].sent, traffic.crossings()[0].size) == (40, 100)
    client.get(FILE, headers={"range": "bytes=40-99"})
    assert traffic.last_crossing() is not None and traffic.sent_today() == 100


@pytest.mark.parametrize("look", opening.LOOKS)
@pytest.mark.parametrize("shares", [(0, 0, 0), (0.5, 0.5, 0.51), (1, 1, 1), (0.9, 0.1, 0.92), (0.4,), ()])
def test_the_covers_stand_apart_and_on_the_bridge(look: opening.Look, shares: tuple[float, ...]) -> None:
    at = opening.places(shares, look)
    assert all(look.left <= x <= look.right for x in at)
    stood = sorted(at)
    assert all(b - a >= look.room - 0.2 for a, b in pairwise(stood))
    assert [at[i] for i in sorted(range(len(at)), key=lambda i: shares[i])] == stood  # nobody overtakes


def _device(name: str, used: str | None = None) -> Any:
    return SimpleNamespace(id=name.lower(), device=name, last_used=used)


def test_a_house_is_lit_while_its_console_is_there() -> None:
    devices = [_device("Den"), _device("Attic"), _device("Car"), _device("Bed", "2026-01-01T00:00:00Z")]
    clients = [Client(f"device:{n}", "", "", 0, last) for n, last in (("den", 990.0), ("attic", 100.0))]
    found = opening.houses(devices, clients, ["device:car"], True, now=1000.0)
    assert len(found) == 3 and [h.name for h in found] == sorted(h.name for h in found)
    assert {h.name for h in found if h.lit} == {"Bed", "Car", "Den"}  # Bed was used later than this made-up now
    assert all(h.name == "" for h in opening.houses(devices, clients, [], False, now=1000.0))


def _bridge(tmp_path: Path) -> tuple[TestClient, Any]:
    client = _admin(_client(tmp_path, sources=True))
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    runtime.cycle(batch=1)
    return client, runtime


def test_a_calm_bridge_and_a_new_one(tmp_path: Path) -> None:
    client, runtime = _bridge(tmp_path)
    page = client.get("/admin/").text
    assert "Everything works</h1>" in page and "Nothing is crossing the bridge right now" in page
    runtime.config.sources.clear()
    page = client.get("/admin/").text
    assert "Your bridge is ready</h1>" in page and "No source configured yet." not in page
    assert page.count('href="/admin/start">Start the setup') == 1


def test_a_download_crosses_the_bridge(tmp_path: Path) -> None:
    client, runtime = _bridge(tmp_path)
    transfers = [_piece(runtime.traffic, 0, 100, 10 * n, path=f"/files/{n}") for n in range(1, 6)]
    block = client.get("/admin/?fragment=opening").text
    assert "<html" not in block and "1 console is downloading" in block
    assert block.count("data-load=") == 6 and "Others on their way: 2" in block  # three, in each of the two drawings
    assert "10%" in block and "Unknown file, to 192.0.2.4: 10%" in block
    for transfer in transfers:
        runtime.traffic.end(transfer, "app")


def test_a_source_that_is_down_is_named_with_what_is_left(tmp_path: Path) -> None:
    client, runtime = _bridge(tmp_path)
    runtime.stats.sources["games"] = SourceState(reachable=False, error="gone")
    runtime.history.event("source_down", "games", "gone")
    block = client.get("/admin/?fragment=opening").text
    assert "games is down</h1>" in block and "No answer since <time" in block
    assert re.search(r'name="source" value="games"', block) and 'href="#wide-library" class="out"' in block
    assert "No game can be downloaded for now" in block


def test_the_silence_of_a_source_is_counted_since_it_last_answered(tmp_path: Path) -> None:
    _, runtime = _bridge(tmp_path)
    assert opening.down_since(runtime.history, "games") is None
    for kind in ("source_down", "source_up", "source_down"):
        runtime.history.event(kind, "games", "")
        time.sleep(0.01)
    last = runtime.history.about("games", ["source_down"])[0].ts
    assert opening.down_since(runtime.history, "games") == last


def test_games_that_another_source_has_are_still_there() -> None:
    def title(*files: tuple[str, str | None]) -> Any:
        return SimpleNamespace(files=[SimpleNamespace(source=s, sha256=h) for s, h in files])

    titles = {"a": title(("one", "x")), "b": title(("one", "x"), ("two", "y")), "c": title(("two", None))}
    assert opening.reachable(titles, ["one"]) == (1, 2)


def test_a_role_that_may_not_open_the_consoles_is_told_no_name(tmp_path: Path) -> None:
    boss, eye = _with_observer(tmp_path)
    runtime, accounts = boss.app.state.runtime, boss.app.state.accounts  # type: ignore[attr-defined]
    runtime.cycle(batch=1)
    accounts.create_user("mia", ["library"])
    accounts.issue("mia", "Attic console", ["library"])
    device = accounts.devices()[0]
    transfer = _piece(runtime.traffic, 0, 100, 40)
    transfer.key = f"device:{device.id}"
    next(iter(runtime.traffic._crossings.values())).key = transfer.key
    assert "to Attic console" in boss.get("/admin/?fragment=opening").text
    block = eye.get("/admin/?fragment=opening").text
    assert "Attic" not in block and "192.0.2.4" not in block and "40%" in block


def test_the_bridge_of_the_signed_out_pages_is_lit_and_still(tmp_path: Path) -> None:
    client = _client(tmp_path, sources=True)
    for path, headers in (("/admin/setup", {}), ("/", {"accept": "text/html"})):
        page = client.get(path, headers=headers).text
        assert page.count('<svg class="wide"') == 1 and page.count('<svg class="narrow"') == 1, path
        assert 'class="out"' not in page and "data-load" not in page and "<h1" in page, path
