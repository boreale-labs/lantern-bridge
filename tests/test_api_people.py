# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The accounts, the consoles, the requests and the messages through the API: who may, what no token touches, and what
no answer says."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from lantern.models import RatingCap
from lantern.server.accounts import utc
from lantern.server.messages import StoredMessage
from lantern.server.sqlite_requests import SqliteRequests
from lantern.server.title_requests import StoredRequest

from lantern_bridge import people
from lantern_bridge.admin import presets
from lantern_bridge.api import BASE
from lantern_bridge.api.people_answers import MOST_ANSWERED
from lantern_bridge.api.rights import BRIDGE_RIGHTS, MEMBER_RIGHTS
from lantern_bridge.config import ApiPlan, GameRequestsPlan, Messages
from lantern_bridge.notice_events import reader_of
from lantern_bridge.notices import APP
from test_account_pages import WORD, _bridge, _pair, _signed
from test_api_queue import WRITES as OF_THE_LINE
from test_api_reading import LONE, MOSS, TIDE, _bearer, _client, _rate, _shelf
from test_api_settings import WRITES as OF_THE_SETTINGS
from test_api_sheets import OF_THE_SHEETS
from test_api_webhooks import WRITES as OF_THE_WEBHOOKS
from test_api_writing import WRITES as OF_THE_LIBRARY
from test_api_writing import _do, _journal
from test_inbox import WRITES as OF_THE_INBOX
from test_mirror_share import WRITES as OF_THE_MIRRORS
from test_targeting import _drawn, _form
from test_targeting import _people as _sharing

DRAWN = "0123456789abcdef-1"
READS = {
    "/accounts": "people.read",
    "/accounts/lea": "people.read",
    "/devices": "people.read",
    "/devices/d_nobody": "people.read",
    "/pairings": "people.read",
    "/invitations": "people.read",
    "/requests": "requests.read",
    "/messages": "messages.read",
    "/messages/m_none/recipients": "messages.read",
    "/conversations": "messages.read",
}
#: Every address that acts on people: the right it asks for, and a body it takes.
WRITES: dict[tuple[str, str], tuple[str, dict[str, Any] | None]] = {
    ("POST", "/accounts"): ("accounts.write", {"name": "mia", "preset": "guest"}),
    ("PATCH", "/accounts/lea"): ("accounts.write", {"state": "frozen"}),
    ("DELETE", "/accounts/lea?confirm=lea"): ("people.delete", None),
    ("POST", "/accounts/group"): ("accounts.write", {"do": "freeze", "accounts": ["lea"]}),
    ("PATCH", "/devices/d_nobody"): ("devices.write", {"state": "suspended"}),
    ("DELETE", "/devices/d_nobody"): ("devices.write", None),
    ("POST", "/devices/group"): ("devices.write", {"do": "revoke", "devices": ["d_nobody"]}),
    ("POST", "/pairings/p_none/approve"): ("pairings.approve", {"account": "lea", "code": "x"}),
    ("POST", "/pairings/p_none/refuse"): ("pairings.approve", None),
    ("POST", "/invitations"): ("invitations.write", {"accounts": ["lea"]}),
    ("DELETE", "/invitations/i_none"): ("invitations.write", None),
    ("POST", "/requests/answers"): ("requests.answer", {"requests": ["r1"], "answer": "done"}),
    ("POST", "/messages"): ("messages.send", {"client_id": DRAWN, "account": "lea", "body": "Hello"}),
    ("POST", "/conversations/lea/settle"): ("messages.send", {"up_to": "m_none"}),
    ("PUT", "/maintenance"): ("maintenance.write", {"minutes": 5}),
    ("DELETE", "/maintenance"): ("maintenance.write", None),
}
#: Those a member's token opens too, when its account may.
FOR_MEMBERS: dict[tuple[str, str], tuple[str, dict[str, Any] | None]] = {
    ("POST", "/requests"): ("requests.ask", {"title_id": MOSS}),
    ("DELETE", "/requests/r_none"): ("requests.ask", None),
}


