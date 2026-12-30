"""The accounts of the players, managed from the pages: made with a preset or scope by scope, an age limit,
changed, frozen, deleted, and chosen when a pairing is approved."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from lantern.models import RatingCap

from lantern_bridge.admin import presets
from test_admin import _admin, _client
from test_roles import _csrf, _team


def _accounts(client: TestClient) -> Any:
    return client.app.state.accounts  # type: ignore[attr-defined]


def _events(client: TestClient, kind: str) -> list[str]:
    return [e.subject or "" for e in client.app.state.runtime.history.events() if e.kind == kind]  # type: ignore[attr-defined]


def _make(client: TestClient, name: str, **fields: str) -> Any:
    return client.post("/admin/accounts", data={"csrf": _csrf(client, "/admin/accounts"), "name": name, **fields})


def test_an_account_is_made_with_a_preset(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    for name, preset in (("lea", "full"), ("sam", "child"), ("guest1", "guest")):
        reply = _make(client, name, preset=preset)
        assert reply.status_code == 303 and reply.headers["location"] == f"/admin/accounts/{name}?m=account_added"
        assert _accounts(client).user(name).scopes == presets.ordered(presets.PRESETS[preset])
    assert _accounts(client).user("lea").rating_cap is None
    assert _accounts(client).user("sam").rating_cap == RatingCap(age=presets.CHILD_AGE)  # a child's takes the usual
    assert sorted(_events(client, "account_added")) == ["boss", "guest1", "lea", "sam"]  # the journal is newest first
    page = client.get("/admin/accounts").text
    assert "sam" in page and "Child" in page and "Guest" in page and "up to age 12" in page


def test_an_account_is_made_scope_by_scope_with_an_age_limit(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    reply = _make(
        client, "ines", preset="custom", **{"scope.library": "on", "scope.saves": "on"}, age="7", hide_unrated="on"
    )
    assert reply.status_code == 303
    made = _accounts(client).user("ines")
    assert made.scopes == ("library", "saves")
    assert made.rating_cap == RatingCap(age=7, unrated="hide")
    assert "Custom" in client.get("/admin/accounts").text


def test_what_a_form_gets_wrong_is_refused_and_changes_nothing(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    _make(client, "lea", preset="full")
    for fields in (
        {"name": "lea", "preset": "full"},  # taken
        {"name": "bad name!", "preset": "full"},
        {"name": "", "preset": "full"},
        {"name": "x", "preset": "emperor"},
        {"name": "x", "preset": "custom"},  # no scope ticked
        {"name": "x", "preset": "full", "age": "abc"},
        {"name": "x", "preset": "full", "age": "120"},
        {"name": "x", "preset": "full", "age": "-3"},
    ):
        assert (
            client.post("/admin/accounts", data={"csrf": _csrf(client, "/admin/accounts"), **fields}).status_code == 400
        ), fields
    assert [u.name for u in _accounts(client).users()] == ["boss", "lea"]


def test_the_rights_of_an_account_are_changed_and_its_devices_follow(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    _make(client, "lea", preset="full")
    accounts = _accounts(client)
    token, device = accounts.issue("lea", "console", ["library", "saves", "cheats"])
    page = client.get("/admin/accounts/lea")
    assert page.status_code == 200 and "console" in page.text
    reply = client.post(
        "/admin/accounts/lea/edit", data={"csrf": _csrf(client, "/admin/accounts/lea"), "preset": "guest", "age": "10"}
    )
    assert reply.status_code == 303
    assert accounts.user("lea").scopes == ("library",) and accounts.user("lea").rating_cap == RatingCap(age=10)
    assert accounts.device_of(token).scopes == ("library",) and accounts.device_of(token).id == device.id
    again = client.post(
        "/admin/accounts/lea/edit", data={"csrf": _csrf(client, "/admin/accounts/lea"), "preset": "full"}
    )
    assert again.status_code == 303 and accounts.user("lea").rating_cap is None  # the age limit is gone with its field
    assert _events(client, "account_changed") == ["lea", "lea"]
    nothing = client.post(
        "/admin/accounts/lea/edit", data={"csrf": _csrf(client, "/admin/accounts/lea"), "preset": "custom"}
    )
    assert nothing.status_code == 400 and accounts.user("lea").scopes == presets.ordered(presets.PRESETS["full"])


def test_an_account_is_frozen_and_thawed(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    _make(client, "lea", preset="full")
    token = _csrf(client, "/admin/accounts/lea")
    assert client.post("/admin/accounts/lea/state", data={"csrf": token, "state": "frozen"}).status_code == 303
    assert _accounts(client).user("lea").state == "frozen" and "frozen" in client.get("/admin/accounts").text
    assert client.post("/admin/accounts/lea/state", data={"csrf": token, "state": "active"}).status_code == 303
    assert _accounts(client).user("lea").state == "active"
    assert client.post("/admin/accounts/lea/state", data={"csrf": token, "state": "weird"}).status_code == 400
    assert client.post("/admin/accounts/nobody/state", data={"csrf": token, "state": "frozen"}).status_code == 404


def test_deleting_an_account_takes_what_is_kept_for_it(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    _make(client, "lea", preset="full")
    _make(client, "sam", preset="full")
    accounts = _accounts(client)
    lea_token, _ = accounts.issue("lea", "console", ["library"])
    sam_token, _ = accounts.issue("sam", "console", ["library"])
    inv = accounts.create_invitation("lea", ["library"], "2999-01-01T00:00:00Z", 1)
    reply = client.post("/admin/accounts/lea/delete", data={"csrf": _csrf(client, "/admin/accounts/lea")})
    assert reply.status_code == 303 and reply.headers["location"] == "/admin/accounts?m=account_deleted"
    assert accounts.user("lea") is None and accounts.device_of(lea_token) is None and accounts.redeem(inv.code) is None
    assert accounts.user("sam") is not None and accounts.device_of(sam_token) is not None
    assert _events(client, "account_deleted") == ["lea"]
    assert client.get("/admin/accounts/lea").status_code == 404
    assert client.post("/admin/accounts/lea/delete", data={"csrf": _csrf(client, "/admin/accounts")}).status_code == 404


def test_a_manager_cannot_change_what_it_may_not_give(tmp_path: Path) -> None:
    team = _team(tmp_path)
    owner, manager, admin = team["owner"], team["manager"], team["admin"]
    _make(owner, "boss-kid", preset="full")
    _accounts(owner).create_user("service", ["library", "admin"])  # an account that reaches the administration API
    # a manager does not tick what is above it, and has no such box
    page = manager.get("/admin/invitations/new").text
    assert 'name="scope.library"' in page and 'name="scope.admin"' not in page
    custom = _make(manager, "x", preset="custom", **{"scope.admin": "on"})
    assert custom.status_code == 400 and _accounts(owner).user("x") is None
    # it does not edit or delete an account that holds such a scope, but may freeze it
    token = _csrf(manager, "/admin/accounts")
    assert manager.post("/admin/accounts/service/edit", data={"csrf": token, "preset": "guest"}).status_code == 403
    assert manager.post("/admin/accounts/service/delete", data={"csrf": token}).status_code == 403
    assert _accounts(owner).user("service").scopes == ("library", "admin")
    assert manager.post("/admin/accounts/service/state", data={"csrf": token, "state": "frozen"}).status_code == 303
    # an administrator does
    assert 'name="scope.admin"' in admin.get("/admin/invitations/new").text
    ok = admin.post("/admin/accounts/service/edit", data={"csrf": _csrf(admin, "/admin/accounts"), "preset": "guest"})
    assert ok.status_code == 303 and _accounts(owner).user("service").scopes == ("library",)


def _start_pairing(client: TestClient, device: str) -> str:
    started = client.post(
        "/api/lantern/v1/pairing", json={"schema": 1, "device": device, "scopes": ["library", "saves"]}
    )
    assert started.status_code in (200, 201, 202), started.text
    found = re.search(r'action="/admin/pairings/(pr_[^"]+)"', client.get("/admin/pairings").text)
    assert found
    return found.group(1)


def test_a_pairing_makes_the_account_with_the_preset_chosen(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    pairing = _start_pairing(client, "Kitchen Switch")
    token = _csrf(client, "/admin/pairings")
    bad = client.post(
        f"/admin/pairings/{pairing}", data={"csrf": token, "decision": "approve", "user": "sam", "preset": "emperor"}
    )
    assert bad.status_code == 400 and _accounts(client).user("sam") is None
    done = client.post(
        f"/admin/pairings/{pairing}", data={"csrf": token, "decision": "approve", "user": "sam", "preset": "child"}
    )
    assert done.status_code == 303
    sam = _accounts(client).user("sam")
    assert sam.scopes == presets.ordered(presets.PRESETS["child"]) and sam.rating_cap == RatingCap(
        age=presets.CHILD_AGE
    )
    assert [d.scopes for d in _accounts(client).devices("sam")] == [("library", "saves")]
    # an account that exists keeps its own rights, whatever preset the form carries
    second = _start_pairing(client, "Bedroom Switch")
    client.post(
        f"/admin/pairings/{second}",
        data={"csrf": _csrf(client, "/admin/pairings"), "decision": "approve", "user": "sam", "preset": "full"},
    )
    assert _accounts(client).user("sam").scopes == presets.ordered(presets.PRESETS["child"])


def _invite(client: TestClient, **fields: str) -> Any:
    token = _csrf(client, "/admin/invitations/new")
    return client.post("/admin/invitations", data={"csrf": token, "devices": "1", "days": "7", **fields})


def test_an_invitation_makes_the_account_with_the_rights_chosen(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    accounts = _accounts(client)
    made = _invite(client, name="visitor", preset="guest", days="1")
    assert made.status_code == 303 and accounts.user("visitor").scopes == ("library",)
    (invitation,) = accounts.invitations()
    assert made.headers["location"] == f"/admin/invitations/{invitation.id}"  # what to give, on a page of its own
    # the same rights as the account form: scope by scope, with an age limit
    by_hand = _invite(client, name="ines", preset="custom", **{"scope.saves": "on"}, age="7", hide_unrated="on")
    assert by_hand.status_code == 303 and accounts.user("ines").scopes == ("saves",)
    assert accounts.user("ines").rating_cap == RatingCap(age=7, unrated="hide")
    assert _events(client, "account_added") == ["ines", "visitor", "boss"]


def test_what_an_invitation_gets_wrong_makes_nothing_and_keeps_what_was_typed(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    for fields in (
        {"name": "other", "preset": "emperor"},
        {"name": "other", "preset": "custom"},
        {"name": "other", "preset": "full", "age": "120"},
        {"name": "bad name!", "preset": "full"},
        {"name": "", "preset": "full"},
        {"name": "other", "preset": "full", "devices": "99"},
        {"name": "other", "preset": "full", "days": "3"},
    ):
        reply = _invite(client, **{"note": "the blue one", **fields})
        assert reply.status_code == 400 and 'role="alert"' in reply.text, fields
        assert "the blue one" in reply.text and f'value="{fields["name"]}"' in reply.text
    assert [u.name for u in _accounts(client).users()] == ["boss"] and not _accounts(client).invitations()
    # a name that is taken leads to the invitation for that account, which keeps its rights
    _make(client, "sam", preset="child")
    taken = _invite(client, name="sam", preset="full")
    assert taken.status_code == 400 and 'href="/admin/invitations/new?user=sam"' in taken.text
    assert _accounts(client).user("sam").scopes == presets.ordered(presets.PRESETS["child"])


def test_a_fault_is_said_beside_its_field(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    _make(client, "mia", preset="child")
    for fields, fault, said in (
        ({"name": "Zoé B"}, "name", "For example: Zoe-B"),
        ({"name": "Mia"}, "name", 'href="/admin/invitations/new?user=mia"'),  # nobody would tell Mia from mia
        ({"name": "x", "age": "0"}, "age", "from 1 to 99"),
        ({"name": "x", "preset": "custom"}, "preset", "at least one right"),
        ({"name": "x", "devices": "50"}, "devices", "from 1 to 20"),
    ):
        page = _invite(client, **{"preset": "full", **fields})
        assert page.status_code == 400 and f'id="fault-{fault}"' in page.text and said in page.text, fields
        assert page.text.count('id="fault-') == 1
    assert 'placeholder="12"' in _invite(client, name="", preset="child").text  # what an empty box means for a child
    assert [u.name for u in _accounts(client).users()] == ["boss", "mia"]


def test_a_console_is_added_to_an_account_that_exists(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    _make(client, "sam", preset="child")
    assert 'href="/admin/invitations/new?user=sam"' in client.get("/admin/accounts/sam").text
    form = client.get("/admin/invitations/new?user=sam").text
    assert 'name="user" value="sam"' in form and 'name="preset"' not in form and "up to age 12" in form
    assert client.get("/admin/invitations/new?user=ghost").status_code == 303
    assert _invite(client, user="ghost").headers["location"] == "/admin/invitations/new"
    done = _invite(client, user="sam", preset="full")  # a preset has no effect on an account that exists
    assert done.status_code == 303
    (invitation,) = _accounts(client).invitations()
    assert invitation.scopes == presets.ordered(presets.PRESETS["child"])
    assert invitation.code in client.get("/admin/accounts/sam").text  # the open ones are on the account's page


def test_an_invitation_says_what_to_give_and_what_became_of_it(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    accounts = _accounts(client)
    where = _invite(client, name="lea", preset="full", devices="2").headers["location"]
    (invitation,) = accounts.invitations()
    page = client.get(where).text
    assert "http://testserver" in page and invitation.code in page and 'class="qr"' in page
    assert f'data-copy-text="http://testserver/pair?invitation={invitation.code}"' in page
    assert "0 of 2 consoles paired" in page
    fragment = client.get(where + "?fragment=1").text
    assert "0 of 2 consoles paired" in fragment and "<html" not in fragment and invitation.code not in fragment
    accounts.redeem(invitation.code)
    _, first = accounts.issue("lea", "Kitchen console", ["library"], invitation=invitation.id)
    half = client.get(where + "?fragment=1").text
    assert "1 of 2 consoles paired" in half and f'href="/admin/devices/{first.id}"' in half
    accounts.redeem(invitation.code)
    accounts.issue("lea", "Bedroom console", ["library"], invitation=invitation.id)
    assert not accounts.invitations()  # used up: only its consoles still name it
    over = client.get(where)
    assert over.status_code == 200 and "this invitation is used up" in over.text and "Bedroom console" in over.text
    assert 'class="qr"' not in over.text and "/revoke" not in over.text
    unknown = client.get("/admin/invitations/nothing")
    assert unknown.status_code == 404 and "This invitation no longer works" in unknown.text


def test_an_address_only_this_computer_understands_is_not_given(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    where = _invite(client, name="lea", preset="full").headers["location"]
    for host in ("localhost:8080", "127.0.0.1:8080", "[::1]:8080"):
        page = client.get(where, headers={"host": host})
        assert page.status_code == 200 and "only this computer understands" in page.text, host
        assert 'class="qr"' not in page.text and "/pair?" not in page.text and "data-copy-text" in page.text
    assert "http://bridge.lan:8080/pair?" in client.get(where, headers={"host": "bridge.lan:8080"}).text


def test_the_presets_are_what_the_page_says() -> None:
    assert presets.preset_of(presets.ordered(presets.PRESETS["full"])) == "full"
    assert presets.preset_of(("library",)) == "guest" and presets.preset_of(("saves",)) == "custom"
    assert "cheats" not in presets.PRESETS["child"] and "cheats" in presets.PRESETS["full"]
    assert "admin" not in presets.grantable("manager") and "admin" in presets.grantable("admin")
    assert presets.cap_from("child", "", False) == (RatingCap(age=12), None)
    assert presets.cap_from("full", "", False) == (None, None)
    assert presets.cap_from("full", "7", True) == (RatingCap(age=7, unrated="hide"), None)
    assert presets.cap_from("full", "100", False)[1] is not None


def test_a_manager_cannot_hand_out_what_it_may_not_give(tmp_path: Path) -> None:
    """An invitation or an approved pairing carries the scopes of the account: not those above its author's role."""
    team = _team(tmp_path)
    owner, manager, admin = team["owner"], team["manager"], team["admin"]
    _accounts(owner).create_user("service", ["library", "admin"])
    before = len(_accounts(owner).invitations())
    refused = manager.post(
        "/admin/invitations",
        data={"csrf": _csrf(manager, "/admin/invitations"), "user": "service", "days": "7", "devices": "1"},
    )
    assert refused.status_code == 403 and "only an administrator may change" in refused.text
    assert len(_accounts(owner).invitations()) == before
    pairing = _start_pairing(manager, "Stranger Switch")
    token = _csrf(manager, "/admin/pairings")
    denied = manager.post(
        f"/admin/pairings/{pairing}", data={"csrf": token, "decision": "approve", "user": "service", "preset": "full"}
    )
    assert denied.status_code == 403 and "only an administrator may change" in denied.text
    assert not _accounts(owner).devices("service")
    # an administrator may give them
    ok = admin.post(
        "/admin/invitations",
        data={"csrf": _csrf(admin, "/admin/invitations"), "user": "service", "days": "7", "devices": "1"},
    )
    assert ok.status_code == 303 and len(_accounts(owner).invitations()) == before + 1
