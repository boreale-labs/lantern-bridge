# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The accounts' own pages: who gets in, what they see, what they may do, and what stays closed to them."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor, wait
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from lantern import signatures as sig
from lantern.models import RatingCap
from lantern.server.accounts import Device, utc
from lantern.uid import new_uid

from lantern_bridge.account.pages import RIGHTS
from lantern_bridge.admin import i18n, presets, signin
from lantern_bridge.app import make_app
from lantern_bridge.config import AccountPages, Config, ConfigError, FolderSource, load, parse_sign_in, parse_text
from lantern_bridge.runtime import SourceState
from test_admin import PASSWORD, _colleague, _csrf
from test_signin import OIDC, Provider

HERE = "https://bridge.example.org"
WORD = "a long enough word"
TEMPLATES = Path(str(resources.files("lantern_bridge.account") / "templates"))


def _bridge(tmp_path: Path, **settings: Any) -> Any:
    games = tmp_path / "games"
    games.mkdir(exist_ok=True)
    (games / "Moss Garden [0100ABCD00020000][v0].nsp").write_bytes(b"moss" * 100)
    settings.setdefault("sources", [FolderSource("games", games)])
    config = Config(uid=new_uid(), name="Test shelf", atlas=False, update_check=False, **settings)
    app = make_app(config, tmp_path / "state", run=False)
    accounts = app.state.accounts
    accounts.create_user("lea", presets.PRESETS["full"])
    accounts.create_user("zoe", presets.PRESETS["guest"])
    return app


def _browser(app: Any, base: str = HERE, host: str = "203.0.113.9") -> TestClient:
    """A browser far from the server's network, over HTTPS."""
    return TestClient(app, base_url=base, client=(host, 50000), follow_redirects=False)


def _link(app: Any, name: str = "lea") -> str:
    return str(app.state.people.make_link(app.state.accounts.user(name)))


def _signed(app: Any, name: str = "lea", host: str = "203.0.113.9") -> TestClient:
    browser = _browser(app, host=host)
    done = browser.post("/account/first", data={"code": _link(app, name), "password": WORD, "again": WORD})
    assert done.status_code == 200 and "lb_signed=" in done.headers["set-cookie"], done.text
    return browser


def _operator(app: Any, name: str = "boss") -> TestClient:
    client = _browser(app, "http://bridge.lan", "192.168.1.9")
    code = app.state.admin.setup_code()
    client.post("/admin/setup", data={"code": code, "name": name, "password": PASSWORD})
    assert client.post("/admin/login", data={"name": name, "password": PASSWORD}).status_code == 303
    return client


def _ask(client: TestClient, scopes: tuple[str, ...] = ("library", "saves"), key: bytes | None = None) -> Any:
    return client.app.state.admin_pages.lantern.desk.start("Kitchen Switch", scopes, key)  # type: ignore[attr-defined]


def _post(client: TestClient, path: str, page: str = "/account/me", **fields: str) -> Any:
    return client.post(path, data={"csrf": _csrf(client.get(page).text), **fields})


def _pair(app: Any, user: str, name: str, scopes: tuple[str, ...]) -> str:
    """A device of this account, paired as an operator approves it; its token."""
    desk = app.state.admin_pages.lantern.desk
    entry = desk.start(name, scopes, None)
    desk.approve(entry, user)
    return str(entry.token)


def _console(app: Any, token: str) -> TestClient:
    return TestClient(
        app, base_url="https://testserver", client=("203.0.113.50", 1), headers={"authorization": f"Bearer {token}"}
    )


def _lines(app: Any, name: str = "lea") -> Any:
    return app.state.runtime.diary.lines(name, app.state.accounts.user(name).created)


# -- getting in -----------------------------------------------------------------


