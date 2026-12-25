# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A game somebody here would like, asked of a friend's bridge: what goes out, what comes back, and what never does."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from lantern.models import RatingCap
from lantern.server.title_requests import StoredRequest

from lantern_bridge.admin import wishes
from lantern_bridge.admin.permissions import may
from lantern_bridge.shares import EVERYTHING, GAMES, MOST_ASKED, NOTHING, SOURCES, Shares
from lantern_bridge.sources.lantern import ASK, CHANNEL
from neighbourhood import Bridge, Net, net
from test_bridge_pages import Desk
from test_shares import LAMP, LINK, MOSS, TIDE, give, giver, let, pair

__all__ = ["giver", "net", "pair"]

ELSEWHERE = "0100ABCD00990000"  # nobody has it


def want(bridge: Bridge, title_id: str, user: str = "mia", name: str = "Moss Town") -> str:
    """Somebody asks this bridge for a game; the id of the request."""
    if bridge.accounts.user(user) is None:
        bridge.accounts.create_user(user, ("library", "requests"))
    ident = f"r_{user}{title_id}"
    store = bridge.runtime.asks
    assert store is not None
    store.add(StoredRequest(ident, user, "switch", title_id, "open", "2026-12-24T10:00:00Z", name=name))
    return ident


def rows(bridge: Bridge) -> list[tuple[str, str, str]]:
    store = bridge.runtime.asks
    assert store is not None
    return [(r.user, r.title_id, r.status) for r in store.requests()]


def line(bridge: Bridge) -> wishes.Row:
    store, people = bridge.runtime.asks, {u.name: u for u in bridge.accounts.users()}
    assert store is not None
    (row,) = wishes.rows(bridge.runtime, store.requests(), people)
    return row


def press(desk: Desk, deed: str, ident: str, **fields: str) -> str:
    answer = desk.send(f"/requests/{deed}", ids=ident, **fields)
    assert answer.status_code == 303, answer.text
    found = re.search(r"m=([a-z_]+)", str(answer.headers["location"]))
    assert found
    return found[1]


@pytest.fixture
def duo(pair: tuple[Bridge, Bridge]) -> tuple[Desk, Desk]:
    """`near` reads `far`, which gives it one game out of three."""
    near, far = pair
    give(far, GAMES, titles=frozenset({TIDE}))
    near.look()
    return Desk(near), Desk(far)


def test_a_game_is_asked_shared_and_the_person_told(net: Net, duo: tuple[Desk, Desk]) -> None:
    near, far = duo
    let(near.bridge, "far", everyone=True)
    ident = want(near.bridge, MOSS)
    page = near.page("/admin/requests")
    assert "Ask a friend" in page and "Ask Bridge far" in page and "never who asked for it" in page
    near.bridge.look()
    assert ASK not in net.paths()  # nothing leaves by itself
    assert press(near, "ask", ident, source="far") == "bridge_asked"
    assert "Game asked of another bridge" in near.page("/admin/activity")
    said = [(e.subject, e.detail, e.actor) for e in near.bridge.runtime.history.events() if e.kind == "bridge_asked"]
    assert said == [("", "far", "boss")]  # which game stays on the page of the requests
    assert "Bridge far is asked at the next contact." in near.page("/admin/requests")
    near.bridge.look()
    sent = next(r for r in net.asked if r.url.path == ASK)
    assert b"mia" not in sent.content and set(json.loads(sent.content)["games"][0]) == {"title_id", "name", "age"}
    assert rows(far.bridge) == [(LINK, MOSS, "open")]
    assert "Bridge far was asked" in re.sub(r"<[^>]+>", "", near.page("/admin/requests"))
    # Over there it is a request of the bridge, which says what only its operator may know
    page = far.page("/admin/requests")
    assert "You have this game and do not share it. Neighbour is not told." in page and LINK.title() in page
    assert "Mark as added" not in page and "Neighbour would like Moss Town" in far.page("/admin")
    assert press(far, "share", f"{next(iter(far.bridge.runtime.asks.requests())).id}") == "bridge_lent"  # type: ignore[union-attr]
    share = far.bridge.runtime.shares.of(LINK)
    assert share is not None and share.titles == {TIDE, MOSS}
    near.bridge.look()
    near.bridge.look()
    assert "Moss Town" in near.bridge.names()
    assert rows(near.bridge) == [("mia", MOSS, "done")]  # closed by the game itself
    assert near.bridge.runtime.shares.asked("far") == {} and not near.bridge.runtime.shares.owed("far")


