"""The operators of the pages and their four roles: what each may open, how the owner manages them, and the file
they live in."""

from __future__ import annotations

import io
import json
import re
from html import unescape
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lantern_bridge.__main__ import main
from lantern_bridge.admin.auth import ROLES, AdminSchemaError, AdminStore
from lantern_bridge.admin.permissions import may, minimum
from lantern_bridge.config import load
from test_admin import PASSWORD, _admin, _client

PASSWORDS = {"observer": "watcher-pass-1", "manager": "manager-pass-12", "admin": "admin-pass-1234"}

#: What each page or gesture needs, written out by hand: the table must give exactly this.
EXPECTED = {
    ("GET", "/admin/"): "observer",
    ("GET", "/admin"): "observer",
    ("GET", "/admin/api/state"): "observer",
    ("GET", "/admin/activity"): "observer",
    ("GET", "/admin/activity/traffic"): "observer",
    ("GET", "/admin/activity/network"): "observer",
    ("GET", "/admin/activity/queue"): "observer",
    ("POST", "/admin/activity/queue"): "manager",
    ("GET", "/admin/library"): "observer",
    ("GET", "/admin/status"): "observer",
    ("GET", "/admin/library/export"): "observer",
    ("GET", "/admin/static/app.css"): "observer",
    ("GET", "/admin/me"): "observer",
    ("POST", "/admin/me"): "observer",
    ("POST", "/admin/logout"): "observer",
    ("GET", "/admin/activity/export"): "manager",
    ("GET", "/admin/pairings"): "manager",
    ("POST", "/admin/pairings/x"): "manager",
    ("GET", "/admin/devices"): "manager",
    ("POST", "/admin/devices/x/revoke"): "manager",
    ("GET", "/admin/devices/x"): "manager",
    ("POST", "/admin/devices/x/rename"): "manager",
    ("POST", "/admin/devices/x/rights"): "manager",
    ("POST", "/admin/devices/x/suspend"): "manager",
    ("POST", "/admin/devices/group"): "manager",
    ("GET", "/admin/accounts"): "manager",
    ("POST", "/admin/accounts/group"): "manager",
    ("GET", "/admin/invitations"): "manager",
    ("POST", "/admin/invitations"): "manager",
    ("POST", "/admin/invitations/x/revoke"): "manager",
    ("GET", "/admin/accounts/lea"): "manager",
    ("GET", "/admin/accounts/lea/access"): "manager",
    ("GET", "/admin/invitations/new"): "manager",
    ("GET", "/admin/invitations/x"): "manager",
    ("POST", "/admin/accounts"): "manager",
    ("POST", "/admin/accounts/lea/edit"): "manager",
    ("POST", "/admin/accounts/lea/state"): "manager",
    ("POST", "/admin/accounts/lea/delete"): "manager",
    ("GET", "/admin/config/api"): "admin",
    ("POST", "/admin/config/api"): "owner",
    ("GET", "/admin/config/api/new"): "owner",
    ("POST", "/admin/config/api/new"): "owner",
    ("POST", "/admin/config/api/revoke"): "admin",
    ("POST", "/admin/accounts/lea/login"): "admin",
    ("POST", "/admin/accounts/lea/login/remove"): "admin",
    ("POST", "/admin/library/rehash"): "admin",
    ("POST", "/admin/library/x/delete"): "admin",
    ("POST", "/admin/scan"): "admin",
    ("GET", "/admin/sources"): "admin",
    ("GET", "/admin/sessions"): "admin",
    ("GET", "/admin/config"): "admin",
    ("POST", "/admin/config/general"): "admin",
    ("GET", "/admin/config/access"): "admin",
    ("POST", "/admin/config/access"): "owner",
    ("POST", "/admin/config/undo"): "admin",
    ("GET", "/admin/config/transfer"): "owner",
    ("GET", "/admin/homebrew"): "admin",
    ("GET", "/admin/tasks"): "admin",
    ("GET", "/admin/logs"): "admin",
    ("GET", "/admin/diagnostic"): "admin",
    ("GET", "/admin/developer"): "admin",
    ("GET", "/admin/start"): "admin",
    ("GET", "/admin/operators"): "owner",
    ("POST", "/admin/operators"): "owner",
    ("POST", "/admin/operators/role"): "owner",
    ("POST", "/admin/operators/password"): "owner",
    ("POST", "/admin/operators/remove"): "owner",
    ("POST", "/admin/config/backup"): "owner",
    ("POST", "/admin/config/backup/schedule"): "owner",
    ("GET", "/admin/config/export"): "owner",
    ("POST", "/admin/config/import"): "owner",
}


