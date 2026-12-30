# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Somebody a trusted proxy or an OpenID Connect provider names, and the one account they are tied to."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from lantern.server.accounts import User

from lantern_bridge import people as gestures
from lantern_bridge.account.store import LAST_WAY_IN, TIED_ELSEWHERE, PeopleStore
from lantern_bridge.actions import Refused
from lantern_bridge.admin.roles import RoleStore
from test_admin import PASSWORD, _colleague, _csrf
from test_signin import HERE, ISSUER, OIDC, PROXY, Provider, _app, _begin, _events, _oidc, _owner, _via_proxy

LEA = _via_proxy("lea", "lantern-family")
HTTPS = {"x-forwarded-proto": "https"}


def _people(client: TestClient) -> PeopleStore:
    return client.app.state.people  # type: ignore[attr-defined,no-any-return]


def _accounts(client: TestClient) -> Any:
    return client.app.state.accounts  # type: ignore[attr-defined]


def _make(client: TestClient, name: str, headers: dict[str, str] | None = None) -> Any:
    """Sends the form of "My account" that makes the account of who is signed in from outside."""
    page = client.get("/admin/me", headers=headers)
    assert page.status_code == 200 and 'action="/admin/me/account"' in page.text, page.text
    return client.post("/admin/me/account", data={"csrf": _csrf(page.text), "name": name}, headers=headers)


def _provider_back(client: TestClient, provider: Provider) -> Any:
    return client.get(f"/admin/login/oidc/callback?code=abc&state={_begin(client, provider)}")


# -- the file ------------------------------------------------------------------------------------


def test_a_tie_is_to_one_account_and_never_found_by_a_name(tmp_path: Path) -> None:
    people = PeopleStore(tmp_path / "people.json", RoleStore(tmp_path / "roles.json"))
    lea, zoe = User("lea", (), "active", "2026-01-01T00:00:00Z"), User("zoe", (), "active", "2026-01-02T00:00:00Z")
    assert people.proxied("lea") is None and people.tied(ISSUER, "u1") is None  # an account's name ties nothing
    assert people.tie(zoe, proxy="lea") is None and people.tie(zoe, sso=(ISSUER, "u1", "lea")) is None
    assert people.proxied("lea") == ("zoe", zoe.created) and people.tied(ISSUER, "u1") == ("zoe", zoe.created)
    assert people.proxied("Lea") is None and people.proxied("") is None  # letter for letter
    assert people.tie(lea, proxy="lea") == TIED_ELSEWHERE and people.tie(lea, sso=(ISSUER, "u1", "x")) == TIED_ELSEWHERE
    access = people.access(zoe)
    assert (access.sso, access.proxy, access.any) == ("lea", "lea", True)
    assert people.sign_in(zoe)["proxy"] == {"name": "lea"}
    # the name of a proxy is no way in that the file can vouch for: the last owner is not left with it alone
    people.give(zoe, ("owner",))
    assert people.untie(zoe, "sso") == LAST_WAY_IN  # neither a password nor a passkey: nothing else signs it in
    assert people.set_password(zoe, PASSWORD, None) is None
    assert people.untie(zoe, "sso") is None and people.tied(ISSUER, "u1") is None
    people.give(lea, ("owner",))
    assert people.tie(lea, proxy="lea.b") is None
    assert [opens for name, _, _, opens in people.holders() if name == "lea"] == [False]
    assert people.untie(zoe, "proxy") is None
    assert people.proxied("lea") is None and people.access(zoe).proxy is None


