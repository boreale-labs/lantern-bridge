# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The waiting line as the consoles, the API, the pages and the metrics have it: one bridge, one place at once."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, cast

import pytest
from lantern.server.library import Account
from lantern.server.line import LineCaller, LineFile

from lantern_bridge import metrics
from lantern_bridge.admin import words
from lantern_bridge.admin.i18n import counter, translator
from lantern_bridge.admin.presets import PRESETS
from lantern_bridge.api import BASE
from lantern_bridge.complete import LINE, _settle_line
from lantern_bridge.config import ApiPlan, QueuePlan
from test_api_reading import _bearer
from test_api_reading import _client as _script
from test_api_writing import _do, _journal
from test_network import _bridge, _folder, _pages

WAITS = {"Lantern-Queue": "?1"}
QUEUE = "/api/lantern/v1/queue"
READS = {"/queue": "status.read", "/queue/places": "people.read", "/queue/ranks": "people.read"}
#: Every address that acts on the line: the right it asks for, and a body it takes.
WRITES: dict[tuple[str, str], tuple[str, dict[str, Any] | None]] = {
    ("POST", "/queue/places/d:none/pass"): ("queue.write", None),
    ("POST", "/queue/places/d:none/move"): ("queue.write", {"to": "first"}),
    ("DELETE", "/queue/places/d:none"): ("queue.write", None),
    ("PUT", "/queue/ranks/account/nobody"): ("queue.write", {"rank": "fast"}),
    ("DELETE", "/queue/ranks/account/nobody"): ("queue.write", None),
}


class Shelf:
    """A bridge where noah's console has the only turn, then mia's and lea's come."""

    def __init__(self, folder: Path, **plan: Any) -> None:
        said: dict[str, Any] = {"mode": "fixed", "consoles": 1, "small_mib": 0} | plan
        client, noah, self.file = _bridge(folder, _folder(folder), api=ApiPlan(True, True, ()), queue=QueuePlan(**said))
        self.client, self.app = client, cast("Any", client.app)
        self.accounts, self.line = self.app.state.accounts, self.app.state.line
        self.who = {"noah": noah | WAITS}
        self.ids = {"noah": next(d.id for d in self.accounts.devices())}
        for name in ("mia", "lea"):
            self.accounts.create_user(name, PRESETS["full"])
            token, device = self.accounts.issue(name, f"{name}'s console", PRESETS["full"])
            self.who[name], self.ids[name] = {"Authorization": f"Bearer {token}"} | WAITS, device.id

    def take(self, name: str, **more: str) -> Any:
        return self.client.get(self.file, headers={**self.who[name], "Range": "bytes=0-99", **more})

    def place(self, name: str) -> str:
        return f"/queue/places/d:{self.ids[name]}"


@pytest.fixture
def shelf(tmp_path: Path) -> Shelf:
    shelf = Shelf(tmp_path, passes_a_week=1)
    assert shelf.take("noah").status_code == 206
    return shelf


# -- the consoles ----------------------------------------------------------------------------------------------------


def test_a_console_waits_then_has_its_turn(shelf: Shelf) -> None:
    refused = shelf.take("mia")
    assert refused.status_code == 503 and refused.headers["Retry-After"] and refused.headers["Lantern-Pace"] == "busy"
    said = refused.json()
    assert said["code"] == "queued" and said["queue"]["position"] == 1 and said["queue"]["passes"] == 1
    assert shelf.take("lea").json()["queue"]["position"] == 2
    lea = shelf.client.put(f"{QUEUE}/pass", headers=shelf.who["lea"]).json()
    assert lea.get("position") == 1, lea
    assert shelf.client.get(QUEUE, headers=shelf.who["mia"]).json()["position"] == 2
    assert shelf.take("noah").status_code == 206  # it goes on
    assert shelf.client.delete(QUEUE, headers=shelf.who["noah"]).status_code == 204
    assert shelf.take("mia").status_code == 503 and shelf.take("lea").status_code == 206


def test_who_waits_is_no_error(shelf: Shelf) -> None:
    network = shelf.app.state.network
    for _ in range(3):
        shelf.take("mia")
    assert shelf.app.state.runtime.traffic.totals.errors == 0
    assert 'kind="server"} 0' in metrics.render(shelf.app.state.runtime) and network.sent == 100


