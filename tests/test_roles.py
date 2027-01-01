"""The accounts that run the bridge and their four roles: what each may open, how the owner gives them, and the
file they live in."""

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
from lantern_bridge.admin.auth import ROLES
from lantern_bridge.admin.permissions import may, minimum
from lantern_bridge.config import load
from test_admin import PASSWORD, _admin, _client, _colleague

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
    ("POST", "/admin/start/address"): "admin",
    ("POST", "/admin/start/backup"): "owner",
    ("POST", "/admin/start/services"): "admin",
    ("GET", "/admin/roles"): "owner",
    ("POST", "/admin/roles"): "owner",
    ("POST", "/admin/accounts/lea/roles"): "owner",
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
    """The owner, and one signed-in account of each other role."""
    owner = _admin(_client(tmp_path, sources=True))
    team = {"owner": owner}
    for number, (role, password) in enumerate(PASSWORDS.items(), start=1):
        _colleague(owner, f"{role}-op", role, password)
        other = TestClient(owner.app, client=("127.0.0.1", 50000 + number), follow_redirects=False)
        assert other.post("/admin/login", data={"name": f"{role}-op", "password": password}).status_code == 303
        team[role] = other
    return team


def _give(owner: TestClient, name: str, *roles: str) -> Any:
    return owner.post(f"/admin/accounts/{name}/roles", data={"csrf": _csrf(owner), **{f"role.{r}": "1" for r in roles}})


def _opens(app: Any, name: str, password: str) -> bool:
    checked: bool = app.state.people.check(app.state.accounts.user(name), password)
    return checked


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
    assert not managers & {"config", "sources", "roles", "logs", "diagnostic", "sessions"}
    assert "config" in menu("admin") and "roles" not in menu("admin")
    assert "roles" in menu("owner") and "operators" not in menu("owner")


def test_the_tabs_of_an_entry_are_those_the_role_may_open(tmp_path: Path) -> None:
    team = _team(tmp_path)
    page = team["admin"].get("/admin/config").text
    assert 'href="/admin/sessions"' in page and 'href="/admin/roles"' not in page
    assert "/admin/sessions" in team["admin"].get("/admin/config/access").text.split('class="tabs"', 1)[1]
    assert 'href="/admin/roles"' in team["owner"].get("/admin/config").text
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


def test_the_owner_gives_a_role_on_the_page_of_an_account(tmp_path: Path) -> None:
    owner = _admin(_client(tmp_path))
    app: Any = owner.app
    app.state.accounts.create_user("lea", ["library"])
    page = owner.get("/admin/accounts/lea/access").text
    assert 'id="roles"' in page and 'name="role.admin"' in page and "Save the roles" in page
    assert _give(owner, "lea", "root").status_code == 409  # a role nobody made
    assert _give(owner, "nobody", "admin").status_code == 404
    assert app.state.people.roles_of(app.state.accounts.user("lea")) == ()
    done = _give(owner, "lea", "manager")
    assert done.status_code == 303 and done.headers["location"].endswith("/accounts/lea/access?m=roles_changed#roles")
    assert app.state.people.roles_of(app.state.accounts.user("lea")) == ("manager",)
    assert app.state.accounts.user("lea").scopes == ("library",)  # a role gives no right of a console
    page = owner.get("/admin/accounts/lea/access").text
    assert re.search(r'name="role.manager" value="1" checked', page) and "cannot sign in yet" in page
    events = [e for e in app.state.runtime.history.events() if e.kind == "roles_changed"]
    assert [(e.subject, e.detail, e.actor) for e in events if e.subject == "lea"] == [("lea", "manager", "boss")]
    assert "lea" in owner.get("/admin/roles").text  # the page of the roles says who holds each


def test_a_role_is_not_for_a_child_nor_for_an_account_somebody_looks_after(tmp_path: Path) -> None:
    owner = _admin(_client(tmp_path))
    app: Any = owner.app
    from lantern.models import RatingCap

    app.state.accounts.create_user("tom", ["library"])
    app.state.accounts.update_user("tom", rating_cap=RatingCap(age=7))
    refused = _give(owner, "tom", "observer")
    assert refused.status_code == 409 and "gets no role" in refused.text
    assert app.state.people.roles_of(app.state.accounts.user("tom")) == ()
    page = owner.get("/admin/accounts/tom/access").text
    assert "gets no role" in page and "Save the roles" not in page


