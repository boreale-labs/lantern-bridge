# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The operators of an older version become accounts: nobody gains a right, nobody is joined to somebody else by a
name, and a stop half way is taken up again."""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

import pyotp
import pytest
from fastapi.testclient import TestClient
from lantern.models import RatingCap
from lantern.server import SqliteAccounts

from lantern_bridge import second, takeover
from lantern_bridge.__main__ import main
from lantern_bridge.account.store import PeopleStore
from lantern_bridge.admin.auth import hash_password
from lantern_bridge.admin.roles import RoleStore
from lantern_bridge.notices import APP, OPERATOR, NoticeStore, Reader
from lantern_bridge.sealing import Sealer
from test_admin import PASSWORD, _client

HERS = "the word of the player"
MADE = 1_700_000_000.25


def _operator(name: str, role: str = "owner", password: str = PASSWORD, **more: Any) -> dict[str, Any]:
    """An operator as the version before wrote it."""
    return {"name": name, "role": role, "kdf": "argon2id", "hash": hash_password(password), "created": MADE, **more}


def _before(tmp_path: Path, *operators: dict[str, Any], schema: int = 2) -> Path:
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    (state / "admin.json").write_text(json.dumps({"schema": schema, "operators": list(operators)}), encoding="utf-8")
    return state


def _player(state: Path, name: str, scopes: tuple[str, ...] = ("library",), password: str | None = HERS) -> Any:
    """An account of somebody who plays, with their own way in."""
    with SqliteAccounts(state / "accounts.sqlite3") as accounts:
        user = accounts.user(name) or accounts.create_user(name, scopes)
    if password is not None:
        people = PeopleStore(state / "people.json")
        assert people.use_link(people.make_link(user), password=password) is None
    return user


def _signs_in(client: TestClient, name: str, password: str = PASSWORD) -> Any:
    fresh = TestClient(client.app, client=("127.0.0.1", 50200), follow_redirects=False)
    return fresh.post("/admin/login", data={"name": name, "password": password}), fresh


def _roles(client: TestClient, name: str) -> tuple[str, ...]:
    app: Any = client.app
    found: tuple[str, ...] = app.state.people.roles_of(app.state.accounts.user(name))
    return found


def _copies(state: Path) -> list[Path]:
    return sorted(p for p in state.iterdir() if p.name.startswith(takeover.KEPT))


def test_an_operator_whose_name_is_free_gets_an_account_of_that_name(tmp_path: Path) -> None:
    state = _before(tmp_path, _operator("boss"), _operator("mia", "manager", "the word of mia 1"))
    before = (state / "admin.json").read_bytes()
    client = _client(tmp_path)
    app: Any = client.app
    assert not (state / "admin.json").exists() and app.state.admin.locked is None
    assert client.get("/admin/").headers["location"] == "/admin/login"  # no setup: the owner is there
    assert _roles(client, "boss") == ("owner",) and _roles(client, "mia") == ("manager",)
    assert app.state.accounts.user("boss").scopes == () and app.state.accounts.user("mia").scopes == ()
    reply, boss = _signs_in(client, "boss")
    assert reply.status_code == 303 and boss.get("/admin/roles").status_code == 200
    reply, mia = _signs_in(client, "mia", "the word of mia 1")
    assert reply.status_code == 303 and mia.get("/admin/devices").status_code == 200
    assert mia.get("/admin/config").status_code == 403  # a manager as before, and no more
    assert _signs_in(client, "mia", PASSWORD)[0].status_code == 401
    (folder,) = _copies(state)
    assert (folder / "admin.json").read_bytes() == before  # what it was, to put back with the version of before
    if os.name != "nt":
        assert folder.stat().st_mode & 0o777 == 0o700 and (folder / "admin.json").stat().st_mode & 0o777 == 0o600
    said = [(e.kind, e.subject, e.detail, e.actor) for e in app.state.runtime.history.events()]
    assert ("roles_changed", "boss", "owner", "(upgrade)") in said and ("account_added", "mia", "", "(upgrade)") in said
    assert "Your name to sign in is now" not in boss.get("/admin/me").text


def test_an_operator_is_never_joined_to_an_account_by_its_name(tmp_path: Path) -> None:
    state = _before(
        tmp_path, _operator("boss"), _operator("lea", "admin"), _operator("Zoe", "observer", "the word of zoe 1")
    )
    lea = _player(state, "lea", ("library", "saves"))
    _player(state, "zoe", password=None)
    client = _client(tmp_path)
    app: Any = client.app
    assert _roles(client, "lea") == () and _roles(client, "zoe") == ()  # the players run nothing
    assert _roles(client, "lea-admin") == ("admin",) and _roles(client, "Zoe-admin") == ("observer",)
    kept = app.state.accounts.user("lea")
    assert (kept.scopes, kept.created) == (lea.scopes, lea.created) and app.state.people.check(kept, HERS)
    assert app.state.accounts.user("lea-admin").scopes == ()
    refused, _ = _signs_in(client, "lea", HERS)  # the player, with her own password
    assert refused.status_code == 403 and "opens no page of the administration" in refused.text
    assert _signs_in(client, "lea", "neither of the two")[0].status_code == 401
    reply, admin = _signs_in(client, "lea")  # the administrator still types the name they had
    assert reply.status_code == 303
    page = admin.get("/admin/me")
    assert page.status_code == 200 and "Your name to sign in is now lea-admin" in page.text
    assert admin.get("/admin/roles").status_code == 403 and admin.get("/admin/config").status_code == 200
    reply, again = _signs_in(client, "lea-admin")  # once they typed the new one, the old one is the player's alone
    assert reply.status_code == 303 and "Your name to sign in is now" not in again.get("/admin/me").text
    assert _signs_in(client, "lea")[0].status_code == 401
    assert _signs_in(client, "Zoe", "the word of zoe 1")[0].status_code == 303


def test_an_operator_tied_to_their_account_gives_it_their_role_and_their_way_in(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    sam = _player(state, "sam", ("library", "requests"))
    people = PeopleStore(state / "people.json")
    assert people.use_link(people.make_link(sam), sso=("https://id.example.org", "sub-1", "Sam")) is None
    _before(tmp_path, _operator("boss", account={"name": "sam", "created": sam.created}))
    client = _client(tmp_path)
    app: Any = client.app
    assert app.state.accounts.user("boss") is None and _roles(client, "sam") == ("owner",)
    assert app.state.accounts.user("sam").scopes == ("library", "requests")  # the rights of the consoles do not move
    held = app.state.accounts.user("sam")
    assert app.state.people.check(held, PASSWORD) and not app.state.people.check(held, HERS)
    assert app.state.people.tied("https://id.example.org", "sub-1") is None  # or whoever had it would run the bridge
    assert _signs_in(client, "sam", HERS)[0].status_code == 401
    reply, boss = _signs_in(client, "boss")  # the name of before
    assert reply.status_code == 303 and "Your name to sign in is now sam" in boss.get("/admin/me").text
    assert _signs_in(client, "sam")[0].status_code == 303


@pytest.mark.parametrize("why", ["child", "frozen", "another", "gone"])
def test_a_tie_that_no_longer_holds_joins_nothing(tmp_path: Path, why: str) -> None:
    state = tmp_path / "state"
    state.mkdir()
    sam = _player(state, "sam")
    with SqliteAccounts(state / "accounts.sqlite3") as accounts:
        if why == "child":
            accounts.update_user("sam", rating_cap=RatingCap(age=7))
        if why == "frozen":
            accounts.update_user("sam", state="frozen")
    tie = {"name": "nobody" if why == "gone" else "sam", "created": "2001-01-01" if why == "another" else sam.created}
    _before(tmp_path, _operator("boss", account=tie))
    client = _client(tmp_path)
    app: Any = client.app
    assert _roles(client, "sam") == () and _roles(client, "boss") == ("owner",)
    assert app.state.people.check(app.state.accounts.user("sam"), HERS)  # the player keeps their own way in
    assert _signs_in(client, "boss")[0].status_code == 303


def test_the_second_factor_and_the_passkeys_follow(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    secret = second.new_secret()
    kept = {
        "secret": Sealer(state).seal(secret, f"two-factor:operator:boss:{MADE}"),
        "since": time.time() - 86400,
        "step": 0,
        "recovery": [hashlib.sha256(b"unused").hexdigest()],
    }
    key = {"id": "a2V5", "name": "1Password", "rp": "bridge.lan", "key": "cHVibGlj", "count": 3, "added": 1.0}
    _before(
        tmp_path,
        _operator(
            "boss", second=kept, passkeys={"user": "dXNlcg", "held": [key]}, told=[{"what": "recovery", "at": 5.0}]
        ),
    )
    client = _client(tmp_path)
    app: Any = client.app
    boss = app.state.accounts.user("boss")
    assert app.state.people.second(boss).on and [k.name for k in app.state.people.passkeys(boss)] == ["1Password"]
    asked, browser = _signs_in(client, "boss")
    assert asked.headers["location"] == "/admin/login/code"  # the password alone still does not open
    code = pyotp.TOTP(secret).now()
    assert browser.post("/admin/login/code", data={"code": code}).status_code == 303
    assert browser.get("/admin/").status_code == 200
    written = (state / "people.json").read_text(encoding="utf-8")
    assert secret not in written and str(kept["secret"]) not in written  # sealed again, for the account


def test_a_second_factor_that_cannot_be_opened_stays_on(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    state = tmp_path / "state"
    state.mkdir()
    kept = {"secret": Sealer(state).seal(second.new_secret(), "for somebody else"), "since": 1.0, "recovery": []}
    _before(tmp_path, _operator("boss", second=kept))
    client = _client(tmp_path)
    app: Any = client.app
    assert app.state.people.second(app.state.accounts.user("boss")).on  # never taken for none
    assert _signs_in(client, "boss")[0].headers["location"] == "/admin/login/code"
    assert any("two-factor" in line.message for line in app.state.logs.since(0, "WARNING"))


def test_a_password_this_version_does_not_read_is_set_again_from_the_machine(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    old = {"name": "boss", "role": "owner", "salt": "02" * 16, "hash": "ab" * 32, "scrypt": {"n": 2}, "created": MADE}
    state = _before(tmp_path, old)
    client = _client(tmp_path)
    app: Any = client.app
    assert _roles(client, "boss") == ("owner",) and _signs_in(client, "boss")[0].status_code == 401
    assert app.state.admin.setup_code() is None or client.get("/admin/setup").status_code == 200
    assert any("password" in line.message for line in app.state.logs.since(0, "WARNING"))
    (state / "config.toml").write_text(app.state.admin_pages.config.to_toml(), encoding="utf-8")
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO("typed-new-password-1\n"))
    assert main(["account", "password", "boss", "--config", str(state / "config.toml")]) == 0
    capsys.readouterr()
    assert _signs_in(client, "boss", "typed-new-password-1")[0].status_code == 303


def test_a_role_is_carried_by_its_name_and_one_nobody_knows_opens_nothing(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    RoleStore(state / "roles.json").create("Desk", {"requests.manage"})
    _before(tmp_path, _operator("boss"), _operator("ada", "Desk"), _operator("eve", "emperor"), _operator("nil", ""))
    client = _client(tmp_path)
    assert _roles(client, "ada") == ("Desk",) and _roles(client, "eve") == ("emperor",) and _roles(client, "nil") == ()
    reply, ada = _signs_in(client, "ada")
    assert reply.status_code == 303 and ada.get("/admin/requests").status_code == 200
    assert ada.get("/admin/accounts").status_code == 403
    for name in ("eve", "nil"):
        assert _signs_in(client, name)[0].status_code == 403, name


def test_what_was_kept_for_an_operator_follows_to_the_account(tmp_path: Path) -> None:
    state = _before(tmp_path, _operator("lea", "admin"))
    _player(state, "lea")
    notices = NoticeStore(state / "notices.sqlite3")
    notices.set(Reader(OPERATOR, "lea", str(MADE)), "security", APP, True)
    notices.close()
    client = _client(tmp_path)
    app: Any = client.app
    made = app.state.accounts.user("lea-admin")
    store = app.state.notices.store
    assert store.choices(Reader(OPERATOR, "lea-admin", made.created)) == {("security", APP)}
    assert store.choices(Reader(OPERATOR, "lea", str(MADE))) == set()  # nothing is left under the name of before


def test_a_stop_half_way_is_taken_up_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = _before(tmp_path, _operator("boss"), _operator("lea", "admin"))
    _player(state, "lea")
    written = PeopleStore._write

    def fails(self: PeopleStore, *args: Any) -> None:
        raise OSError("the disk is full")

    monkeypatch.setattr(PeopleStore, "_write", fails)
    stopped = _client(tmp_path)
    assert stopped.app.state.admin.locked and stopped.get("/admin/login").status_code == 503  # type: ignore[attr-defined]
    assert stopped.get("/healthz").status_code == 200
    kept = json.loads((state / "admin.json").read_text(encoding="utf-8"))
    assert [o["account"]["name"] for o in kept["operators"]] == ["boss", "lea-admin"]  # written before anything else
    monkeypatch.setattr(PeopleStore, "_write", written)
    client = _client(tmp_path)
    app: Any = client.app
    assert not (state / "admin.json").exists() and app.state.admin.locked is None
    assert sorted(u.name for u in app.state.accounts.users()) == ["boss", "lea", "lea-admin"]  # and no second one
    assert (
        _roles(client, "boss") == ("owner",) and _roles(client, "lea-admin") == ("admin",) and not _roles(client, "lea")
    )
    assert _signs_in(client, "boss")[0].status_code == 303 and _signs_in(client, "lea")[0].status_code == 303
    assert len(_copies(state)) == 2  # each try copied what it was about to change
    again = _client(tmp_path)  # and a start after it changes nothing
    assert sorted(u.name for u in again.app.state.accounts.users()) == ["boss", "lea", "lea-admin"]  # type: ignore[attr-defined]
    assert len(_copies(state)) == 2


@pytest.mark.parametrize(
    "content", ['{"schema": 3, "operators": [{"name": "x", "role": "owner"}]}', "{ not json", "[1]"]
)
def test_a_file_that_cannot_be_read_is_left_and_the_pages_stay_off(tmp_path: Path, content: str) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (state / "admin.json").write_text(content, encoding="utf-8")
    client = _client(tmp_path)
    assert client.app.state.admin.locked and client.get("/healthz").status_code == 200  # type: ignore[attr-defined]
    for url in ("/admin/", "/admin/setup", "/admin/login"):
        assert client.get(url).status_code == 503
    assert client.post("/admin/setup", data={"code": "AAAA-BBBB", "name": "x", "password": PASSWORD}).status_code == 503
    assert (state / "admin.json").read_text(encoding="utf-8") == content and not _copies(state)
    assert client.app.state.accounts.users() == []  # type: ignore[attr-defined]


def test_accounts_of_a_newer_version_are_not_written_over(tmp_path: Path) -> None:
    state = _before(tmp_path, _operator("boss"))
    before = (state / "admin.json").read_bytes()
    (state / "people.json").write_text('{"schema": 99, "people": []}', encoding="utf-8")
    client = _client(tmp_path)
    assert client.app.state.admin.locked and client.get("/admin/login").status_code == 503  # type: ignore[attr-defined]
    assert (state / "admin.json").read_bytes() == before and not _copies(state)
    assert (state / "people.json").read_text(encoding="utf-8") == '{"schema": 99, "people": []}'


def test_a_file_from_before_the_roles_holds_nobody(tmp_path: Path) -> None:
    state = _before(tmp_path, schema=1)
    client = _client(tmp_path)
    assert not (state / "admin.json").exists()
    assert client.get("/admin/").headers["location"] == "/admin/setup"  # the setup code makes the first owner


def test_the_command_line_waits_for_the_bridge_to_take_the_operators_over(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    state = _before(tmp_path, _operator("boss"))
    _player(state, "lea", password=None)
    config = state / "config.toml"
    assert main(["account", "role", "lea", "owner", "--config", str(config)]) == 1
    assert "start the bridge once first" in capsys.readouterr().err
    assert (state / "admin.json").exists() and PeopleStore(state / "people.json").roles_of(
        _player(state, "lea", password=None)
    ) == ()