def _open(tmp_path: Path, **settings: Any) -> Any:
    app = _bridge(tmp_path, api=ApiPlan(True, True, tuple(MEMBER_RIGHTS)), **settings)
    app.state.accounts.create_user("boss", [*presets.PRESETS["full"], "admin"])
    return app


def _device(app: Any, user: str = "lea", name: str = "Lite", scopes: Any = None) -> str:
    return str(app.state.accounts.issue(user, name, scopes or presets.PRESETS["full"])[1].id)


def _member(app: Any, name: str = "lea") -> dict[str, str]:
    owner = app.state.accounts.user(name)
    return _bearer(app, *MEMBER_RIGHTS, owner=owner, member_rights=tuple(MEMBER_RIGHTS))


def _as(app: Any, who: dict[str, str], method: str, path: str, body: Any = None) -> httpx2.Response:
    answer: httpx2.Response = _client(app).request(method, BASE + path, headers=who, json=body)
    return answer


def _asked(ident: str, user: str, title: str = MOSS, created: str = "2026-12-20T10:00:00Z") -> StoredRequest:
    return StoredRequest(ident, user, "switch", title, "open", created)


def _said(ident: str, user: str | None, body: str, ago: int = 0, **more: Any) -> StoredMessage:
    sender = "account" if user and not more.pop("ours", False) else "server"
    created = utc(datetime.now(UTC) - timedelta(minutes=ago))
    return StoredMessage(ident, sender, user or "" if sender == "account" else "", user, ident, created, body, **more)


def _results(answer: Any) -> dict[str, str]:
    return {line.get("id", line.get("account")): line["result"] for line in answer["items"]}


# -- who may -------------------------------------------------------------------------------------------


def test_the_tables_have_every_address(tmp_path: Path) -> None:
    acts = [
        (method.upper(), operation["security"][0]["token"])
        for item in _open(tmp_path).state.api.openapi()["paths"].values()
        for method, operation in item.items()
        if method != "get"
    ]
    known = (
        OF_THE_LIBRARY
        | WRITES
        | OF_THE_SETTINGS
        | OF_THE_WEBHOOKS
        | OF_THE_MIRRORS
        | OF_THE_LINE
        | OF_THE_SHEETS
        | OF_THE_INBOX
        | FOR_MEMBERS
    )
    assert sorted(acts) == sorted((method, [right]) for (method, _), (right, _) in known.items())


@pytest.mark.parametrize("path", READS)
def test_each_list_asks_for_its_right(tmp_path: Path, path: str) -> None:
    app, right = _open(tmp_path), READS[path]
    assert _as(app, {}, "GET", path).status_code == 401
    refused = _as(app, _bearer(app, *(r for r in BRIDGE_RIGHTS if r != right)), "GET", path)
    assert refused.status_code == 403 and right in refused.json()["detail"]
    assert _as(app, _bearer(app, right), "GET", path).status_code in (200, 404)
    assert _as(app, _member(app), "GET", path).status_code == (200 if path == "/requests" else 403)


@pytest.mark.parametrize("call", WRITES)
def test_each_gesture_asks_for_its_right_and_is_closed_to_members(tmp_path: Path, call: tuple[str, str]) -> None:
    app, (method, path), (right, body) = _open(tmp_path), call, WRITES[call]
    lines = app.state.runtime.history.count_events()
    assert _as(app, {}, method, path, body).status_code == 401
    refused = _as(app, _bearer(app, *(r for r in BRIDGE_RIGHTS if r != right)), method, path, body)
    assert refused.status_code == 403 and right in refused.json()["detail"]
    assert _as(app, _member(app), method, path, body).status_code == 403
    # nothing was done: the only line is the refusal of the token that lacks the right
    assert app.state.runtime.history.count_events() == lines + 1
    assert _as(app, _bearer(app, right), method, path, body).status_code in (200, 201, 404)