def test_the_operator_gives_a_link_which_opens_the_account_once(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    page = boss.get("/admin/accounts/lea/access")
    assert "no access" in page.text
    made = boss.post("/admin/accounts/lea/access", data={"csrf": _csrf(page.text), "do": "link"})
    assert made.status_code == 200 and "You are not on an https address" in made.text
    code = re.search(r"<code>((?:[0-9A-Z]{4}-){5}[0-9A-Z]{4})</code>", made.text)
    assert code and code.group(1) not in boss.get("/admin/accounts/lea/access").text  # shown once
    browser = _browser(app)
    first = browser.get("/account/first")
    assert first.status_code == 200 and "data-from-hash" in first.text
    fields = {"code": code.group(1), "password": WORD, "again": WORD}
    assert browser.post("/account/first", data={**fields, "again": "other"}).status_code == 400
    assert browser.post("/account/first", data=fields).status_code == 200
    home = browser.get("/account")
    assert home.status_code == 200 and "lea" in home.text and RIGHTS["saves"] in browser.get("/account/me").text
    assert _browser(app).post("/account/first", data=fields).status_code == 400
    assert "password set" in boss.get("/admin/accounts/lea/access").text
    kinds = [(e.kind, e.subject, e.detail) for e in app.state.runtime.history.events()]
    assert ("account_changed", "lea", "own pages: first-access link") in kinds


def test_on_https_the_operator_gets_the_whole_link_with_its_code_after_the_hash(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    boss.base_url = httpx.URL("https://bridge.lan")
    csrf = _csrf(boss.get("/admin/accounts/lea").text)
    made = boss.post("/admin/accounts/lea/access", data={"csrf": csrf, "do": "link"})
    assert re.search(r"<code>https://bridge\.lan/account/first#[0-9A-Z-]{29}</code>", made.text), made.text


def test_signing_in_and_out(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _signed(app)
    browser = _browser(app)
    assert browser.get("/account").headers["location"] == "/account/login"
    wrong = browser.post("/account/login", data={"name": "lea", "password": "not the word"})
    unknown = browser.post("/account/login", data={"name": "nobody", "password": WORD})
    without = browser.post("/account/login", data={"name": "zoe", "password": WORD})
    assert [r.status_code for r in (wrong, unknown, without)] == [401] * 3
    assert all("Wrong name or password." in r.text for r in (wrong, unknown, without))
    signed = browser.post("/account/login", data={"name": "lea", "password": WORD})
    cookie = signed.headers["set-cookie"].lower()
    assert all(x in cookie for x in ("httponly", "samesite=strict", "secure", "path=/account"))
    assert browser.get("/account").status_code == 200
    old = browser.cookies["lb_signed"]
    assert _post(browser, "/account/logout").headers["location"] == "/account/login?out=1"
    browser.cookies.set("lb_signed", old, domain="bridge.example.org", path="/account")
    assert browser.get("/account").status_code == 303  # the session is over, not only its cookie


@pytest.mark.parametrize("path", ["/account", "/account/login", "/account/first", "/account/pair?code=ABCDEFGH"])
def test_nothing_is_asked_over_plain_http(tmp_path: Path, path: str) -> None:
    app = _bridge(tmp_path)
    code = _link(app)
    far = _browser(app, "http://bridge.example.org", "192.168.1.9")
    page = far.get(path)
    assert page.status_code == 403 and "not encrypted" in page.text and 'type="password"' not in page.text
    assert far.post("/account/first", data={"code": code, "password": WORD, "again": WORD}).status_code == 403
    assert far.post("/account/login", data={"name": "lea", "password": WORD}).status_code == 403
    # a proxy on the machine that the settings do not trust: the address is loopback, the name is not
    assert _browser(app, "http://bridge.example.org", "127.0.0.1").get("/account/login").status_code == 403
    assert _browser(app, "http://127.0.0.1:8080", "127.0.0.1").get("/account/login").status_code == 200


def test_a_trusted_proxy_says_it_is_https(tmp_path: Path) -> None:
    app = _bridge(tmp_path, trusted_proxies=["10.0.0.5"])
    proxied = _browser(app, "http://bridge.example.org", "10.0.0.5")
    assert proxied.get("/account/login").status_code == 403
    assert proxied.get("/account/login", headers={"x-forwarded-proto": "https"}).status_code == 200


def test_wrong_passwords_shut_the_door_per_address_and_per_name(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _signed(app)
    browser = _browser(app, host="2001:db8::1")
    codes = [browser.post("/account/login", data={"name": f"n{n}", "password": "x"}).status_code for n in range(11)]
    assert codes == [401] * 10 + [429]
    good = {"name": "lea", "password": WORD}
    assert _browser(app, host="2001:db8::ffff").post("/account/login", data=good).status_code == 429  # the same /64
    assert _browser(app, host="2001:db8:1::1").post("/account/login", data=good).status_code == 200
    assert "signin_blocked" in [e.kind for e in app.state.runtime.history.events()]
    space = app.state.admin_pages.space
    for _ in range(30):
        space.names.record("lea")
    assert _browser(app, host="198.51.100.7").post("/account/login", data=good).status_code == 429


def test_first_access_codes_cannot_be_guessed_without_end(tmp_path: Path) -> None:
    browser = _browser(_bridge(tmp_path))
    tries = [browser.post("/account/first", data={"code": f"{n}" * 24}).status_code for n in range(11)]
    assert tries == [400] * 10 + [429]


def test_a_form_of_another_site_or_without_its_token_does_nothing(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser = _signed(app)
    away = {"sec-fetch-site": "cross-site"}
    for path in ("/account/login", "/account/first", "/account/lang", "/account/theme"):
        assert browser.post(path, data={"name": "lea", "password": WORD}, headers=away).status_code == 403, path
    device = app.state.accounts.issue("lea", "Switch", ("library",))[1]
    for path in (
        "/account/logout",
        "/account/pair",
        "/account/activity/erase",
        "/account/security/password",
        "/account/security/others",
        f"/account/devices/{device.id}/rename",
        f"/account/devices/{device.id}/signout",
    ):
        assert browser.post(path, data={"csrf": "x"}).status_code == 403, path
        assert _browser(app).post(path, data={"csrf": "x"}).headers["location"] == "/account/login", path
    assert app.state.accounts.devices("lea")


# -- apart from the administration ------------------------------------------------


def test_one_session_opens_the_administration_and_the_accounts_own_pages(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    assert boss.cookies.get("lb_signed") and boss.cookies.get("lb_session") is None
    boss.base_url = httpx.URL("https://bridge.lan")
    mine = boss.get("/account")  # the same browser: no second sign-in
    assert mine.status_code == 200 and "boss" in mine.text and 'href="/admin/"' in mine.text
    assert 'href="/account"' in boss.get("/admin/").text  # and the way back
    assert boss.get("/admin/me").headers["location"] == "/account/me"  # one account, one page about it
    assert boss.get("/admin/me?m=passkey_added").headers["location"] == "/account/security?m=passkey_added"
    assert "Change my password" not in boss.get("/admin/me/alerts").text
    assert _post(boss, "/admin/logout", "/admin/me/alerts").status_code == 303
    assert boss.get("/admin/").headers["location"] == "/admin/login"
    assert boss.get("/account").headers["location"] == "/account/login"
    assert boss.post("/account/login", data={"name": "boss", "password": PASSWORD}).status_code == 200
    assert boss.get("/admin/").status_code == 200  # signed in on its own pages, it runs the bridge too


def test_an_account_with_no_right_is_told_so_and_who_can_give_one_is_offered_to(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    boss.base_url = httpx.URL("https://bridge.lan")
    mine = boss.get("/account/me").text
    assert "This account has no rights yet." in mine and 'href="/admin/accounts/boss/access"' in mine
    messages = boss.get("/account/messages").text
    assert 'href="/admin/messages#rights"' in messages and "ask the person who runs" not in messages
    assert boss.get("/admin/accounts/boss/access").status_code == 200

    app.state.accounts.create_user("nil", ())
    other = _signed(app, "nil", "192.168.1.8")
    theirs = other.get("/account/me").text
    assert "This account has no rights yet." in theirs and "/admin/accounts/nil/access" not in theirs
    messages = other.get("/account/messages").text
    assert "ask the person who runs the server" in messages and "/admin/messages#rights" not in messages


def test_an_account_with_no_role_opens_no_page_of_the_administration(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _operator(app)
    browser = _signed(app, host="192.168.1.8")
    assert browser.get("/account").status_code == 200 and 'href="/admin/"' not in browser.get("/account").text
    browser.cookies.set("lb_signed", browser.cookies["lb_signed"], domain="bridge.lan", path="/")
    browser.base_url = httpx.URL("https://bridge.lan")
    assert browser.get("/account").status_code == 200
    for path in ("/admin/", "/admin/accounts", "/admin/roles", "/admin/me"):
        reply = browser.get(path)
        assert (reply.status_code, reply.headers.get("location")) == (303, "/admin/login"), (path, reply.status_code)
    assert browser.post("/admin/accounts/lea/roles", data={"csrf": "x", "role.owner": "1"}).status_code in (303, 403)
    refused = browser.post("/admin/login", data={"name": "lea", "password": WORD})
    assert refused.status_code == 403 and "opens no page of the administration" in refused.text
    assert app.state.people.roles_of(app.state.accounts.user("lea")) == ()
    assert browser.get("/account").status_code == 200  # the refusal closed nothing of theirs


def test_a_manager_makes_no_link_for_an_account_that_holds_more(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.accounts.create_user("root", ("library", "admin"))
    boss = _operator(app)
    _colleague(boss, "theo", "manager")
    _colleague(boss, "ines", "observer")
    for name, expected in (("theo", 200), ("ines", 403)):
        client = _browser(app, "http://bridge.lan", "192.168.1.9")
        client.post("/admin/login", data={"name": name, "password": PASSWORD})
        csrf = _csrf(client.get("/admin/").text)
        assert client.post("/admin/accounts/lea/access", data={"csrf": csrf, "do": "link"}).status_code == expected
        assert client.post("/admin/accounts/root/access", data={"csrf": csrf, "do": "link"}).status_code == 403


def test_the_pages_can_be_turned_off_and_stay_off_with_a_newer_file(tmp_path: Path) -> None:
    off = _bridge(tmp_path, account_pages=AccountPages(enabled=False))
    assert _browser(off).get("/account/login").status_code == 404
    boss = _operator(off)
    csrf = _csrf(boss.get("/admin/accounts/lea").text)
    assert boss.post("/admin/accounts/lea/access", data={"csrf": csrf, "do": "link"}).status_code == 409
    other = tmp_path / "other"
    other.mkdir()
    locked = _bridge(other)
    locked.state.people.path.write_text('{"schema": 99}')
    assert _browser(locked).get("/account/login").status_code == 503
    assert _browser(locked).get("/pair").status_code == 200
    assert (
        _browser(locked, "http://bridge.lan", "192.168.1.9").get("/admin/login").status_code == 503
    )  # the roles are there


def test_the_settings_are_read_checked_and_written_back(tmp_path: Path) -> None:
    text = Config(uid=new_uid()).to_toml()
    assert parse_text(text).account_pages == AccountPages(True, 30)
    kept = parse_text(text.replace("[account_pages]", "[account_pages]\nlater = 1"))
    assert "later = 1" in kept.to_toml()
    for bad in ("activity_days = 91", "activity_days = -1", "activity_days = true", 'activity_days = "7"'):
        with pytest.raises(ConfigError, match="activity_days"):
            parse_text(text.replace("activity_days = 30", bad))
    with pytest.raises(ConfigError, match="enabled"):
        parse_text(text.replace("[account_pages]\nenabled = true", '[account_pages]\nenabled = "yes"'))
    app = _bridge(tmp_path)
    boss = _operator(app)
    page = boss.get("/admin/config/access").text
    assert 'name="activity_days"' in page
    fields = {"csrf": _csrf(page), "name": "Test shelf", "account_pages": "on", "activity_days": "7"}
    assert boss.post("/admin/config/access", data=fields).status_code == 303
    assert load(tmp_path / "state" / "config.toml").account_pages == AccountPages(True, 7)


# -- the devices --------------------------------------------------------------------


def test_a_person_renames_and_signs_out_their_own_devices_only(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    accounts = app.state.accounts
    mine, theirs = accounts.issue("lea", "Switch", ("library",))[1], accounts.issue("zoe", "Hers", ("library",))[1]
    browser = _signed(app)
    home = browser.get("/account").text
    assert "Switch" in home and "Hers" not in home
    assert _post(browser, f"/account/devices/{mine.id}/rename", name=" Living  room ").status_code == 303
    assert accounts.devices("lea")[0].device == "Living room"
    assert _post(browser, f"/account/devices/{mine.id}/rename", name=" ").status_code == 400
    for what in ("rename", "signout"):
        assert _post(browser, f"/account/devices/{theirs.id}/{what}", name="x").status_code == 404
    assert accounts.devices("zoe")[0].device == "Hers"
    assert _post(browser, f"/account/devices/{mine.id}/signout").status_code == 303
    assert accounts.devices("lea") == []
    assert ("revoked", "lea") in [(e.kind, e.actor) for e in app.state.runtime.history.events()]


def test_a_suspended_device_is_not_removed_nor_paired_again_by_its_person(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    accounts = app.state.accounts
    key = sig.DeviceKey(bytes([1] * 32)).public
    device = accounts.issue("lea", "Switch", ("library",), key=key)[1]
    accounts.update_device(device.id, suspended=True)
    browser = _signed(app)
    assert _post(browser, f"/account/devices/{device.id}/signout").status_code == 403
    entry = _ask(browser, key=key)
    page = f"/account/pair?code={entry.code}"
    assert (
        _post(
            browser, "/account/pair", page, code=entry.code, decision="approve", **{"scope.library": "on"}
        ).status_code
        == 403
    )
    assert entry.state == "pending" and len(accounts.devices("lea")) == 1


# -- approving a device ----------------------------------------------------------------


def test_the_qr_code_leads_through_the_sign_in_to_the_approval(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    assert "Sign in with my account" not in _browser(app).get("/pair").text  # nobody could
    _signed(app)
    browser = _browser(app)
    entry = _ask(browser)
    public = browser.get(f"/pair?code={entry.code}")
    way = re.search(r'<a class="go" href="(/account/pair\?code=[^"]+)"', public.text)
    assert way and "/admin/pair" not in public.text  # the administration does not answer this address
    assert browser.get(way.group(1)).headers["location"] == "/account/login"
    assert "Sign in to approve the device" in browser.get("/account/login").text
    signed = browser.post("/account/login", data={"name": "lea", "password": WORD})
    assert way.group(1) in signed.text
    page = browser.get(way.group(1)).text
    assert "Kitchen Switch" in page and entry.code in page
    done = browser.post(
        "/account/pair",
        data={"csrf": _csrf(page), "code": entry.code, "decision": "approve", "scope.library": "on"},
    )
    assert done.headers["location"].startswith("/account/pair?m=paired&after=pr_")
    assert 'data-state="approved"' in browser.get(done.headers["location"]).text
    device = app.state.accounts.devices("lea")[0]
    assert (device.device, device.scopes) == ("Kitchen Switch", ("library",))  # saves was not ticked
    near = _browser(app, "https://bridge.lan", "192.168.1.9").get(f"/pair?code={_ask(browser).code}").text
    assert "/account/pair?code=" in near and "/admin/pair?code=" in near
    assert "/account/pair" not in _browser(app, "http://bridge.lan", "192.168.1.9").get("/pair").text


def test_nobody_gives_more_than_their_account_has_nor_the_administration(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.accounts.create_user("root", ("library", "admin"))
    for name, expected in (("zoe", ("library",)), ("root", ("library",))):
        browser = _signed(app, name)
        entry = _ask(browser, ("library", "saves", "admin"))
        page = f"/account/pair?code={entry.code}"
        assert "scope.library" in browser.get(page).text and "scope.admin" not in browser.get(page).text
        ticked = {f"scope.{s}": "on" for s in ("library", "saves", "admin")}
        _post(browser, "/account/pair", page, code=entry.code, decision="approve", **ticked)
        assert entry.granted == expected and entry.user == name
        nothing = _ask(browser, ("admin",))
        page = f"/account/pair?code={nothing.code}"
        assert 'value="approve"' not in browser.get(page).text
        assert _post(browser, "/account/pair", page, code=nothing.code, decision="approve").status_code == 400


def test_refusing_a_frozen_account_and_codes_that_name_nothing(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser = _signed(app)
    refused = _ask(browser)
    assert _post(browser, "/account/pair", code=refused.code, decision="refuse").status_code == 303
    assert refused.state == "refused"
    app.state.accounts.update_user("lea", state="frozen")
    entry = _ask(browser)
    answer = _post(browser, "/account/pair", code=entry.code, decision="approve", **{"scope.library": "on"})
    assert answer.status_code == 403 and entry.state == "pending" and "frozen" in browser.get("/account").text
    tries = [browser.get("/account/pair?code=ZZZZZZZZ").status_code for _ in range(11)]
    assert tries == [404] * 10 + [429]
    assert browser.get(f"/account/pair?code={entry.code}").status_code == 429


def test_the_same_device_again_keeps_the_limit_an_operator_put_on_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    key = sig.DeviceKey(bytes([2] * 32)).public
    app.state.accounts.issue("lea", "Kids", ("library",), key=key, rating_cap=RatingCap(age=7))
    browser = _signed(app)
    entry = _ask(browser, key=key)
    _post(browser, "/account/pair", code=entry.code, decision="approve", **{"scope.library": "on"})
    assert entry.rating_cap is not None and entry.rating_cap.age == 7


# -- the activity ------------------------------------------------------------------------


def test_the_activity_has_what_the_accounts_devices_did_and_nobody_elses(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.runtime.cycle()
    accounts = app.state.accounts
    token = _pair(app, "lea", "Switch", presets.PRESETS["full"])
    _pair(app, "zoe", "Hers", ("library",))
    console = TestClient(
        app, base_url="https://testserver", client=("203.0.113.50", 1), headers={"authorization": f"Bearer {token}"}
    )
    file = console.get("/api/lantern/v1/apps?platform=switch").json()["items"][0]["file"]
    for part in ("bytes=0-99", "bytes=100-399"):
        assert console.get(file, headers={"range": part}).status_code == 206
    console.get("/api/lantern/v1/titles?platform=switch")
    browser = _signed(app)
    page = browser.get("/account/activity").text
    rows = re.findall(r'<tr><td class="lead">.*?</tr>', page)
    assert len(rows) == 2 and "Moss Garden" in rows[0] and "400\u00a0B" in rows[0] and "Signed in" in rows[1]
    assert "<td>Device paired</td>" in rows[1].replace(' class=""', "")  # what happened, not a dash
    assert "Hers" not in page and "203.0.113.50" not in page
    assert "Moss Garden" not in _signed(app, "zoe", "198.51.100.1").get("/account/activity").text
    boss = _operator(app)
    assert "Moss Garden" not in boss.get("/admin/accounts/lea").text
    # a tighter age limit hides the title from the list too
    accounts.update_user("lea", rating_cap=RatingCap(age=7, unrated="hide"))
    assert "Moss Garden" not in browser.get("/account/activity").text
    accounts.update_user("lea", rating_cap=None)
    assert _post(browser, "/account/activity/erase").status_code == 303
    assert "Nothing yet." in browser.get("/account/activity").text


def test_the_end_of_a_download_does_not_read_every_device(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A game is thousands of pieces: reading thousands of consoles at the end of each one stops the bridge."""
    app = _bridge(tmp_path)
    app.state.runtime.cycle()
    console = _console(app, _pair(app, "lea", "Switch", presets.PRESETS["full"]))
    file = console.get("/api/lantern/v1/apps?platform=switch").json()["items"][0]["file"]
    asked: list[str | None] = []

    def devices(user: str | None = None) -> list[Device]:
        asked.append(user)
        return []

    monkeypatch.setattr(app.state.accounts, "devices", devices)
    assert console.get(file, headers={"range": "bytes=0-99"}).status_code == 206
    assert not asked
    app.state.runtime.diary.flush()
    with contextlib.closing(sqlite3.connect(tmp_path / "state" / "diary.sqlite3")) as db:
        assert db.execute("SELECT sent FROM sent").fetchall() == [(100,)]


def test_a_download_is_kept_with_the_versions_of_the_file(tmp_path: Path) -> None:
    from test_nup import make_nup

    app = _bridge(tmp_path)
    merged = make_nup([(0x0100AAAA00000000, 0, 0), (0x0100AAAA00000800, 1, 0x20000)], name="Sun Garden")
    (tmp_path / "games" / "Sun.nup").write_bytes(merged)  # a game with its update merged in
    app.state.runtime.cycle()
    console = _console(app, _pair(app, "lea", "Switch", presets.PRESETS["full"]))
    began = utc()
    for item in console.get("/api/lantern/v1/apps?platform=switch").json()["items"]:
        assert console.get(item["file"]).status_code == 200
    app.state.runtime.diary.flush()
    with contextlib.closing(sqlite3.connect(tmp_path / "state" / "diary.sqlite3")) as db:
        rows = db.execute("SELECT content, code, part, sent, last FROM sent ORDER BY content").fetchall()
    assert [row[:4] for row in rows] == [
        ("0100AAAA00000000", 0, "base", len(merged)),
        ("0100AAAA00000800", 0x20000, "base", 0),
        ("0100ABCD00020000", 0, "base", 400),
    ]
    assert all(began <= row[4] <= utc() for row in rows)
    assert _post(_signed(app), "/account/activity/erase").status_code == 303
    with contextlib.closing(sqlite3.connect(tmp_path / "state" / "diary.sqlite3")) as db:
        assert db.execute("SELECT COUNT(*) FROM sent").fetchone() == (0,)


def test_a_console_reads_its_account_and_erases_its_activity(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.runtime.cycle()
    lite = _console(app, _pair(app, "lea", "Lite", ("library", "account")))
    old = _console(app, _pair(app, "lea", "Old", ("library",)))  # paired before its app asked for `account`
    _pair(app, "zoe", "Hers", ("library",))
    shake = lite.get("/.well-known/lantern")
    assert shake.json()["features"]["account"] > 0 and shake.json()["limits"]["activity_days"] == 30
    me = lite.get("/api/lantern/v1/account").json()
    assert me["name"] == "lea" and me["totals"]["devices"] == 2 and "account" in me["scopes"]
    assert "scopes" not in old.get("/api/lantern/v1/account").json()
    assert old.get("/api/lantern/v1/account/activity").status_code == 403
    file = lite.get("/api/lantern/v1/apps?platform=switch").json()["items"][0]["file"]
    for _ in range(2):
        assert lite.get(file, headers={"range": "bytes=0-99"}).status_code == 206
    listed = lite.get("/api/lantern/v1/account/activity").json()
    assert [(i["kind"], i["device"], i.get("title_id")) for i in listed["items"]] == [
        ("download", "Lite", "0100ABCD00020000"),
        ("signed_in", "Old", None),
        ("signed_in", "Lite", None),
    ]
    page = _signed(app).get("/account/activity").text
    assert page.count('<tr><td class="lead">') == 3 and "200\u00a0B" in page  # the same list, with the bytes
    assert lite.delete("/api/lantern/v1/account/activity").status_code == 204
    assert lite.get("/api/lantern/v1/account/activity").json()["total"] == 0
    assert "Nothing yet." in _signed(app, host="198.51.100.2").get("/account/activity").text


def test_a_console_signs_itself_out_and_everybody_concerned_sees_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console = _console(app, _pair(app, "lea", "Lite", ("library",)))
    assert console.delete("/api/lantern/v1/account/devices/current").status_code == 204
    assert console.get("/api/lantern/v1/account").status_code == 401 and app.state.accounts.devices("lea") == []
    assert [i.kind for i in _lines(app)] == ["signed_out", "signed_in"]
    assert ("revoked", "lea", "lea") in [(e.kind, e.subject, e.actor) for e in app.state.runtime.history.events()]


def test_each_way_to_sign_a_device_out_is_one_line(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    for name in ("One", "Two"):
        _pair(app, "lea", name, ("library",))
    one, two = sorted(app.state.accounts.devices("lea"), key=lambda d: d.device)
    assert _post(_signed(app), f"/account/devices/{one.id}/signout").status_code == 303
    boss = _operator(app)
    csrf = _csrf(boss.get(f"/admin/devices/{two.id}").text)
    assert boss.post(f"/admin/devices/{two.id}/revoke", data={"csrf": csrf}).status_code == 303
    assert [(i.kind, i.device) for i in _lines(app)][:2] == [("signed_out", "Two"), ("signed_out", "One")]
    assert len(_lines(app)) == 4


def test_the_command_line_signs_a_device_out_with_its_line(tmp_path: Path) -> None:
    from lantern_bridge.__main__ import main

    app = _bridge(tmp_path)
    path = tmp_path / "state" / "config.toml"
    path.write_text(app.state.runtime.config.to_toml())
    _pair(app, "lea", "Lite", ("library",))
    assert main(["device", "revoke", "--config", str(path), app.state.accounts.devices("lea")[0].id]) == 0
    assert [i.kind for i in _lines(app)] == ["signed_out", "signed_in"]


def test_backups_and_requests_are_lines_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from lantern_bridge.config import AerofoilSource
    from test_aerofoil import _save

    monkeypatch.setenv("AERO_PASSWORD", "x")
    source = AerofoilSource("aero", "https://aero.example.org", user="u", password_env="AERO_PASSWORD")
    app = _bridge(tmp_path, sources=[source])
    runtime = app.state.runtime
    monkeypatch.setattr(runtime.saves, "_push", lambda *_: None)
    monkeypatch.setattr(runtime.requests.logins, "of", lambda _: None)
    console = _console(app, _pair(app, "lea", "Lite", ("library", "saves", "requests")))
    runtime.saves.inner.keep("lea", *_save("bcat"))  # what is brought over from the AeroFoil is not the device's doing
    data = _save("device")[1]
    digest = base64.b64encode(hashlib.sha256(data).digest()).decode()
    sent = console.post(
        "/api/lantern/v1/saves/0100ABCD00020000?platform=switch",
        content=data,
        headers={"content-digest": f"sha-256=:{digest}:", "content-type": "application/zip"},
    )
    assert sent.status_code == 201, sent.text
    asked = console.post(
        "/api/lantern/v1/requests", json={"schema": 1, "platform": "switch", "title_id": "0100ABCD00030000"}
    )
    assert asked.status_code in (200, 201), asked.text
    assert [(i.kind, i.device) for i in _lines(app)] == [("request", "Lite"), ("save", "Lite"), ("signed_in", "Lite")]


def test_zero_days_keeps_nothing_and_says_so(tmp_path: Path) -> None:
    app = _bridge(tmp_path, account_pages=AccountPages(activity_days=0))
    _pair(app, "lea", "Switch", ("library",))
    assert "keeps no activity" in _signed(app).get("/account/activity").text
    assert app.state.runtime.diary.lines("lea", app.state.accounts.user("lea").created) == []


def test_deleting_an_account_leaves_nothing_of_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _pair(app, "lea", "Switch", ("library",))
    browser = _signed(app)
    created = app.state.accounts.user("lea").created
    boss = _operator(app)
    csrf = _csrf(boss.get("/admin/accounts/lea").text)
    assert boss.post("/admin/accounts/lea/delete", data={"csrf": csrf}).status_code == 303
    assert browser.get("/account").headers["location"] == "/account/login"
    assert "lea" not in app.state.people.path.read_text()
    assert app.state.runtime.diary.lines("lea", created) == []
    app.state.accounts.create_user("lea", ("library",))
    assert browser.post("/account/login", data={"name": "lea", "password": WORD}).status_code == 401


def test_an_account_made_again_is_told_nothing_of_the_one_deleted(tmp_path: Path) -> None:
    """Its events are erased with it: an id the console of the old one kept brings none of them back (spec § 5.7)."""
    app, scopes = _bridge(tmp_path), presets.PRESETS["full"]
    lantern, boss = app.state.admin_pages.lantern, _operator(app)
    old = _console(app, _pair(app, "lea", "Living room", scopes))
    since = old.get("/api/lantern/v1/changes").json()["since"]

    def told(console: TestClient) -> list[str]:
        answer = console.get("/api/lantern/v1/changes", params={"since": since, "wait": "0"})
        assert answer.status_code == 200
        return [e["event"] for e in answer.json()["events"]]

    lantern.emit("save", {"schema": 1, "save_id": "s_1", "device": "Living room"}, user="lea")
    lantern.write_message("The shelf moves on Sunday", everyone=True)
    assert told(old) == ["save", "message"]
    assert _post(boss, "/admin/accounts/lea/delete", "/admin/accounts/lea").status_code == 303
    app.state.accounts.create_user("lea", scopes)
    assert told(_console(app, _pair(app, "lea", "Bedroom", scopes))) == []


def test_a_request_under_way_leaves_nothing_to_the_next_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its console had its token read when the account was deleted: what it writes is erased too (spec § 5.7)."""
    app, scopes = _bridge(tmp_path), presets.PRESETS["full"]
    accounts, boss = app.state.accounts, _operator(app)
    old = _console(app, _pair(app, "lea", "Living room", scopes))
    real, reading, go = accounts.user, threading.Event(), threading.Event()

    def held(name: str) -> Any:
        found = real(name)
        if name == "lea" and not reading.is_set():
            reading.set()
            assert go.wait(10)
        return found

    said = {"schema": 1, "client_id": new_uid(), "body": "Hello"}
    with ThreadPoolExecutor() as pool:
        monkeypatch.setattr(accounts, "user", held)
        written = pool.submit(old.post, "/api/lantern/v1/messages", json=said)
        assert reading.wait(10)
        erased = pool.submit(_post, boss, "/admin/accounts/lea/delete", "/admin/accounts/zoe")
        wait([erased], timeout=0.5)
        assert not erased.done()
        go.set()
        assert written.result(10).status_code == 201
        assert erased.result(10).status_code == 303
    accounts.create_user("lea", scopes)
    kept = _console(app, _pair(app, "lea", "Bedroom", scopes)).get("/api/lantern/v1/messages")
    assert (kept.status_code, kept.json()["items"]) == (200, [])


def test_the_command_line_deletes_the_same(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from lantern_bridge.__main__ import main

    app = _bridge(tmp_path)
    path = tmp_path / "state" / "config.toml"
    path.write_text(app.state.runtime.config.to_toml())
    _pair(app, "lea", "Switch", ("library",))
    browser = _signed(app)
    assert main(["account", "delete", "--config", str(path), "lea", "--yes"]) == 0
    assert browser.get("/account").headers["location"] == "/account/login"
    assert app.state.runtime.diary.lines("lea", "") == [] and "lea" not in app.state.people.path.read_text()


# -- the password and the sessions ---------------------------------------------------------


def test_the_password_changes_with_the_current_one_and_ends_the_other_sessions(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser = _signed(app)
    other = _browser(app)
    other.post("/account/login", data={"name": "lea", "password": WORD})
    assert "elsewhere: 1" in browser.get("/account/security").text
    new = "another long word"
    fields = {"password": new, "again": new}
    assert _post(browser, "/account/security/password", current="wrong", **fields).status_code == 400
    assert _post(browser, "/account/security/password", current=WORD, password=new, again="x").status_code == 400
    assert (
        _post(browser, "/account/security/password", current=WORD, password="short", again="short").status_code == 400
    )
    assert _post(browser, "/account/security/password", current=WORD, **fields).status_code == 303
    assert browser.get("/account").status_code == 200 and other.get("/account").status_code == 303
    assert other.post("/account/login", data={"name": "lea", "password": new}).status_code == 200
    assert _post(browser, "/account/security/others").status_code == 303
    assert other.get("/account").status_code == 303


def test_the_operator_takes_the_access_away(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _pair(app, "lea", "Switch", ("library",))
    browser, boss = _signed(app), _operator(app)
    csrf = _csrf(boss.get("/admin/accounts/lea").text)
    assert boss.post("/admin/accounts/lea/access", data={"csrf": csrf, "do": "remove"}).status_code == 303
    assert browser.get("/account").status_code == 303
    assert browser.post("/account/login", data={"name": "lea", "password": WORD}).status_code == 401
    assert len(app.state.accounts.devices("lea")) == 1


# -- the single sign-on ----------------------------------------------------------------------


def _sso(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Provider]:
    monkeypatch.setenv("BRIDGE_SECRET", "s3cret")
    app = _bridge(tmp_path, sign_in=parse_sign_in(OIDC, []))
    provider = Provider()
    space = app.state.admin_pages.space
    web = httpx.Client(transport=httpx.MockTransport(provider), follow_redirects=False)
    space.oidc = signin.OidcSignIn(space.oidc.oidc, "s3cret", web, "/account")
    return app, provider


def _back(browser: TestClient, provider: Provider, address: str) -> Any:
    query = parse_qs(urlsplit(address.replace("&amp;", "&")).query)
    assert query["redirect_uri"] == [f"{HERE}/account/login/oidc/callback"]
    provider.nonce = query["nonce"][0]
    return browser.get(f"/account/login/oidc/callback?code=abc&state={query['state'][0]}")


def test_the_single_sign_on_opens_the_account_a_link_tied_it_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, provider = _sso(tmp_path, monkeypatch)
    browser = _browser(app)
    # the provider says "lea", and there is an account "lea": a name ties nothing
    refused = _back(browser, provider, browser.get("/account/login/oidc").headers["location"])
    assert refused.status_code == 403 and browser.get("/account").status_code == 303
    code = _link(app)
    sent = browser.post("/account/first", data={"code": code, "how": "sso"})
    assert sent.status_code == 200  # a page, not a redirect: the policy keeps forms on this site
    address = re.search(r'url=([^"]+)"', sent.text)
    assert address
    assert _back(browser, provider, address.group(1)).status_code == 200
    assert browser.get("/account").status_code == 200 and app.state.people.link_opens(code) is None
    security = browser.get("/account/security").text
    assert "tied to lea" in security and 'name="current"' not in security
    again = _browser(app)
    provider.claims["preferred_username"] = "someone else"  # the name changed there, the person did not
    assert _back(again, provider, again.get("/account/login/oidc").headers["location"]).status_code == 200
    provider.claims["sub"] = "u2"
    stranger = _browser(app)
    assert _back(stranger, provider, stranger.get("/account/login/oidc").headers["location"]).status_code == 403


def test_the_way_back_needs_the_browser_that_left(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, provider = _sso(tmp_path, monkeypatch)
    address = _browser(app).get("/account/login/oidc").headers["location"]
    assert _back(_browser(app), provider, address).status_code == 400


# -- what the pages are made of -----------------------------------------------------------------


def test_the_pages_have_the_strict_headers_and_only_their_own_files(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser = _signed(app)
    pages = ["/account", "/account/activity", "/account/security", "/account/pair"]
    out = _browser(app)
    for client, path in [*((browser, p) for p in pages), (out, "/account/login"), (out, "/account/first")]:
        reply = client.get(path)
        assert reply.status_code == 200, path
        assert "default-src 'none'" in reply.headers["content-security-policy"]
        assert reply.headers["cache-control"] == "no-store" and reply.headers["referrer-policy"] == "same-origin"
        assert '<meta name="referrer" content="same-origin">' in reply.text and "/admin/" not in reply.text, path
        for used in re.findall(r'(?:src|href)="(/account/static/[^"]+)"', reply.text):
            assert out.get(used).status_code == 200, used
        assert not re.search(r"<(?:script|style)>| style=| on\w+=", reply.text), path
    css = out.get("/account/static/app.css").text
    assert "/admin/" not in css and out.get("/account/static/sora.woff2").status_code == 200
    assert out.get("/account/static/sw.js").status_code == 404


def test_the_language_and_the_theme_are_kept_and_lead_nowhere_else(tmp_path: Path) -> None:
    browser = _signed(_bridge(tmp_path))
    for target in ("https://evil.example", "//evil.example", "/admin/", "/account/\\x"):
        assert browser.post("/account/lang", data={"lang": "fr", "next": target}).headers["location"] == "/account"
    assert '<html lang="fr"' in browser.get("/account").text
    browser.post("/account/theme", data={"theme": "light", "next": "/account/pair"})
    assert 'data-theme="light"' in browser.get("/account").text


def test_every_text_of_the_pages_has_its_french() -> None:
    from lantern_bridge.account import pages

    texts = {*pages.RIGHTS.values(), *pages.KINDS.values(), *pages.PARTS.values(), *pages._DONE.values()}
    for page in TEMPLATES.glob("*.html"):
        texts |= {a or b for a, b in re.findall(r"""_\((?:"([^"]*)"|'([^']*)')[,)]""", page.read_text())}
    source = Path(pages.__file__).read_text()
    texts |= set(re.findall(r"""\bt\(\s*"([^"]+)"\s*\)""", source))
    assert len(texts) > 80
    assert sorted(t for t in texts if t not in i18n.FR) == []


# -- the top of the page: the person's consoles on the shore --------------------------------------------


def _device(app: Any, user: str, name: str) -> Any:
    _pair(app, user, name, presets.PRESETS["full"])
    return next(d for d in app.state.accounts.devices(user) if d.device == name)


def _crossing(app: Any, device: Any, file: str = "/files/abc", sent: int = 40) -> None:
    traffic = app.state.runtime.traffic
    transfer = traffic.begin("192.0.2.4", "GET", file, None)
    transfer.key = f"device:{device.id}"
    traffic.cross(transfer, 0, 100)
    traffic.sent(transfer, sent)


def test_a_person_sees_their_consoles_cross_the_bridge_and_nobody_elses(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser = _signed(app)
    assert "No device is paired with your account yet." in browser.get("/account").text
    den, theirs = _device(app, "lea", "Den"), _device(app, "zoe", "Attic")
    calm = browser.get("/account").text
    assert "Nothing is crossing the bridge right now" in calm and 'href="#wide-house-0" class="out"' in calm
    _crossing(app, theirs)
    assert browser.get("/account").text.count("data-load=") == 0
    _crossing(app, den)
    block = browser.get("/account?fragment=opening").text
    assert "<html" not in block and "1 console is downloading" in block and "Unknown file, to Den: 40%" in block
    assert block.count("data-load=") == 2 and "Attic" not in block  # one, in each of the two drawings
    assert "online" in browser.get("/account").text


def test_the_bridge_goes_dark_for_a_person_without_a_word_of_the_sources(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser, runtime = _signed(app), app.state.runtime
    runtime.cycle(batch=1)
    _device(app, "lea", "Den")
    runtime.stats.sources["games"] = SourceState(reachable=False, error="gone")
    block = browser.get("/account?fragment=opening").text
    assert "No game can be downloaded for now" in block and 'href="#wide-library" class="out"' in block
    assert "gone" not in block and ">games<" not in block


def test_a_title_the_age_limit_hides_crosses_without_its_name(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser, admin = _signed(app), app.state.admin_pages
    app.state.runtime.cycle(batch=1)
    _crossing(app, _device(app, "lea", "Den"), "/files/moss")
    admin.behind = lambda path: ("0100ABCD00020000", "base")
    assert "Moss Garden, to Den" in browser.get("/account?fragment=opening").text
    app.state.accounts.update_user("lea", rating_cap=RatingCap(age=12, unrated="hide"))
    block = browser.get("/account?fragment=opening").text
    assert "Moss" not in block and "0100ABCD00020000" not in block and "Unknown file, to Den" in block


def test_a_wrong_password_keeps_the_name_that_was_typed(tmp_path: Path) -> None:
    page = _browser(_bridge(tmp_path)).post("/account/login", data={"name": 'le"a', "password": WORD}).text
    assert 'value="le&#34;a"' in page and WORD not in page and 'aria-describedby="wrong"' in page