def test_roles_that_open_more_end_the_sessions_and_less_counts_at_once(tmp_path: Path) -> None:
    team = _team(tmp_path)
    assert team["manager"].get("/admin/sources").status_code == 403
    owner = team["owner"]
    assert _give(owner, "manager-op", "admin").status_code == 303
    assert team["manager"].get("/admin/sources").status_code == 303  # it signs in again to hold more
    again = TestClient(owner.app, client=("127.0.0.1", 50060), follow_redirects=False)
    assert again.post("/admin/login", data={"name": "manager-op", "password": PASSWORDS["manager"]}).status_code == 303
    assert again.get("/admin/sources").status_code == 200
    assert _give(owner, "manager-op", "observer").status_code == 303
    assert again.get("/admin/sources").status_code == 403 and again.get("/admin/").status_code == 200  # at once
    assert _give(owner, "manager-op", "observer", "manager").status_code == 303  # two roles add up
    assert again.get("/admin/").status_code == 303


def test_the_last_owner_keeps_the_role(tmp_path: Path) -> None:
    owner = _admin(_client(tmp_path))
    app: Any = owner.app
    refused = _give(owner, "boss", "admin")
    assert refused.status_code == 409 and "only owner who can sign in" in refused.text
    assert _give(owner, "boss").status_code == 409
    token = _csrf(owner)
    assert owner.post("/admin/accounts/boss/state", data={"csrf": token, "state": "frozen"}).status_code in (400, 409)
    assert owner.post("/admin/accounts/boss/delete", data={"csrf": token, "confirm": "boss"}).status_code in (400, 409)
    assert app.state.accounts.user("boss").state == "active"
    app.state.accounts.create_user("second", [])
    assert _give(owner, "second", "owner").status_code == 303
    assert _give(owner, "boss", "admin").status_code == 409  # an owner who cannot sign in yet does not count
    assert app.state.people.set_password(app.state.accounts.user("second"), "second-pass-12", None) is None
    assert _give(owner, "boss", "admin").status_code == 303
    assert owner.get("/admin/roles").status_code == 403  # no longer an owner, at once
    assert app.state.people.roles_of(app.state.accounts.user("boss")) == ("admin",)


def test_taking_every_role_away_closes_the_administration_and_keeps_the_account(tmp_path: Path) -> None:
    team = _team(tmp_path)
    owner = team["owner"]
    assert team["admin"].get("/admin/sources").status_code == 200
    assert _give(owner, "admin-op").status_code == 303
    assert team["admin"].get("/admin/sources").status_code == 303  # to the sign-in
    fresh = TestClient(owner.app, client=("127.0.0.1", 50077), follow_redirects=False)
    refused = fresh.post("/admin/login", data={"name": "admin-op", "password": PASSWORDS["admin"]})
    assert refused.status_code == 403 and "opens no page of the administration" in refused.text
    assert "lb_signed" not in refused.headers.get("set-cookie", "")
    assert _opens(owner.app, "admin-op", PASSWORDS["admin"])  # its own pages still know it


def test_nobody_gives_what_they_do_not_hold_nor_touches_somebody_stronger(tmp_path: Path) -> None:
    team = _team(tmp_path)
    owner = team["owner"]
    made = owner.post(
        "/admin/roles",
        data={
            "csrf": _csrf(owner, "/admin/roles"),
            "name": "Delegate",
            "perm.roles.manage": "1",
            "perm.accounts.manage": "1",
        },
    )
    assert made.status_code == 303, made.text[:300]
    _colleague(owner, "delegate", "Delegate")
    delegate = TestClient(owner.app, client=("127.0.0.1", 50070), follow_redirects=False)
    assert delegate.post("/admin/login", data={"name": "delegate", "password": PASSWORD}).status_code == 303
    state: Any = owner.app.state  # type: ignore[attr-defined]
    state.accounts.create_user("lea", ["library"])
    for role in ("owner", "admin", "manager", "observer"):  # each opens something the delegate does not hold
        assert _give(delegate, "lea", role).status_code == 403, role
    assert _give(delegate, "lea", "Delegate").status_code == 303
    assert _give(delegate, "admin-op", "Delegate").status_code == 403  # stronger than who asks
    assert _give(delegate, "admin-op").status_code == 403
    assert state.people.roles_of(state.accounts.user("admin-op")) == ("admin",)
    page = delegate.get("/admin/accounts/admin-op/access").text
    assert "Save the roles" not in page and "more than your own roles" in page
    word = {"do": "password", "password": "brand-new-pass-1", "again": "brand-new-pass-1"}
    refused = delegate.post("/admin/accounts/admin-op/roles", data={"csrf": _csrf(delegate), **word})
    assert refused.status_code == 403 and _opens(owner.app, "admin-op", PASSWORDS["admin"])