def test_no_answer_tells_how_a_person_signs_in_nor_a_code(tmp_path: Path) -> None:
    app = _open(tmp_path)
    _signed(app)  # lea has a password now
    desk = app.state.admin_pages.lantern.desk
    entry = desk.start("Kitchen Switch", ("library",), None)
    made = _do(app, "POST", "/invitations", {"accounts": ["lea"]})["items"][0]
    everything = _bearer(app, *BRIDGE_RIGHTS)
    for path in READS:
        text = _as(app, everything, "GET", path).text
        for secret in (entry.code, entry.token, made["code"], WORD, "password", "passkey", "mail"):
            assert secret is None or str(secret) not in text, (path, secret)


# -- the accounts --------------------------------------------------------------------------------------


def test_an_account_is_created_changed_and_deleted(tmp_path: Path) -> None:
    app = _open(tmp_path)
    accounts = app.state.accounts
    made = _do(app, "POST", "/accounts", {"name": "mia", "preset": "child"}, status=201)
    assert made["schema"] == 1 and made["rating_cap"] == {"age": presets.CHILD_AGE} and made["devices"] == 0
    assert made["state"] == "active" and not made["protected"] and "last_used" not in made
    assert _do(app, "POST", "/accounts", {"name": "Mia", "preset": "full"}, status=409)["code"] == "conflict"
    device = _device(app, "mia", scopes=["library", "requests"])
    changed = _do(app, "PATCH", "/accounts/mia", {"scopes": ["library"], "rating_cap": None})
    assert changed["scopes"] == ["library"] and "rating_cap" not in changed and changed["devices"] == 1
    assert accounts.device(device).scopes == ("library",), "its consoles lose what it loses"
    _do(app, "PATCH", "/accounts/mia", {"state": "frozen"})
    lines = _journal(app, "account_changed")
    assert _do(app, "PATCH", "/accounts/mia", {"state": "frozen", "scopes": ["library"]})["state"] == "frozen"
    assert _journal(app, "account_changed") == lines, "the same again is nothing"
    assert _do(app, "DELETE", "/accounts/mia?confirm=lea", status=400)["code"] == "bad_request"
    assert _do(app, "DELETE", "/accounts/mia?confirm=mia") == {"schema": 1, "name": "mia", "deleted": True}
    assert accounts.user("mia") is None and accounts.device(device) is None
    assert _do(app, "DELETE", "/accounts/mia?confirm=mia", status=404)["code"] == "not_found"
    assert _journal(app, "account_added") == [("mia", "", True)] == _journal(app, "account_deleted")


@pytest.mark.parametrize(
    "body",
    [
        {"name": "mia"},
        {"name": "mia", "preset": "guest", "scopes": ["library"]},
        {"name": "mia", "scopes": []},
        {"name": "mia", "scopes": ["fly"]},
        {"name": "m a", "preset": "guest"},
        {"name": "mia", "preset": "guest", "rating_cap": {"age": 0}},
        {"name": "mia", "preset": "guest", "password": WORD},
    ],
)
def test_an_account_that_means_nothing_is_not_created(tmp_path: Path, body: dict[str, Any]) -> None:
    app = _open(tmp_path)
    assert _do(app, "POST", "/accounts", body, status=400)["code"] == "bad_request"
    assert app.state.accounts.user("mia") is None


