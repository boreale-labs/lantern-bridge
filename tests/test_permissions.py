"""The permissions of the administration: the built-in roles made of them, and every page's route named in the table."""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

import pytest

from lantern_bridge.admin import permissions, presets
from lantern_bridge.admin.auth import ROLES
from test_admin import _client

#: What answers without a session: no permission is asked there.
PUBLIC = re.compile(r"/admin/(setup|login(/.+)?|lang|theme|sw\.js)")


def _routes(routes: Iterable[Any]) -> Iterator[tuple[str, str]]:
    for route in routes:
        if getattr(route, "methods", None):
            yield from ((method, route.path) for method in route.methods)
        elif hasattr(route, "original_router"):
            yield from _routes(route.original_router.routes)
        elif hasattr(route, "routes"):
            yield from _routes(route.routes)


def test_every_route_of_the_pages_is_named(tmp_path: Path) -> None:
    app = _client(tmp_path, sources=True).app.current  # type: ignore[attr-defined]
    found = [
        (method, re.sub(r"\{[^}]+\}", "x", path))
        for method, path in _routes(app.routes)
        if path.startswith("/admin") and not PUBLIC.fullmatch(path)
    ]
    assert len(found) > 200  # the walk still finds them
    assert sorted({f"{m} {p}" for m, p in found if permissions.rule(m, p) is None}) == []


def test_each_built_in_role_holds_what_the_one_before_does() -> None:
    sets = [permissions.ROLE_PERMISSIONS[role] for role in ROLES]
    assert all(less < more for less, more in itertools.pairwise(sets))
    assert sets[-1] == permissions.PERMISSIONS


def test_every_permission_a_rule_names_exists_and_is_used() -> None:
    named = {permission for _, permission, _ in permissions._RULES} - {permissions.SIGNED_IN}
    named |= {"system.manage", "accounts.advanced_rights"}  # asked outside the table
    assert named == permissions.PERMISSIONS


@pytest.mark.parametrize("role", [None, "", "someone", "OWNER"])
def test_an_unknown_role_may_do_nothing(role: str | None) -> None:
    assert not permissions.may(role, "GET", "/admin/me")
    assert not permissions.holds(role, permissions.SIGNED_IN)
    assert presets.grantable(role) == presets.BASIC_SCOPES


def test_a_route_nobody_named_is_closed_below_the_administrator() -> None:
    assert permissions.rule("POST", "/admin/something/new") is None
    assert not permissions.may("manager", "POST", "/admin/something/new")
    assert permissions.may("admin", "POST", "/admin/something/new")
