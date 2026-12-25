# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The pages of the waiting line: the operator's, the settings, the access of an account or a console, the player's."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lantern_bridge.config import QueuePlan
from test_account_pages import _operator, _signed
from test_api_queue import Shelf

PAGE = "/admin/activity/queue"


def _text(client: TestClient, path: str = PAGE) -> str:
    reply = client.get(path)
    assert reply.status_code == 200, (path, reply.status_code)
    return " ".join(re.sub(r"<[^>]+>", " ", reply.text).split())


def _csrf(client: TestClient, path: str) -> str:
    found = re.search(r'name="csrf" value="([^"]+)"', client.get(path).text)
    assert found
    return found.group(1)


def _colleague(shelf: Shelf, boss: TestClient, role: str) -> TestClient:
    fields = {"csrf": _csrf(boss, "/admin/operators"), "name": role, "role": role, "password": "a-colleague-1234"}
    assert boss.post("/admin/operators", data=fields).status_code == 303
    other = TestClient(shelf.app, "http://bridge.lan", client=("192.168.1.8", 50002), follow_redirects=False)
    assert other.post("/admin/login", data={"name": role, "password": "a-colleague-1234"}).status_code == 303
    return other


class Room:
    """noah's console downloads, mia's then lea's wait, and an operator looks."""

    def __init__(self, folder: Path, **plan: Any) -> None:
        self.shelf = Shelf(folder, **plan)
        self.line, self.app = self.shelf.line, self.shelf.app
        self.boss = _operator(self.app)
        for name in ("noah", "mia", "lea"):
            self.shelf.take(name)

    def do(self, deed: str, name: str, client: TestClient | None = None) -> Any:
        client = client or self.boss
        fields = {"csrf": _csrf(client, "/admin/me"), "place": f"d:{self.shelf.ids[name]}", "do": deed}
        return client.post(PAGE, data=fields)

    def order(self) -> list[str]:
        rows = [row for row in self.line.rows() if row.state == "waiting"]
        return [row.user for row in sorted(rows, key=lambda row: row.position or 99)]


@pytest.fixture
def room(tmp_path: Path) -> Room:
    return Room(tmp_path, passes_a_week=1)


# -- the page of the operator ----------------------------------------------------------------------------------------


def test_the_page_says_who_downloads_and_who_waits(room: Room) -> None:
    text = _text(room.boss)
    assert "2 consoles wait their turn" in text and "1 console downloads at a time" in text
    having, waiting = text.split("Waiting their turn", 1)
    assert "noah" in having.split("Downloading now", 1)[1]
    assert waiting.index("mia's console" if "mia's console" in waiting else "mia") < waiting.index("lea")
    piece = room.boss.get(f"{PAGE}?fragment=1").text
    assert "<html" not in piece and "mia" in piece  # what the page reads again while it is open


def test_the_search_and_the_kinds_find_a_console(room: Room) -> None:
    waiting = _text(room.boss, f"{PAGE}?q=lea").split("Waiting their turn", 1)[1]
    assert "lea" in waiting and "mia" not in waiting
    room.line.set_rank("account", "mia", "last")
    waiting = room.boss.get(f"{PAGE}?q=nobody-here").text
    assert "Waiting their turn" in waiting and f"d:{room.shelf.ids['mia']}" not in waiting


@pytest.mark.parametrize(
    ("deed", "name", "after", "said"),
    [
        ("pass", "lea", ["lea", "mia"], "It has a fast pass"),
        ("first", "lea", ["lea", "mia"], "It is the next one"),
        ("last", "mia", ["lea", "mia"], "It goes after those who wait now"),
        ("remove", "mia", ["lea"], "Its place is taken away"),
    ],
)
def test_an_operator_moves_a_place_and_the_journal_keeps_it(
    room: Room, deed: str, name: str, after: list[str], said: str
) -> None:
    assert room.order() == ["mia", "lea"]
    reply = room.do(deed, name)
    assert reply.status_code == 303 and reply.headers["location"].startswith(PAGE)
    assert room.order() == after
    assert said in _text(room.boss, reply.headers["location"])
    kind = {"pass": "queue_pass", "remove": "queue_removed"}.get(deed, "queue_moved")
    kept = [event for event in room.app.state.runtime.history.events(100) if event.kind == kind]
    assert [(event.subject, event.actor) for event in kept] == [(name, "boss")]


def test_a_place_that_is_gone_or_a_turn_that_came_is_said(room: Room) -> None:
    assert "m=queue_late" in room.do("first", "noah").headers["location"]  # it has its turn
    room.line.remove(f"d:{room.shelf.ids['mia']}")
    gone = room.do("first", "mia")
    assert "m=queue_gone" in gone.headers["location"]
    assert 'role="alert"' in room.boss.get(gone.headers["location"]).text
    assert room.do("dance", "lea").status_code == 303 and room.order() == ["lea"]