def test_no_token_touches_an_administrator_nor_makes_one(tmp_path: Path) -> None:
    app = _open(tmp_path)
    accounts, device = app.state.accounts, _device(app, "boss")
    theirs = accounts.create_invitation("boss", ("library",), utc(datetime.now(UTC) + timedelta(days=1)), 1)
    entry = app.state.admin_pages.lantern.desk.start("Kitchen Switch", ("library",), None)
    before = accounts.user("boss"), accounts.device(device)
    assert _do(app, "GET", "/accounts/boss")["protected"] is True
    for method, path, body in (
        ("PATCH", "/accounts/boss", {"state": "frozen"}),
        ("PATCH", "/accounts/boss", {"scopes": ["library"]}),
        ("DELETE", "/accounts/boss?confirm=boss", None),
        ("PATCH", f"/devices/{device}", {"name": "Mine"}),
        ("DELETE", f"/devices/{device}", None),
        ("DELETE", f"/invitations/{theirs.id}", None),
        ("POST", f"/pairings/{entry.id}/approve", {"account": "boss", "code": entry.code}),
        ("PATCH", "/accounts/lea", {"scopes": ["library", "admin"]}),
        ("POST", "/accounts", {"name": "mia", "scopes": ["library", "cheats.write"]}),
        ("POST", "/accounts/group", {"do": "scopes", "accounts": ["lea"], "add": ["admin"]}),
    ):
        assert _do(app, method, path, body, status=403)["code"] == "protected", path
    for path, body in (
        ("/accounts/group", {"do": "freeze", "accounts": ["boss"]}),
        ("/devices/group", {"do": "revoke", "devices": [device]}),
        ("/invitations", {"accounts": ["boss"]}),
    ):
        assert list(_results(_do(app, "POST", path, body)).values()) == ["protected"]
    assert (accounts.user("boss"), accounts.device(device)) == before
    assert len(accounts.invitations()) == 1 and "admin" not in accounts.user("lea").scopes


def test_a_group_of_accounts_has_a_result_for_each(tmp_path: Path) -> None:
    app = _open(tmp_path)
    accounts = app.state.accounts
    asked = {"do": "freeze", "accounts": ["lea", "zoe", "nobody", "boss", "lea"]}
    expected = {"lea": "changed", "zoe": "changed", "nobody": "not_found", "boss": "protected"}
    tried = _do(app, "POST", "/accounts/group", {**asked, "dry_run": True})
    assert _results(tried) == expected and tried["dry_run"] and accounts.user("lea").state == "active"
    done = _do(app, "POST", "/accounts/group", asked)
    assert _results(done) == expected and done["changed"] == 2 and accounts.user("lea").state == "frozen"
    assert _results(_do(app, "POST", "/accounts/group", asked))["lea"] == "unchanged"
    accounts.update_user("zoe", scopes=("library",))
    less = {"do": "scopes", "accounts": ["lea", "zoe"], "remove": ["library"]}
    assert _results(_do(app, "POST", "/accounts/group", less)) == {"lea": "changed", "zoe": "refused"}
    assert "library" not in accounts.user("lea").scopes and accounts.user("zoe").scopes == ("library",)
    for wrong in ({"do": "scopes", "accounts": ["lea"]}, {**asked, "add": ["library"]}, {**asked, "accounts": []}):
        _do(app, "POST", "/accounts/group", wrong, status=400)
    _do(app, "POST", "/accounts/group", {**asked, "accounts": [f"a{n}" for n in range(501)]}, status=400)


def test_the_accounts_are_paged_and_narrowed(tmp_path: Path) -> None:
    app = _open(tmp_path)
    app.state.accounts.update_user("zoe", state="frozen")
    who, names, cursor = _bearer(app, "people.read"), list[str](), ""
    while True:
        page = _as(app, who, "GET", f"/accounts?page_size=1{cursor}").json()
        names += [a["name"] for a in page["items"]]
        assert page["total"] == 3
        if "next" not in page:
            break
        cursor = f"&cursor={page['next']}"
    assert names == ["boss", "lea", "zoe"]
    assert [a["name"] for a in _do(app, "GET", "/accounts?state=frozen")["items"]] == ["zoe"]
    assert [a["name"] for a in _do(app, "GET", "/accounts?q=LE")["items"]] == ["lea"]
    app.state.runtime.family.give(app.state.accounts.user("zoe"), app.state.accounts.user("lea"))
    looked = {a["name"]: a["looked_after_by"] for a in _do(app, "GET", "/accounts")["items"]}
    assert looked == {"boss": [], "lea": [], "zoe": ["lea"]}


