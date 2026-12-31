# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""One right for each action: a token made before keeps exactly what it could do, and no token gets more than it was
made with, makes an operator or reads a secret."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from lantern_bridge.api import tokens as kept
from lantern_bridge.api.rights import BRIDGE_RIGHTS, MEMBER_RIGHTS, MEMBERS_ONLY, RIGHTS, TEMPLATES, taken_over
from lantern_bridge.api.tokens import TokenError, TokenStore
from lantern_bridge.config import load, rename_api_rights
from test_api_people import _as, _open
from test_api_reading import _bearer, _shelf
from test_api_sheets import SHEET, _do

#: The rights of schema 1, and those of them that changed, with the routes that asked for each.
OLD = (
    "status.read",
    "status.run",
    "maintenance.write",
    "library.read",
    "library.write",
    "sheets.write",
    "files.delete",
    "people.read",
    "people.write",
    "people.delete",
    "requests.read",
    "requests.write",
    "messages.read",
    "messages.send",
    "journal.read",
    "statistics.read",
    "settings.read",
    "settings.write",
)
ASKED = {
    "status.run": (
        "POST /sources/read",
        "POST /sources/{source_id}/read",
        "POST /sources/{source_id}/test",
        "POST /sources/{source_id}/rehash",
        "POST /library/rehash",
        "POST /library/homebrew/check",
        "POST /cache/read",
        "POST /mirrors/{mirror}/pause",
        "POST /mirrors/{mirror}/resume",
        "POST /mirrors/{mirror}/copy-again",
    ),
    "library.write": (
        "POST /library/files/{file_id}/convert",
        "POST /tasks/{task_id}/cancel",
        "PUT /library/files/{ident}/game",
        "DELETE /library/files/{ident}/game",
        "PUT /library/homebrew/repositories/{owner}/{name}",
        "DELETE /library/homebrew/repositories/{owner}/{name}",
        "PUT /library/homebrew/sources/{source}/homebrew/{homebrew}",
        "DELETE /library/homebrew/sources/{source}/homebrew/{homebrew}",
        "PUT /cache/pins/{title_id}",
        "DELETE /cache/pins/{title_id}",
    ),
    "people.write": (
        "POST /accounts",
        "PATCH /accounts/{name}",
        "POST /accounts/group",
        "PATCH /devices/{device_id}",
        "DELETE /devices/{device_id}",
        "POST /devices/group",
        "POST /pairings/{pairing_id}/approve",
        "POST /pairings/{pairing_id}/refuse",
        "POST /invitations",
        "DELETE /invitations/{invitation_id}",
        "POST /queue/places/{place}/pass",
        "POST /queue/places/{place}/move",
        "DELETE /queue/places/{place}",
        "PUT /queue/ranks/{kind}/{name}",
        "DELETE /queue/ranks/{kind}/{name}",
    ),
    "requests.write": (
        "POST /requests",
        "DELETE /requests/{request_id}",
        "POST /requests/answers",
    ),
    "settings.write": (
        "PATCH /settings",
        "POST /backup",
        "POST /webhooks/{webhook}/test",
        "POST /webhooks/{webhook}/deliveries/{delivery}/again",
        "POST /webhooks/{webhook}/pause",
        "POST /webhooks/{webhook}/resume",
    ),
}
#: Asked by the bridge's own routes, or by those of members alone.
OF_MEMBERS = {"POST /requests", "DELETE /requests/{request_id}"}


def _routes(app: Any) -> dict[str, str]:
    """Each address that changes something, with the right it asks for."""
    return {
        f"{method.upper()} {path}": operation["security"][0]["token"][0]
        for path, item in app.state.api.openapi()["paths"].items()
        for method, operation in item.items()
        if method != "get"
    }


@pytest.mark.parametrize("member", [False, True])
@pytest.mark.parametrize("old", ASKED)
def test_a_right_of_before_opens_the_same_addresses_and_no_other(tmp_path: Path, old: str, member: bool) -> None:
    routes = _routes(_open(tmp_path))
    now = set(taken_over([old], member=member))
    opened = {address for address, right in routes.items() if right in now}
    # a route for members alone opens to no token of the bridge, and theirs open no other
    could = {address for address in ASKED[old] if (address in OF_MEMBERS) == member or old != "requests.write"}
    assert opened == could


def test_the_rights_that_did_not_change_stay() -> None:
    for right in set(OLD) - set(ASKED):
        assert taken_over([right], member=False) == ((right, "sheets.age") if right == "sheets.write" else (right,))
    # the arrival folder came after: a token made before gets nothing of it
    assert set(taken_over(OLD, member=False)) == set(BRIDGE_RIGHTS) - {"inbox.read", "inbox.undo"}
    assert set(taken_over(("library.read", "requests.read", "requests.write"), member=True)) == set(MEMBER_RIGHTS)