def test_an_app_that_cannot_wait_has_its_file(shelf: Shelf) -> None:
    old = shelf.take("mia", **{"Lantern-Queue": "?0"})
    assert old.status_code == 206 and len(old.content) == 100
    (row,) = [row for row in shelf.line.rows() if row.state == "waiting"]
    assert row.old and row.user == "mia"


def test_without_the_line_nobody_hears_of_it(tmp_path: Path) -> None:
    shelf = Shelf(tmp_path, mode="off")
    assert {shelf.take(name).status_code for name in shelf.who} == {206}
    assert shelf.client.get(QUEUE, headers=shelf.who["mia"]).status_code == 404
    assert shelf.line.rows() == []


def test_a_maintenance_comes_first(shelf: Shelf) -> None:
    _do(shelf.app, "PUT", "/maintenance", {"minutes": 5})
    assert shelf.take("mia").json()["code"] != "queued"
    assert shelf.line.frozen()


# -- the API ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("path", READS)
def test_each_reading_asks_for_its_right(shelf: Shelf, path: str) -> None:
    client = _script(shelf.app)
    assert client.get(BASE + path).status_code == 401
    assert client.get(BASE + path, headers=_bearer(shelf.app, "library.read")).status_code == 403
    assert client.get(BASE + path, headers=_bearer(shelf.app, READS[path])).status_code == 200


@pytest.mark.parametrize("call", WRITES)
def test_each_gesture_asks_for_its_right(shelf: Shelf, call: tuple[str, str]) -> None:
    (method, path), (right, body) = call, WRITES[call]
    client = _script(shelf.app)
    sent: dict[str, Any] = {} if body is None else {"json": body}
    refused = client.request(method, BASE + path, headers=_bearer(shelf.app, "people.read"), **sent)
    assert refused.status_code == 403 and right in refused.json()["detail"]
    assert client.request(method, BASE + path, headers=_bearer(shelf.app, right), **sent).status_code == 404


def test_the_line_is_read(shelf: Shelf) -> None:
    app = shelf.app
    assert _do(app, "GET", "/queue")["waiting"] == 0
    shelf.take("mia")
    shelf.take("lea")
    queue = _do(app, "GET", "/queue")
    assert (queue["mode"], queue["open"], queue["downloading"], queue["waiting"]) == ("fixed", True, 1, 2)
    assert "capacity" not in queue  # nobody said it
    places = _do(app, "GET", "/queue/places?limit=2")
    assert places["total"] == 3 and [one["account"] for one in places["items"]] == ["noah", "mia"]
    assert places["items"][1] | {"since": 0} == {
        "id": f"d:{shelf.ids['mia']}", "console": shelf.ids["mia"], "name": "mia's console", "account": "mia",
        "state": "waiting", "position": 1, "since": 0, "rank": "usual", "here": True, "old": False, "left": 3 << 20,
    }  # fmt: skip


def test_an_operator_acts_on_a_place(shelf: Shelf) -> None:
    app = shelf.app
    shelf.take("mia")
    shelf.take("lea")

    def order() -> list[str]:
        return [row.user for row in shelf.line.rows() if row.state == "waiting"]

    assert _do(app, "POST", shelf.place("lea") + "/pass")["waiting"] == 2 and order() == ["lea", "mia"]
    assert _journal(app, "queue_pass") == [("lea", "lea's console", True)]
    _do(app, "POST", shelf.place("mia") + "/move", {"to": "first"})
    assert order() == ["mia", "lea"] and _journal(app, "queue_moved") == [("mia", "mia's console: first", True)]
    assert _do(app, "POST", shelf.place("noah") + "/pass", status=409)["code"] == "conflict"
    assert _do(app, "DELETE", shelf.place("mia"))["waiting"] == 1 and order() == ["lea"]
    assert _journal(app, "queue_removed") == [("mia", "mia's console", True)]
    _do(app, "POST", shelf.place("lea") + "/move", {"to": "middle"}, status=400)