def test_who_may_look_and_who_may_act(room: Room) -> None:
    observer, manager = _colleague(room.shelf, room.boss, "observer"), _colleague(room.shelf, room.boss, "manager")
    page = observer.get(PAGE).text
    assert "mia" in page and "<form method" not in page.split('id="live"', 1)[1].split("</main>", 1)[0]
    assert room.do("last", "mia", observer).status_code == 403 and room.order() == ["mia", "lea"]
    assert room.do("last", "mia", manager).status_code == 303 and room.order() == ["lea", "mia"]


def test_the_tab_is_there_only_when_the_line_matters(tmp_path: Path) -> None:
    room = Room(tmp_path, mode="auto")
    tab = f'href="{PAGE}"'
    assert tab not in room.boss.get("/admin/activity").text
    assert "Nobody waits" in _text(room.boss)  # the address answers all the same
    room.line.configure(QueuePlan(mode="fixed", consoles=1, small_mib=0))
    assert tab in room.boss.get("/admin/activity").text
    room.line.configure(QueuePlan(mode="off"))
    assert tab not in room.boss.get("/admin/activity").text
    assert "Nobody ever waits" in _text(room.boss)


# -- who always goes first or last -----------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["account", "console"])
def test_an_account_or_a_console_always_goes_first(room: Room, kind: str) -> None:
    key = "lea" if kind == "account" else room.shelf.ids["lea"]
    page = f"/admin/{'accounts' if kind == 'account' else 'devices'}/{key}"
    fields = {"csrf": _csrf(room.boss, f"{page}/access"), "rank": "fast"}
    reply = room.boss.post(f"{page}/queue", data=fields)
    assert reply.headers["location"] == f"{page}/access?m=queue_rank"
    assert "Saved: it counts from now on." in _text(room.boss, reply.headers["location"])
    assert room.order() == ["lea", "mia"] and room.line.ranks() == {(kind, key): "fast"}
    assert "Always first or last" in _text(room.boss)
    reply = room.boss.post(f"{page}/queue", data=fields | {"rank": "usual", "back": "queue"})
    assert reply.headers["location"].startswith(PAGE) and room.line.ranks() == {}
    room.boss.post(f"{page}/queue", data=fields | {"rank": "king"})
    assert room.line.ranks() == {}


def test_a_small_house_hears_nothing_of_the_line(tmp_path: Path) -> None:
    room = Room(tmp_path, mode="auto")
    assert 'id="queue"' not in room.boss.get("/admin/accounts/lea/access").text
    page = _signed(room.app, "lea").get("/account").text
    assert "Waiting line" not in page


# -- the settings ----------------------------------------------------------------------------------------------------


def test_the_settings_of_the_line_are_saved_and_say_what_they_give(room: Room) -> None:
    path = "/admin/config/queue"
    assert "1 console downloads at a time" in _text(room.boss, path)
    page = room.boss.get(path).text
    fields = dict(re.findall(r'<input[^>]*name="([^"]+)"[^>]*value="([^"]*)"', page))
    fields |= {"queue_mode": "fixed", "queue_consoles": "2", "queue_passes_a_week": "3", "queue_tell_place": "on"}
    reply = room.boss.post(path, data=fields)
    assert reply.status_code == 303, reply.text[-600:]
    plan = room.app.state.runtime.line.plan
    assert (plan.mode, plan.consoles, plan.passes_a_week, plan.tell_place) == ("fixed", 2, 3, True)
    wrong = room.boss.post(path, data=fields | {"queue_pass_percent": "95"})
    assert wrong.status_code == 400 and room.app.state.runtime.line.plan.pass_percent == 50


# -- the pages of the player -----------------------------------------------------------------------------------------


def test_a_player_sees_their_place_and_uses_their_pass(room: Room) -> None:
    lea = _signed(room.app, "lea")
    page = lea.get("/account").text
    assert "Place 2" in page and "1 fast pass left this week" in page
    assert "mia" not in page and "noah" not in page
    assert "<html" not in lea.get("/account?fragment=line").text
    csrf = _csrf(lea, "/account")
    deed = f"/account/line/{room.shelf.ids['lea']}/pass"
    reply = lea.post(deed, data={"csrf": csrf})
    assert reply.headers["location"].endswith("?m=pass_used") and room.order() == ["lea", "mia"]
    assert "It is the next one" in lea.get("/account").text
    lea.post(deed, data={"csrf": csrf})  # pressed twice: the same pass
    assert "No fast pass left this week" in lea.get("/account").text
    assert room.line.passes_used == 1


def test_a_player_never_acts_on_the_console_of_another(room: Room) -> None:
    lea = _signed(room.app, "lea")
    reply = lea.post(f"/account/line/{room.shelf.ids['mia']}/pass", data={"csrf": _csrf(lea, "/account")})
    assert reply.status_code == 404 and room.order() == ["mia", "lea"]


def test_a_player_whose_console_downloads_is_told_nothing(room: Room) -> None:
    assert "Waiting line" not in _signed(room.app, "noah").get("/account").text


def test_a_place_that_is_not_told_has_no_number(tmp_path: Path) -> None:
    room = Room(tmp_path, tell_place=False)
    page = _signed(room.app, "lea").get("/account").text
    assert "It waits its turn" in page and "Place 2" not in page