# -- the consoles --------------------------------------------------------------------------------------


def test_a_console_is_renamed_limited_suspended_and_signed_out(tmp_path: Path) -> None:
    app = _open(tmp_path)
    device = _device(app)
    path = f"/devices/{device}"
    body = {"name": " Living  room ", "scopes": ["library", "saves"], "rating_cap": {"age": 7}, "state": "suspended"}
    changed = _do(app, "PATCH", path, body)
    assert (changed["name"], changed["scopes"], changed["state"]) == ("Living room", ["library", "saves"], "suspended")
    assert changed["rating_cap"] == {"age": 7} and changed["account"] == "lea"
    lines = _journal(app, "device_changed")
    assert _do(app, "PATCH", path, body) == changed and _journal(app, "device_changed") == lines
    assert _do(app, "PATCH", path, {"scopes": ["library", "cheats"]}, status=409)["code"] == "conflict"
    assert _do(app, "PATCH", path, {"scopes": []}, status=400)["code"] == "bad_request"
    assert "rating_cap" not in _do(app, "PATCH", path, {"rating_cap": None, "state": "active"})
    assert _do(app, "DELETE", path) == {"schema": 1, "id": device, "revoked": True}
    _do(app, "DELETE", path, status=404)
    assert _journal(app, "revoked") == [("lea", "Living room", True)]


def test_a_group_of_consoles_has_a_result_for_each(tmp_path: Path) -> None:
    app = _open(tmp_path)
    one, two = _device(app, name="One"), _device(app, name="Two", scopes=["library"])
    kept = app.state.accounts

    def group(do: str, **more: Any) -> dict[str, str]:
        return _results(_do(app, "POST", "/devices/group", {"do": do, "devices": [one, two, "d_nobody"], **more}))

    assert group("suspend", dry_run=True) == {one: "changed", two: "changed", "d_nobody": "not_found"}
    assert not kept.device(one).suspended
    assert group("suspend")[one] == "changed" and kept.device(one).suspended
    assert group("suspend")[one] == "unchanged"
    assert group("scopes", remove=["library"]) == {one: "changed", two: "refused", "d_nobody": "not_found"}
    assert "library" not in kept.device(one).scopes and kept.device(two).scopes == ("library",)
    assert group("resume")[two] == "changed" and group("revoke")[two] == "changed"
    assert kept.devices("lea") == []


def test_the_consoles_are_narrowed(tmp_path: Path) -> None:
    app = _open(tmp_path)
    lite, dock = _device(app, name="Lite"), _device(app, "zoe", "Dock", ["library"])
    app.state.accounts.update_device(dock, suspended=True)

    def ids(asked: str) -> list[str]:
        return [d["id"] for d in _do(app, "GET", f"/devices?{asked}")["items"]]

    assert ids("") == [lite, dock] and ids("q=ZO") == [dock] == ids("account=zoe") == ids("state=suspended")
    assert ids("idle_since=2020-01-01T00:00:00Z") == [] and ids("idle_since=2100-01-01T00:00:00Z") == [lite, dock]
    _do(app, "GET", "/devices?idle_since=yesterday", status=400)


# -- the ways in ---------------------------------------------------------------------------------------


