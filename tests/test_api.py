# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The bridge's own API: who gets in, what a token may do, and what never gets out."""

from __future__ import annotations

import json
import logging
import sqlite3
import stat
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from lantern.server.accounts import User
from lantern.server.http import ProblemError
from lantern.uid import new_uid

from lantern_bridge.__main__ import main
from lantern_bridge.api import BASE
from lantern_bridge.api import tokens as kept
from lantern_bridge.api.limits import TOKEN as RATE
from lantern_bridge.api.limits import WRONG
from lantern_bridge.api.paging import MOST, Pages
from lantern_bridge.api.rights import BRIDGE_RIGHTS, MEMBER_RIGHTS, RIGHTS, TEMPLATES, for_member
from lantern_bridge.api.routes import _Route
from lantern_bridge.api.tokens import MAX_MEMBER, TokenError, TokensOff, TokenStore
from lantern_bridge.app import make_app
from lantern_bridge.config import ApiPlan, Config, ConfigError, FolderSource, load, parse_text, save
from lantern_bridge.history import History

STATUS, TOKEN = f"{BASE}/status", f"{BASE}/token"
MEMBERS = ("library.read", "requests.read", "requests.ask")


@pytest.fixture(autouse=True)
def _quiet() -> Iterator[None]:
    yield
    logging.getLogger("lantern_bridge").handlers.clear()


def _client(tmp_path: Path, *, host: str = "127.0.0.1", base: str = "http://bridge", **settings: Any) -> TestClient:
    api = ApiPlan(
        settings.pop("enabled", True), settings.pop("lan_only", True), tuple(settings.pop("member_rights", ()))
    )
    config = Config(uid=new_uid(), name="Test shelf", api=api, **settings)
    app = make_app(config, tmp_path, run=False)
    return TestClient(app, base_url=base, client=(host, 50000), follow_redirects=False, raise_server_exceptions=False)


def _store(client: TestClient) -> TokenStore:
    found: TokenStore = client.app.state.accounts.tokens  # type: ignore[attr-defined]
    return found


