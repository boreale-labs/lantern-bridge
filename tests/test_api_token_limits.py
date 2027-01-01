# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A token limited to some sources or some accounts: what it sees, what it may do, and that nothing tells it of the
rest. Every route is walked, so that a new one is closed until it says what it keeps to."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

import httpx2
import pytest
from lantern.server.title_requests import StoredRequest

from lantern_bridge.__main__ import main
from lantern_bridge.admin import presets
from lantern_bridge.api import BASE
from lantern_bridge.api import tokens as kept
from lantern_bridge.api.rights import ACCOUNTS, BRIDGE_RIGHTS, CLOSED, MEMBER_RIGHTS, SOURCES
from lantern_bridge.api.tokens import TokenError, TokenStore
from lantern_bridge.config import ApiPlan, FolderSource, GameRequestsPlan, Messages, save
from test_account_pages import _bridge, _operator, _post
from test_api_people import _said
from test_api_reading import LONE, MOSS, TIDE, _client
from test_token_pages import PAGE, _make, _on, _secret

#: Names that a token limited to the other source, or the other account, must never read anywhere.
FAR_SOURCE = ("attic-shelf", "Lone", "mystery", LONE)
LIMIT = "/admin/config/api/limit"
FAR_ACCOUNT = ("zed", "Zedbox", "zed-says", "r_zed", "m_zed")


def _open(tmp_path: Path) -> Any:
    """A bridge with a source and an account to keep to, and one of each that is another's business."""
    near, far = tmp_path / "games", tmp_path / "other games"
    for folder in (near, far):
        folder.mkdir()
    (near / f"Moss Garden [{MOSS}][v0].nsp").write_bytes(b"moss")
    (near / f"Calm Tide [{TIDE}][v0].nsp").write_bytes(b"tide")
    (far / f"Calm Tide [{TIDE}][v0].nsp").write_bytes(b"tide")
    (far / f"Lone DLC [{LONE[:-4]}1001][v0].nsp").write_bytes(b"lone")
    (far / "mystery.nsp").write_bytes(b"?")
    app = _bridge(
        tmp_path,
        sources=[FolderSource("shelf", near, writable=True), FolderSource("attic-shelf", far)],
        api=ApiPlan(True, True, tuple(MEMBER_RIGHTS)),
        requests=GameRequestsPlan(True),
        messages=Messages(True),
    )
    app.state.runtime.cycle(batch=50)
    accounts = app.state.accounts
    accounts.create_user("zed", presets.PRESETS["full"])
    accounts.issue("lea", "Leabox", presets.PRESETS["full"])
    accounts.issue("zed", "Zedbox", presets.PRESETS["full"])
    for user in ("lea", "zed"):
        app.state.runtime.asks.add(StoredRequest(f"r_{user}", user, "switch", MOSS, "open", "2026-12-20T10:00:00Z"))
        app.state.runtime.messages.add(_said(f"m_{user}", user, f"{user}-says"))
    return app


def _token(app: Any, *rights: str, **limit: Any) -> dict[str, str]:
    store = app.state.accounts.tokens
    if "accounts" in limit:
        limit["accounts"] = [app.state.accounts.user(name) for name in limit["accounts"]]
    name = f"Script {len(store.everyone())}"
    secret = store.create(name, rights or BRIDGE_RIGHTS, made_by="boss", **limit)[0]
    return {"Authorization": f"Bearer {secret}"}


def _call(app: Any, who: dict[str, str], method: str, path: str, body: Any = None) -> httpx2.Response:
    answer: httpx2.Response = _client(app).request(method, BASE + path, headers=who, json=body)
    return answer


def _routes(app: Any) -> list[Any]:
    return [route for route in app.state.api.routes if getattr(route, "check", None) is not None]