def test_a_console_is_let_in_by_the_code_it_shows(tmp_path: Path) -> None:
    app = _open(tmp_path)
    desk = app.state.admin_pages.lantern.desk
    entry, other = (desk.start(name, ("library", "saves"), None) for name in ("Kitchen", "Attic"))
    waiting = _do(app, "GET", "/pairings")["items"]
    assert {p["device"] for p in waiting} == {"Kitchen", "Attic"} and "code" not in waiting[0]
    path = f"/pairings/{entry.id}/approve"
    _do(app, "POST", path, {"account": "lea", "code": other.code}, status=400)
    _do(app, "POST", path, {"account": "nobody", "code": entry.code}, status=404)
    assert app.state.accounts.devices("lea") == []
    body = {"account": "lea", "code": entry.code, "scopes": ["library"], "rating_cap": {"age": 7}}
    assert _do(app, "POST", path, body)["scopes"] == ["library"]
    (device,) = app.state.accounts.devices("lea")
    assert device.device == "Kitchen" and device.rating_cap.age == 7
    _do(app, "POST", path, body, status=404)
    assert _do(app, "POST", f"/pairings/{other.id}/refuse")["refused"] is True
    _do(app, "POST", f"/pairings/{other.id}/refuse", status=404)
    assert _journal(app, "paired") == [("lea", "Kitchen", True)] and _do(app, "GET", "/pairings")["total"] == 0


def test_invitations_are_made_together_and_their_codes_said_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _open(tmp_path)
    body = {"accounts": ["lea", "zoe", "nobody"], "devices": 2, "note": "For  the holidays"}
    assert "code" not in _do(app, "POST", "/invitations", {**body, "dry_run": True})["items"][0]
    assert app.state.accounts.invitations() == []
    answer = _as(app, _bearer(app, "invitations.write"), "POST", "/invitations", body)
    assert answer.headers["cache-control"] == "no-store"
    lea, zoe, nobody = answer.json()["items"]
    assert lea["code"] and lea["code"] != zoe["code"] and nobody == {"account": "nobody", "result": "not_found"}
    kept = _do(app, "GET", "/invitations?account=lea")["items"]
    assert [(i["id"], i["note"], i["devices"], i["used"]) for i in kept] == [(lea["id"], "For the holidays", 2, 0)]
    assert lea["code"] not in json.dumps(kept)
    assert all(lea["code"] not in line[1] for line in _journal(app, "account_changed"))
    assert _do(app, "DELETE", f"/invitations/{lea['id']}")["revoked"] is True
    _do(app, "DELETE", f"/invitations/{lea['id']}", status=404)
    monkeypatch.setattr(people, "MOST_INVITATIONS", 2)
    made = _results(_do(app, "POST", "/invitations", {"accounts": ["lea", "zoe"]}))
    assert sorted(made.values()) == ["full", "made"]


# -- the requests --------------------------------------------------------------------------------------


def test_a_member_asks_for_a_game_and_sees_their_own(tmp_path: Path) -> None:
    app = _open(tmp_path)
    store = app.state.runtime.asks
    store.add(_asked("r-zoe", "zoe", TIDE))
    app.state.accounts.update_user("lea", scopes=("library", "requests"))
    who = _member(app)
    made = _as(app, who, "POST", "/requests", {"title_id": MOSS})
    assert made.status_code == 201 and made.json()["status"] == "open" and "account" not in made.json()
    again = _as(app, who, "POST", "/requests", {"title_id": MOSS})
    assert again.status_code == 200 and again.json()["id"] == made.json()["id"]
    assert [r["id"] for r in _as(app, who, "GET", "/requests").json()["items"]] == [made.json()["id"]]
    assert _as(app, who, "GET", "/requests?account=zoe").status_code == 403
    assert _as(app, who, "DELETE", "/requests/r-zoe").status_code == 404 and len(store.requests("zoe")) == 1
    everyone = _do(app, "GET", "/requests")["items"]
    assert [r["account"] for r in everyone] == ["lea", "zoe"]
    assert _as(app, who, "DELETE", f"/requests/{made.json()['id']}").status_code == 200
    # the bridge's own token asks in nobody's name
    _do(app, "POST", "/requests", {"title_id": MOSS}, status=403)
    _do(app, "DELETE", "/requests/r-zoe", status=403)
    app.state.accounts.update_user("lea", scopes=("library",))
    assert _as(app, who, "GET", "/requests").status_code == 403, "the account lost it, and so did the token"


