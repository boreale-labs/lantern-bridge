# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Two-factor sign-in: the codes, every way in, the fresh check before a sensitive change, the policy, the resets."""

from __future__ import annotations

import base64
import html
import json
import logging
import os
import re
import time
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import pyotp
import pytest
from fastapi.testclient import TestClient
from lantern.server.accounts import User
from lantern.uid import new_uid

from lantern_bridge import __main__, sealing, second, second_pages
from lantern_bridge.account.store import PeopleStore
from lantern_bridge.admin.permissions import confirmed
from lantern_bridge.admin.roles import RoleStore
from lantern_bridge.config import Config, ConfigError, TwoFactor, load, parse_text, parse_two_factor
from lantern_bridge.notice_events import reader_of
from lantern_bridge.notices import APP
from test_account_pages import WORD, _back, _bridge, _browser, _link, _operator, _pair, _post, _signed, _sso
from test_admin import PASSWORD, _colleague, _csrf
from test_mail_pages import _confirmed, _leave, _on
from test_signin import PROXY, _app, _via_proxy

ME, SECURITY = "/admin/me/two-factor", "/account/security/two-factor"


class Clock:
    """The time as the second factor sees it."""

    def __init__(self) -> None:
        self.ahead = 0.0

    def time(self) -> float:
        return time.time() + self.ahead

    def monotonic(self) -> float:
        return time.monotonic() + self.ahead


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    found = Clock()
    monkeypatch.setattr(second, "time", SimpleNamespace(time=found.time, monotonic=found.monotonic))
    return found


def _code(secret: str, clock: Clock) -> str:
    """The code of the next step: each one serves once."""
    clock.ahead += 30
    return pyotp.TOTP(secret).at(int(clock.time()))


def _turn_on(client: TestClient, base: str, clock: Clock, home: str) -> tuple[str, list[str]]:
    """Through the pages, as a person does: the secret and the recovery codes."""
    started = _post(client, f"{base}/start", home)
    assert started.status_code == 303 and started.headers["location"] == base
    page = client.get(base).text
    link = html.unescape(re.findall(r'href="(otpauth://[^"]+)"', page)[0])
    secret = parse_qs(urlsplit(link).query)["secret"][0]
    done = _post(client, base, base, code=_code(secret, clock))
    assert done.status_code == 200, done.text
    codes = re.findall(r"<li><code>([^<]+)</code></li>", done.text)
    assert len(codes) == 10 and secret not in done.text
    return secret, codes


def _step(client: TestClient, name: str = "boss", password: str = PASSWORD, root: str = "/admin") -> Any:
    client.cookies.clear()
    return client.post(f"{root}/login", data={"name": name, "password": password})


def _events(app: Any) -> list[str]:
    return [e.kind for e in app.state.runtime.history.events()]


# -- the seal --------------------------------------------------------------------------------------


def test_a_sealed_secret_opens_only_where_it_was_sealed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sealer = sealing.Sealer(tmp_path)
    kept = sealer.seal("a secret", "for lea")
    assert "secret" not in kept and kept != sealer.seal("a secret", "for lea")
    assert sealing.Sealer(tmp_path).open(kept, "for lea") == "a secret"
    assert sealer.open(kept, "for zoe") is None and sealer.open(kept[:-4] + "AAAA", "for lea") is None
    assert sealer.open("", "for lea") is None and sealer.open("nonsense", "for lea") is None
    key = tmp_path / "seal.key"
    assert os.name == "nt" or key.stat().st_mode & 0o777 == 0o600  # Windows has no such modes
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setenv("LANTERN_BRIDGE_SEAL_KEY", str(elsewhere / "my.key"))
    other = sealing.Sealer(tmp_path)
    assert other.open(kept, "for lea") is None
    with pytest.raises(sealing.SealError):  # a file somebody named is theirs to make
        other.seal("x", "y")
    (elsewhere / "my.key").write_text(base64.b64encode(b"k" * 32).decode() + "\n")
    assert other.open(other.seal("x", "y"), "y") == "x"
    (elsewhere / "my.key").write_text("too short")
    with pytest.raises(sealing.SealError):
        sealing.Sealer(tmp_path).seal("x", "y")