def _csrf(client: TestClient, path: str = "/admin/me") -> str:
    found = re.search(r'name="csrf" value="([^"]+)"', client.get(path).text)
    assert found
    return found.group(1)


def _team(tmp_path: Path) -> dict[str, TestClient]:
    """The owner, and one signed-in operator of each other role."""
    owner = _admin(_client(tmp_path, sources=True))
    team = {"owner": owner}
    for number, (role, password) in enumerate(PASSWORDS.items(), start=1):
        added = owner.post(
            "/admin/operators",
            data={"csrf": _csrf(owner), "name": f"{role}-op", "role": role, "password": password},
        )
        assert added.status_code == 303, role
        other = TestClient(owner.app, client=("127.0.0.1", 50000 + number), follow_redirects=False)
        assert other.post("/admin/login", data={"name": f"{role}-op", "password": password}).status_code == 303
        team[role] = other
    return team


def test_the_table_gives_each_page_the_role_written_out_here() -> None:
    for (method, path), role in EXPECTED.items():
        assert minimum(method, path) == role, (method, path)


def test_a_role_goes_as_far_as_the_ones_before_it() -> None:
    for (method, path), role in EXPECTED.items():
        for candidate in ROLES:
            assert may(candidate, method, path) == (ROLES.index(candidate) >= ROLES.index(role)), (candidate, path)
    assert not may(None, "GET", "/admin/") and not may("stranger", "GET", "/admin/")


def test_what_no_rule_names_is_for_the_admins_and_above() -> None:
    for path in ("/admin/something-new", "/admin/library/x/convert", "/admin/developer/anything"):
        assert minimum("POST", path) == "admin", path
    assert minimum("GET", "/admin/library/x") == "observer" and minimum("POST", "/admin/library/x/rehash") == "admin"
    assert minimum("GET", "/admin/sources#now") == "admin" and minimum("GET", "/admin/library?filter=x") == "observer"


def test_every_role_is_refused_what_is_above_it_and_only_that(tmp_path: Path) -> None:
    team = _team(tmp_path)
    for (method, path), needed in EXPECTED.items():
        if path.startswith("/admin/static") or path in ("/admin", "/admin/logout"):
            continue
        for role in ("observer", "manager", "admin"):
            client, csrf = team[role], _csrf(team[role])
            if method == "GET":
                reply = client.get(path)
            else:
                reply = client.post(path, data={"csrf": csrf})
            refused = reply.status_code == 403 and "Not for this account" in reply.text
            assert refused == (ROLES.index(role) < ROLES.index(needed)), (role, method, path, reply.status_code)


def test_no_page_leads_a_role_to_what_it_is_refused(tmp_path: Path) -> None:
    """Every link of every page an observer and a manager reach, on a bridge with a game, an account and a console."""
    team = _team(tmp_path)
    app: Any = team["owner"].app
    (tmp_path / "games" / "Moss Garden [0100ABCD00020000][v0].nsp").write_bytes(b"moss" * 100)
    for _ in range(2):
        app.state.runtime.cycle()
    app.state.runtime.browser.forget()
    app.state.accounts.create_user("lea", ["library", "requests", "messages"])
    app.state.accounts.issue("lea", "Living room", ["library"])
    for role in ("observer", "manager"):
        left, read = ["/admin/", "/admin/library?q=nothing-like-this", "/admin/library?missing=yes"], set[str]()
        while left and len(read) < 150:
            path = left.pop(0)
            if path in read:
                continue
            read.add(path)
            reply = team[role].get(path)
            assert reply.status_code in (200, 303, 404), (role, path)
            for written in re.findall(r'href="(/admin[^"]*)"', reply.text):
                link = unescape(written).split("#")[0]
                assert may(role, "GET", link), f"{path} leads the {role} to {link}"
                if not re.search(r"/(static|logout|export|image)\b", link) and link.count("=") < 2:
                    left.append(link)
        assert "/admin/library/0100ABCD00020000" in read, role