def test_a_game_that_is_there_and_not_shared_is_not_told(net: Net, duo: tuple[Desk, Desk]) -> None:
    near, far = duo
    for title in (MOSS, ELSEWHERE):
        press(near, "ask", want(near.bridge, title, name=""), source="far")
    near.bridge.look()
    said = near.bridge.runtime.shares.asked("far")
    assert {(a.status, a.reason) for a in said.values()} == {("open", "")} and len(said) == 2
    shop = near.bridge.shop("far")
    wished: list[Any] = [{"title_id": t, "name": "", "age": 5} for t in (MOSS, ELSEWHERE)]
    answers = shop.ask({"schema": 1, "games": wished})["games"]
    assert [set(a) for a in answers] == [{"title_id", "status"}] * 2
    # An age limit hides one that is shared: it is not told either
    user = far.bridge.accounts.user(LINK)
    give(far.bridge, EVERYTHING)
    far.bridge.accounts.update_user(user.name, rating_cap=RatingCap(age=7, unrated="hide"))
    near.bridge.look()
    assert near.bridge.runtime.shares.asked("far")[MOSS].status == "open"
    assert "above the age limit of Neighbour, which is not told" in far.page("/admin/requests")


def test_a_no_is_final_and_comes_with_its_word(duo: tuple[Desk, Desk]) -> None:
    near, far = duo
    ident = want(near.bridge, MOSS)
    press(near, "ask", ident, source="far")
    near.bridge.look()
    store = far.bridge.runtime.asks
    assert store is not None
    (theirs,) = store.requests()
    far.send("/requests", ids=theirs.id, answer="declined", reason="Not this <one>")
    near.bridge.look()
    page = near.page("/admin/requests")
    assert "Bridge far said no: Not this <one>" in page
    assert rows(near.bridge) == [("mia", MOSS, "open")]  # what to tell the person is for this operator to say
    assert "Another bridge answered a request" in near.page("/admin/activity")
    # Taken back and asked again: the same answer, and nothing new over there
    assert press(near, "unask", ident, source="far") == "bridge_unasked"
    near.bridge.look()
    press(near, "ask", ident, source="far")
    near.bridge.look()
    assert near.bridge.runtime.shares.asked("far")[MOSS].status == "declined"
    assert rows(far.bridge) == [(LINK, MOSS, "declined")]


@pytest.mark.parametrize("how", ["taken back", "answered", "withdrawn"])
def test_what_is_not_wanted_any_more_is_not_asked_any_more(net: Net, duo: tuple[Desk, Desk], how: str) -> None:
    near, far = duo
    ident = want(near.bridge, ELSEWHERE)
    press(near, "ask", ident, source="far")
    near.bridge.look()
    assert rows(far.bridge) == [(LINK, ELSEWHERE, "open")]
    net.off.add("far")
    if how == "taken back":
        press(near, "unask", ident, source="far")
    elif how == "answered":
        near.send("/requests", ids=ident, answer="declined")
    else:
        assert near.bridge.runtime.asks is not None
        near.bridge.runtime.asks.remove("mia", ident)
    near.bridge.look()
    assert rows(far.bridge) == [(LINK, ELSEWHERE, "open")]  # it was off: it is told once it is back
    net.off.clear()
    near.bridge.look()
    assert rows(far.bridge) == [] and not near.bridge.runtime.shares.owed("far")
    net.asked.clear()
    near.bridge.look()
    assert ASK not in net.paths()  # there is nothing to say


def test_a_game_shared_once_can_be_asked_for_again(duo: tuple[Desk, Desk]) -> None:
    near, far = duo
    shop, wish = near.bridge.shop("far"), {"title_id": TIDE, "name": "Calm Tide"}

    def ask(age: int) -> str:
        return str(shop.ask({"schema": 1, "games": [{**wish, "age": age}]})["games"][0]["status"])

    give(far.bridge, NOTHING)
    assert ask(0) == "open"
    give(far.bridge, GAMES, titles=frozenset({TIDE}))
    assert ask(60) == "done" and rows(far.bridge) == [(LINK, TIDE, "done")]
    give(far.bridge, NOTHING)
    assert ask(60) == "done"  # the request that was answered
    store = far.bridge.runtime.asks
    assert store is not None
    store.set_status(store.requests()[0].id, "done", updated="2026-12-01T00:00:00Z")
    assert ask(60) == "open" and [status for *_, status in rows(far.bridge)] == ["done", "open"]