# -- the codes -------------------------------------------------------------------------------------


BOSS = User("boss", (), "active", "2026-01-01T00:00:00Z")


def _store(tmp_path: Path) -> PeopleStore:
    store = PeopleStore(tmp_path / "people.json", RoleStore(tmp_path / "roles.json"))
    store.give(BOSS, ("owner",))
    assert store.set_password(BOSS, PASSWORD, None) is None
    return store


def test_a_code_serves_once_and_a_recovery_code_too(tmp_path: Path, clock: Clock) -> None:
    store, secret = _store(tmp_path), second.new_secret()
    now = pyotp.TOTP(secret).at(int(clock.time()))
    assert store.turn_on(BOSS, secret, "000000" if now != "000000" else "111111", None) is None
    assert not store.second(BOSS).on
    codes = store.turn_on(BOSS, secret, now, None)
    assert codes is not None and store.second(BOSS).codes == 10
    assert store.turn_on(BOSS, second.new_secret(), now, None) is None  # it never replaces the one there is
    assert store.try_code(BOSS, now) is None  # the code that turned it on is spent
    later = _code(secret, clock)
    assert store.try_code(BOSS, f"{later[:3]} {later[3:]}") == "code" and store.try_code(BOSS, later) is None
    assert store.try_code(BOSS, codes[0].lower().replace("-", " ")) == "recovery"
    assert store.try_code(BOSS, codes[0]) is None and store.second(BOSS).codes == 9
    assert [one["what"] for one in store.told(BOSS)] == ["recovery"]
    fresh = store.new_codes(BOSS)
    assert fresh is not None and store.try_code(BOSS, codes[1]) is None
    assert store.try_code(BOSS, fresh[0]) == "recovery"
    for typed in ("", "12345", "1234567", "١٢٣٤٥٦", "\ud800"):
        assert store.try_code(BOSS, typed) is None


def test_nothing_that_opens_is_in_the_file(tmp_path: Path, clock: Clock) -> None:
    store, secret = _store(tmp_path), second.new_secret()
    codes = store.turn_on(BOSS, secret, _code(secret, clock), None) or []
    kept = (tmp_path / "people.json").read_text(encoding="utf-8")
    assert secret not in kept and codes
    assert not any(code in kept or code.replace("-", "") in kept for code in codes)


def test_a_second_factor_that_cannot_be_read_is_never_taken_for_none(tmp_path: Path, clock: Clock) -> None:
    store, secret = _store(tmp_path), second.new_secret()
    codes = store.turn_on(BOSS, secret, _code(secret, clock), None) or []
    (tmp_path / "seal.key").unlink()
    again = PeopleStore(tmp_path / "people.json")
    assert again.second(BOSS).on and again.try_code(BOSS, _code(secret, clock)) is None
    assert again.try_code(BOSS, codes[0]) == "recovery"  # which need no key
    data = json.loads((tmp_path / "people.json").read_text())
    data["people"][0]["second"] = "written by something else"
    (tmp_path / "people.json").write_text(json.dumps(data))
    odd = PeopleStore(tmp_path / "people.json")
    assert odd.second(BOSS).on and odd.try_code(BOSS, codes[1]) is None
    assert odd.turn_off(BOSS, by="") and not odd.second(BOSS).on


def test_the_address_names_the_server_and_the_person() -> None:
    link = second.address("JBSWY3DPEHPK3PXP" * 2, "lea: 1", second.issuer("Living: room"))
    assert unquote(link).startswith("otpauth://totp/Living room:lea 1?")
    assert parse_qs(urlsplit(link).query)["issuer"] == ["Living room"] and second.issuer(" : ") == "Lantern"


# -- an operator -----------------------------------------------------------------------------------