def test_who_manages_the_roles_sets_a_password_and_the_old_one_stops_working(tmp_path: Path) -> None:
    team = _team(tmp_path)
    owner = team["owner"]
    word = {"do": "password", "password": "brand-new-pass-1", "again": "brand-new-pass-1"}
    done = owner.post("/admin/accounts/manager-op/roles", data={"csrf": _csrf(owner), **word})
    assert done.status_code == 303 and done.headers["location"].endswith("?m=password_set#roles")
    assert team["manager"].get("/admin/pairings").status_code == 303  # its session ended
    assert _opens(owner.app, "manager-op", "brand-new-pass-1") and not _opens(
        owner.app, "manager-op", PASSWORDS["manager"]
    )
    for wrong in ({"password": "short", "again": "short"}, {"again": "another-pass-99"}):
        refused = owner.post("/admin/accounts/manager-op/roles", data={"csrf": _csrf(owner), **word, **wrong})
        assert refused.status_code == 400
    state: Any = owner.app.state  # type: ignore[attr-defined]
    state.accounts.create_user("lea", ["library"])  # a player's password is theirs alone: a link, never a word of ours
    refused = owner.post("/admin/accounts/lea/roles", data={"csrf": _csrf(owner), **word})
    assert refused.status_code == 400 and not _opens(owner.app, "lea", "brand-new-pass-1")
    assert _opens(owner.app, "manager-op", "brand-new-pass-1")


def test_somebody_changes_their_own_password_and_keeps_only_this_session(tmp_path: Path) -> None:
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
    assert _opens(mine.app, "observer-op", "another-pass-12") and not _opens(
        mine.app, "observer-op", PASSWORDS["observer"]
    )


def test_guessing_the_current_password_is_slowed_down(tmp_path: Path) -> None:
    mine = _team(tmp_path)["manager"]
    token = _csrf(mine)
    data = {"csrf": token, "current": "wrong-one-1234", "password": "another-pass-12", "again": "another-pass-12"}
    codes = [mine.post("/admin/me", data=data).status_code for _ in range(12)]
    assert 429 in codes and codes[0] == 400


# The file the roles live in.


@pytest.mark.parametrize(
    "content",
    [
        json.dumps({"schema": 2, "people": [{"name": "x", "created": "c", "roles": ["owner"]}]}),
        json.dumps({"schema": True, "people": []}),
        json.dumps({"schema": 0, "people": []}),
        "{ not json",
        "[1, 2]",
    ],
)
def test_a_file_that_cannot_be_used_leaves_the_bridge_up_and_the_pages_off(tmp_path: Path, content: str) -> None:
    state = tmp_path / "state"
    state.mkdir()
    path = state / "people.json"
    path.write_text(content, encoding="utf-8")
    client = _client(tmp_path)  # the bridge starts
    assert client.app.state.admin.locked  # type: ignore[attr-defined]
    assert client.get("/healthz").status_code == 200  # and goes on serving
    for url in ("/admin/", "/admin/setup", "/admin/login"):
        assert client.get(url).status_code == 503
    assert client.post("/admin/setup", data={"code": "AAAA-BBBB", "name": "x", "password": PASSWORD}).status_code == 503
    assert path.read_text(encoding="utf-8") == content  # nobody was set up over it, nothing was written