def _filled(path: str) -> str:
    """An address of a route, with something that is far in each place when there is one."""
    lone = path.replace("{title_id}", LONE).replace("{name}", "zed").replace("{account}", "zed")
    lone = lone.replace("{source_id}", "attic-shelf").replace("{message_id}", "m_zed")
    lone = lone.replace("{request_id}", "r_zed").replace("{kind}", "icon").replace("{owner}", "example")
    return re.sub(r"\{[^}]+\}", "1", lone)


@pytest.mark.parametrize(("kind", "limit", "far"), [
    (SOURCES, {"sources": ["shelf"]}, FAR_SOURCE),
    (ACCOUNTS, {"accounts": ["lea"]}, FAR_ACCOUNT),
])  # fmt: skip
def test_no_route_tells_a_limited_token_of_the_rest(
    tmp_path: Path, kind: str, limit: dict[str, Any], far: tuple[str, ...]
) -> None:
    app = _open(tmp_path)
    everything, limited = _token(app), _token(app, **dict(limit))
    seen: set[str] = set()
    for route in _routes(app):
        for method in route.methods:
            if method != "GET" or route.path == "/events":
                continue
            path = route.path
            if "{" not in path:
                answer = _call(app, limited, method, path)
                assert answer.status_code == (200 if kind in route.keeps else 403), (path, answer.text)
                seen |= {word for word in far if word in _call(app, everything, method, path).text}
                if answer.status_code == 200:
                    assert not [word for word in far if word in answer.text], (path, answer.text)
    # the test means something: the whole token does read these words
    assert len(seen) >= 3, seen


@pytest.mark.parametrize(("kind", "limit"), [(SOURCES, {"sources": ["shelf"]}), (ACCOUNTS, {"accounts": ["lea"]})])
def test_a_route_that_does_not_keep_to_a_limit_is_closed_to_it(
    tmp_path: Path, kind: str, limit: dict[str, Any]
) -> None:
    app = _open(tmp_path)
    limited = _token(app, **dict(limit))
    for route in _routes(app):
        if kind in route.keeps or (route.right in MEMBER_RIGHTS and route.right.endswith(".ask")):
            continue
        for method in route.methods:
            answer = _call(app, limited, method, _filled(route.path), {})
            assert answer.status_code == 403 and "limited" in answer.json()["detail"], (method, route.path)


def test_the_rights_that_open_nothing_to_a_limit_are_those_listed(tmp_path: Path) -> None:
    routes = _routes(_open(tmp_path))
    asked = {route.right for route in routes if route.right is not None and route.right in BRIDGE_RIGHTS}
    for kind in (SOURCES, ACCOUNTS):
        opened = {route.right for route in routes if kind in route.keeps}
        closed = {right for right in asked if right not in opened}
        # sheets.age is asked inside a route that keeps to both
        assert closed == CLOSED[kind] & asked, kind


def test_a_token_limited_to_a_source_sees_the_library_as_if_it_were_alone(tmp_path: Path) -> None:
    app = _open(tmp_path)
    token = _token(app, sources=["shelf"])

    def get(path: str) -> Any:
        answer = _call(app, token, "GET", path)
        assert answer.status_code == 200, answer.text
        return answer.json()

    assert {t["id"] for t in get("/library/titles")["items"]} == {MOSS, TIDE}
    assert get(f"/library/titles/{TIDE}")["sources"] == ["shelf"]
    assert [f["source"] for f in get(f"/library/titles/{TIDE}")["files"]] == ["shelf"]
    assert [s["id"] for s in get("/sources")["items"]] == ["shelf"]
    assert get("/library/issues")["total"] == 0, "the copy in the other source is not said"
    assert get("/token")["sources"] == ["shelf"]
    for method, path, body in (
        ("GET", f"/library/titles/{LONE}", None),
        ("GET", f"/library/titles/{LONE}/sheet", None),
        ("POST", "/sources/attic-shelf/read", None),
        ("POST", "/sources/attic-shelf/rehash", {"confirm": "attic-shelf"}),
        ("PUT", f"/cache/pins/{LONE}", None),
    ):
        assert _call(app, token, method, path, body).status_code == 404, path
    rehashed = _call(app, token, "POST", "/library/rehash", {"titles": [LONE, TIDE], "dry_run": True}).json()
    assert [(line["id"], line["result"], line["files"]) for line in rehashed["items"]] == [
        (LONE, "not_found", 0),
        (TIDE, "queued", 1),
    ]