def test_the_tokens_of_before_are_taken_over_once(tmp_path: Path) -> None:
    path = tmp_path / kept.FILE
    store = TokenStore(path)
    store.create("Script", ["status.read"], made_by="boss")
    store.create("Narrow", ["status.read"], made_by="boss")
    store.close()
    with sqlite3.connect(path) as db:  # as a bridge of before left it
        db.execute("UPDATE tokens SET rights = 'status.run settings.write requests.write' WHERE name = 'Script'")
        db.execute("UPDATE tokens SET rights = 'library.read' WHERE name = 'Narrow'")
        for column in ("networks", "sources", "accounts"):
            db.execute(f"ALTER TABLE tokens DROP COLUMN {column}")
        db.execute("PRAGMA user_version = 1")

    def rights() -> dict[str, tuple[str, ...]]:
        held = TokenStore(path)
        found = {token.name: token.rights for token in held.everyone()}
        held.close()
        return found

    first = rights()
    assert first["Narrow"] == ("library.read",)
    assert set(first["Script"]) == {
        "sources.scan",
        "sources.hash",
        "mirrors.run",
        "requests.answer",
        "settings.write",
        "backup.run",
        "webhooks.run",
    }
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == kept.SCHEMA
        stored = " ".join(row[0] for row in db.execute("SELECT rights FROM tokens"))
    assert "status.run" not in stored and "requests.write" not in stored
    # one made since with a name that stayed gets nothing more at the next start
    held = TokenStore(path)
    held.create("New", ["settings.write"], made_by="boss")
    held.close()
    assert rights()["New"] == ("settings.write",)


def test_the_old_name_leaves_the_settings_file(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[api]\nenabled = true\nmember_rights = ["library.read", "requests.write"]\n', encoding="utf-8")
    assert load(path).api.member_rights == ("library.read", "requests.ask")
    assert rename_api_rights(path) is True
    assert "requests.write" not in path.read_text(encoding="utf-8")
    assert load(path).api.member_rights == ("library.read", "requests.ask")
    assert rename_api_rights(path) is False
    assert rename_api_rights(tmp_path / "none.toml") is False


def test_no_template_deletes_reaches_people_or_changes_anything_but_a_scan() -> None:
    assert {right for rights in TEMPLATES.values() for right in rights} == {
        "status.read",
        "library.read",
        "requests.read",
        "sources.scan",
    }


def test_a_right_of_members_alone_is_not_the_bridges(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / kept.FILE)
    for right in MEMBERS_ONLY:
        with pytest.raises(TokenError, match="member"):
            store.create("Script", [right], made_by="boss")


def test_no_route_makes_a_token_an_operator_or_adds_a_right(tmp_path: Path) -> None:
    app = _open(tmp_path)
    for address in _routes(app):
        assert not any(word in address.split()[1] for word in ("/token", "/operators", "/admins", "/roles")), address
    everything = _bearer(app, *BRIDGE_RIGHTS)
    for method, path in (("POST", "/token"), ("PATCH", "/token"), ("PUT", "/token"), ("POST", "/tokens")):
        assert _as(app, everything, method, path, {"rights": list(RIGHTS)}).status_code in (404, 405)
    assert app.state.accounts.tokens.standing()[0] == 1


@pytest.mark.parametrize("scope", ["admin", "cheats.write"])
def test_no_token_gives_what_only_an_administrator_may(tmp_path: Path, scope: str) -> None:
    app = _open(tmp_path)
    everything = _bearer(app, *BRIDGE_RIGHTS)
    for method, path, body in (
        ("POST", "/accounts", {"name": "mia", "scopes": ["library", scope]}),
        ("PATCH", "/accounts/lea", {"scopes": ["library", scope]}),
        ("POST", "/accounts/group", {"do": "scopes", "accounts": ["lea"], "add": [scope]}),
    ):
        assert _as(app, everything, method, path, body).status_code in (400, 403), path
    assert app.state.accounts.user("mia") is None
    assert scope not in app.state.accounts.user("lea").scopes


def test_opening_a_game_to_younger_people_takes_its_own_right(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    runtime = app.state.runtime
    only = ("library.read", "sheets.write")
    # raising an age closes a game: the right of the sheets is enough
    _do(app, "PATCH", SHEET, json={"ratings": "PEGI:18"}, rights=only)
    _do(app, "PATCH", SHEET, json={"name": "Moss", "ratings": "PEGI:18"}, rights=only)
    for method, body in (("PATCH", {"ratings": "PEGI:3"}), ("PATCH", {"ratings": None}), ("DELETE", None)):
        refused = _do(app, method, SHEET, json=body, rights=only, status=403)
        assert "sheets.age" in refused["detail"]
    assert runtime.sheet_edits.get(_moss())["ratings"] == "PEGI:18"
    _do(app, "PATCH", SHEET, json={"ratings": "PEGI:3", "confirm": "PEGI:3"}, rights=(*only, "sheets.age"))
    _do(app, "DELETE", SHEET, rights=(*only, "sheets.age"))


def test_a_first_age_under_18_opens_a_game_too(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    only = ("library.read", "sheets.write")
    _do(app, "PATCH", SHEET, json={"ratings": "PEGI:7", "confirm": "PEGI:7"}, rights=only, status=403)
    assert app.state.runtime.sheet_edits.get(_moss()) == {}


def _moss() -> str:
    return SHEET.split("/")[3]