def test_each_role_sees_its_own_menu(tmp_path: Path) -> None:
    team = _team(tmp_path)

    def menu(role: str) -> set[str]:
        html = team[role].get("/admin/").text
        shown = set(re.findall(r'href="/admin/([a-z-]*)"', html.split("<nav", 1)[1].split("</nav>", 1)[0]))
        found = re.search(r"data-pages='([^']+)'", html)  # what the search box offers: the tabs too
        assert found
        pages = {page["href"].removeprefix("/admin/") for page in json.loads(found[1])}
        assert shown <= pages
        return pages

    assert menu("observer") == {
        "",
        "library",
        "activity",
        "activity/traffic",
        "activity/network",
        "status",
    }
    managers = menu("manager")
    assert managers >= {"pairings", "devices", "accounts", "invitations"}
    assert not managers & {"config", "sources", "operators", "logs", "diagnostic", "sessions"}
    assert "config" in menu("admin") and "operators" not in menu("admin")
    assert "operators" in menu("owner")


def test_the_tabs_of_an_entry_are_those_the_role_may_open(tmp_path: Path) -> None:
    team = _team(tmp_path)
    page = team["admin"].get("/admin/config").text
    assert 'href="/admin/sessions"' in page and "/admin/operators" not in page
    assert "/admin/sessions" in team["admin"].get("/admin/config/access").text.split('class="tabs"', 1)[1]
    assert "/admin/operators" in team["owner"].get("/admin/config").text
    assert '<nav class="tabs"' in team["admin"].get("/admin/homebrew").text
    assert '<nav class="tabs"' not in team["observer"].get("/admin/library").text  # a single page has no tabs


def test_an_admin_does_not_see_the_backup_nor_the_transfer_of_the_settings(tmp_path: Path) -> None:
    team = _team(tmp_path)
    assert "/admin/config/backup" not in team["admin"].get("/admin/config").text
    assert "/admin/config/backup" in team["owner"].get("/admin/config").text


def test_a_manager_decides_on_consoles_but_sees_no_secret_names(tmp_path: Path) -> None:
    team = _team(tmp_path)
    assert team["manager"].get("/admin/pairings").status_code == 200
    assert team["manager"].get("/admin/accounts").status_code == 200
    assert "Journal" in team["manager"].get("/admin/activity").text
    assert team["manager"].post("/admin/scan", data={"csrf": _csrf(team["manager"])}).status_code == 403


def test_the_command_box_offers_the_scan_only_to_those_who_may_ask_for_it(tmp_path: Path) -> None:
    team = _team(tmp_path)
    for role, offered in (("observer", False), ("manager", False), ("admin", True), ("owner", True)):
        assert ("data-csrf=" in team[role].get("/admin/").text) == offered, role


def test_the_owner_adds_an_operator_and_the_names_and_passwords_are_checked(tmp_path: Path) -> None:
    owner = _admin(_client(tmp_path))
    token = _csrf(owner)
    for data in (
        {"name": "boss", "role": "admin", "password": PASSWORDS["admin"]},
        {"name": "BOSS", "role": "admin", "password": PASSWORDS["admin"]},
        {"name": "w", "role": "admin", "password": "short"},
        {"name": "", "role": "admin", "password": PASSWORDS["admin"]},
        {"name": "two\nlines", "role": "admin", "password": PASSWORDS["admin"]},  # a log and a journal line apiece
        {"name": "w", "role": "root", "password": PASSWORDS["admin"]},
    ):
        assert owner.post("/admin/operators", data={"csrf": token, **data}).status_code == 400, data
    assert [o.name for o in AdminStore(tmp_path / "state" / "admin.json").operators()] == ["boss"]
    page = owner.get("/admin/operators")
    assert page.status_code == 200 and "boss" in page.text


def test_changing_a_role_takes_effect_in_the_sessions_already_open(tmp_path: Path) -> None:
    team = _team(tmp_path)
    assert team["manager"].get("/admin/sources").status_code == 403
    owner = team["owner"]
    done = owner.post("/admin/operators/role", data={"csrf": _csrf(owner), "name": "manager-op", "role": "admin"})
    assert done.status_code == 303
    assert team["manager"].get("/admin/sources").status_code == 200
    owner.post("/admin/operators/role", data={"csrf": _csrf(owner), "name": "manager-op", "role": "observer"})
    assert team["manager"].get("/admin/pairings").status_code == 403