def test_a_token_limited_to_an_account_acts_on_it_alone(tmp_path: Path) -> None:
    app = _open(tmp_path)
    token = _token(app, accounts=["lea"])
    accounts = app.state.accounts
    device = next(d.id for d in accounts.devices("zed"))
    for method, path, body in (
        ("GET", "/accounts/zed", None),
        ("PATCH", "/accounts/zed", {"state": "frozen"}),
        ("DELETE", "/accounts/zed?confirm=zed", None),
        ("DELETE", f"/devices/{device}", None),
        ("POST", "/conversations/zed/settle", {"up_to": "m_zed"}),
        ("GET", "/messages/m_zed/recipients", None),
    ):
        assert _call(app, token, method, path, body).status_code == 404, path
    said = {"client_id": "0123456789abcdef-1", "body": "Hello"}
    assert _call(app, token, "POST", "/messages", said | {"everyone": True}).status_code == 403
    assert _call(app, token, "POST", "/messages", said | {"account": "zed"}).status_code == 404
    assert _call(app, token, "POST", "/messages", said | {"account": "lea"}).status_code == 201
    group = _call(app, token, "POST", "/accounts/group", {"do": "freeze", "accounts": ["lea", "zed"]}).json()
    assert [(line["id"], line["result"]) for line in group["items"]] == [("lea", "changed"), ("zed", "not_found")]
    answered = _call(app, token, "POST", "/requests/answers", {"requests": ["r_zed"], "answer": "done"}).json()
    assert answered["items"][0]["result"] == "not_found"
    assert accounts.user("zed").state == "active" and accounts.devices("zed")


def test_a_limit_never_passes_to_another_account_of_the_same_name(tmp_path: Path) -> None:
    app = _open(tmp_path)
    token = _token(app, accounts=["zed"])
    accounts = app.state.accounts
    assert _call(app, token, "GET", "/accounts").json()["total"] == 1
    accounts.delete_user("zed")
    accounts.create_user("zed", presets.PRESETS["full"])
    with sqlite3.connect(app.state.accounts.tokens.path) as db:  # as made for one of an earlier moment
        db.execute("""UPDATE tokens SET accounts = '[["zed","2000-01-01T00:00:00Z"]]' WHERE accounts <> ''""")
    answer = _call(app, token, "GET", "/accounts").json()
    assert answer["total"] == 0, "an emptied limit stays a limit"


def test_the_refusal_of_a_limit_is_a_line_of_the_journal(tmp_path: Path) -> None:
    app = _open(tmp_path)
    token = _token(app, sources=["shelf"])
    for _ in range(3):
        assert _call(app, token, "GET", "/journal").status_code == 403
    lines = [e.detail for e in app.state.runtime.history.events(50) if e.kind == "token_refused"]
    assert lines == ["limit /journal"]


def test_a_limit_is_only_narrowed_and_never_emptied(tmp_path: Path) -> None:
    app = _open(tmp_path)
    store, accounts = app.state.accounts.tokens, app.state.accounts
    lea, zed = accounts.user("lea"), accounts.user("zed")
    free = store.create("Free", ["people.read"], made_by="boss")[1]
    narrowed = store.narrow(free.id, sources=["shelf", "attic-shelf"], accounts=[lea, zed])
    assert narrowed is not None and narrowed[1].account_names == ("lea", "zed")
    assert store.narrow(free.id, sources=["shelf"], accounts=[lea]) is not None
    wider: list[dict[str, Any]] = [{"sources": ["attic-shelf"]}, {"sources": []}, {"accounts": [zed]}, {"accounts": []}]
    for more in wider:
        with pytest.raises(TokenError):
            store.narrow(free.id, **more)
    held = store.get(free.id)
    assert held is not None and held.sources == ("shelf",) and held.account_names == ("lea",)
    with pytest.raises(TokenError, match="member"):
        store.create(
            "Mine", ["library.read"], made_by="boss", owner=lea, member_rights=("library.read",), accounts=[lea]
        )