def test_a_tie_ends_the_other_sessions_and_the_roles_of_the_groups_live_on_the_session(tmp_path: Path) -> None:
    people = PeopleStore(tmp_path / "people.json", RoleStore(tmp_path / "roles.json"))
    lea = User("lea", (), "active", "2026-01-01T00:00:00Z")
    people.make_link(lea)
    assert people.set_password(lea, PASSWORD, None) is None
    kept, other = people.open(lea, "password"), people.open(lea, "password")
    assert people.tie(lea, sso=(ISSUER, "u1", "lea"), keep=kept) is None
    assert people.session(kept) is not None and people.session(other) is None
    outside = people.open(lea, "sso", extra=("manager",))
    assert people.granted(lea) is None and people.granted_with(lea, ("manager",)) == "manager"
    assert [(r["name"], r["role"], r["source"]) for r in people.listing()] == [("lea", "manager", "oidc")]
    assert people.revoke_others(kept) == 1 and people.session(outside) is None
    # what the groups last gave is kept for who may change the account, and gives nothing
    people.vouch(lea, ("admin",))
    assert people.standing(lea) == "admin" and people.granted(lea) is None and people.roles_of(lea) == ()
    people.vouch(lea, ())
    assert people.standing(lea) is None


# -- a trusted proxy -----------------------------------------------------------------------------


def test_somebody_the_proxy_names_makes_their_account_and_keeps_their_rights(tmp_path: Path) -> None:
    client = _app(tmp_path, PROXY)
    _owner(client)
    client.get("/admin/login", headers=LEA)
    home = client.get("/admin/", headers=LEA)
    assert home.status_code == 200 and "no account on this bridge yet" in home.text
    assert _make(client, "not a name!", LEA).status_code == 400 and _make(client, "boss", LEA).status_code == 400
    made = _make(client, "lea", LEA)
    assert made.status_code == 200 and "lb_signed=" in made.headers["set-cookie"], made.text
    user = _accounts(client).user("lea")
    assert user is not None and user.scopes == () and _people(client).roles_of(user) == ()  # nothing was given
    assert _people(client).proxied("lea") == ("lea", user.created)
    assert client.app.state.admin.listing() == []  # type: ignore[attr-defined]  # the session of before is closed
    assert client.get("/admin/devices", headers=LEA).status_code == 200
    assert client.get("/admin/roles", headers=LEA).status_code == 403  # a manager, as before
    me = client.get("/admin/me", headers=LEA).text
    assert 'action="/admin/me/account"' not in me and "no account on this bridge yet" not in me
    assert ("account_tied", "lea") in _events(client) and ("account_added", "lea") in _events(client)
    # the next time, the proxy opens the account at once
    again = TestClient(client.app, client=("10.0.0.5", 50002), follow_redirects=False)
    opened = again.get("/admin/login", headers=LEA)
    assert "lb_signed=" in opened.headers["set-cookie"] and 'lb_session=""' in opened.headers["set-cookie"]
    rows = _people(client).listing()
    assert {(r["name"], r["role"], r["source"]) for r in rows} == {("lea", "manager", "proxy")}


def test_the_proxy_is_still_asked_at_every_request_of_the_administration(tmp_path: Path) -> None:
    client = _app(tmp_path, PROXY)
    _owner(client)
    client.get("/admin/login", headers=LEA)
    _make(client, "lea-here", LEA)
    assert client.get("/admin/devices", headers=_via_proxy("lea", "lantern-guests")).status_code == 403  # demoted now
    assert client.get("/admin/", headers=_via_proxy("lea", "lantern-guests")).status_code == 200
    assert client.get("/admin/roles", headers=_via_proxy("lea", "lantern-owners")).status_code == 200
    user = _accounts(client).user("lea-here")
    assert _people(client).standing(user) == "owner" and _people(client).roles_of(user) == ()
    assert client.get("/admin/", headers=_via_proxy("lea", "nobody")).headers["location"] == "/admin/login"  # no role
    client.get("/admin/login", headers=LEA)
    assert client.get("/admin/", headers=_via_proxy("zoe", "lantern-owners")).headers["location"] == "/admin/login"
    client.get("/admin/login", headers=LEA)
    assert client.get("/admin/").headers["location"] == "/admin/login"  # no header at all: no session
    # headers from anything but the trusted proxy tie and open nothing
    far = TestClient(client.app, client=("203.0.113.7", 50000), follow_redirects=False)
    assert "lb_signed" not in far.get("/admin/login", headers=LEA).headers.get("set-cookie", "")