def test_what_a_file_holds_beside_what_is_known_is_kept_when_it_is_written(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (state / "people.json").write_text(json.dumps({"schema": 1, "people": [], "from_a_later_version": {"a": 1}}))
    owner = _admin(_client(tmp_path))
    written = json.loads((state / "people.json").read_text(encoding="utf-8"))
    assert written["from_a_later_version"] == {"a": 1} and [o["name"] for o in written["people"]] == ["boss"]
    assert owner.get("/admin/").status_code == 200


def test_a_role_nobody_knows_opens_nothing(tmp_path: Path) -> None:
    owner = _admin(_client(tmp_path))
    path = tmp_path / "state" / "people.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["people"][0]["roles"] = ["emperor"]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert owner.get("/admin/").status_code == 303  # a role this version does not know is no role
    fresh = TestClient(owner.app, client=("127.0.0.1", 50072), follow_redirects=False)
    assert fresh.post("/admin/login", data={"name": "boss", "password": PASSWORD}).status_code == 403
    assert fresh.get("/admin/setup").status_code == 200  # nobody owns the bridge: the setup code is the way back


# The command line, for an owner who lost the password.


def test_the_command_line_lists_and_sets_a_password(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _admin(_client(tmp_path))
    config = tmp_path / "state" / "config.toml"
    assert main(["account", "list", "--config", str(config)]) == 0
    assert capsys.readouterr().out.split("\t")[0::5][:1] == ["boss"]
    assert main(["account", "role", "boss", "--config", str(config)]) == 0
    assert capsys.readouterr().out.split() == ["owner"]
    monkeypatch.setattr("sys.stdin", io.StringIO("typed-new-password-1\n"))
    assert main(["account", "password", "boss", "--config", str(config)]) == 0
    printed = capsys.readouterr()
    assert "typed-new-password-1" not in printed.out + printed.err  # a password is typed, never shown
    assert _opens(client.app, "boss", "typed-new-password-1") and not _opens(client.app, "boss", PASSWORD)
    assert client.get("/admin/").status_code == 303  # the sessions of the bridge that runs end too
    monkeypatch.setattr("sys.stdin", io.StringIO("typed-new-password-1\n"))
    assert main(["account", "password", "nobody", "--config", str(config)]) == 1
    assert "No such account" in capsys.readouterr().err
    monkeypatch.setattr("sys.stdin", io.StringIO("short\n"))
    assert main(["account", "password", "boss", "--config", str(config)]) == 1
    assert "at least 10 characters" in capsys.readouterr().err
    assert _opens(client.app, "boss", "typed-new-password-1")  # a refused password changes nothing


def test_the_command_line_asks_twice_on_a_terminal(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _admin(_client(tmp_path))
    config = tmp_path / "state" / "config.toml"
    monkeypatch.setattr("sys.stdin", type("Tty", (io.StringIO,), {"isatty": lambda self: True})())
    answers = iter(["terminal-password-1", "terminal-password-2", "terminal-password-1", "terminal-password-1"])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    assert main(["account", "password", "boss", "--config", str(config)]) == 1  # they differ
    assert "differ" in capsys.readouterr().err
    assert main(["account", "password", "boss", "--config", str(config)]) == 0
    assert _opens(client.app, "boss", "terminal-password-1")


def test_the_command_line_gives_a_role_and_keeps_an_owner(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    client = _admin(_client(tmp_path))
    app: Any = client.app
    config = str(tmp_path / "state" / "config.toml")
    assert main(["account", "role", "boss", "--none", "--config", config]) == 1
    assert "only owner who can sign in" in capsys.readouterr().err
    assert main(["account", "role", "boss", "admin", "--config", config]) == 1
    capsys.readouterr()
    assert main(["account", "create", "noor", "--config", config]) == 0
    assert main(["account", "role", "noor", "emperor", "--config", config]) == 1
    assert "Choose a role" in capsys.readouterr().err
    assert main(["account", "role", "noor", "owner", "--config", config]) == 0
    assert "no password yet" in capsys.readouterr().out
    assert app.state.people.roles_of(app.state.accounts.user("noor")) == ("owner",)
    assert main(["account", "list", "--json", "--config", config]) == 0
    listed = {a["name"]: a["roles"] for a in json.loads(capsys.readouterr().out)["accounts"]}
    assert listed == {"boss": ["owner"], "noor": ["owner"]}
    events = [e for e in app.state.runtime.history.events() if e.kind == "roles_changed"]
    assert [(e.detail, e.actor) for e in events if e.subject == "noor"] == [("owner", "(command line)")]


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