def test_a_file_of_schema_3_gains_the_columns_and_limits_nothing(tmp_path: Path) -> None:
    path = tmp_path / kept.FILE
    store = TokenStore(path)
    store.create("Script", ["status.read"], made_by="boss")
    store.close()
    with sqlite3.connect(path) as db:  # as a bridge of before left it
        db.execute("ALTER TABLE tokens DROP COLUMN sources")
        db.execute("ALTER TABLE tokens DROP COLUMN accounts")
        db.execute("PRAGMA user_version = 3")
    held = TokenStore(path)
    found = held.everyone()
    held.close()
    assert [(t.name, t.sources, t.accounts) for t in found] == [("Script", (), ())]
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == kept.SCHEMA


def test_the_pages_limit_a_token_say_what_it_cannot_open_and_narrow_it(tmp_path: Path) -> None:
    app = _on(tmp_path)
    boss = _operator(app)
    many = [f"person-{n:04}-{'x' * 20}" for n in range(300)]  # their boxes are more than a small form holds
    for name in many:
        app.state.accounts.create_user(name, presets.PRESETS["guest"])
    assert "Limit to some sources or accounts" in boss.get(f"{PAGE}/new").text
    ticked = {f"account.{name}": "on" for name in many}
    _secret(_make(boss, kind="automation", **ticked).text)
    token = app.state.accounts.tokens.everyone()[0]
    assert token.account_names == tuple(many)
    card = f"{PAGE}/token/{token.id}"
    shown = boss.get(card).text
    assert "Only the accounts" not in shown and many[0] in shown
    listed = boss.get(PAGE).text
    assert "Only the accounts" in listed
    wider = _post(boss, LIMIT, card, id=token.id, **{"right.status.read": "on"})  # no box: every account again
    assert wider.status_code == 400 and "only narrowed" in wider.text
    fields = {"id": token.id, "right.status.read": "on", f"account.{many[1]}": "on"}
    assert _post(boss, LIMIT, card, **fields).status_code == 303
    held = app.state.accounts.tokens.everyone()[0]
    assert held.account_names == (many[1],) and held.rights == ("status.read",)
    app.state.accounts.delete_user(many[1])  # gone: it stays in the limit, and the card still narrows
    assert _post(boss, LIMIT, card, **{**fields, "from": "192.168.1.9"}).status_code == 303
    assert app.state.accounts.tokens.everyone()[0].account_names == (many[1],)


def test_a_form_that_names_what_is_not_there_makes_no_token(tmp_path: Path) -> None:
    app = _on(tmp_path)
    boss = _operator(app)
    for field in ("source.nowhere", "account.nobody"):
        refused = _make(boss, **{field: "on"})
        assert refused.status_code == 400, field
    assert app.state.accounts.tokens.everyone() == []


def test_the_command_line_limits_a_token_and_narrows_it(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    app = _open(tmp_path)
    config = app.state.accounts.tokens.path.parent / "config.toml"
    save(config, app.state.runtime.config)
    end = ["--config", str(config)]
    assert main(["token", "create", "Feed", "--source", "shelf", "--only-account", "lea", "--json", *end]) == 0
    made = json.loads(capsys.readouterr().out)["token"]
    assert (made["sources"], made["accounts"]) == (["shelf"], ["lea"])
    assert main(["token", "create", "Wrong", "--source", "nowhere", *end]) == 1
    assert main(["token", "create", "Wrong", "--only-account", "nobody", *end]) == 1
    assert main(["token", "narrow", made["id"], "--source", "attic-shelf", *end]) == 1
    assert main(["token", "narrow", made["id"], "--only-account", "zed", *end]) == 1
    assert main(["token", "narrow", made["id"], "--only-account", "lea", *end]) == 0
