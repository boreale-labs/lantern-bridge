# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""An operator who is also a player: the tie between their two accounts, and the way from one to the other."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from test_account_pages import WORD, _bridge, _browser, _link, _signed
from test_admin import PASSWORD, _csrf


def _operator(app: Any, name: str = "boss", role: str = "owner") -> TestClient:
    client = _browser(app, "https://bridge.lan", "192.168.1.9")
    if role == "owner":
        app.state.admin.create(app.state.admin.setup_code(), name, PASSWORD)
    else:
        assert app.state.admin.add(name, role, PASSWORD) is None
    assert client.post("/admin/login", data={"name": name, "password": PASSWORD}).status_code == 303
    return client


def _press(client: TestClient, path: str, page: str = "/admin/me", **fields: str) -> Any:
    return client.post(path, data={"csrf": _csrf(client.get(page).text), **fields})


def test_an_owner_makes_their_player_account_and_switches_both_ways(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    made = _press(boss, "/admin/me/player/create", name="boss")
    assert made.status_code == 303, made.text
    assert app.state.accounts.user("boss") is not None
    assert app.state.admin.tied("boss")[0] == "boss"
    assert 'action="/admin/me/player/open"' in boss.get("/admin/").text  # in the menu of every page

    assert _press(boss, "/admin/me/player/open").status_code == 200
    page = boss.get("/account")
    assert page.status_code == 200 and 'href="/admin/"' in page.text
    assert boss.get("/admin/").status_code == 200  # the administration's session is still there


def test_an_account_that_exists_is_tied_only_by_signing_in_to_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    _signed(app, "lea")  # sets the password, elsewhere
    assert _press(boss, "/admin/me/player/link").status_code == 200
    asked = boss.get("/account/tie")
    assert asked.headers["location"] == "/account/login?to=tie"
    assert "boss" in boss.get("/account/login?to=tie").text

    done = boss.post("/account/login", data={"name": "lea", "password": WORD})
    assert "/account/tie" in done.text
    assert _press(boss, "/account/tie", "/account/tie", decision="tie").status_code == 303
    assert app.state.admin.tied("boss")[0] == "lea"


def test_a_session_opened_before_the_asking_proves_nothing(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    done = boss.post("/account/first", data={"code": _link(app), "password": WORD, "again": WORD})
    assert done.status_code == 200
    token = _csrf(boss.get("/account/me").text)
    _press(boss, "/admin/me/player/link")
    boss.post("/account/tie", data={"csrf": token, "decision": "tie"})
    assert app.state.admin.tied("boss") is None
    assert boss.get("/account/tie").headers["location"] == "/account/login?to=tie"


def test_an_account_alone_never_reaches_the_administration(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    _press(boss, "/admin/me/player/create", name="boss")
    _press(boss, "/admin/me/player/open")
    boss.cookies.delete("lb_session")
    assert boss.get("/account").status_code == 200
    assert boss.get("/admin/").headers["location"] == "/admin/login"


def test_signing_out_of_the_administration_ends_the_session_it_opened(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    _press(boss, "/admin/me/player/create", name="boss")
    _press(boss, "/admin/me/player/open")
    _press(boss, "/admin/logout")
    assert boss.get("/account").headers["location"] == "/account/login"


def test_untying_from_either_side_ends_the_switch(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    _press(boss, "/admin/me/player/create", name="boss")
    _press(boss, "/admin/me/player/open")
    assert _press(boss, "/account/security/untie", "/account/security").headers["location"] == "/account/login?out=1"
    assert app.state.admin.tied("boss") is None
    assert boss.get("/account").headers["location"] == "/account/login"

    app.state.accounts.create_user("mia", ("library",))
    app.state.admin.tie("boss", "mia", app.state.accounts.user("mia").created)
    _press(boss, "/admin/me/player/open")
    _press(boss, "/admin/me/player/untie")
    assert boss.get("/account").headers["location"] == "/account/login"


def test_a_new_link_made_by_somebody_else_breaks_the_tie(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    _press(boss, "/admin/me/player/create", name="boss")
    other = _operator(app, "nina", "admin")
    _press(boss, "/admin/accounts/boss/access", "/admin/accounts/boss/access")
    assert app.state.admin.tied("boss") is not None  # their own link keeps it
    _press(other, "/admin/accounts/boss/access", "/admin/accounts/boss/access")
    assert app.state.admin.tied("boss") is None


def test_a_read_only_operator_makes_no_account(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _operator(app)
    eye = _operator(app, "eye", "observer")
    assert "/admin/me/player/create" not in eye.get("/admin/me").text
    _press(eye, "/admin/me/player/create", name="eye")
    assert app.state.accounts.user("eye") is None


def test_an_account_with_a_password_asks_for_it_again_after_a_switch(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    _signed(app, "lea")
    app.state.admin.tie("boss", "lea", app.state.accounts.user("lea").created)
    _press(boss, "/admin/me/player/open")
    held = _press(boss, "/account/security/tokens", "/account/security", name="x")
    assert 'name="held"' in held.text and 'type="password"' in held.text


def test_the_account_of_one_operator_is_not_taken_by_another(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _operator(app)
    app.state.admin.add("nina", "admin", PASSWORD)
    created = app.state.accounts.user("lea").created
    assert app.state.admin.tie("boss", "lea", created) is None
    assert app.state.admin.tie("nina", "lea", created) is not None