def test_only_a_bridge_that_was_given_an_account_may_ask(net: Net, tmp_path: Path, duo: tuple[Desk, Desk]) -> None:
    _, far = duo
    client, accounts = far.bridge.client, far.bridge.accounts
    body = {"schema": 1, "games": [{"title_id": MOSS, "name": "", "age": 0}]}
    assert client.post(ASK, json=body).status_code == 401
    accounts.create_user("lea", ("library",))
    accounts.add_token("lea-token", "lea", "Handheld", ["library"])
    lea = {"Authorization": "Bearer lea-token"}
    assert client.post(ASK, json=body, headers=lea).status_code == 404
    assert client.get(CHANNEL, headers=lea).json()["asks"] is False
    accounts.add_token("bridge-token", LINK, "Bridge", ["library"])
    bridge = {"Authorization": "Bearer bridge-token"}
    assert client.get(CHANNEL, headers=bridge).json()["asks"] is True
    refused: list[Any] = [{}, [], {"schema": 2, "games": []}, {"schema": True, "games": []}, {"schema": 1, "games": {}}]
    for wrong in refused:
        assert client.post(ASK, json=wrong, headers=bridge).status_code == 400, wrong
    odd = [None, 3, {"title_id": 4}, {"title_id": "../x"}, {"title_id": MOSS.lower()}]
    odd += [{"title_id": ELSEWHERE, "name": "A\n[b]/c" + "x" * 300, "age": "old"}]
    said = client.post(ASK, json={"schema": 1, "games": odd, "later": 1}, headers=bridge).json()
    assert [g["title_id"] for g in said.get("games", [said])] == [ELSEWHERE]
    assert far.bridge.runtime.asks is not None
    (kept,) = far.bridge.runtime.asks.requests()
    assert kept.name is not None and kept.name.startswith("A b cxx") and len(kept.name) <= 120
    many = [{"title_id": f"0100AAAA{n:04X}0000", "name": "", "age": 0} for n in range(MOST_ASKED + 9)]
    client.post(ASK, json={"schema": 1, "games": many}, headers=bridge)
    assert len(rows(far.bridge)) == MOST_ASKED


def test_a_bridge_that_cannot_be_asked_is_not_offered(net: Net, duo: tuple[Desk, Desk]) -> None:
    near, _ = duo
    ident = want(near.bridge, MOSS)
    shop = near.bridge.shop("far")
    press(near, "ask", ident, source="far")
    net.instead = lambda r: httpx.Response(404) if r.url.path in (ASK, CHANNEL) else None
    shop._forget()
    near.bridge.look()  # a bridge from before: its games are read all the same
    assert near.bridge.error("far") is None and "Calm Tide" in near.bridge.names()
    assert not shop.neighbour.asks and near.bridge.runtime.shares.asked("far")[MOSS].status == ""
    other = want(near.bridge, ELSEWHERE, name="Nowhere")
    assert press(near, "ask", other, source="far") == "bridge_not_asked"
    assert press(near, "ask", other, source="folder") == "bridge_not_asked"
    assert press(near, "ask", "r_nobody", source="far") == "request_gone"


def test_what_a_bridge_answers_is_read_with_care(net: Net, duo: tuple[Desk, Desk]) -> None:
    near, _ = duo
    press(near, "ask", want(near.bridge, MOSS), source="far")
    told = [7, {"title_id": MOSS, "status": "sold"}, {"title_id": ELSEWHERE, "status": "done"}]
    for games in (None, told, [{"title_id": MOSS, "status": "declined", "reason": "é" * 300}]):
        net.instead = lambda r, g=games: (
            httpx.Response(200, json={"schema": 1, "games": g}) if r.url.path == ASK else None
        )  # type: ignore[misc]
        near.bridge.look()
        assert ASK in net.paths()
        assert set(near.bridge.runtime.shares.asked("far")) == {MOSS} and near.bridge.error("far") is None
    asked = near.bridge.runtime.shares.asked("far")[MOSS]
    assert (asked.status, asked.reason) == ("declined", "")


