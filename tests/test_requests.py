# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The games people ask for: kept with any source, answered from the pages, gone with their account."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.server.sqlite_requests import SqliteRequests
from lantern.server.title_requests import StoredRequest
from lantern.uid import new_uid

from lantern_bridge.admin import attention, listing, wishes
from lantern_bridge.app import make_app
from lantern_bridge.atlas import Entry
from lantern_bridge.config import Config, GameRequestsPlan, parse_requests
from lantern_bridge.game_requests import FILE, GameRequests, gather, open_requests
from lantern_bridge.notices import ACCOUNT, APP, Reader
from lantern_bridge.upstream import Ledger
from test_account_pages import _bridge, _console, _pair, _post, _signed
from test_admin import _admin, _client
from test_roles import _csrf

GAME, OTHER = "0100ABCD00030000", "0100ABCD00050000"


def _ask(ident: str, user: str, title: str = GAME, created: str = "2026-12-20T10:00:00Z", **more: Any) -> StoredRequest:
    return StoredRequest(ident, user, "switch", title, "open", created, **more)


def _people(tmp_path: Path, *names: str) -> tuple[TestClient, GameRequests]:
    client = _admin(_client(tmp_path))
    app: Any = client.app
    for name in names:
        app.state.accounts.create_user(name, ("library", "requests"))
    store = app.state.runtime.asks
    assert store is not None
    return client, store


def _answer(client: TestClient, ids: str, answer: str = "done", **more: str) -> Any:
    csrf = _csrf(client)
    return client.post("/admin/requests", data={"csrf": csrf, "ids": ids, "answer": answer, **more})


# -- what is kept -----------------------------------------------------------------------------------------