def test_requests_are_answered_together_and_once(tmp_path: Path) -> None:
    app = _open(tmp_path)
    store = app.state.runtime.asks
    for n, title in enumerate((MOSS, TIDE, LONE)):
        store.add(_asked(f"r{n}", "lea", title))
    body = {"requests": ["r0", "r1", "r9"], "answer": "declined", "reason": "Not this  year"}
    assert _results(_do(app, "POST", "/requests/answers", {**body, "dry_run": True}))["r0"] == "answered"
    assert {r.status for r in store.requests()} == {"open"}
    assert _results(_do(app, "POST", "/requests/answers", body)) == {
        "r0": "answered",
        "r1": "answered",
        "r9": "not_found",
    }
    assert _results(_do(app, "POST", "/requests/answers", body))["r0"] == "not_open"
    (told, _) = _do(app, "GET", "/requests?status=declined")["items"]
    assert told["reason"] == "Not this year" and told["updated"]
    assert _do(app, "GET", "/requests?status=open")["total"] == 1
    for wrong in ({**body, "answer": "done"}, {**body, "reason": "é" * 300}):
        _do(app, "POST", "/requests/answers", wrong, status=400)


def test_a_thousand_requests_are_answered_in_one_call(tmp_path: Path) -> None:
    app = _open(tmp_path)
    store, notices = app.state.runtime.asks, app.state.notices
    lea = reader_of(app.state.accounts.user("lea"))
    notices.set(lea, "request_answered", APP, True)
    ids = [f"r_{n:012d}" for n in range(MOST_ANSWERED)]
    for n, ident in enumerate(ids):
        SqliteRequests.add(store, _asked(ident, "lea" if n % 2 else "zoe", f"01{n:09X}0000A"))
    body = {"requests": ids, "answer": "declined", "reason": "Not this year"}
    _do(app, "POST", "/requests/answers", {**body, "requests": [*ids, "r_more"]}, status=400)
    assert set(_results(_do(app, "POST", "/requests/answers", body)).values()) == {"answered"}
    assert {r.status for r in store.requests()} == {"declined"}
    assert [(x.subject, x.count) for x in notices.store.lines(lea)] == [("request_answered", len(ids) // 2)]
    assert sorted(_journal(app, "request_answered")) == [("lea", "declined", True), ("zoe", "declined", True)]


# -- the messages --------------------------------------------------------------------------------------


def test_a_message_is_sent_once_however_often_it_is_asked(tmp_path: Path) -> None:
    app = _open(tmp_path)
    body = {"client_id": DRAWN, "account": "lea", "body": "The server moves tonight."}
    first = _do(app, "POST", "/messages", body, status=201)
    assert (first["from"], first["account"], first["announcement"]) == ("server", "lea", False)
    assert _do(app, "POST", "/messages", body)["id"] == first["id"]
    assert _do(app, "POST", "/messages", {**body, "body": "Other"}, status=409)["code"] == "conflict"
    assert _journal(app, "message_sent") == [("lea", "", True)]
    news = {"client_id": DRAWN + "2", "everyone": True, "body": "Hello all"}
    assert _do(app, "POST", "/messages", news, status=201)["announcement"] is True
    assert _journal(app, "message_sent")[0] == ("", "to everyone", True)
    for wrong in ({**news, "account": "lea"}, {**body, "account": None}, {**body, "client_id": "short"}):
        _do(app, "POST", "/messages", wrong, status=400)
    _do(app, "POST", "/messages", {**body, "client_id": DRAWN + "3", "account": "nobody"}, status=404)
    receipts = _do(app, "GET", f"/messages/{first['id']}/recipients")["items"]
    assert receipts == [{"account": "lea", "view": "unknown"}]


def test_the_messages_come_newest_first_page_by_page(tmp_path: Path) -> None:
    app = _open(tmp_path)
    store = app.state.runtime.messages
    for n in range(5):
        store.add(_said(f"m{n}", "lea" if n % 2 else "zoe", f"Text {n}", ago=10 - n), ())
    who, seen, cursor = _bearer(app, "messages.read"), list[str](), ""
    while True:
        page = _as(app, who, "GET", f"/messages?page_size=2{cursor}").json()
        seen += [m["id"] for m in page["items"]]
        assert page["total"] == 5
        if "next" not in page:
            break
        cursor = f"&cursor={page['next']}"
    assert seen == ["m4", "m3", "m2", "m1", "m0"]
    assert [m["id"] for m in _do(app, "GET", "/messages?account=lea")["items"]] == ["m3", "m1"]
    assert _do(app, "GET", "/messages?from=server")["total"] == 0
    _do(app, "GET", "/messages/m0/recipients", status=404)  # a person's own message


def test_a_message_telemetry_chose_is_not_told_of(tmp_path: Path) -> None:
    from test_account_pages import _operator
    from test_targeting import WHERE

    app = _open(tmp_path)
    _sharing(app, tom="22.1.0")
    boss = _operator(app, "chief")
    boss.post(WHERE, data=_form(_drawn(boss), title="An update", days="7"))
    store = app.state.runtime.messages
    (hidden,) = store.targets()
    store.add(_said("m-answer", "tom", "Thanks", reply_to=hidden), ())
    (told,) = _do(app, "GET", "/messages")["items"]
    assert told["id"] == "m-answer" and "reply_to" not in told
    _do(app, "GET", f"/messages/{hidden}/recipients", status=404)


def test_a_conversation_is_settled_up_to_what_was_read(tmp_path: Path) -> None:
    app = _open(tmp_path)
    store = app.state.runtime.messages
    store.add(_said("m1", "lea", "Are you there?", ago=5), ())
    store.add(_said("m2", "lea", "Hello?", ago=4), ())
    (one,) = _do(app, "GET", "/conversations?waiting=true")["items"]
    assert one["account"] == "lea" and one["messages"] == 2
    assert (one["last"]["id"], one["last"]["from"]) == ("m2", "account")
    path = "/conversations/lea/settle"
    assert _do(app, "POST", path, {"up_to": "m1"})["waiting"] is True, "another came since"
    assert _do(app, "POST", path, {"up_to": "m2"})["waiting"] is False
    assert _do(app, "GET", "/conversations?waiting=true")["total"] == 0
    _do(app, "POST", path, {"up_to": "m9"}, status=400)
    _do(app, "POST", "/conversations/zoe/settle", {"up_to": "m2"}, status=404)


def test_what_the_settings_turn_off_says_so(tmp_path: Path) -> None:
    app = _open(tmp_path, messages=Messages(enabled=False), requests=GameRequestsPlan(enabled=False))
    for method, path, body in (
        ("GET", "/messages", None),
        ("GET", "/conversations", None),
        ("POST", "/messages", WRITES["POST", "/messages"][1]),
        ("GET", "/requests", None),
        ("POST", "/requests/answers", WRITES["POST", "/requests/answers"][1]),
    ):
        assert _do(app, method, path, body, status=409)["code"] == "turned_off", path


# -- the age limit of a member's token -------------------------------------------------------------------


def test_the_strictest_limit_of_the_consoles_holds_for_the_members_token(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    _rate(app, MOSS, "18")
    _rate(app, TIDE, "7")
    accounts = app.state.accounts
    _pair(app, "lea", "Lite", presets.PRESETS["full"])
    (device,) = accounts.devices("lea")
    who = _bearer(app, "library.read", owner=accounts.user("lea"), member_rights=tuple(MEMBER_RIGHTS))

    def seen() -> set[str]:
        return {t["id"] for t in _as(app, who, "GET", "/library/titles").json()["items"]}

    assert seen() == {MOSS, TIDE, LONE}
    accounts.update_device(device.id, rating_cap=RatingCap(age=12))
    assert seen() == {TIDE, LONE}
    accounts.update_user("lea", rating_cap=RatingCap(age=3, unrated="hide"))
    assert seen() == set(), "whichever is the strictest"