def test_an_account_of_the_same_name_is_never_taken_by_somebody_from_outside(tmp_path: Path) -> None:
    client = _app(tmp_path, PROXY)
    _owner(client)
    _colleague(client, "lea", "owner")  # an owner called lea, with a password of their own
    opened = client.get("/admin/login", headers=_via_proxy("lea", "lantern-guests"))
    assert "lb_session=" in opened.headers["set-cookie"] and "lb_signed=" not in opened.headers["set-cookie"]
    guest = _via_proxy("lea", "lantern-guests")
    assert client.get("/admin/roles", headers=guest).status_code == 403  # read-only: the role of their groups
    assert _make(client, "lea", guest).status_code == 400  # nor by making it
    assert _people(client).proxied("lea") is None
    # a name somebody who ran the bridge before still types is theirs too
    people = _people(client)
    data = people._read()
    people._write({**data, "renamed": {"anna": "anna-admin"}}, people._entries(data))
    assert _make(client, "Anna", guest).status_code == 400


def test_the_roles_of_the_account_and_of_the_groups_add_up(tmp_path: Path) -> None:
    client = _app(tmp_path, PROXY)
    _owner(client)
    guest = _via_proxy("lea", "lantern-guests")
    client.get("/admin/login", headers=guest)
    _make(client, "lea", guest)
    assert client.get("/admin/devices", headers=guest).status_code == 403
    _people(client).give(_accounts(client).user("lea"), ("manager",))
    client.get("/admin/login", headers=guest)  # more rights closed the session: the proxy opens it again
    assert client.get("/admin/devices", headers=guest).status_code == 200  # the account's own role
    assert client.get("/admin/roles", headers=guest).status_code == 403
    assert client.get("/admin/roles", headers=_via_proxy("lea", "lantern-owners")).status_code == 200  # the groups'


def test_a_frozen_account_opens_nothing_and_nobody_weaker_freezes_who_runs_the_bridge(tmp_path: Path) -> None:
    client = _app(tmp_path, PROXY)
    _owner(client)
    owner = _via_proxy("lea", "lantern-owners")
    client.get("/admin/login", headers=owner)
    _make(client, "lea", owner)
    runtime, accounts = client.app.state.runtime, _accounts(client)  # type: ignore[attr-defined]
    with pytest.raises(Refused) as refused:  # a manager: the account holds no role, its person is an owner
        gestures.shut_access(accounts, runtime, accounts.user("lea"), role="manager", actor="someone")
    assert refused.value.code == "protected"
    accounts.update_user("lea", state="frozen")
    assert client.get("/admin/", headers=owner).headers["location"] == "/admin/login"
    closed = client.get("/admin/login", headers=owner)
    assert closed.status_code == 403 and "lb_s" not in closed.headers.get("set-cookie", "")  # a page, not a loop


def test_the_account_signs_out_with_the_proxy_and_ties_itself_from_its_security_page(tmp_path: Path) -> None:
    client = _app(tmp_path, PROXY)
    _owner(client)
    _colleague(client, "mia", "admin")
    client = TestClient(client.app, base_url=HERE, client=("10.0.0.5", 50008), follow_redirects=False)
    via = {**_via_proxy("mia.b", "lantern-guests"), **HTTPS}
    assert client.post("/account/login", data={"name": "mia", "password": PASSWORD}, headers=via).status_code == 200
    page = client.get("/account/security", headers=via)
    assert page.status_code == 200 and "says you are mia.b" in page.text
    tied = client.post("/account/security/proxy", data={"csrf": _csrf(page.text)}, headers=via)
    assert tied.status_code == 303 and tied.headers["location"] == "/account/security?m=tied", tied.text
    assert _people(client).proxied("mia.b") == ("mia", _accounts(client).user("mia").created)
    other = TestClient(client.app, client=("10.0.0.5", 50003), follow_redirects=False)
    said = _via_proxy("mia.b", "lantern-guests")
    assert "lb_signed=" in other.get("/admin/login", headers=said).headers["set-cookie"]
    assert other.get("/admin/config", headers=said).status_code == 200  # an administrator by the account's role
    out = other.post("/admin/logout", data={"csrf": _csrf(other.get("/admin/me", headers=said).text)}, headers=said)
    assert out.headers["location"] == "https://id.example.org/logout"
    assert other.get("/admin/", headers=said).headers["location"] == "/admin/login"
    removed = client.post(
        "/account/security/proxy/remove",
        data={"csrf": _csrf(client.get("/account/security", headers=via).text)},
        headers=via,
    )
    assert removed.headers["location"] == "/account/security?m=untied" and _people(client).proxied("mia.b") is None