def _bearer(secret: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {secret}"}


def _made(client: TestClient, *rights: str, **how: Any) -> dict[str, str]:
    return _bearer(_store(client).create("Script", rights or ("status.read",), made_by="boss", **how)[0])


def _member(client: TestClient, *rights: str, scopes: tuple[str, ...] = ("library", "requests")) -> dict[str, str]:
    owner = client.app.state.accounts.create_user("lea", scopes)  # type: ignore[attr-defined]
    return _made(client, *(rights or ("library.read",)), owner=owner, member_rights=MEMBERS)


def _code(answer: Any) -> tuple[int, str]:
    assert answer.headers["content-type"] == "application/problem+json"
    assert answer.headers["cache-control"] == "no-store"
    document = answer.json()
    assert document["schema"] == 1 and document["status"] == answer.status_code
    return answer.status_code, document["code"]


# -- where it answers ------------------------------------------------------------------------------


def test_the_api_is_off_until_the_settings_turn_it_on(tmp_path: Path) -> None:
    client = _client(tmp_path, enabled=False)
    for path in (STATUS, TOKEN, f"{BASE}/openapi.json"):
        assert client.get(path, headers=_made(client) if path == STATUS else {}).status_code == 404


def test_it_answers_on_the_local_network_only(tmp_path: Path) -> None:
    client = _client(tmp_path, host="8.8.8.8", base="https://bridge")
    assert _code(client.get(STATUS, headers=_made(client))) == (403, "forbidden")
    assert client.get(f"{BASE}/openapi.json").status_code == 403


def test_a_public_name_is_not_local_even_when_the_address_looks_it(tmp_path: Path) -> None:
    """A reverse proxy the settings do not name: every caller has its address."""
    client = _client(tmp_path, host="172.18.0.2", base="http://bridge.example.org")
    assert _code(client.get(STATUS, headers=_made(client))) == (403, "forbidden")


def test_the_networks_and_names_of_the_pages_hold_for_the_api(tmp_path: Path) -> None:
    how: dict[str, Any] = {"admin_allow": ["192.0.2.0/24"], "admin_hosts": ["bridge.example.org"]}
    inside = _client(tmp_path / "a", host="192.0.2.5", base="http://bridge.example.org", **how)
    assert inside.get(STATUS, headers=_made(inside)).status_code == 200
    outside = _client(tmp_path / "b", host="192.168.1.5", base="http://bridge.example.org", **how)
    assert outside.get(STATUS, headers=_made(outside)).status_code == 403


def test_open_to_the_outside_it_asks_for_https(tmp_path: Path) -> None:
    how: dict[str, Any] = {"lan_only": False, "trusted_proxies": ["172.18.0.0/16"]}
    client = _client(tmp_path, host="172.18.0.2", base="http://bridge.example.org", **how)
    headers = _made(client) | {"X-Forwarded-For": "8.8.8.8"}
    assert _code(client.get(STATUS, headers=headers)) == (403, "https_required")
    assert client.get(STATUS, headers=headers | {"X-Forwarded-Proto": "https"}).status_code == 200
    forged = headers | {"X-Forwarded-For": "192.168.1.5, 8.8.8.8", "Host": "localhost"}
    assert client.get(STATUS, headers=forged).status_code == 403


def test_a_caller_from_outside_stays_outside_however_the_proxy_says_it(tmp_path: Path) -> None:
    client = _client(tmp_path, host="172.18.0.2", trusted_proxies=["172.18.0.0/16"])
    held = list(_made(client).items())
    for lines in (["8.8.8.8"], ["192.168.1.5", "8.8.8.8"], ["8.8.8.8:4711"], ["192.168.1.5", "unknown"]):
        said = [("X-Forwarded-For", line) for line in lines]
        assert _code(client.get(STATUS, headers=[*held, *said])) == (403, "forbidden")
        assert client.get("/admin/login", headers=said).status_code == 403
    inside = [*held, ("X-Forwarded-For", "192.168.1.5")]
    assert client.get(STATUS, headers=inside).status_code == 200


def test_a_stranger_cannot_say_it_came_over_https(tmp_path: Path) -> None:
    client = _client(tmp_path, host="8.8.8.8", base="http://bridge.example.org", lan_only=False)
    headers = _made(client) | {"X-Forwarded-Proto": "https", "X-Forwarded-For": "127.0.0.1"}
    assert _code(client.get(STATUS, headers=headers)) == (403, "https_required")


# -- the token -------------------------------------------------------------------------------------


@pytest.mark.parametrize("path", [STATUS, TOKEN])
def test_every_route_refuses_what_is_not_a_good_token(tmp_path: Path, path: str) -> None:
    client = _client(tmp_path)
    store = _store(client)
    secret, token = store.create("Gone", ["status.read"], made_by="boss")
    store.revoke(token.id)
    for headers in (
        {},
        {"Authorization": "Basic Ym9zczpwYXNz"},
        {"Authorization": "Bearer "},
        _bearer("lbr_" + "a" * 43),
        _bearer("x" * 5000),
        _bearer(secret),
    ):
        answer = client.get(path, headers=headers)
        assert _code(answer) == (401, "unauthorized")
        assert answer.headers["www-authenticate"].startswith("Bearer ")


def test_two_authorization_headers_are_none(tmp_path: Path) -> None:
    client = _client(tmp_path)
    good = _made(client)["Authorization"]
    twice = [("Authorization", good), ("Authorization", "Bearer lbr_x")]
    assert client.get(STATUS, headers=twice).status_code == 401


def test_a_token_is_never_taken_from_an_address_or_a_cookie(tmp_path: Path) -> None:
    client = _client(tmp_path)
    secret = _made(client)["Authorization"].removeprefix("Bearer ")
    for name in ("token", "access_token", "authorization"):
        assert client.get(STATUS, params={name: secret}).status_code == 401
        assert client.get(STATUS, headers={"Cookie": f"{name}={secret}"}).status_code == 401


def test_a_token_ends_when_it_expires(tmp_path: Path) -> None:
    client = _client(tmp_path)
    headers = _made(client)
    assert client.get(STATUS, headers=headers).status_code == 200
    with sqlite3.connect(tmp_path / kept.FILE) as db:
        db.execute("UPDATE tokens SET expires = 1000")
    answer = client.get(STATUS, headers=headers)
    assert _code(answer) == (401, "unauthorized") and "expired" in answer.json()["detail"]


def test_a_token_without_the_right_is_told_which_one(tmp_path: Path) -> None:
    client = _client(tmp_path)
    headers = _made(client, *(r for r in BRIDGE_RIGHTS if r != "status.read"))
    answer = client.get(STATUS, headers=headers)
    assert _code(answer) == (403, "forbidden") and "status.read" in answer.json()["detail"]
    assert 'error="insufficient_scope", scope="status.read"' in answer.headers["www-authenticate"]


def test_a_token_that_calls_too_much_waits_and_the_others_do_not(tmp_path: Path) -> None:
    client = _client(tmp_path)
    headers = _made(client)
    other = _bearer(_store(client).create("Other", ["status.read"], made_by="boss")[0])
    for _ in range(RATE[0]):
        assert client.get(TOKEN, headers=headers).status_code == 200
    answer = client.get(TOKEN, headers=headers)
    assert _code(answer) == (429, "slow_down") and 1 <= int(answer.headers["retry-after"]) <= 60
    assert client.get(TOKEN, headers=other).status_code == 200


def test_wrong_tokens_from_an_address_are_counted_and_a_good_one_still_passes(tmp_path: Path) -> None:
    client = _client(tmp_path)
    headers = _made(client)
    for n in range(WRONG[0]):
        assert client.get(STATUS, headers=_bearer(f"lbr_{n}")).status_code == 401
    answer = client.get(STATUS, headers=_bearer("lbr_again"))
    assert _code(answer) == (429, "slow_down") and int(answer.headers["retry-after"]) > 0
    assert client.get(STATUS, headers=headers).status_code == 200


# -- a member's token --------------------------------------------------------------------------------


def test_a_member_has_no_token_unless_the_settings_say_so(tmp_path: Path) -> None:
    assert Config(uid=new_uid()).api.member_rights == ()
    client = _client(tmp_path)
    with pytest.raises(TokenError, match=r"library\.read"):
        _store(client).create("Mine", ["library.read"], made_by="lea", owner=User("lea", ("library",)))
    assert _code(client.get(TOKEN, headers=_member(client))) == (403, "forbidden")  # made before they were closed


def test_a_members_token_never_goes_past_the_account_nor_the_settings(tmp_path: Path) -> None:
    client = _client(tmp_path, member_rights=("library.read", "requests.read"))
    headers = _member(client, "library.read", "requests.read", "requests.ask")
    sheet = client.get(TOKEN, headers=headers).json()
    assert sheet["account"] == "lea" and sheet["rights"] == ["library.read", "requests.read"]
    accounts = client.app.state.accounts  # type: ignore[attr-defined]
    accounts.update_user("lea", scopes=("requests",))
    assert client.get(TOKEN, headers=headers).json()["rights"] == ["requests.read"]
    assert _code(client.get(STATUS, headers=headers)) == (403, "forbidden")


def test_even_a_member_with_every_scope_reaches_nobody_else() -> None:
    from lantern.server.accounts import SCOPES

    assert set(for_member(SCOPES, RIGHTS)) == set(MEMBER_RIGHTS)
    assert not {r for r in MEMBER_RIGHTS if r.split(".")[0] in ("people", "settings", "messages", "status", "files")}


def test_a_frozen_account_stops_its_tokens_and_a_deleted_one_erases_them(tmp_path: Path) -> None:
    client = _client(tmp_path, member_rights=MEMBERS)
    headers = _member(client)
    accounts = client.app.state.accounts  # type: ignore[attr-defined]
    accounts.update_user("lea", state="frozen")
    assert _code(client.get(TOKEN, headers=headers)) == (403, "account_frozen")
    accounts.update_user("lea", state="active")
    assert client.get(TOKEN, headers=headers).status_code == 200
    accounts.delete_user("lea")
    assert _store(client).page("lea") == []
    accounts.create_user("lea", ("library",))
    assert _code(client.get(TOKEN, headers=headers)) == (401, "unauthorized")


def test_another_account_of_the_same_name_takes_no_token_over(tmp_path: Path) -> None:
    client = _client(tmp_path, member_rights=MEMBERS)
    headers = _member(client)
    with sqlite3.connect(tmp_path / kept.FILE) as db:
        db.execute("UPDATE tokens SET account_created = '2020-01-01T00:00:00Z'")
    assert _code(client.get(TOKEN, headers=headers)) == (401, "unauthorized")


def test_a_members_token_has_an_end_and_an_account_a_few_of_them(tmp_path: Path) -> None:
    store, lea = TokenStore(tmp_path / kept.FILE), User("lea", ("library",))
    how: dict[str, Any] = {"made_by": "lea", "owner": lea, "member_rights": MEMBERS}
    with pytest.raises(TokenError, match="end"):
        store.create("a", ["library.read"], days=None, **how)
    with pytest.raises(TokenError, match="frozen"):
        store.create("a", ["library.read"], **{**how, "owner": User("lea", ("library",), state="frozen")})
    with pytest.raises(TokenError, match=r"people\.read"):
        store.create("a", ["library.read", "people.read"], **{**how, "member_rights": RIGHTS})
    for n in range(MAX_MEMBER):
        store.create(f"n{n}", ["library.read"], **how)
    with pytest.raises(TokenError, match="revoke one"):
        store.create("one more", ["library.read"], **how)
    store.close()


# -- what is kept ------------------------------------------------------------------------------------


def test_only_a_hash_is_kept_in_a_file_its_owner_alone_reads(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / kept.FILE)
    secret, token = store.create(" Script ", TEMPLATES["read"], made_by="boss")
    assert secret.startswith("lbr_") and len(secret) == 47 and token.name == "Script"
    assert secret not in repr(token) and secret.encode() not in (tmp_path / kept.FILE).read_bytes()
    if sys.platform != "win32":
        assert stat.S_IMODE((tmp_path / kept.FILE).stat().st_mode) == 0o600
    assert store.find(secret) == token
    store.close()
    again = TokenStore(tmp_path / kept.FILE)  # after a restart
    assert again.find(secret) == token
    again.close()


@pytest.mark.parametrize(
    ("name", "rights", "days"),
    [
        ("", ["status.read"], 90),
        ("a\nb", ["status.read"], 90),
        ("x" * 41, ["status.read"], 90),
        ("a", [], 90),
        ("a", ["everything"], 90),
        ("a", ["status.read"], 7),
        ("TAKEN", ["status.read"], 90),
    ],
)
def test_a_token_that_makes_no_sense_is_not_made(tmp_path: Path, name: str, rights: list[str], days: int) -> None:
    store = TokenStore(tmp_path / kept.FILE)
    store.create("taken", ["status.read"], made_by="boss")
    with pytest.raises(TokenError):
        store.create(name, rights, made_by="boss", days=days)
    assert len(store.page()) == 1
    store.close()


def test_a_file_of_a_newer_version_opens_to_nobody_and_stays_as_it_is(tmp_path: Path) -> None:
    client = _client(tmp_path)
    headers = _made(client)
    _store(client).close()
    with sqlite3.connect(tmp_path / kept.FILE) as db:
        db.execute(f"PRAGMA user_version = {kept.SCHEMA + 1}")
    before = (tmp_path / kept.FILE).read_bytes()
    newer = _client(tmp_path)
    assert _code(newer.get(STATUS, headers=headers)) == (503, "unavailable")
    with pytest.raises(TokensOff):
        _store(newer).create("a", ["status.read"], made_by="boss")
    accounts = newer.app.state.accounts  # type: ignore[attr-defined]
    accounts.create_user("lea", ("library",))
    accounts.delete_user("lea")  # still possible
    assert (tmp_path / kept.FILE).read_bytes() == before


def test_a_right_this_version_does_not_know_is_not_given(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / kept.FILE)
    secret, _ = store.create("a", ["status.read"], made_by="boss")
    with sqlite3.connect(tmp_path / kept.FILE) as db:
        db.execute("UPDATE tokens SET rights = 'status.read network.write'")
    found = store.find(secret)
    assert found is not None and found.rights == ("status.read",)
    store.close()


def test_the_last_use_is_kept_without_a_write_for_each_request(tmp_path: Path) -> None:
    client = _client(tmp_path)
    headers = _made(client)
    store = _store(client)
    client.get(STATUS, headers=headers)
    used = store.page()[0]
    assert used.address == "127.0.0.1" and used.used is not None and used.used % 86400 == 0
    assert store._db is not None
    writes = store._db.total_changes
    for _ in range(20):
        client.get(STATUS, headers=headers)
    assert store._db.total_changes == writes


# -- for a thousand consoles and more -----------------------------------------------------------------


def test_five_thousand_tokens_are_found_by_an_index_and_read_by_pages(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / kept.FILE)
    with sqlite3.connect(tmp_path / kept.FILE) as db:
        db.executemany(
            "INSERT INTO tokens VALUES (?, ?, ?, ?, '', 'library.read', 'x', 1, NULL, NULL, '', '', '', '')",
            [(f"t_{n:05}", f"h{n}", f"n{n % 5}", f"account-{n // 5:04}") for n in range(5000)],
        )
        plans = [
            " ".join(str(row[3]) for row in db.execute(f"EXPLAIN QUERY PLAN SELECT id FROM tokens WHERE {where}"))
            for where in ("hash = 'h1'", "id = 't_1'", "account = 'account-0001'")
        ]
    assert all(plan.startswith("SEARCH") for plan in plans), plans
    seen, after = [], None
    while page := store.page(after=after, limit=500):
        assert len(page) <= 500
        seen += [t.id for t in page]
        after = (page[-1].account, page[-1].id)
    assert len(seen) == len(set(seen)) == 5000
    assert [t.account for t in store.page("account-0999")] == ["account-0999"] * 5
    store.close()


def test_a_list_is_read_by_pages_that_neither_skip_nor_repeat(tmp_path: Path) -> None:
    rows, asked = [(f"c{n:04}",) for n in range(1500)], []

    def read(after: Any, count: int) -> list[tuple[str]]:
        asked.append(count)
        return [r for r in rows if after is None or r > after][:count]

    def page(cursor: str | None, size: str | None = None, listing: tuple[str, ...] = ("consoles",)) -> Any:
        return Pages(b"k" * 32).cut(read, lambda r: r, cursor=cursor, size=size, listing=listing)

    seen, following = page(None, "9999")
    assert len(seen) == MOST and asked == [MOST + 1]  # never the whole list
    rows.remove(("c0100",))  # one already given goes: nothing is skipped
    while following is not None:
        more, following = page(following, "500")
        seen += more
    assert [r[0] for r in seen] == [f"c{n:04}" for n in range(1500)]
    assert len(page(None)[0]) == 100
    cursor = page(None)[1]
    for wrong in (lambda: page("c_forged.x"), lambda: page(cursor, listing=("others",)), lambda: page(None, "0")):
        with pytest.raises(ProblemError) as refused:
            wrong()  # type: ignore[no-untyped-call]
        assert refused.value.status == 400


# -- the routes and their description ------------------------------------------------------------------


def test_the_status_says_how_the_bridge_is_and_no_path(tmp_path: Path) -> None:
    client = _client(tmp_path, sources=[FolderSource("games", tmp_path / "secret-folder")])
    client.app.state.runtime.cycle()  # type: ignore[attr-defined]
    answer = client.get(STATUS, headers=_made(client))
    document = answer.json()
    assert document["schema"] == 1 and document["name"] == "Test shelf"
    assert document["library"] == {"titles": 0, "apps": 0, "hashed": 0, "pending": 0}
    assert {"kind": "index", "status": "ok"} in document["checks"]
    assert [c["source"] for c in document["checks"] if c["kind"] == "source"] == ["games"]
    assert "secret-folder" not in answer.text and str(tmp_path) not in answer.text


def test_an_answer_that_did_not_change_costs_a_304_and_no_cache_shares_it(tmp_path: Path) -> None:
    client = _client(tmp_path)
    headers = _made(client)
    first = client.get(TOKEN, headers=headers)
    assert first.headers["cache-control"] == "private, no-cache" and first.headers["vary"] == "Authorization"
    again = client.get(TOKEN, headers=headers | {"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304 and again.content == b"" and again.headers["etag"] == first.headers["etag"]
    assert client.get(TOKEN, headers={"If-None-Match": "*"}).status_code == 401


def test_no_page_of_another_site_can_read_it(tmp_path: Path) -> None:
    client = _client(tmp_path)
    asked = {"Origin": "https://example.org", "Access-Control-Request-Method": "GET"}
    assert client.options(STATUS, headers=asked).status_code == 405
    for answer in (client.options(STATUS, headers=asked), client.get(STATUS, headers=_made(client) | asked)):
        assert not [h for h in answer.headers if h.startswith("access-control")]


def test_what_is_not_there_answers_a_problem_too(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert _code(client.get(f"{BASE}/nothing")) == (404, "not_found")
    assert _code(client.post(STATUS)) == (405, "bad_request")


def test_every_route_asks_for_a_right_and_one_that_does_not_opens_to_nobody(tmp_path: Path) -> None:
    client = _client(tmp_path)
    api: FastAPI = client.app.state.api  # type: ignore[attr-defined]
    routes = [r for r in api.router.routes if getattr(r, "path", "") != "/openapi.json"]
    assert routes and all(isinstance(r, _Route) and r.check is not None for r in routes)
    for operations in api.openapi()["paths"].values():
        for operation in operations.values():
            assert set(operation["security"][0]["token"]) <= set(RIGHTS)

    @api.get("/forgotten")
    def forgotten(request: Request) -> dict[str, str]:
        return {"secret": "seen"}

    answer = client.get(f"{BASE}/forgotten", headers=_made(client, *BRIDGE_RIGHTS))
    assert _code(answer) == (500, "internal_error") and "seen" not in answer.text


def test_a_failure_says_nothing_of_itself(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(tmp_path)

    def broken() -> None:
        raise RuntimeError("/srv/secret")

    monkeypatch.setattr(client.app.state.runtime.projection, "served", broken)  # type: ignore[attr-defined]
    answer = client.get(STATUS, headers=_made(client))
    assert _code(answer) == (500, "internal_error") and "secret" not in answer.text


def test_the_description_in_the_repository_is_the_one_served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = Path(__file__).resolve().parent.parent
    monkeypatch.syspath_prepend(str(root / "tools"))
    import openapi  # type: ignore[import-not-found]

    served = _client(tmp_path).get(f"{BASE}/openapi.json").json()
    late = "docs/openapi.json is late: run `uv run python tools/openapi.py`"
    assert (root / "docs" / "openapi.json").read_text(encoding="utf-8") == openapi.written(served), late
    fewer = json.loads(json.dumps(served))
    del fewer["paths"]["/token"], fewer["components"]["schemas"]["Status"]["properties"]["name"]
    assert openapi.promises(served) - openapi.promises(fewer) == {"GET /token", "Status.name"}


# -- the settings and the command line -----------------------------------------------------------------


def test_the_settings_of_the_api_are_read_checked_and_written_back(tmp_path: Path) -> None:
    assert "[api]" not in Config(uid=new_uid()).to_toml()
    text = '[api]\nenabled = true\nmember_rights = ["requests.read", "library.read"]\nlater = 1\n'
    plan = parse_text(text).api
    assert plan.enabled and plan.lan_only and plan.member_rights == ("library.read", "requests.read")
    assert "later = 1" in parse_text(text).to_toml()
    for wrong in ("enabled = 1", 'lan_only = "no"', 'member_rights = ["people.read"]', "member_rights = 3"):
        with pytest.raises(ConfigError):
            parse_text(f"[api]\n{wrong}\n")


def _run(tmp_path: Path, capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = main(["token", argv[0], "--config", str(tmp_path / "config.toml"), *argv[1:]])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_a_token_made_in_a_terminal_serves_at_once_and_ends_at_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    client = _client(tmp_path)
    code, out, err = _run(tmp_path, capsys, "create", "Status screen")
    secret = out.strip()
    assert code == 0 and len(out.splitlines()) == 1 and "not shown again" in err and "API is off" in err
    assert client.get(STATUS, headers=_bearer(secret)).status_code == 200
    code, listed, _ = _run(tmp_path, capsys, "list", "--json")
    token = json.loads(listed)["tokens"][0]
    assert secret not in listed and token["rights"] == list(TEMPLATES["read"]) and token["address"] == "127.0.0.1"
    assert _run(tmp_path, capsys, "revoke", token["id"])[0] == 0
    assert client.get(STATUS, headers=_bearer(secret)).status_code == 401
    assert _run(tmp_path, capsys, "revoke", token["id"])[0] == 1
    history = History(tmp_path / "activity.sqlite3")
    lines = [(e.kind, e.subject, e.actor) for e in history.events()]
    history.close()
    assert lines[:2] == [
        ("token_revoked", "Status screen", "(command line)"),
        ("token_created", "Status screen", "(command line)"),
    ]


def test_a_members_token_from_a_terminal_keeps_to_the_same_limits(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    client = _client(tmp_path)
    client.app.state.accounts.create_user("lea", ("library",))  # type: ignore[attr-defined]
    make = ("create", "Mine", "--account", "lea", "--right", "library.read")
    code, _, err = _run(tmp_path, capsys, *make)
    assert code == 1 and "library.read" in err  # the settings let members have none
    config = load(tmp_path / "config.toml")
    config.api = ApiPlan(True, True, ("library.read",))
    save(tmp_path / "config.toml", config)
    assert _run(tmp_path, capsys, *make)[0] == 0
    assert _run(tmp_path, capsys, "create", "B", "--account", "lea", "--right", "requests.read")[0] == 1
    assert _run(tmp_path, capsys, "create", "C", "--account", "nobody")[0] == 1
    assert "lea" in _run(tmp_path, capsys, "list", "--account", "lea")[1]
    assert main(["account", "delete", "lea", "--yes", "--config", str(tmp_path / "config.toml")]) == 0
    capsys.readouterr()
    assert _run(tmp_path, capsys, "list")[1] == ""