def test_what_a_friend_asks_is_not_passed_on(net: Net, tmp_path: Path, duo: tuple[Desk, Desk]) -> None:
    near, _ = duo
    give(near.bridge, NOTHING, "lou")
    ident = want(near.bridge, ELSEWHERE, "lou")
    assert "Ask a friend" not in near.page("/admin/requests")
    assert press(near, "ask", ident, source="far") == "bridge_not_asked"
    # Nor can what comes from one bridge be shared with another one
    near.bridge.runtime.asks.remove("lou", ident)  # type: ignore[union-attr]
    ident = want(near.bridge, TIDE, "lou")
    assert "it cannot be passed on" in near.page("/admin/requests")
    assert press(near, "share", ident) == "bridge_not_lent"


def test_a_press_shares_that_game_and_no_other(duo: tuple[Desk, Desk]) -> None:
    _, far = duo
    ident = want(far.bridge, MOSS, LINK)
    for what, choice, why in (
        (NOTHING, {}, "share"),
        (GAMES, {"titles": frozenset({TIDE})}, "share"),
        (NOTHING, {"titles": frozenset({LAMP})}, "choice"),  # kept from an earlier choice: it would come back as well
        (SOURCES, {"sources": frozenset()}, "choice"),
        (EVERYTHING, {}, "seen"),
    ):
        give(far.bridge, what, **choice)
        assert line(far.bridge).kept_from == why
        if why != "share":
            assert press(far, "share", ident) == "bridge_not_lent"
    give(far.bridge, NOTHING)
    assert press(far, "share", ident) == "bridge_lent"
    share = far.bridge.runtime.shares.of(LINK)
    assert share is not None and share.what == GAMES and share.titles == {MOSS}


def test_a_bridge_and_a_person_who_want_the_same_game_are_two_lines(duo: tuple[Desk, Desk]) -> None:
    _, far = duo
    want(far.bridge, ELSEWHERE)
    want(far.bridge, ELSEWHERE, LINK)
    store, people = far.bridge.runtime.asks, {u.name: u for u in far.bridge.accounts.users()}
    assert store is not None
    found = wishes.rows(far.bridge.runtime, store.requests(), people)
    assert sorted(r.names for r in found) == [["Neighbour"], ["mia"]]
    assert "Also asked by" not in far.page("/admin/accounts/mia/requests")
    assert far.page(f"/admin/bridges/to/{LINK}").count("It would like") == 1


def test_what_was_asked_is_kept_with_what_it_does_not_know(tmp_path: Path) -> None:
    kept = Shares(tmp_path)
    assert kept.ask("lou", MOSS, "Moss Town") and kept.owed("lou")
    document = json.loads(kept.path.read_text(encoding="utf-8"))
    document["received"][0]["asked"][0]["mood"] = "kind"
    kept.path.write_text(json.dumps(document), encoding="utf-8")
    again = Shares(tmp_path)
    again.answered("lou", [MOSS], {MOSS: ("open", "")})
    assert not again.owed("lou") and again.asked("lou")[MOSS].status == "open"
    assert json.loads(again.path.read_text(encoding="utf-8"))["received"][0]["asked"][0]["mood"] == "kind"
    for n in range(MOST_ASKED - 1):
        assert again.ask("lou", f"{n:016X}", "")
    assert not again.ask("lou", ELSEWHERE, "") and again.ask("lou", MOSS, "")
    # One more was asked while the other bridge was told: it is owed that one
    again.keep_asked("lou", [MOSS])
    again.ask("lou", ELSEWHERE, "")
    again.answered("lou", [MOSS], {})
    assert again.owed("lou")


def test_who_may_do_it() -> None:
    for deed in ("ask", "unask", "share"):
        assert may("admin", "POST", f"/admin/requests/{deed}") and not may("manager", "POST", f"/admin/requests/{deed}")
    assert may("manager", "POST", "/admin/requests")


def test_a_thousand_requests_are_shown_quickly(duo: tuple[Desk, Desk]) -> None:
    near, _ = duo
    store = near.bridge.runtime.asks
    assert store is not None
    for n in range(1000):
        store.add(StoredRequest(f"r_{n}", f"p{n}", "switch", f"0100BBBB{n:04X}0000", "open", "2026-12-24T10:00:00Z"))
    began = time.monotonic()
    found = wishes.rows(near.bridge.runtime, store.requests(), {})
    assert len(found) == 1000 and all(r.friends for r in found) and time.monotonic() - began < 5
