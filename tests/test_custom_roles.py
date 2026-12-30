"""Roles one makes: what they open, who may make or give them, and the file they live in."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lantern_bridge.admin import permissions, role_pages, signin
from lantern_bridge.admin.roles import RoleStore
from test_admin import _admin, _client, _colleague
from test_permissions import _routes

PASSWORD = "a-long-enough-password"


def _csrf(client: TestClient, path: str = "/admin/me") -> str:
    found = re.search(r'name="csrf" value="([^"]+)"', client.get(path).text)
    assert found, path
    return found.group(1)


def _post(client: TestClient, path: str, **data: str | list[str]):  # type: ignore[no-untyped-def]
    return client.post(path, data={"csrf": _csrf(client), **data})


def _role(client: TestClient, name: str, *held: str):  # type: ignore[no-untyped-def]
    return _post(client, "/admin/roles", name=name, **{f"perm.{p}": "1" for p in held})


def _operator(owner: TestClient, name: str, role: str, number: int = 1) -> TestClient:
    _colleague(owner, name, role, PASSWORD)
    other = TestClient(owner.app, client=("127.0.0.1", 50100 + number), follow_redirects=False)
    assert other.post("/admin/login", data={"name": name, "password": PASSWORD}).status_code == 303
    return other


def _give(client: TestClient, name: str, *roles: str):  # type: ignore[no-untyped-def]
    return _post(client, f"/admin/accounts/{name}/roles", **{f"role.{r}": "1" for r in roles})


@pytest.fixture
def owner(tmp_path: Path) -> TestClient:
    return _admin(_client(tmp_path, sources=True))


def test_a_custom_role_opens_what_it_holds_and_nothing_else(owner: TestClient) -> None:
    assert _role(owner, "Desk", "requests.manage").status_code == 303
    writer = _operator(owner, "writer", "Desk")
    assert writer.get("/admin/").status_code == 200  # the home page comes with every role
    assert writer.get("/admin/requests").status_code == 200
    assert writer.get("/admin/accounts").status_code == 403
    assert writer.get("/admin/config/api").status_code == 403


def test_a_permission_brings_the_one_it_cannot_do_without(owner: TestClient, tmp_path: Path) -> None:
    assert _role(owner, "Shelver", "library.manage").status_code == 303
    held = RoleStore(tmp_path / "state" / "roles.json").resolve("Shelver")
    assert held is not None
    assert {"library.view", "library.manage", "dashboard.view"} <= held.permissions


def test_a_change_of_a_role_counts_from_the_next_request(owner: TestClient) -> None:
    _role(owner, "Helper", "requests.manage")
    helper = _operator(owner, "helper", "Helper")
    assert helper.get("/admin/accounts").status_code == 403
    changed = _post(owner, "/admin/roles/edit", name="Helper", **{"perm.accounts.manage": "1"})
    assert changed.status_code == 303
    assert helper.get("/admin/accounts").status_code == 200
    assert helper.get("/admin/requests").status_code == 403


def test_a_role_someone_holds_is_not_deleted(owner: TestClient) -> None:
    _role(owner, "Helper", "news.publish")
    _operator(owner, "helper", "Helper")
    refused = _post(owner, "/admin/roles/remove", name="Helper")
    assert refused.status_code == 400 and "helper" in refused.text
    assert _give(owner, "helper", "observer").status_code == 303
    assert _post(owner, "/admin/roles/remove", name="Helper").status_code == 303


@pytest.mark.parametrize("name", ["", "owner", "Administrator", "a, b", "x" * 41, "bad\nname"])
def test_a_name_that_is_taken_or_cannot_be_written_is_refused(owner: TestClient, name: str) -> None:
    assert _role(owner, name, "news.publish").status_code == 400


def test_two_roles_never_share_a_name(owner: TestClient) -> None:
    assert _role(owner, "Helper", "news.publish").status_code == 303
    assert _role(owner, "helper", "news.publish").status_code == 400


# -- rule 1: nobody gives what they do not have


@pytest.fixture
def delegate(owner: TestClient) -> TestClient:
    """Holds the roles, and the news; nothing else."""
    assert _role(owner, "Delegate", "roles.manage", "news.publish").status_code == 303
    return _operator(owner, "delegate", "Delegate")


def test_nobody_makes_a_role_holding_more_than_theirs(delegate: TestClient) -> None:
    assert _role(delegate, "Writers", "news.publish").status_code == 303
    assert _role(delegate, "Keys", "settings.manage").status_code == 403


def test_nobody_gives_a_role_holding_more_than_theirs(owner: TestClient, delegate: TestClient) -> None:
    owner.app.state.accounts.create_user("lea", ["library"])  # type: ignore[attr-defined]
    for role in ("owner", "admin", "manager", "observer"):
        assert _give(delegate, "lea", role).status_code == 403, role
    assert _give(delegate, "delegate", "Delegate", "owner").status_code == 403
    assert _give(delegate, "lea", "Delegate").status_code == 303


def test_nobody_takes_away_a_role_holding_more_than_theirs(owner: TestClient, delegate: TestClient) -> None:
    people: Any = owner.app.state.people  # type: ignore[attr-defined]
    _role(owner, "Sources", "sources.manage")
    _role(owner, "Writers", "news.publish")
    _operator(owner, "mixed", "Writers", 3)
    assert _give(delegate, "mixed", "Writers", "Delegate").status_code == 303
    assert _give(owner, "mixed", "Writers", "Delegate", "Sources").status_code == 303
    assert _give(delegate, "mixed", "Writers").status_code == 403  # it holds more than who asks, now
    assert set(people.roles_of(owner.app.state.accounts.user("mixed"))) == {"Writers", "Delegate", "Sources"}  # type: ignore[attr-defined]


def test_nobody_changes_or_deletes_a_role_holding_more_than_theirs(owner: TestClient, delegate: TestClient) -> None:
    _role(owner, "Sources", "sources.manage")
    for path, data in (
        ("/admin/roles/edit", {"name": "Sources", "perm.news.publish": "1"}),
        ("/admin/roles/remove", {"name": "Sources"}),
    ):
        assert _post(delegate, path, **data).status_code == 403, path


# -- rule 2: nobody touches someone stronger


def test_nobody_touches_an_account_stronger_than_them(owner: TestClient, delegate: TestClient) -> None:
    _operator(owner, "chief", "admin", 2)
    for name in ("boss", "chief"):
        for data in (
            {"role.Delegate": "1"},
            {},
            {"do": "password", "password": PASSWORD + "x", "again": PASSWORD + "x"},
        ):
            assert _post(delegate, f"/admin/accounts/{name}/roles", **data).status_code == 403, (name, data)
    state: Any = owner.app.state  # type: ignore[attr-defined]
    assert state.people.roles_of(state.accounts.user("chief")) == ("admin",)
    assert state.people.check(state.accounts.user("chief"), PASSWORD)


def test_an_owner_is_stronger_than_a_role_that_holds_everything(owner: TestClient) -> None:
    _role(owner, "All", *permissions.PERMISSIONS)
    almost = _operator(owner, "almost", "All")
    word = {"do": "password", "password": PASSWORD + "x", "again": PASSWORD + "x"}
    assert _post(almost, "/admin/accounts/boss/roles", **word).status_code == 403
    owner.app.state.accounts.create_user("second", [])  # type: ignore[attr-defined]
    assert _give(almost, "second", "owner").status_code == 403
    assert _give(almost, "second", "admin").status_code == 303


def test_a_token_holds_no_more_than_its_maker(owner: TestClient) -> None:
    assert _post(owner, "/admin/config/api", api="on").status_code == 303
    _role(owner, "Keys", "api_tokens.create")
    keys = _operator(owner, "keys", "Keys")
    refused = _post(keys, "/admin/config/api/new", name="script", kind="custom", **{"right.settings.write": "1"})
    assert refused.status_code == 403
    assert (
        _post(keys, "/admin/config/api/new", name="script", kind="custom", **{"right.status.read": "1"}).status_code
        == 200
    )


# -- the file


def test_what_a_newer_bridge_wrote_is_left_alone(tmp_path: Path) -> None:
    file = tmp_path / "roles.json"
    text = json.dumps({"schema": 2, "roles": [{"name": "Later", "permissions": ["news.publish"]}]})
    file.write_text(text)
    roles = RoleStore(file)
    assert roles.custom() == [] and roles.resolve("Later") is None
    assert roles.create("Now", {"news.publish"}) is not None
    assert file.read_text() == text


def test_unknown_keys_and_permissions_are_kept(tmp_path: Path) -> None:
    file = tmp_path / "roles.json"
    later = {"name": "Mixed", "permissions": ["news.publish", "moons.visit"], "colour": "teal"}
    file.write_text(json.dumps({"schema": 1, "roles": [later], "note": "kept"}))
    roles = RoleStore(file)
    held = roles.resolve("Mixed")
    assert held is not None and "moons.visit" not in held.permissions
    assert roles.update("Mixed", {"statistics.view"}) is None
    written = json.loads(file.read_text())
    assert written["note"] == "kept" and written["roles"][0]["colour"] == "teal"
    assert "moons.visit" in written["roles"][0]["permissions"]
    assert os.name == "nt" or file.stat().st_mode & 0o777 == 0o600  # Windows has no such modes


def test_without_the_file_there_are_only_the_built_in_roles(tmp_path: Path) -> None:
    roles = RoleStore(tmp_path / "roles.json")
    assert roles.custom() == []
    assert roles.resolve("manager") is not None and roles.resolve("Ghost") is None


# -- single sign-on


def test_the_groups_of_a_sign_on_may_give_a_custom_role_and_add_up(tmp_path: Path) -> None:
    roles = RoleStore(tmp_path / "roles.json")
    roles.create("Newsroom", {"news.publish"})
    roles.create("Shelvers", {"library.manage"})
    mapped = {"news": "Newsroom", "shelf": "Shelvers", "staff": "manager", "look": "observer", "old": "Gone"}
    both = signin.role_for(("news", "shelf"), mapped, roles)
    assert both is not None and {"news.publish", "library.manage"} <= both.permissions
    assert signin.role_for(("staff", "look", "news"), mapped, roles) == "manager"  # what one holds already adds nothing
    assert signin.role_for(("old",), mapped, roles) is None
    assert roles.resolve(str(both)) == both  # what a session keeps reads back the same


def test_every_permission_is_said_on_the_page() -> None:
    said = [p.key for _, listed in role_pages.AREAS for p in listed]
    assert sorted(said) == sorted(permissions.PERMISSIONS)


@pytest.mark.parametrize("held", sorted(permissions.PERMISSIONS))
def test_a_role_of_one_permission_opens_its_pages_without_an_error(owner: TestClient, held: str) -> None:
    """The built-in roles are nested; a role one makes is not: every page it may open must do without the others."""
    assert _role(owner, "One", held).status_code == 303
    one = _operator(owner, "one", "One")
    held_now = RoleStore(Path(owner.app.state.people.path).with_name("roles.json")).resolve("One")  # type: ignore[attr-defined]
    assert held_now is not None
    for route in _routes(owner.app.current.routes):  # type: ignore[attr-defined]
        method, path = route
        if (
            method == "GET"
            and path.startswith("/admin")
            and "{" not in path
            and path not in ("/admin/live", "/admin/logs/stream")
        ):  # streams never end
            answer = one.get(path)
            assert answer.status_code < 500, path
            if (
                permissions.may(held_now, "GET", path)
                and answer.status_code == 200
                and "text/html" in answer.headers.get("content-type", "")
            ):
                assert "Your role does not open this page" not in answer.text, path
