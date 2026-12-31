# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The pages of the API's tokens: the operators' in the settings, a person's in their own pages. A token is shown once
and nowhere else, a right that can do harm is asked twice, and a person never goes past their account."""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lantern_bridge.admin import attention, tokens
from lantern_bridge.admin.i18n import CATALOGS, FR
from lantern_bridge.admin.permissions import TOKEN_RIGHTS
from lantern_bridge.api import BASE
from lantern_bridge.api import live as events
from lantern_bridge.api import tokens as kept
from lantern_bridge.api.rights import BRIDGE_RIGHTS, IN_ROUTES, MEMBER_RIGHTS, MEMBER_ROUTED, OF_EVENTS, RIGHTS, ROUTED
from lantern_bridge.api.routes import _Route
from lantern_bridge.config import ApiPlan, load
from test_account_pages import _bridge, _operator, _post, _signed
from test_admin import PASSWORD, _colleague, _csrf

PAGE, NEW, REVOKE = "/admin/config/api", "/admin/config/api/new", "/admin/config/api/revoke"
OWN = "/account/security"
SECRET = re.compile(r"lbr_[A-Za-z0-9_-]{43}")
ALL = tuple(MEMBER_RIGHTS)


def _on(tmp_path: Path, *member_rights: str, enabled: bool = True) -> Any:
    return _bridge(tmp_path, api=ApiPlan(enabled=enabled, lan_only=False, member_rights=member_rights))


def _secret(html: str) -> str:
    found = set(SECRET.findall(html))
    assert len(found) == 1, found
    return str(found.pop())


def _make(boss: TestClient, name: str = "Status screen", **fields: str) -> Any:
    return _post(boss, NEW, NEW, name=name, **{"kind": "read", "days": "90", **fields})


def _ask(app: Any, secret: str, path: str = "/token") -> Any:
    client = TestClient(app, base_url="https://bridge.example.org", client=("192.168.1.9", 1))
    return client.get(BASE + path, headers={"Authorization": f"Bearer {secret}"})


def _files(app: Any) -> bytes:
    """All that the bridge wrote beside its settings."""
    folder = app.state.runtime.state_dir
    return b"".join(p.read_bytes() for p in folder.rglob("*") if p.is_file())


# -- the words ---------------------------------------------------------------------------------------------------


def test_every_right_has_its_words_its_group_and_every_language() -> None:
    assert set(tokens.WORDS) == set(BRIDGE_RIGHTS) == {right for _, group in tokens.GROUPS for right in group}
    assert set(TOKEN_RIGHTS) == set(RIGHTS), "who may hand each right is said, or making such a token fails"
    assert set(tokens.OWN) == set(MEMBER_RIGHTS)
    texts = {text for x in (*tokens.WORDS.values(), *tokens.OWN.values()) for text in (x.label, x.what, x.risk) if text}
    texts |= {text for _, label, what in tokens.KINDS for text in (label, what)} | {tokens.ENDLESS}
    texts |= {tokens.serves(right, own=own) for right in MEMBER_RIGHTS for own in (True, False)} - {""}
    texts |= {tokens.serves(right) for right in BRIDGE_RIGHTS} - {""}
    texts |= {"account deleted", "account frozen", "no right left"}
    source = Path(kept.__file__).read_text(encoding="utf-8")
    texts |= set(re.findall(r'TokenError\(\s*"([^"]+)"', source))
    for code, catalog in CATALOGS.items():
        if code not in ("fr-CA", "es-419", "pt-BR"):
            assert sorted(texts - set(catalog)) == [], code


def test_what_the_pages_say_no_route_uses_is_what_no_route_uses(tmp_path: Path) -> None:
    api = _on(tmp_path).state.api
    asked, of_members = set(), set()
    for route in api.routes:
        if isinstance(route, _Route) and route.right is not None:
            asked.add(route.right)
            of_members |= {route.right} if route.members else set()
    assert asked | IN_ROUTES == ROUTED and of_members == MEMBER_ROUTED
    assert set(events.RIGHTS.values()) - ROUTED == OF_EVENTS


# -- the operators' page -------------------------------------------------------------------------------------------


def test_the_page_turns_the_api_on_and_says_what_the_accounts_may_do(tmp_path: Path) -> None:
    app = _on(tmp_path, enabled=False)
    boss = _operator(app)
    page = boss.get(PAGE).text
    assert "Create a token" not in page and 'id="tokens"' not in page
    assert boss.get(NEW).headers["location"] == PAGE  # nothing to make while it is off
    fields = {"api": "on", "api_lan_only": "on", "api_member.library.read": "on"}
    assert _post(boss, PAGE, PAGE, **fields).headers["location"] == f"{PAGE}?m=saved"
    plan = load(app.state.admin_pages.config_path).api
    assert (plan.enabled, plan.lan_only, plan.member_rights) == (True, True, ("library.read",))


def test_a_token_is_shown_once_serves_at_once_and_is_nowhere_else(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    app = _on(tmp_path)
    boss = _operator(app)
    made = _make(boss)
    secret = _secret(made.text)
    assert made.status_code == 200 and "no-store" in made.headers["cache-control"]
    assert _ask(app, secret).json()["rights"] == ["status.read", "library.read", "requests.read"]
    assert _ask(app, secret, "/status").status_code == 200
    page = boss.get(PAGE).text
    assert "Status screen" in page and "Made by boss" in page and not SECRET.search(page)
    assert secret not in caplog.text and secret.encode() not in _files(app)
    assert secret not in "".join(line.message for line in app.state.logs.since(0, "DEBUG", limit=5000))
    (line,) = [e for e in app.state.runtime.history.events() if e.kind == "token_created"]
    assert (line.subject, line.detail, line.actor) == ("Status screen", "", "boss")


def test_a_revoked_token_stops_at_once_and_the_journal_says_who_did_it(tmp_path: Path) -> None:
    app = _on(tmp_path)
    boss = _operator(app)
    secret = _secret(_make(boss).text)
    (token,) = app.state.accounts.tokens.everyone()
    assert _ask(app, secret).status_code == 200
    assert _post(boss, REVOKE, PAGE, id=token.id).headers["location"] == f"{PAGE}?m=token_revoked"
    assert _ask(app, secret).status_code == 401 and app.state.accounts.tokens.everyone() == []
    assert _post(boss, REVOKE, PAGE, id=token.id).status_code == 303  # pressed twice: nothing more
    lines = [e for e in app.state.runtime.history.events() if e.kind == "token_revoked"]
    assert [(e.subject, e.actor) for e in lines] == [("Status screen", "boss")]


def test_a_right_that_can_do_harm_is_asked_twice_and_so_is_a_token_without_an_end(tmp_path: Path) -> None:
    app = _on(tmp_path)
    boss = _operator(app)
    custom = {"kind": "custom", "right.status.read": "on", "right.files.delete": "on"}
    asked = _make(boss, **custom)
    assert asked.status_code == 200 and "for good" in asked.text and not SECRET.search(asked.text)
    assert app.state.accounts.tokens.everyone() == []
    # an answer given for one thing is not one for another
    more = _make(boss, **{**custom, "right.pairings.approve": "on", "days": "never"}, sure="files.delete")
    assert "let consoles in" in more.text and "never ends" in more.text and not SECRET.search(more.text)
    again = _make(boss, **custom, back="1")
    assert re.search(r'name="right\.files\.delete" checked', again.text) and 'value="Status screen"' in again.text
    secret = _secret(_make(boss, **custom, sure="files.delete").text)
    assert _ask(app, secret).json()["rights"] == ["status.read", "files.delete"]


def test_the_form_says_what_is_wrong_and_keeps_what_was_typed(tmp_path: Path) -> None:
    boss = _operator(_on(tmp_path))
    none = _make(boss, "Shelf", kind="custom")
    assert none.status_code == 400 and "at least one right" in none.text and 'value="Shelf"' in none.text
    assert _make(boss, "x" * 41).status_code == 400
    assert _make(boss, days="7").status_code == 400
    _make(boss, "Shelf")
    twice = _make(boss, "shelf")
    assert twice.status_code == 400 and "A token has that name already." in twice.text
    assert 'aria-invalid="true"' in twice.text and "e-name" in twice.text


def test_a_name_is_never_read_as_markup(tmp_path: Path) -> None:
    boss = _operator(_on(tmp_path))
    made = _make(boss, "<b>{x}</b>")
    assert made.status_code == 200 and "<b>{x}" not in made.text
    page = boss.get(PAGE)
    assert page.status_code == 200 and "<b>{x}" not in page.text and "&lt;b&gt;{x}" in page.text


def test_only_the_owner_makes_tokens_and_an_admin_may_end_one(tmp_path: Path) -> None:
    app = _on(tmp_path)
    boss = _operator(app)
    secret = _secret(_make(boss).text)
    (token,) = app.state.accounts.tokens.everyone()
    for role, reads in (("admin", 200), ("manager", 403)):
        _colleague(app, role, role, PASSWORD)
        other = TestClient(app, base_url="http://bridge.lan", client=("192.168.1.9", 1), follow_redirects=False)
        other.post("/admin/login", data={"name": role, "password": PASSWORD})
        page = other.get(PAGE)
        assert page.status_code == reads and "Create a token" not in page.text
        csrf = _csrf(other.get("/admin/me").text)
        assert other.post(NEW, data={"csrf": csrf, "name": "Mine", "kind": "read"}).status_code == 403
        assert other.post(PAGE, data={"csrf": csrf}).status_code == 403
        done = other.post(REVOKE, data={"csrf": csrf, "id": token.id if role == "admin" else "x"})
        assert done.status_code == (303 if role == "admin" else 403)
    assert _ask(app, secret).status_code == 401


def test_a_form_of_another_site_makes_and_ends_nothing(tmp_path: Path) -> None:
    app = _on(tmp_path)
    boss = _operator(app)
    assert boss.post(NEW, data={"name": "x", "kind": "read"}).status_code == 403
    _make(boss)
    (token,) = app.state.accounts.tokens.everyone()
    assert boss.post(REVOKE, data={"id": token.id}).status_code == 403
    assert len(app.state.accounts.tokens.everyone()) == 1


def test_a_file_that_cannot_be_used_is_said(tmp_path: Path) -> None:
    app = _on(tmp_path)
    boss = _operator(app)
    app.state.accounts.tokens.close()
    assert "The API opens to nobody." in boss.get(PAGE).text
    assert _make(boss).headers["location"] == PAGE


def test_the_home_page_warns_a_week_before_a_token_of_the_bridge_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _on(tmp_path, *ALL)
    boss = _operator(app)
    store = app.state.accounts.tokens
    now = time.time()

    def said() -> list[str]:
        return [x.text for x in attention.collect(app.state.runtime, [], False) if "API token" in x.text]

    store.create("Fresh", ["status.read"], made_by="boss", days=30)
    assert said() == []
    with monkeypatch.context() as past:
        past.setattr("time.time", lambda: now - 24 * 86400)
        for name in ("Nightly job", "Shelf", "Clock", "Lamp"):
            store.create(name, ["status.read"], made_by="boss", days=30)
        store.create("Endless", ["status.read"], made_by="boss", days=None)
        lea = app.state.accounts.user("lea")
        store.create("Of lea", ["library.read"], made_by="lea", days=30, owner=lea, member_rights=ALL)
    assert said() == ["The API token {name} ends soon"] * 3 + ["Other API tokens that end soon: {count}"]
    assert "Nightly job" in boss.get("/admin/").text
    assert {"The API token {name} ends soon", "Other API tokens that end soon: {count}", "See the tokens"} <= set(FR)


# -- a person's page -----------------------------------------------------------------------------------------------


def test_a_person_sees_nothing_of_tokens_until_the_operator_allows_it(tmp_path: Path) -> None:
    for number, (enabled, allowed) in enumerate(((True, ()), (False, ALL))):
        folder = tmp_path / str(number)
        folder.mkdir()
        app = _on(folder, *allowed, enabled=enabled)
        lea = _signed(app)
        assert "My API tokens" not in lea.get(OWN).text, number
        _post(lea, f"{OWN}/tokens", OWN, name="Mine", days="90", **{"right.library.read": "on"})
        assert app.state.accounts.tokens.everyone() == []


def test_a_person_makes_a_token_within_their_account_and_ends_it(tmp_path: Path) -> None:
    app = _on(tmp_path, "library.read")
    lea = _signed(app)
    page = lea.get(OWN).text
    assert "My API tokens" in page and "right.library.read" in page and "right.requests.read" not in page
    made = _post(lea, f"{OWN}/tokens", OWN, name="Shelf", days="30", **{"right.library.read": "on"})
    secret = _secret(made.text)
    assert "no-store" in made.headers["cache-control"] and not SECRET.search(lea.get(OWN).text)
    sheet = _ask(app, secret).json()
    assert (sheet["account"], sheet["rights"]) == ("lea", ["library.read"])
    boss = _operator(app)
    seen = boss.get(PAGE).text
    assert "Shelf" in seen and 'href="/admin/accounts/lea"' in seen and not SECRET.search(seen)
    (token,) = app.state.accounts.tokens.everyone()
    assert _post(lea, f"{OWN}/tokens/revoke", OWN, id=token.id).headers["location"] == f"{OWN}?m=token_revoked"
    assert _ask(app, secret).status_code == 401
    told = [(e.kind, e.subject, e.detail, e.actor) for e in app.state.runtime.history.events() if "token" in e.kind]
    assert told == [("token_revoked", "Shelf", "lea", "lea"), ("token_created", "Shelf", "lea", "lea")]


@pytest.mark.parametrize("more", [{"right.requests.read": "on"}, {"right.files.delete": "on"}, {"days": "never"}])
def test_a_person_never_goes_past_what_is_allowed(tmp_path: Path, more: dict[str, str]) -> None:
    app = _on(tmp_path, "library.read")
    lea = _signed(app)
    fields = {"name": "Mine", "days": "90", "right.library.read": "on", "kind": "automation", **more}
    refused = _post(lea, f"{OWN}/tokens", OWN, **fields)
    assert refused.status_code == 400 and app.state.accounts.tokens.everyone() == []


def test_a_person_neither_sees_nor_ends_the_token_of_another(tmp_path: Path) -> None:
    app = _on(tmp_path, *ALL)
    store, accounts = app.state.accounts.tokens, app.state.accounts
    store.create("Of the bridge", ["status.read"], made_by="boss")
    store.create("Of zoe", ["library.read"], made_by="zoe", owner=accounts.user("zoe"), member_rights=ALL)
    lea = _signed(app)
    page = lea.get(OWN).text
    assert "Of the bridge" not in page and "Of zoe" not in page
    for token in store.everyone():
        assert _post(lea, f"{OWN}/tokens/revoke", OWN, id=token.id).status_code == 303
    assert len(store.everyone()) == 2


def test_the_operator_ends_the_token_of_a_person_and_sees_one_that_does_nothing(tmp_path: Path) -> None:
    app = _on(tmp_path, *ALL)
    accounts = app.state.accounts
    secret, token = accounts.tokens.create(
        "Shelf", ["library.read"], made_by="lea", owner=accounts.user("lea"), member_rights=ALL
    )
    boss = _operator(app)
    accounts.update_user("lea", state="frozen")
    assert "account frozen" in boss.get(PAGE).text and _ask(app, secret).status_code == 403
    accounts.update_user("lea", state="active")
    assert _ask(app, secret).status_code == 200
    _post(boss, REVOKE, PAGE, id=token.id)
    assert _ask(app, secret).status_code == 401


def test_an_account_has_five_tokens_and_makes_ten_an_hour(tmp_path: Path) -> None:
    app = _on(tmp_path, *ALL)
    lea = _signed(app)
    fields = {"days": "30", "right.library.read": "on"}
    for n in range(5):
        assert _post(lea, f"{OWN}/tokens", OWN, name=f"Mine {n}", **fields).status_code == 200
    page = lea.get(OWN).text
    assert "There are 5 tokens already" in page and "Create the token" not in page
    assert _post(lea, f"{OWN}/tokens", OWN, name="One more", **fields).status_code == 400
    codes = []
    for n in range(6):
        for token in app.state.accounts.tokens.everyone():
            app.state.accounts.tokens.revoke(token.id)
        codes.append(_post(lea, f"{OWN}/tokens", OWN, name=f"Again {n}", **fields).status_code)
    assert codes == [200] * 4 + [429] * 2