def test_the_last_owner_keeps_the_role_and_nobody_removes_themselves(tmp_path: Path) -> None:
    owner = _admin(_client(tmp_path))
    token = _csrf(owner)
    assert owner.post("/admin/operators/role", data={"csrf": token, "name": "boss", "role": "admin"}).status_code == 400
    assert owner.post("/admin/operators/remove", data={"csrf": token, "name": "boss"}).status_code == 400
    owner.post(
        "/admin/operators", data={"csrf": token, "name": "second", "role": "owner", "password": "second-pass-12"}
    )
    assert owner.post("/admin/operators/role", data={"csrf": token, "name": "boss", "role": "admin"}).status_code == 303
    assert owner.get("/admin/operators").status_code == 403  # no longer an owner, at once
    assert AdminStore(tmp_path / "state" / "admin.json").identify("boss", PASSWORD) == "admin"


def test_removing_an_operator_closes_its_sessions_and_its_password_stops_working(tmp_path: Path) -> None:
    team = _team(tmp_path)
    owner = team["owner"]
    assert team["admin"].get("/admin/sources").status_code == 200
    removed = owner.post("/admin/operators/remove", data={"csrf": _csrf(owner), "name": "admin-op"})
    assert removed.status_code == 303
    assert team["admin"].get("/admin/sources").status_code == 303  # to the sign-in
    fresh = TestClient(owner.app, client=("127.0.0.1", 50077), follow_redirects=False)
    assert fresh.post("/admin/login", data={"name": "admin-op", "password": PASSWORDS["admin"]}).status_code == 401


def test_the_owner_sets_a_password_and_the_old_one_stops_working(tmp_path: Path) -> None:
    team = _team(tmp_path)
    owner = team["owner"]
    done = owner.post(
        "/admin/operators/password", data={"csrf": _csrf(owner), "name": "manager-op", "password": "brand-new-pass-1"}
    )
    assert done.status_code == 303
    assert team["manager"].get("/admin/pairings").status_code == 303  # its session ended
    store = AdminStore(tmp_path / "state" / "admin.json")
    assert store.identify("manager-op", "brand-new-pass-1") == "manager"
    assert store.identify("manager-op", PASSWORDS["manager"]) is None
    short = owner.post(
        "/admin/operators/password", data={"csrf": _csrf(owner), "name": "manager-op", "password": "short"}
    )
    assert short.status_code == 400


def test_an_operator_changes_its_own_password_and_keeps_only_this_session(tmp_path: Path) -> None:
    team = _team(tmp_path)
    mine = team["observer"]
    second = TestClient(mine.app, client=("127.0.0.1", 50090), follow_redirects=False)
    assert (
        second.post("/admin/login", data={"name": "observer-op", "password": PASSWORDS["observer"]}).status_code == 303
    )
    token = _csrf(mine)
    base = {"csrf": token, "current": PASSWORDS["observer"], "password": "another-pass-12", "again": "another-pass-12"}
    assert mine.post("/admin/me", data={**base, "current": "not-it-at-all"}).status_code == 400
    assert mine.post("/admin/me", data={**base, "again": "another-pass-13"}).status_code == 400
    assert mine.post("/admin/me", data={**base, "password": "short", "again": "short"}).status_code == 400
    assert mine.post("/admin/me", data=base).status_code == 303
    assert mine.get("/admin/").status_code == 200  # this one stays
    assert second.get("/admin/").status_code == 303  # the other ends
    store = AdminStore(tmp_path / "state" / "admin.json")
    assert store.identify("observer-op", "another-pass-12") == "observer"
    assert store.identify("observer-op", PASSWORDS["observer"]) is None


def test_guessing_the_current_password_is_slowed_down(tmp_path: Path) -> None:
    mine = _team(tmp_path)["manager"]
    token = _csrf(mine)
    data = {"csrf": token, "current": "wrong-one-1234", "password": "another-pass-12", "again": "another-pass-12"}
    codes = [mine.post("/admin/me", data=data).status_code for _ in range(12)]
    assert 429 in codes and codes[0] == 400


# The file the operators live in.


def _file(tmp_path: Path, data: dict[str, object]) -> Path:
    path = tmp_path / "admin.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_a_file_of_an_older_version_holds_nobody_and_the_next_owner_replaces_it(tmp_path: Path) -> None:
    path = _file(tmp_path, {"schema": 1, "name": "boss", "salt": "01", "hash": "02", "observer": {"name": "watcher"}})
    store = AdminStore(path)
    assert store.locked is None and store.operators() == [] and not store.configured
    code = store.setup_code()
    assert code is not None and json.loads(path.read_text(encoding="utf-8"))["schema"] == 1
    assert store.create(code, "noor", PASSWORD) is None
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["schema"] == 2 and [o["name"] for o in written["operators"]] == ["noor"]
    assert "hash" not in written and "observer" not in written  # nothing of the old one stays