def test_who_always_goes_first(shelf: Shelf) -> None:
    app, lea = shelf.app, shelf.ids["lea"]
    shelf.take("mia")
    shelf.take("lea")
    ranks = _do(app, "PUT", f"/queue/ranks/console/{lea}", {"rank": "fast"})
    assert ranks["items"] == [{"kind": "console", "name": lea, "rank": "fast"}]
    assert [row.user for row in shelf.line.rows()] == ["noah", "lea", "mia"]
    _do(app, "PUT", f"/queue/ranks/console/{lea}", {"rank": "fast"})  # once more: nothing to write down
    _do(app, "PUT", "/queue/ranks/account/mia", {"rank": "last"})
    assert _do(app, "DELETE", f"/queue/ranks/console/{lea}")["items"] == [
        {"kind": "account", "name": "mia", "rank": "last"}
    ]
    said = [("lea", "lea's console: usual", True), ("mia", "last", True), ("lea", "lea's console: fast", True)]
    assert _journal(app, "queue_rank") == said
    shelf.accounts.delete_user("mia")
    assert shelf.line.ranks() == {} and [row.user for row in shelf.line.rows()] == ["noah", "lea"]
    shelf.accounts.revoke(lea)
    assert [row.user for row in shelf.line.rows()] == ["noah"]


def test_a_rank_that_cannot_be_written_is_said(shelf: Shelf, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shelf.line._store, "write", lambda *_: False)
    assert _do(shelf.app, "PUT", "/queue/ranks/account/mia", {"rank": "last"}, status=500)["code"] == "not_done"
    assert shelf.line.ranks() == {} and _journal(shelf.app, "queue_rank") == []


# -- what is said of it ----------------------------------------------------------------------------------------------


def test_the_journal_reads_it_in_the_language_of_the_page() -> None:
    def said(kind: str, detail: str) -> str:
        return str(words.happened(kind, detail, translator("fr"), counter("fr")))

    assert said("queue_moved", "Living room: first") == "Living room: en tête de la file"
    assert (
        said("queue_rank", "last") == "après les autres" and said("queue_rank", "fast") == "toujours avant les autres"
    )
    assert said("queue_pass", "last") == "last"  # a console may have any name


def test_the_metrics_name_nobody(shelf: Shelf) -> None:
    shelf.take("mia")
    text = metrics.render(shelf.app.state.runtime)
    for line in ("queue_open 1", "queue_waiting 1", "queue_turns 1", "queue_turns_total 0", "queue_passes_total 0"):
        assert f"lantern_bridge_{line}\n" in text
    assert "mia" not in text


def test_the_network_page_says_that_the_line_is_open(tmp_path: Path) -> None:
    client, state = _pages(tmp_path)
    page = "/admin/activity/network"
    assert "waiting line" not in client.get(page).text
    line = state.line
    line.configure(QueuePlan(mode="fixed", consoles=1, small_mib=0))
    _wait(line, 3)
    text = client.get(page).text
    assert "The waiting line is open: 2 consoles wait their turn" in text and "1 console downloads meanwhile" in text


def _wait(line: Any, consoles: int) -> None:
    for n in range(consoles):
        line.place(LineCaller(f"d:{n}", f"user{n}", "192.0.2.1", Account()), LineFile("0" * 64, 1 << 30, 1 << 20, True))


def test_a_change_of_the_settings_loses_no_place(shelf: Shelf) -> None:
    shelf.take("mia")
    shelf.take("lea")
    assert _do(shelf.app, "PATCH", "/settings", {"queue": {"consoles": 2}})["applied"]
    shelf.line.turn()
    assert [(row.user, row.state) for row in shelf.line.rows()] == [
        ("noah", "turn"),
        ("mia", "turn"),
        ("lea", "waiting"),
    ]
    settings = _do(shelf.app, "GET", "/settings")["queue"]
    assert settings["mode"] == "fixed" and settings["least_mbps"] == 32 and settings["tell_place"] is True
    _do(shelf.app, "PATCH", "/settings", {"queue": {"pass_percent": 90}}, status=400)


def test_a_copy_of_the_bridge_takes_the_ranks_and_not_the_places(tmp_path: Path) -> None:
    shelf = Shelf(tmp_path)
    shelf.take("noah")
    shelf.take("mia")
    shelf.line.set_rank("account", "mia", "last")
    shelf.line.close()
    with sqlite3.connect(tmp_path / "state" / LINE) as db:
        assert db.execute("SELECT count(*) FROM seats").fetchone() == (2,)
        _settle_line(db, 0.0)
        assert db.execute("SELECT count(*) FROM seats").fetchone() == (0,)
        assert db.execute("SELECT * FROM ranks").fetchall() == [("account", "mia", "last")]