def test_an_operator_signs_in_with_a_code(tmp_path: Path, clock: Clock, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    app = _bridge(tmp_path)
    client, other = _operator(app), _browser(app, "http://bridge.lan", "192.168.1.10")
    assert other.post("/admin/login", data={"name": "boss", "password": PASSWORD}).status_code == 303
    secret, codes = _turn_on(client, ME, clock, "/admin/me")
    assert client.get("/admin/me").status_code == 200
    assert other.get("/admin/me").headers["location"] == "/admin/login"  # the other sessions ended

    asked = _step(client)
    assert asked.status_code == 303 and asked.headers["location"] == "/admin/login/code"
    cookie = asked.headers["set-cookie"]
    assert "lb_step=" in cookie and "HttpOnly" in cookie and "path=/admin/login" in cookie.lower().replace("P", "p")
    assert "lb_admin" not in cookie
    assert client.get("/admin/").headers["location"] == "/admin/login"  # the password alone opens nothing
    page = client.get("/admin/login/code").text
    assert 'autocomplete="one-time-code"' in page and 'inputmode="numeric"' in page and "boss" in page
    code = _code(secret, clock)
    wrong = client.post("/admin/login/code", data={"code": "000000" if code != "000000" else "111111"})
    assert wrong.status_code == 401 and "This code is not right." in wrong.text
    done = client.post("/admin/login/code", data={"code": code})
    assert done.status_code == 303 and client.get("/admin/me").status_code == 200
    _step(client)
    assert client.post("/admin/login/code", data={"code": code}).status_code == 401  # it served
    done = client.post("/admin/login/code", data={"code": codes[3], "recovery": "1"})
    assert done.status_code == 303
    assert "A recovery code opened your account" in client.get("/admin/me").text
    assert _post(client, f"{ME}/read", "/admin/me", next="/admin/me").status_code == 303
    assert "A recovery code opened your account" not in client.get("/admin/me").text
    events = _events(app)
    assert "second_on" in events and "recovery_used" in events
    for hidden in (secret, code, *codes):
        assert hidden not in caplog.text


def test_the_step_of_a_sign_in_ends(tmp_path: Path, clock: Clock) -> None:
    app = _bridge(tmp_path)
    client = _operator(app)
    secret, _ = _turn_on(client, ME, clock, "/admin/me")
    client.cookies.clear()
    late = client.get("/admin/login/code")
    assert late.headers["location"] == "/admin/login?late=1"  # no password came first
    assert "took too long" in client.get("/admin/login?late=1").text
    _step(client)
    for _ in range(second.STEP_TRIES - 1):
        assert client.post("/admin/login/code", data={"code": "abc"}).status_code == 401
    assert client.post("/admin/login/code", data={"code": "abc"}).headers["location"] == "/admin/login?late=1"
    assert client.post("/admin/login/code", data={"code": _code(secret, clock)}).status_code == 303
    assert client.get("/admin/me").headers["location"] == "/admin/login"  # even with the right code
    _step(client)
    clock.ahead += second.STEP_SECONDS
    assert client.get("/admin/login/code").headers["location"] == "/admin/login?late=1"
    _step(client)
    boss = app.state.accounts.user("boss")
    assert app.state.people.set_password(boss, "another long password", None) is None  # changed meanwhile
    assert client.post("/admin/login/code", data={"code": _code(secret, clock)}).status_code == 303
    assert client.get("/admin/me").headers["location"] == "/admin/login"


def test_many_wrong_codes_shut_the_door_even_over_many_sign_ins(tmp_path: Path, clock: Clock) -> None:
    app = _bridge(tmp_path)
    client = _operator(app)
    secret, _ = _turn_on(client, ME, clock, "/admin/me")
    for _ in range(2):
        _step(client)
        for _ in range(second.STEP_TRIES):
            client.post("/admin/login/code", data={"code": "abc"})
    _step(client)
    shut = client.post("/admin/login/code", data={"code": _code(secret, clock)})
    assert shut.status_code == 401 and "Too many tries" in shut.text and "signin_blocked" in _events(app)


# -- a fresh check ---------------------------------------------------------------------------------


def test_what_a_fresh_check_guards() -> None:
    for path in (
        "/admin/me/two-factor/off",
        "/admin/me/two-factor/start",
        "/admin/accounts/lea/roles",
        "/admin/config/access",
        "/admin/config/two-factor",
        "/admin/config/api/new",
        "/admin/config/webhooks",
        "/admin/config/webhooks/abc/secret",
        "/admin/config/undo",
        "/admin/accounts/lea/access",
        "/admin/accounts/lea/two-factor",
        "/admin/accounts/lea/delete",
    ):
        assert confirmed(path), path
    for path in ("/admin/me/two-factor", "/admin/pair", "/admin/logout", "/admin/accounts/lea", "/admin/config/home"):
        assert not confirmed(path), path


def test_a_sensitive_change_waits_for_a_check_and_goes_on_once(tmp_path: Path, clock: Clock) -> None:
    app = _bridge(tmp_path)
    client = _operator(app)
    app.state.accounts.create_user("mia", ())
    new = {"do": "password", "password": "a word of mia's own", "again": "a word of mia's own"}
    here, page = "/admin/accounts/mia/roles", "/admin/accounts/mia/access"
    clock.ahead += second.FRESH_SECONDS
    asked = _post(client, here, page, **{"role.observer": "1"})
    assert asked.status_code == 200 and "Confirm that it is you" in asked.text
    assert 'autocomplete="current-password"' in asked.text and 'autocomplete="username"' in asked.text
    held = re.findall(r'name="held" value="([^"]+)"', asked.text)[0]
    csrf = _csrf(asked.text)

    def roles() -> tuple[str, ...]:
        found: tuple[str, ...] = app.state.people.roles_of(app.state.accounts.user("mia"))
        return found

    wrong = client.post(here, data={"csrf": csrf, "held": held, "password": "not it"})
    assert wrong.status_code == 400 and "The current password is not right." in wrong.text and roles() == ()
    elsewhere = client.post("/admin/config/undo", data={"csrf": csrf, "held": held, "password": PASSWORD})
    assert elsewhere.status_code == 403  # a form goes on where it was sent
    done = client.post(here, data={"csrf": csrf, "held": held, "password": PASSWORD})
    assert done.status_code == 303 and roles() == ("observer",)
    again = client.post(here, data={"csrf": csrf, "held": held, "password": PASSWORD})
    assert again.status_code == 403 and roles() == ("observer",)
    assert _post(client, here, page, **new).status_code == 303  # still fresh, and the word typed is the new one
    assert app.state.people.check(app.state.accounts.user("mia"), "a word of mia's own")
    assert _post(client, here, page).status_code == 303 and roles() == ()


def test_the_check_takes_a_code_once_there_is_one(tmp_path: Path, clock: Clock) -> None:
    app = _bridge(tmp_path)
    client = _operator(app)
    secret, _ = _turn_on(client, ME, clock, "/admin/me")
    clock.ahead += second.FRESH_SECONDS
    asked = _post(client, f"{ME}/off", "/admin/me")
    assert 'autocomplete="one-time-code"' in asked.text and app.state.people.second(app.state.accounts.user("boss")).on
    form = {"csrf": _csrf(asked.text), "held": re.findall(r'name="held" value="([^"]+)"', asked.text)[0]}
    assert client.post(f"{ME}/off", data={**form, "password": PASSWORD}).status_code == 400  # not the password
    done = client.post(f"{ME}/off", data={**form, "code": _code(secret, clock)})
    assert done.status_code == 303 and not app.state.people.second(app.state.accounts.user("boss")).on
    assert "Two-factor sign-in is off." in client.get(done.headers["location"]).text


# -- the holder of an account ----------------------------------------------------------------------


def test_an_account_signs_in_with_a_code_whichever_way_in(tmp_path: Path, clock: Clock) -> None:
    app = _bridge(tmp_path)
    client = _signed(app)
    secret, _ = _turn_on(client, SECURITY, clock, "/account/security")
    step = _step(client, "lea", WORD, "/account")
    assert "lb_step=" in step.headers["set-cookie"] and "lb_signed=" not in step.headers["set-cookie"]
    assert client.get("/account").headers["location"] == "/account/login"
    done = client.post("/account/login/code", data={"code": _code(secret, clock)})
    assert "lb_signed=" in done.headers["set-cookie"] and client.get("/account").status_code == 200

    link = app.state.people.make_link(app.state.accounts.user("lea"))
    lost = _browser(app)
    word = "a second long word"
    first = lost.post("/account/first", data={"code": link, "password": word, "again": word})
    assert "lb_step=" in first.headers["set-cookie"] and "lb_signed=" not in first.headers["set-cookie"]
    assert lost.get("/account").headers["location"] == "/account/login"  # a new password is not a new phone


def test_a_single_sign_on_to_an_account_asks_for_its_code(
    tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, provider = _sso(tmp_path, monkeypatch)
    app.state.people.use_link(_link(app), sso=("https://id.example.org", "u1", "lea"))
    secret, _ = _turn_on(_signed(app), SECURITY, clock, "/account/security")
    browser = _browser(app)
    back = _back(browser, provider, browser.get("/account/login/oidc").headers["location"])
    assert back.status_code == 200 and "lb_signed=" not in back.headers["set-cookie"]
    assert browser.get("/account").headers["location"] == "/account/login"
    assert browser.get("/account/login/code").status_code == 200
    browser.post("/account/login/code", data={"code": _code(secret, clock)})
    assert browser.get("/account").status_code == 200


def test_an_accounts_reset_is_told_and_ends_its_sessions(tmp_path: Path, clock: Clock) -> None:
    app = _bridge(tmp_path)
    boss, lea = _operator(app), _signed(app)
    refused = _post(boss, "/admin/accounts/lea/two-factor", "/admin/accounts/lea/access")
    assert refused.status_code == 400 and "has no two-factor" in refused.text
    _turn_on(lea, SECURITY, clock, "/account/security")
    assert "/admin/accounts/lea/two-factor" in boss.get("/admin/accounts/lea/access").text
    assert _post(boss, "/admin/accounts/lea/two-factor", "/admin/accounts/lea/access").status_code == 303
    assert lea.get("/account").headers["location"] == "/account/login"
    assert "lb_signed=" in _step(lea, "lea", WORD, "/account").headers["set-cookie"]
    page = lea.get("/account").text
    assert "boss reset your two-factor sign-in" in page
    assert _post(lea, f"{SECURITY}/read", next="//evil.example.org").headers["location"].startswith("/account")
    assert "reset your two-factor" not in lea.get("/account").text


def test_a_change_of_the_way_in_is_told_on_the_persons_devices(tmp_path: Path, clock: Clock) -> None:
    app = _bridge(tmp_path)
    boss, lea = _operator(app), _signed(app)
    _colleague(boss, "mia", "manager")
    events, notices = app.state.admin_pages.events, app.state.notices
    readers = {"lea": reader_of(app.state.accounts.user("lea"))}
    readers |= {name: events.operator_of(app.state.accounts.user(name)) for name in ("boss", "mia")}
    for who in readers.values():
        notices.set(who, "security", APP, True)

    def told(name: str) -> str:
        return "\n".join(x.facts["what"] for x in notices.store.lines(readers[name]))

    secret, _ = _turn_on(lea, SECURITY, clock, "/account/security")
    assert told("lea") == "second_on"
    assert "How you sign in to your account changed." in lea.get("/account/notifications").text
    assert _post(boss, "/admin/accounts/lea/two-factor", "/admin/accounts/lea/access").status_code == 303
    assert told("lea").split("\n") == ["second_reset", "second_on"]
    _turn_on(boss, ME, clock, "/admin/me")
    _post(boss, f"{ME}/off", "/admin/me")
    assert told("boss").split("\n") == ["second_off", "second_on"]
    assert "How you sign in to your account changed." in boss.get("/admin/notifications").text
    mia = _browser(app, "http://bridge.lan", "192.168.1.11")
    mia.post("/admin/login", data={"name": "mia", "password": PASSWORD})
    _turn_on(mia, ME, clock, "/admin/me")
    assert _post(boss, "/admin/accounts/mia/two-factor", "/admin/accounts/mia/access").status_code == 303
    assert told("mia").split("\n") == ["second_reset", "second_on"]
    assert secret not in json.dumps([x.facts for who in readers.values() for x in notices.store.lines(who)])


def test_a_change_of_the_way_in_is_told_by_e_mail(tmp_path: Path, clock: Clock) -> None:
    app, box = _on(tmp_path)
    boss, lea = _operator(app), _signed(app)
    _confirmed(app, box, lea)
    _turn_on(lea, SECURITY, clock, "/account/security")
    (told,) = _leave(app, box)
    assert told.to == "lea@example.org" and "Two-factor sign-in turned on" in told.subject
    assert _post(lea, f"{SECURITY}/off", "/account/security").status_code == 303
    assert ["turned off" in m.subject for m in _leave(app, box)] == [True]
    _turn_on(lea, SECURITY, clock, "/account/security")
    _leave(app, box)
    assert _post(boss, "/admin/accounts/lea/two-factor", "/admin/accounts/lea/access").status_code == 303
    assert ["sign-in reset" in m.subject for m in _leave(app, box)] == [True]
    assert not app.state.mail.tell_account(app.state.accounts.user("lea"), "a word of later") and not _leave(app, box)
    # an operator has no address: nothing leaves for their own
    _turn_on(boss, ME, clock, "/admin/me")
    assert not _leave(app, box)


def test_the_address_of_an_account_asks_for_its_code_too(tmp_path: Path, clock: Clock) -> None:
    app, box = _on(tmp_path)
    lea, user = _signed(app), app.state.accounts.user("lea")
    path = "/account/security/email"
    # without a second factor the password of the form is enough, however old the sign-in is
    clock.ahead += second.FRESH_SECONDS
    _confirmed(app, box, lea)
    clock.ahead -= second.FRESH_SECONDS
    secret, _ = _turn_on(lea, SECURITY, clock, "/account/security")
    _leave(app, box)
    clock.ahead += second.FRESH_SECONDS
    for to, form in ((path, {"address": "new@example.org"}), (f"{path}/remove", {})):
        asked = _post(lea, to, "/account/security", **form, current=WORD)
        assert asked.status_code == 200 and 'autocomplete="one-time-code"' in asked.text and WORD not in asked.text
        assert not _leave(app, box) and app.state.mail.mailbox(user).address == "lea@example.org"
        held = {"csrf": _csrf(asked.text), "held": re.findall(r'name="held" value="([^"]+)"', asked.text)[0]}
        assert lea.post(to, data={**held, "code": "000000"}).status_code == 400
        assert lea.post(to, data={**held, "code": _code(secret, clock)}).status_code == 303
        assert len(_leave(app, box)) == 1
        clock.ahead += second.FRESH_SECONDS
    assert app.state.mail.mailbox(user) is None


def test_a_browser_is_noted_once_the_code_is_right(
    tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _bridge(tmp_path)
    boss, lea = _operator(app), _signed(app)
    codes = {
        "/admin": _turn_on(boss, ME, clock, "/admin/me")[0],
        "/account": _turn_on(lea, SECURITY, clock, "/account/security")[0],
    }
    noted: list[str] = []
    monkeypatch.setattr(app.state.notices, "signed_in", lambda who, agent, network: noted.append(who.name))
    for client, name, word, root in ((boss, "boss", PASSWORD, "/admin"), (lea, "lea", WORD, "/account")):
        _step(client, name, word, root)
        assert name not in noted
        client.post(f"{root}/login/code", data={"code": _code(codes[root], clock)})
        assert noted[-1] == name


def test_consoles_and_the_api_do_not_change(tmp_path: Path, clock: Clock) -> None:
    app = _bridge(tmp_path, two_factor=TwoFactor("everyone", 0, date.today()))
    app.state.runtime.cycle()
    token = _pair(app, "lea", "Switch", ("library",))
    console = _browser(app)
    console.headers["Authorization"] = f"Bearer {token}"
    assert console.get("/api/lantern/v1/apps?platform=switch").status_code == 200
    _turn_on(_signed(app), SECURITY, clock, SECURITY)
    assert console.get("/api/lantern/v1/apps?platform=switch").status_code == 200


# -- who has to have one ---------------------------------------------------------------------------


def test_the_settings_are_read_and_written_back(tmp_path: Path) -> None:
    plan = parse_two_factor({"required": "operators", "days": 3, "starts": date(2026, 5, 4), "later": 1})
    assert plan.required == "operators" and plan.starts == date(2026, 5, 4)
    config = Config(uid=new_uid(), two_factor=plan)
    (tmp_path / "config.toml").write_text(config.to_toml(), encoding="utf-8")
    assert load(tmp_path / "config.toml").two_factor.starts == date(2026, 5, 4)
    assert parse_text(Config(uid=new_uid()).to_toml()).two_factor == TwoFactor()
    for wrong in ({"required": "some"}, {"days": -1}, {"days": 400}, {"starts": "soon"}):
        with pytest.raises(ConfigError):
            parse_two_factor(wrong)


def test_a_policy_gives_time_then_opens_nothing_else(tmp_path: Path, clock: Clock) -> None:
    app = _bridge(tmp_path)
    client, lea = _operator(app), _signed(app)
    saved = _post(
        client, "/admin/config/two-factor", "/admin/config/two-factor", second_for="operators", second_days="14"
    )
    assert saved.status_code == 303, saved.text
    plan = app.state.admin_pages.config.two_factor
    assert (plan.required, plan.starts) == ("operators", date.today() + timedelta(days=14))
    page = client.get("/admin/").text
    assert (
        "you will need two-factor sign-in" in page
        and "Administrators without it" in client.get("/admin/config/two-factor").text
    )
    assert "you will need" not in lea.get("/account").text
    assert (
        _post(
            client, "/admin/config/two-factor", "/admin/config/two-factor", second_for="everyone", second_days="0"
        ).status_code
        == 303
    )
    for browser, home, base in ((client, "/admin/me", ME), (lea, "/account", SECURITY)):
        assert browser.get(home).headers["location"] == base
        assert "asks for two-factor sign-in" in browser.get(base).text
        _turn_on(browser, base, clock, base)
        assert browser.get(home).status_code == 200
    refused = _post(client, f"{ME}/off", "/admin/me")
    assert refused.status_code == 409 and app.state.people.second(app.state.accounts.user("boss")).on


def test_somebody_from_outside_never_touches_the_way_in_of_an_account_of_their_name(
    tmp_path: Path, clock: Clock
) -> None:
    client = _app(tmp_path, PROXY)
    app: Any = client.app
    _colleague(client, "boss", "owner")
    boss, store = app.state.accounts.user("boss"), app.state.people
    secret = second.new_secret()
    assert store.turn_on(boss, secret, _code(secret, clock), None)
    client.headers.update(_via_proxy("boss", "lantern-owners"))  # the very name of the owner's account
    client.get("/admin/login")
    page = client.get("/admin/me")
    assert page.status_code == 200 and f"{ME}/off" not in page.text
    for path in ("off", "codes", "start", "read"):
        client.post(f"{ME}/{path}", data={"csrf": _csrf(page.text)})
    assert store.second(boss).on and store.second(boss).codes == 10
    assert _post(client, "/admin/accounts/boss/two-factor", "/admin/accounts/boss/access").status_code == 303
    assert not store.second(boss).on  # but an owner of the pages resets anybody's, and it is told
    assert [one["by"] for one in store.told(boss)] == ["boss"]


def test_only_who_covers_an_account_resets_it_and_nobody_their_own(tmp_path: Path, clock: Clock) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    _colleague(boss, "mia", "manager")
    mia = _browser(app, "http://bridge.lan", "192.168.1.11")
    mia.post("/admin/login", data={"name": "mia", "password": PASSWORD})
    _turn_on(boss, ME, clock, "/admin/me")
    csrf = _csrf(mia.get("/admin/me").text)
    assert mia.post("/admin/accounts/boss/two-factor", data={"csrf": csrf}).status_code == 403
    _post(boss, "/admin/config/two-factor", "/admin/config/two-factor", second_for="operators", second_days="30")
    assert mia.post("/admin/config/two-factor", data={"csrf": csrf, "second_for": "nobody"}).status_code == 403
    assert mia.post("/admin/config/undo", data={"csrf": csrf}).status_code in (400, 403)
    assert app.state.admin_pages.config.two_factor.required == "operators"
    own = _post(boss, "/admin/accounts/boss/two-factor", "/admin/accounts/boss/access")
    assert own.status_code == 400 and app.state.people.second(app.state.accounts.user("boss")).on


def test_the_rule_of_the_operators_follows_a_role_to_the_accounts_own_pages(tmp_path: Path, clock: Clock) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    _post(boss, "/admin/config/two-factor", "/admin/config/two-factor", second_for="operators", second_days="0")
    assert app.state.admin_pages.config.two_factor.required == "operators"
    lea = _signed(app)  # a player: the rule is not for her
    assert lea.get("/account").status_code == 200
    _colleague(boss, "mia", "manager")
    mia = _browser(app)
    mia.post("/account/login", data={"name": "mia", "password": PASSWORD})  # by the players' door
    assert mia.get("/account").status_code == 303 and "two-factor" in mia.get("/account").headers["location"]
    near = _browser(app, "http://bridge.lan", "192.168.1.11")
    near.post("/admin/login", data={"name": "mia", "password": PASSWORD})
    assert (
        near.get("/admin/devices").status_code == 303 and "two-factor" in near.get("/admin/devices").headers["location"]
    )


# -- what a password manager looks for -------------------------------------------------------------


def test_password_managers_find_their_way(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    client, lea, nobody = _operator(app), _signed(app), _browser(app)
    page = nobody.get("/.well-known/change-password")
    assert (
        page.status_code in (200, 303) and nobody.get("/.well-known/resource-that-should-not-exist").status_code == 404
    )
    assert client.get("/admin/login?to=password").headers["location"] == "/admin/me"
    assert lea.get("/account/login?to=password").headers["location"] == "/account/security"
    for browser, path in ((client, "/admin/me"), (lea, "/account/security")):
        text = browser.get(path).text
        form = next(f for f in re.findall(r"<form.*?</form>", text, re.S) if 'autocomplete="new-password"' in f)
        order = re.findall(r'autocomplete="([^"]+)"', form)
        assert order == ["username", "current-password", "new-password", "new-password"], path
        assert "passwordrules=" in form
    near = _browser(app, "http://bridge.lan", "192.168.1.12")
    for browser, path in ((near, "/admin/login"), (nobody, "/account/login")):
        text = browser.get(path).text
        assert 'autocomplete="username' in text and 'autocomplete="current-password"' in text
    for browser, paths in ((client, ("/admin/me", "/admin/accounts/lea/access")), (lea, ("/account/security",))):
        for path in paths:
            ids = re.findall(r'\sid="([^"]+)"', browser.get(path).text)
            assert len(ids) == len(set(ids)), path


# -- the command line and the copies ---------------------------------------------------------------


def test_the_command_line_gets_them_back_in(tmp_path: Path, clock: Clock, capsys: pytest.CaptureFixture[str]) -> None:
    app = _bridge(tmp_path)
    client, lea = _operator(app), _signed(app)
    _turn_on(client, ME, clock, "/admin/me")
    _turn_on(lea, SECURITY, clock, "/account/security")
    state = tmp_path / "state"
    config = state / "config.toml"
    config.write_text(app.state.admin_pages.config.to_toml(), encoding="utf-8")

    def run(*words: str) -> int:
        return __main__.main([*words, "--config", str(config)])

    assert run("account", "reset-two-factor", "nobody") == 1
    assert run("account", "reset-two-factor", "boss") == 0 and run("account", "reset-two-factor", "boss") == 1
    assert run("account", "reset-two-factor", "lea") == 0 and run("account", "reset-two-factor", "zoe") == 1
    assert not PeopleStore(state / "people.json").second(app.state.accounts.user("boss")).on
    assert not PeopleStore(state / "people.json").second(app.state.accounts.user("lea")).on
    assert lea.get("/account").headers["location"] == "/account/login"
    assert _step(client).headers["location"] == "/admin/"
    assert "from the machine that runs the server" in client.get("/admin/me").text
    assert [k for k in _events(app) if k == "second_reset"] == ["second_reset"]


def test_no_page_of_the_second_factor_is_kept_by_a_browser(tmp_path: Path, clock: Clock) -> None:
    client = _operator(_bridge(tmp_path))
    _post(client, f"{ME}/start", "/admin/me")
    assert "no-store" in client.get(ME).headers["cache-control"]
    assert second_pages.COOKIE not in client.cookies