# -- an OpenID Connect provider --------------------------------------------------------------------


def test_somebody_the_provider_names_makes_their_account_tied_to_who_they_are(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, provider = _oidc(tmp_path, monkeypatch)
    _colleague(client, "lea", "owner")  # the provider says "lea" too: it is not theirs
    done = _provider_back(client, provider)
    assert "lb_session=" in done.headers["set-cookie"] and client.get("/admin/roles").status_code == 403
    assert _make(client, "lea").status_code == 400
    made = _make(client, "lea.family")
    assert made.status_code == 200 and "lb_signed=" in made.headers["set-cookie"]
    user = _accounts(client).user("lea.family")
    assert _people(client).tied(ISSUER, "u1") == ("lea.family", user.created) and _people(client).roles_of(user) == ()
    assert client.get("/admin/devices").status_code == 200 and client.get("/admin/roles").status_code == 403
    # the next sign-in opens the account, whatever name the provider gives now; another person does not
    again = TestClient(client.app, client=("192.168.1.9", 50004), follow_redirects=False)
    provider.claims |= {"preferred_username": "renamed", "groups": ["lantern-owners"]}
    opened = _provider_back(again, provider)
    assert "lb_signed=" in opened.headers["set-cookie"] and again.get("/admin/roles").status_code == 200
    assert "lea.family" in again.get("/admin/me").text and _people(client).standing(user) == "owner"
    stranger = TestClient(client.app, client=("192.168.1.9", 50005), follow_redirects=False)
    provider.claims |= {"sub": "u2", "preferred_username": "lea.family", "groups": ["lantern-guests"]}
    assert "lb_session=" in _provider_back(stranger, provider).headers["set-cookie"]
    assert _make(stranger, "lea.family").status_code == 400


def test_a_tied_account_without_a_role_or_a_group_opens_no_page_of_the_administration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, provider = _oidc(tmp_path, monkeypatch)
    _provider_back(client, provider)
    _make(client, "lea")
    other = TestClient(client.app, client=("192.168.1.9", 50006), follow_redirects=False)
    provider.claims["groups"] = ["nothing"]
    refused = _provider_back(other, provider)
    assert refused.status_code == 403 and "lb_s" not in refused.headers.get("set-cookie", "")
    assert ("signin_denied", "lea") in _events(client)


def test_an_account_ties_itself_to_the_provider_from_its_security_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, provider = _oidc(tmp_path, monkeypatch)
    space = client.app.state.admin_pages.space  # type: ignore[attr-defined]
    space.oidc = client.app.state.admin_pages.oidc.sibling("/account")  # type: ignore[attr-defined]
    _colleague(client, "mia", "admin")
    lan, client = client, TestClient(client.app, base_url=HERE, client=("192.168.1.9", 50010), follow_redirects=False)
    assert client.post("/account/login", data={"name": "mia", "password": PASSWORD}, headers=HTTPS).status_code == 200
    page = client.get("/account/security", headers=HTTPS)
    assert 'action="/account/security/sso"' in page.text
    held_session = _people(client).session(client.cookies.get("lb_signed"), touch=False)
    assert held_session is not None
    held_session.gate.checked = -1e9  # the last check is old
    asked = client.post("/account/security/sso", data={"csrf": _csrf(page.text)}, headers=HTTPS)
    assert asked.status_code == 200 and "Confirm that it is you" in asked.text  # the password again first
    held = re.search(r'name="held" value="([^"]+)"', asked.text)
    assert held
    sent = client.post(
        "/account/security/sso",
        data={"csrf": _csrf(asked.text), "held": held.group(1), "password": PASSWORD},
        headers=HTTPS,
    )
    address = re.search(r'url=([^"]+)"', sent.text)
    assert sent.status_code == 200 and address, sent.text
    query = parse_qs(urlsplit(address.group(1).replace("&amp;", "&")).query)
    provider.nonce = query["nonce"][0]
    # the session cookie is strict: it does not come back with the visit from the provider
    signed = client.cookies.get("lb_signed")
    client.cookies.delete("lb_signed")
    back = client.get(f"/account/login/oidc/callback?code=abc&state={query['state'][0]}", headers=HTTPS)
    assert back.status_code == 200 and "/account/security?m=tied" in back.text
    user = _accounts(client).user("mia")
    assert _people(client).tied(ISSUER, "u1") == ("mia", user.created) and ("account_tied", "mia") in _events(client)
    client.cookies.set("lb_signed", signed or "")
    assert "tied to lea" in client.get("/account/security?m=tied", headers=HTTPS).text  # the session that asked stays
    # the provider now opens the account in the administration, with the account's role and the groups'
    other = TestClient(lan.app, client=("192.168.1.9", 50007), follow_redirects=False)
    assert "lb_signed=" in _provider_back(other, provider).headers["set-cookie"]
    assert other.get("/admin/config").status_code == 200 and other.get("/admin/roles").status_code == 403


def test_a_tie_asked_by_a_session_that_ended_is_not_made(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, provider = _oidc(tmp_path, monkeypatch)
    space = client.app.state.admin_pages.space  # type: ignore[attr-defined]
    space.oidc = client.app.state.admin_pages.oidc.sibling("/account")  # type: ignore[attr-defined]
    _colleague(client, "mia", "admin")
    client = TestClient(client.app, base_url=HERE, client=("192.168.1.9", 50010), follow_redirects=False)
    client.post("/account/login", data={"name": "mia", "password": PASSWORD}, headers=HTTPS)
    page = client.get("/account/security", headers=HTTPS)
    sent = client.post("/account/security/sso", data={"csrf": _csrf(page.text)}, headers=HTTPS)  # just signed in
    address = re.search(r'url=([^"]+)"', sent.text)
    assert address
    query = parse_qs(urlsplit(address.group(1).replace("&amp;", "&")).query)
    provider.nonce = query["nonce"][0]
    _people(client).close(client.cookies.get("lb_signed"))
    back = client.get(f"/account/login/oidc/callback?code=abc&state={query['state'][0]}", headers=HTTPS)
    assert back.status_code == 401 and _people(client).tied(ISSUER, "u1") is None


def test_the_settings_of_before_still_open_the_pages_without_any_account(tmp_path: Path) -> None:
    """An installation behind a proxy goes on as it was: nobody has to do anything."""
    client = _app(tmp_path, {**PROXY, "local": False})
    _owner(client)
    owner = _via_proxy("root", "lantern-owners")
    assert "lb_session=" in client.get("/admin/login", headers=owner).headers["set-cookie"]
    assert client.get("/admin/roles", headers=owner).status_code == 200
    assert OIDC["roles"] == PROXY["roles"]


def test_the_pages_of_the_account_ask_the_proxy_again_too(tmp_path: Path) -> None:
    client = _app(tmp_path, PROXY)
    _owner(client)
    client.get("/admin/login", headers=LEA)
    made = _make(client, "lea", LEA)
    token = made.headers["set-cookie"].partition("lb_signed=")[2].partition(";")[0]
    pages = TestClient(client.app, base_url=HERE, client=("10.0.0.5", 50011), follow_redirects=False)
    pages.cookies.set("lb_signed", token)
    said = {**_via_proxy(LEA["Remote-User"], LEA["Remote-Groups"]), **HTTPS}
    assert pages.get("/account/security", headers=said).status_code == 200
    # the proxy names somebody else, or nobody: the session it opened ends, for good
    assert pages.get("/account/security", headers={**said, "Remote-User": "tom"}).status_code == 303
    assert _people(client).session(token, touch=False) is None
    assert pages.get("/account/security", headers=said).status_code == 303