def test_a_bridge_without_an_aerofoil_takes_requests_and_answers_them(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console = _console(app, _pair(app, "lea", "Lite", ("library", "requests")))
    made = console.post("/api/lantern/v1/requests", json={"schema": 1, "platform": "switch", "title_id": GAME})
    assert made.status_code == 201
    (kept,) = app.state.runtime.requests.requests()
    assert (kept.user, kept.title_id, kept.status) == ("lea", GAME, "open")
    app.state.admin_pages.lantern.answer_request(kept.id, "declined", "Not this year")
    (seen,) = console.get("/api/lantern/v1/requests").json()["requests"]
    assert (seen["status"], seen["reason"]) == ("declined", "Not this year")


def test_a_name_is_kept_with_a_request_when_atlas_has_one(tmp_path: Path) -> None:
    store = GameRequests(tmp_path / FILE, {GAME: "Orchard Knights"}.get)
    store.add(_ask("r1", "lea"))
    store.add(StoredRequest("r2", "lea", "other", GAME, "open", "2026-12-20T10:00:00Z"))
    assert [r.name for r in store.requests()] == ["Orchard Knights", None]
    store.close()


def test_several_games_in_a_row_are_told_of_once(tmp_path: Path) -> None:
    store = GameRequests(tmp_path / FILE, lambda _: None)
    told: list[str] = []
    drawn: list[int] = []
    store.asked, store.changed = told.append, lambda: drawn.append(1)
    store.add(_ask("r1", "lea"))
    store.add(_ask("r2", "lea", OTHER, "2026-12-20T10:03:00Z"))
    store.add(_ask("r3", "zoe", GAME, "2026-12-20T10:04:00Z"))
    store.add(_ask("r4", "lea", "0100ABCD00070000", "2026-12-20T11:00:00Z"))
    assert told == ["lea", "zoe", "lea"] and len(drawn) == 4
    store.close()


def test_answers_draw_the_pages_again_once_and_only_when_there_are_some(tmp_path: Path) -> None:
    store = GameRequests(tmp_path / FILE, lambda _: None)
    for n in range(3):
        store.add(_ask(f"r{n}", f"person-{n}"))
    drawn: list[int] = []
    store.changed = lambda: drawn.append(1)
    assert [r.id for r in store.decide(["r0", "r2", "r9"], "done")[0]] == ["r0", "r2"] and drawn == [1]
    assert [r.id for r in store.decide(["r0", "r2"], "declined")[1]] == ["r0", "r2"] and drawn == [1]
    store.close()


def test_a_game_that_arrives_tells_everybody_who_asked_for_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    runtime, notices, webhooks = app.state.runtime, app.state.notices, app.state.webhooks
    runtime.cycle(batch=50)
    webhooks.keep(True)  # every event is noted, whether a destination chose it or not
    people = [Reader(ACCOUNT, name, app.state.accounts.user(name).created) for name in ("lea", "zoe")]
    for who in people:
        app.state.accounts.update_user(who.name, scopes=("library", "requests"))
        notices.set(who, "request_answered", APP, True)
        runtime.asks.add(_ask(f"{who.name}-1", who.name))
        runtime.asks.add(_ask(f"{who.name}-2", who.name, OTHER))
    runtime.asks.set_status("zoe-1", "declined")  # has its answer already, and hears nothing more
    drawn: list[int] = []
    runtime.asks.changed = lambda: drawn.append(1)
    (tmp_path / "games" / f"Harbor Days [{GAME}][v0].nsp").write_bytes(b"harbor" * 50)
    (tmp_path / "games" / f"Orchard Knights [{OTHER}][v0].nsp").write_bytes(b"orchard" * 50)
    runtime.cycle(batch=50)
    runtime.cycle(batch=50)
    assert {r.id: r.status for r in runtime.asks.requests()} == {
        "lea-1": "done",
        "lea-2": "done",
        "zoe-1": "declined",
        "zoe-2": "done",
    }
    said = [[(x.subject, x.count) for x in notices.store.lines(who)] for who in people]
    assert said == [[("request_answered", 2)], [("request_answered", 1)]]
    (group,) = [g for g in webhooks._gathered.take(everything=True) if g.kind == "request.answered"]
    assert group.count == 3 and sorted(i["account"] for i in group.items) == ["lea", "lea", "zoe"]
    assert {i["answer"] for i in group.items} == {"added"}
    assert drawn, "the pages show it"


def test_the_requests_of_an_older_bridge_move_from_its_ledger_once(tmp_path: Path) -> None:
    path = tmp_path / "upstream.sqlite3"
    ledger = Ledger(path)
    ledger.run(
        "CREATE TABLE ask (id TEXT PRIMARY KEY, user TEXT, platform TEXT, title_id TEXT, name TEXT, status TEXT, "
        "created TEXT, updated TEXT, reason TEXT, asked INTEGER)"
    )
    row = ("r1", "lea", "switch", GAME, "Moss Quest", "declined", "2026-11-06T10:00:00Z", "2026-11-07T10:00:00Z", "No")
    ledger.run("INSERT INTO ask VALUES (?,?,?,?,?,?,?,?,?,1)", *row)
    for _ in range(2):  # the second start finds nothing to take
        store = GameRequests(tmp_path / FILE, lambda _: None, None, ledger)
        (kept,) = store.requests()
        assert (kept.id, kept.name, kept.status, kept.updated, kept.reason) == (
            "r1",
            "Moss Quest",
            "declined",
            *row[7:],
        )
        store.close()
    assert ledger.run("SELECT name FROM sqlite_master WHERE name = 'ask'") == []
    ledger.close()


def test_a_newer_file_is_left_alone_and_nobody_can_ask(tmp_path: Path) -> None:
    GameRequests(tmp_path / FILE, lambda _: None).close()
    db = sqlite3.connect(tmp_path / FILE)
    db.execute("PRAGMA user_version = 99")
    db.commit()
    db.close()
    before = (tmp_path / FILE).read_bytes()
    assert open_requests(tmp_path, lambda _: None) is None and (tmp_path / FILE).read_bytes() == before
    (tmp_path / FILE).write_bytes(b"not a database, whatever its name says" * 40)
    assert open_requests(tmp_path, lambda _: None) is None


def test_the_setting_reads_and_writes_what_it_does_not_know(tmp_path: Path) -> None:
    assert parse_requests(None) == GameRequestsPlan() and parse_requests({}).enabled
    plan = parse_requests({"enabled": False, "later": 3})
    assert not plan.enabled and plan.table() == {"later": 3, "enabled": False}
    wrong: Any
    for wrong in ([], {"enabled": "no"}):
        with pytest.raises(ValueError, match="requests"):
            parse_requests(wrong)


def test_off_nobody_can_ask_but_what_was_asked_is_kept_and_goes_with_its_account(tmp_path: Path) -> None:
    state = tmp_path / "state"
    app = make_app(Config(uid=new_uid(), requests=GameRequestsPlan(False)), state, run=False)
    runtime = app.state.runtime
    assert runtime.asks is None and app.state.admin_pages.lantern.requests is None
    for name in ("lea", "zoe"):
        app.state.accounts.create_user(name, ("library", "requests"))
        runtime.requests.add(_ask(f"r-{name}", name))
    app.state.accounts.delete_user("lea")
    assert [r.user for r in runtime.requests.requests()] == ["zoe"]


def test_no_trace_of_the_game_stays_once_the_account_is_deleted(tmp_path: Path) -> None:
    client, store = _people(tmp_path, "lea")
    store.add(_ask("r1", "lea", name="Orchard Knights"))
    app: Any = client.app
    app.state.admin_pages.lantern.delete_account("lea")
    assert store.requests() == []
    journal = app.state.runtime.history.events()
    assert ("requested", "lea") in [(e.kind, e.subject) for e in journal]
    assert not [e for e in journal if "Orchard" in e.detail or GAME in e.detail]


# -- the lines --------------------------------------------------------------------------------------------


def test_a_game_asked_by_several_is_one_line_and_one_answer_given_to_several_too() -> None:
    later = "2026-12-21T10:00:00Z"
    rows = [
        _ask("r1", "lea"),
        _ask("r2", "zoe", created=later),
        _ask("r3", "sam", OTHER),
        StoredRequest("r4", "lea", "switch", OTHER, "declined", later, updated="2026-12-22T10:00:00Z", reason="No"),
        StoredRequest("r5", "zoe", "switch", OTHER, "declined", later, updated="2026-12-22T11:00:00Z", reason="No"),
        StoredRequest("r6", "ana", "switch", OTHER, "declined", later, updated="2026-12-22T12:00:00Z"),
    ]
    found = gather(rows)
    assert [(a.status, a.people) for a in found] == [
        ("declined", ["ana"]),
        ("declined", ["lea", "zoe"]),
        ("open", ["lea", "zoe"]),
        ("open", ["sam"]),
    ]
    both = next(a for a in found if a.status == "open" and a.title_id == GAME)
    assert (both.ids, both.first, both.last) == (["r1", "r2"], "2026-12-20T10:00:00Z", later)


def test_a_list_with_a_usual_kind_opens_on_it() -> None:
    kinds = [("low", "Low", lambda n: n < 3), ("high", "High", lambda n: n >= 3)]
    shown = listing.arrange([1, 2, 3], {}, "/x", {}, kinds=kinds, usual="low", steady=True)
    assert (shown.kind, shown.rows, shown.narrowed, shown.href(kind="low")) == ("low", [1, 2], False, "/x")
    other = listing.arrange([1, 2, 3], {"kind": "high"}, "/x", {}, kinds=kinds, usual="low", steady=True)
    assert (other.rows, other.narrowed, other.href(page=1)) == ([3], True, "/x?kind=high")
    assert listing.arrange([1, 2, 3], {"kind": "none"}, "/x", {}, kinds=kinds, usual="low").kind == "low"


def test_a_line_says_what_helps_to_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from lantern.models import Rating, RatingCap, Title

    client, store = _people(tmp_path, "lea", "zoe")
    app: Any = client.app
    app.state.accounts.update_user("zoe", rating_cap=RatingCap(age=12))
    store.add(_ask("r1", "lea"))
    store.add(_ask("r2", "zoe"))

    class Atlas:
        fetched, error = time.time(), None

        def get(self, _: str) -> Entry:
            return Entry("Orchard Knights", release="2199-02-14")

        def title_name(self, _: str) -> None:
            return None

    runtime = app.state.runtime
    monkeypatch.setattr(runtime, "atlas", Atlas())
    rated = [Rating(system="PEGI", rating="16")]
    sheet = Title(platform="switch", title_id=GAME, name="Orchard Knights", ratings=rated)
    monkeypatch.setattr(runtime.projection, "title", lambda _: sheet)
    people = {u.name: u for u in app.state.accounts.users()}
    (row,) = wishes.rows(runtime, store.requests(), people)
    assert (row.name, row.due, row.barred, row.listed) == ("Orchard Knights", "2199-02-14", ("zoe",), False)
    assert (row.initials, row.shown, row.others) == ("OK", ["lea", "zoe"], 0)
    text = client.get("/admin/requests").text
    assert "Comes out on" in text and "Above the age limit of zoe" in text


def test_a_long_list_of_people_is_cut_and_a_strange_platform_has_a_colour() -> None:
    ask = gather(
        [StoredRequest(f"r{n}", f"p{n}", "ps2", "SLUS-201.88", "open", f"2026-12-20T10:0{n}:00Z") for n in range(8)]
    )
    row = wishes.Row(ask[0], "SLUS", False, False)
    assert (row.shown, row.others) == (["p0", "p1", "p2", "p3"], 4) and 0 <= row.tone < 12


# -- the pages --------------------------------------------------------------------------------------------


def test_the_page_answers_everybody_who_asked_for_a_game(tmp_path: Path) -> None:
    client, store = _people(tmp_path, "lea", "zoe")
    assert "Nobody has asked for a game yet." in client.get("/admin/requests").text
    store.add(_ask("r1", "lea", name="Orchard Knights"))
    store.add(_ask("r2", "zoe", name="Orchard Knights"))
    page = client.get("/admin/requests").text
    assert page.count('dir="auto">Orchard Knights</span>') == 1 and 'value="r1,r2"' in page
    done = _answer(client, "r1,r2", "declined", reason="  Not \r\n this year ")
    assert done.headers["location"] == "/admin/requests?m=request_declined#content"
    assert {(r.status, r.reason) for r in store.requests()} == {("declined", "Not this year")}
    assert "Not this year" in client.get("/admin/requests?kind=declined").text
    assert "Every request has its answer." in client.get("/admin/requests").text
    app: Any = client.app
    said = [(e.subject, e.detail, e.actor) for e in app.state.runtime.history.events() if e.kind == "request_answered"]
    assert sorted(said) == [("lea", "declined", "boss"), ("zoe", "declined", "boss")]


def test_an_answer_is_final_and_a_second_press_says_so(tmp_path: Path) -> None:
    client, store = _people(tmp_path, "lea")
    store.add(_ask("r1", "lea"))
    assert _answer(client, "r1", q="orch", sort="name").headers["location"] == (
        "/admin/requests?q=orch&sort=name&m=request_added#content"
    )
    assert _answer(client, "r1", "declined").headers["location"] == "/admin/requests?m=request_gone#content"
    assert _answer(client, "nothing,", "done").headers["location"] == "/admin/requests?m=request_gone#content"
    assert [r.status for r in store.requests()] == ["done"]
    assert _answer(client, "r1", "maybe").status_code == 404 and _answer(client, "r1", user="nobody").status_code == 404


def test_a_game_a_thousand_people_ask_for_is_answered_from_the_page(tmp_path: Path) -> None:
    client, store = _people(tmp_path, "lea")
    for n in range(1000):  # added below the bridge's own store, which looks at the others at each one
        SqliteRequests.add(store, _ask(f"r_{n:012d}", "lea", f"01{n:09X}0000A"))
    ids = ",".join(r.id for r in store.requests())
    assert "m=request_declined" in _answer(client, ids, "declined").headers["location"]
    assert {r.status for r in store.requests()} == {"declined"}


def test_a_word_that_is_too_long_comes_back_as_it_was_typed(tmp_path: Path) -> None:
    client, store = _people(tmp_path, "lea")
    store.add(_ask("r1", "lea"))
    refused = _answer(client, "r1", "declined", reason="é" * 300)
    assert refused.status_code == 400 and "é" * 300 in refused.text and "160 characters at most" in refused.text
    assert [r.status for r in store.requests()] == ["open"]
    assert _answer(client, "r1", "declined", reason="世" * wishes.WORD).status_code == 303


def test_the_page_of_an_account_answers_that_person_alone(tmp_path: Path) -> None:
    client, store = _people(tmp_path, "lea", "zoe")
    store.add(_ask("r1", "lea"))
    store.add(_ask("r2", "zoe"))
    page = client.get("/admin/accounts/lea/requests").text
    assert 'value="r1"' in page and 'value="r2"' not in page
    done = _answer(client, "r1,r2", user="lea")
    assert done.headers["location"] == "/admin/accounts/lea/requests?m=request_added#content"
    assert {r.user: r.status for r in store.requests()} == {"lea": "done", "zoe": "open"}
    assert "Game added" in client.get("/admin/accounts/lea/requests").text
    assert client.get("/admin/accounts/nobody/requests").status_code == 404
    assert "/admin/accounts/lea/requests" in client.get("/admin/accounts/lea").text


def test_the_menu_and_the_home_page_say_that_somebody_asks(tmp_path: Path) -> None:
    from lantern.server.accounts import utc

    client, store = _people(tmp_path, "lea", "zoe", "sam")
    store.add(_ask("old", "sam", OTHER, "2026-01-01T10:00:00Z", name="Lost Letters"))
    store.add(_ask("r1", "lea", created=utc(), name="Orchard Knights"))
    app: Any = client.app
    pages = app.state.admin_pages
    assert pages.badges("manager")["requests"] == {"n": 2, "level": "info"} and "requests" not in pages.badges(
        "observer"
    )
    home = client.get("/admin/").text
    assert "lea would like Orchard Knights" in home and "Lost Letters" not in home  # it waits on its own page
    store.add(_ask("r2", "zoe", created=utc(), name="Orchard Knights"))
    item, others = attention._wishes(app.state.runtime)
    assert others.fields == {"count": 1}  # the one of January is counted, not told of
    assert item.href == "/admin/requests?q=Orchard+Knights"
    assert item.text == "Several people would like {game}" and item.detail == "lea, zoe" and item.private
    for n in range(5):
        store.add(_ask(f"m{n}", "sam", f"0100ABCD000{n}1000", utc()))
    assert attention._wishes(app.state.runtime)[-1].fields == {"count": 4}


def test_the_reader_goes_on_from_the_next_line(tmp_path: Path) -> None:
    client, store = _people(tmp_path, "lea", "zoe")
    for ident, user, title in (("r1", "lea", GAME), ("r2", "zoe", GAME), ("r3", "lea", OTHER)):
        store.add(_ask(ident, user, title))
    page = client.get("/admin/accounts/lea/requests").text
    assert page.count("Also asked by zoe") == 1  # whom an answer from here does not reach
    assert 'id="ask-r1"' in page and 'name="near" value="r3"' in page
    where = _answer(client, "r1,r2", near="r3", page="2", q="0100").headers["location"]
    assert where == "/admin/requests?q=0100&page=2&m=request_added#ask-r3"
    page = client.get("/admin/messages/new?to=lea&title=Orchard%20%22Knights%22").text
    assert 'value="Orchard &#34;Knights&#34;"' in page


def test_turned_off_from_the_settings_the_page_says_so(tmp_path: Path) -> None:
    app: Any = make_app(Config(uid=new_uid(), requests=GameRequestsPlan(False)), tmp_path / "state", run=False)
    client = _admin(TestClient(app, client=("127.0.0.1", 50000), follow_redirects=False))
    app.state.accounts.create_user("lea", ("library", "requests"))
    page = client.get("/admin/requests").text
    assert "Game requests are off." in page and "/admin/config/requests" in page
    assert "/admin/accounts/lea/requests" not in client.get("/admin/accounts/lea").text
    assert client.get("/admin/accounts/lea/requests").status_code == 404 and _answer(client, "r1").status_code == 404


# -- the person's own page --------------------------------------------------------------------------------


def test_a_person_sees_the_answer_and_takes_a_request_back(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.accounts.update_user("lea", scopes=("library", "requests"))
    browser, store = _signed(app), app.state.runtime.asks
    assert "You have no game request." in browser.get("/account/requests").text
    store.add(_ask("r1", "lea", name="Orchard Knights"))
    store.add(_ask("r2", "lea", OTHER, name="Lost Letters"))
    store.add(_ask("r3", "zoe", name="Orchard Knights"))
    app.state.admin_pages.lantern.answer_request("r2", "declined", "Not this year")
    page = browser.get("/account/requests").text
    assert page.index("Orchard Knights") < page.index("Lost Letters") and "Not this year" in page
    assert 'value="r3"' not in page
    assert _post(browser, "/account/requests/withdraw", id="r3").status_code == 303  # somebody else's: nothing happens
    assert (
        _post(browser, "/account/requests/withdraw", id="r1")
        .headers["location"]
        .endswith("m=request_withdrawn#content")
    )
    assert (
        _post(browser, "/account/requests/withdraw", id="r2").headers["location"].endswith("m=request_removed#content")
    )
    assert [r.id for r in store.requests()] == ["r3"]