def test_a_newer_file_is_not_read_nor_written(tmp_path: Path) -> None:
    path = _file(tmp_path, {"schema": 3, "operators": [{"name": "x", "role": "owner"}]})
    before = path.read_bytes()
    store = AdminStore(path)
    with pytest.raises(AdminSchemaError):
        store.configured  # noqa: B018
    with pytest.raises(AdminSchemaError):
        store.add("y", "admin", "long-enough-pass")
    assert path.read_bytes() == before


def test_what_a_file_holds_beside_what_is_known_is_kept_when_it_is_written(tmp_path: Path) -> None:
    path = _file(tmp_path, {"schema": 2, "operators": [], "from_a_later_version": {"a": 1}})
    store = AdminStore(path)
    code = store.setup_code()
    assert code is not None and store.create(code, "boss", PASSWORD) is None
    written = json.loads(path.read_text(encoding="utf-8"))
    assert written["from_a_later_version"] == {"a": 1} and [o["name"] for o in written["operators"]] == ["boss"]


@pytest.mark.parametrize(
    "content",
    [
        json.dumps({"schema": 3, "operators": [{"name": "x", "role": "owner"}]}),
        json.dumps({"schema": True, "operators": []}),
        json.dumps({"schema": 0, "operators": []}),
        "{ not json",
        "[1, 2]",
    ],
)
def test_a_file_that_cannot_be_used_leaves_the_bridge_up_and_the_pages_off(tmp_path: Path, content: str) -> None:
    state = tmp_path / "state"
    state.mkdir()
    path = state / "admin.json"
    path.write_text(content, encoding="utf-8")
    client = _client(tmp_path)  # the bridge starts
    assert client.app.state.admin.locked  # type: ignore[attr-defined]
    assert client.get("/healthz").status_code == 200  # and goes on serving
    for url in ("/admin/", "/admin/setup", "/admin/login"):
        assert client.get(url).status_code == 503
    assert client.post("/admin/setup", data={"code": "AAAA-BBBB", "name": "x", "password": PASSWORD}).status_code == 503
    assert path.read_text(encoding="utf-8") == content  # nobody was set up over it, nothing was written


def test_an_unknown_role_or_name_opens_nothing(tmp_path: Path) -> None:
    owner = _admin(_client(tmp_path))
    store = AdminStore(tmp_path / "state" / "admin.json")
    assert store.identify("boss", PASSWORD) == "owner" and store.identify("nobody", PASSWORD) is None
    data = json.loads(store.path.read_text(encoding="utf-8"))
    data["operators"][0]["role"] = "emperor"
    store.path.write_text(json.dumps(data), encoding="utf-8")
    assert store.identify("boss", PASSWORD) is None  # a role this version does not know is no role
    assert owner  # the client is only there to have made the file


# The command line, for an owner who lost the password.


def test_the_command_line_lists_and_resets(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _admin(_client(tmp_path))
    config = tmp_path / "state" / "config.toml"
    assert main(["operator", "list", "--config", str(config)]) == 0
    assert capsys.readouterr().out.split() == ["boss", "owner"]
    monkeypatch.setattr("sys.stdin", io.StringIO("typed-new-password-1\n"))
    assert main(["operator", "reset", "boss", "--config", str(config)]) == 0
    printed = capsys.readouterr()
    assert "typed-new-password-1" not in printed.out + printed.err  # a password is typed, never shown
    store = AdminStore(tmp_path / "state" / "admin.json")
    assert store.identify("boss", "typed-new-password-1") == "owner" and store.identify("boss", PASSWORD) is None
    monkeypatch.setattr("sys.stdin", io.StringIO("typed-new-password-1\n"))
    assert main(["operator", "reset", "nobody", "--config", str(config)]) == 1
    assert "no such operator" in capsys.readouterr().err
    monkeypatch.setattr("sys.stdin", io.StringIO("short\n"))
    assert main(["operator", "reset", "boss", "--config", str(config)]) == 1
    assert "at least 10 characters" in capsys.readouterr().err
    assert store.identify("boss", "typed-new-password-1") == "owner"  # a refused password changes nothing


def test_the_command_line_asks_twice_on_a_terminal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _admin(_client(tmp_path))
    config = tmp_path / "state" / "config.toml"
    monkeypatch.setattr("sys.stdin", type("Tty", (io.StringIO,), {"isatty": lambda self: True})())
    answers = iter(["terminal-password-1", "terminal-password-2", "terminal-password-1", "terminal-password-1"])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    assert main(["operator", "reset", "boss", "--config", str(config)]) == 1  # they differ
    assert "differ" in capsys.readouterr().err
    assert main(["operator", "reset", "boss", "--config", str(config)]) == 0
    assert AdminStore(tmp_path / "state" / "admin.json").identify("boss", "terminal-password-1") == "owner"


def test_the_command_line_says_when_there_is_no_operator_yet(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["operator", "list", "--config", str(tmp_path / "config.toml")]) == 1
    assert "no operator yet" in capsys.readouterr().err


def test_only_the_owner_changes_who_may_reach_the_library_and_the_pages(tmp_path: Path) -> None:
    assert minimum("POST", "/admin/config/access") == "owner" and minimum("GET", "/admin/config/access") == "admin"
    team = _team(tmp_path)
    owner, admin = team["owner"], team["admin"]
    config = owner.app.state.admin_pages.config_path  # type: ignore[attr-defined]
    page = admin.get("/admin/config/access").text  # an administrator reads them
    assert re.search(r'id="f-public"[^>]*disabled', page) and re.search(r'id="f-admin_lan_only"[^>]*disabled', page)
    assert "Only an owner can change these settings." in page and ">Save</button>" not in page
    refused = admin.post("/admin/config/access", data={"csrf": _csrf(admin), "public": "on"})
    assert refused.status_code == 403 and not load(config).public
    page = owner.get("/admin/config/access").text  # the owner does
    assert not re.search(r'id="f-public"[^>]*disabled', page)
    saved = owner.post("/admin/config/access", data={"csrf": _csrf(owner), "public": "on"})
    assert saved.status_code == 303 and load(config).public and not load(config).admin_lan_only


def test_new_passwords_are_argon2id_and_an_scrypt_entry_is_replaced_at_sign_in(tmp_path: Path) -> None:
    from lantern_bridge.admin.auth import _SCRYPT, _hash

    salt = b"\x02" * 16
    old = {
        "name": "boss",
        "role": "owner",
        "salt": salt.hex(),
        "hash": _hash(PASSWORD, salt, **_SCRYPT),
        "scrypt": _SCRYPT,
        "created": 1.0,
        "future_key": "kept",
    }
    path = _file(tmp_path, {"schema": 2, "operators": [old]})
    store = AdminStore(path)
    assert store.identify("boss", "not-the-password") is None
    assert "kdf" not in json.loads(path.read_text(encoding="utf-8"))["operators"][0]  # a wrong password changes nothing
    assert store.identify("boss", PASSWORD) == "owner"
    entry = json.loads(path.read_text(encoding="utf-8"))["operators"][0]
    assert entry["kdf"] == "argon2id" and entry["hash"].startswith("$argon2id$")
    assert "salt" not in entry and "scrypt" not in entry and entry["future_key"] == "kept"
    assert PASSWORD not in path.read_text(encoding="utf-8")
    assert AdminStore(path).identify("boss", PASSWORD) == "owner" and store.identify("ghost", PASSWORD) is None


def test_an_entry_of_a_kdf_this_version_does_not_know_opens_nothing(tmp_path: Path) -> None:
    path = _file(tmp_path, {"schema": 2, "operators": [{"name": "x", "role": "owner", "kdf": "future", "hash": "h"}]})
    before = path.read_bytes()
    assert AdminStore(path).identify("x", PASSWORD) is None
    assert path.read_bytes() == before


def test_a_password_change_leaves_an_argon2id_entry_without_scrypt_keys(tmp_path: Path) -> None:
    path = _file(tmp_path, {"schema": 2, "operators": []})
    store = AdminStore(path)
    assert store.create(store.setup_code() or "", "boss", PASSWORD) is None
    assert store.add("amy", "manager", PASSWORD) is None
    assert store.set_password("amy", "another-pass-456", None) is None
    entry = next(e for e in json.loads(path.read_text(encoding="utf-8"))["operators"] if e["name"] == "amy")
    assert entry["kdf"] == "argon2id" and "salt" not in entry
    assert store.identify("amy", "another-pass-456") == "manager" and store.identify("amy", PASSWORD) is None
