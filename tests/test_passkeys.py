# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Passkeys: making one, signing in and confirming with it, where it serves, what it stands for, and losing it."""

from __future__ import annotations

import html
import json
import re
import time
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from authenticator import Manager
from lantern_bridge import __main__, passkeys, second
from lantern_bridge.account.store import PeopleStore
from lantern_bridge.admin.permissions import confirmed
from lantern_bridge.config import TwoFactor
from lantern_bridge.notice_events import reader_of
from lantern_bridge.notices import APP
from lantern_bridge.passkeys import Site, site
from test_account_pages import HERE, WORD, _back, _bridge, _browser, _link, _operator, _post, _signed, _sso
from test_admin import PASSWORD, _colleague, _csrf
from test_mail_pages import _confirmed, _leave, _on
from test_two_factor import Clock, _code, _events, _step, _turn_on, clock  # noqa: F401 (a fixture)

ADMIN = "https://bridge.lan"
ME, SECURITY = "/admin/me/passkeys", "/account/security/passkeys"
#: Where each way's passkeys are listed: one account, one Security page. BACK: where its forms lead back to.
HOMES = {ME: "/account/security", SECURITY: "/account/security"}
BACK = {ME: "/admin/me", SECURITY: "/account/security"}


def _boss(app: Any) -> TestClient:
    """The owner, over https by a name: where a passkey can be."""
    _operator(app)
    client = _browser(app, ADMIN, "192.168.1.9")
    assert client.post("/admin/login", data={"name": "boss", "password": PASSWORD}).status_code == 303
    return client


def _asked(page: str, action: str | None = None) -> str:
    """What the page would ask the browser."""
    forms = re.findall(r'<form method="post" action="([^"]+)"[^>]* data-ask="([^"]+)"', page)
    return next(html.unescape(ask) for where, ask in forms if action is None or where == action)


def _origin(client: TestClient) -> str:
    return str(client.base_url).rstrip("/")


def _add(client: TestClient, base: str, manager: Manager) -> Any:
    started = _post(client, f"{base}/start", HOMES[base])
    assert started.status_code == 303 and started.headers["location"] == base, started.text
    page = client.get(base).text
    return client.post(base, data={"csrf": _csrf(page), "credential": manager.create(_asked(page), _origin(client))})


def _enter(client: TestClient, root: str, manager: Manager, **how: Any) -> Any:
    """A new sign-in, with the passkey alone."""
    client.cookies.clear()
    page = client.get(f"{root}/login").text
    return client.post(
        f"{root}/login/passkey",
        data={"credential": manager.get(_asked(page, f"{root}/login/passkey"), _origin(client), **how)},
    )


# -- where ------------------------------------------------------------------------------------------------------------


def test_a_passkey_wants_a_name_and_https() -> None:
    assert site([(True, "Games.Example.org")]) == Site("games.example.org", "https://games.example.org")
    assert site([(True, "nas.lan:8443")]) == Site("nas.lan", "https://nas.lan:8443")
    assert site([(True, "nas.lan:443")]) == Site("nas.lan", "https://nas.lan")
    assert site([(False, "localhost:8000")]) == Site("localhost", "http://localhost:8000")
    for secure, address in (
        (False, "nas.lan"),
        (True, "192.168.1.4:8443"),
        (True, "[fd00::1]"),
        (True, ""),
        (True, "a:b"),
    ):
        assert site([(secure, address)]) is None
    both = [(True, "inside"), (True, "games.example.org")]
    assert site(both) == Site("inside", "https://inside")
    assert site(both, "https://games.example.org") == Site("games.example.org", "https://games.example.org")
    assert site(both, "https://evil.example.net") == Site("inside", "https://inside")  # it only chooses


def test_a_challenge_serves_once_for_one_purpose_and_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    all_of_them, now = passkeys.Challenges(), time.monotonic()
    one = all_of_them.make("sign-in")
    assert all_of_them.good(one, "sign-in") and not all_of_them.good(one, "add:operator:x")
    assert not passkeys.Challenges().good(one, "sign-in") and not all_of_them.good(b"", "sign-in")
    assert all_of_them.serve(one) and not all_of_them.serve(one) and not all_of_them.good(one, "sign-in")
    late = all_of_them.make("sign-in")
    monkeypatch.setattr(passkeys, "time", SimpleNamespace(monotonic=lambda: now + passkeys.CHALLENGE_SECONDS + 2))
    assert not all_of_them.good(late, "sign-in")


# -- through the pages ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("quantum", [False, True])
@pytest.mark.parametrize(("base", "root", "name"), [(ME, "/admin", "boss"), (SECURITY, "/account", "lea")])
def test_a_passkey_is_added_and_signs_in_alone(tmp_path: Path, base: str, root: str, name: str, quantum: bool) -> None:
    app = _bridge(tmp_path)
    client = _boss(app) if root == "/admin" else _signed(app)
    manager = Manager(quantum=quantum)
    assert "data-passkey" not in client.get(f"{root}/login").text
    page = client.get(HOMES[base]).text
    assert "Add a passkey" in page and "data-passkeys-known" not in page
    done = _add(client, base, manager)
    assert done.status_code == 303 and done.headers["location"] == f"{BACK[base]}?m=passkey_added", done.text
    page = client.get(HOMES[base]).text
    assert "<strong>1Password</strong>" in page and "never used yet" in page
    known = json.loads(html.unescape(re.findall(r'data-passkeys-known="([^"]+)"', page)[0]))
    assert known["allAcceptedCredentialIds"] == list(manager.held) and name not in json.dumps(known)
    assert client.get(base).headers["location"] == BACK[base]  # another one asks for a start again

    client.cookies.clear()
    page = client.get(f"{root}/login").text
    assert 'autocomplete="username webauthn"' in page and "Sign in with a passkey" in page
    asked = json.loads(_asked(page))
    assert asked["userVerification"] == "required" and not asked.get("allowCredentials")
    again = client.get(f"{root}/login/passkey")
    assert again.json()["challenge"] != asked["challenge"] and again.headers["cache-control"] == "no-store"
    assert _enter(client, root, manager).status_code in (200, 303)
    page = client.get(HOMES[base])
    assert page.status_code == 200 and "last used on" in page.text
    assert "passkey_added" in _events(app)


def test_what_the_manager_is_told_names_the_person_well(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, lea = _boss(app), _signed(app)
    for client, base, label in ((boss, ME, "boss (admin)"), (lea, SECURITY, "lea")):
        manager = Manager()
        _post(client, f"{base}/start", HOMES[base])
        asked = json.loads(_asked(client.get(base).text))
        assert asked["rp"]["name"] == "Test shelf" and asked["user"]["name"] == label
        assert asked["user"]["displayName"] == label.split()[0] and asked["attestation"] == "none"
        assert asked["authenticatorSelection"]["residentKey"] == "required"
        _add(client, base, manager)
        _post(client, f"{base}/start", HOMES[base])
        second_time = json.loads(_asked(client.get(base).text))
        assert [one["id"] for one in second_time["excludeCredentials"]] == list(manager.held)
        assert second_time["user"]["id"] == asked["user"]["id"]  # so that a manager puts them together


def test_a_passkey_opens_nothing_else(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, lea, manager = _boss(app), _signed(app), Manager()
    _add(lea, SECURITY, manager)
    client = _browser(app)
    page = client.get("/account/login").text
    asked = _asked(page)
    good = manager.get(asked, HERE)
    bad = json.loads(good)
    signature = bad["response"]["signature"]
    bad["response"]["signature"] = signature[:20] + ("A" if signature[20] != "A" else "B") + signature[21:]

    def refused(credential: str) -> bool:
        done = client.post("/account/login/passkey", data={"credential": credential})
        return bool(done.status_code == 401) and "lb_signed=" not in done.headers.get("set-cookie", "")

    assert refused("") and refused("{}") and refused("[" * 5000) and refused(json.dumps(bad))
    assert refused(manager.get(asked, "https://evil.example.net"))  # signed on a page that is not ours
    manager.verifies = False
    assert refused(manager.get(asked, HERE))  # nobody checked who held it
    manager.verifies = True
    _post(lea, f"{SECURITY}/start", "/account/security")
    adding = json.loads(_asked(lea.get(SECURITY).text))["challenge"]
    refusing = json.dumps({**json.loads(asked), "challenge": adding})
    assert refused(manager.get(refusing, HERE))  # asked for to add one, not to sign in
    assert client.post("/account/login/passkey", data={"credential": good}).status_code == 200
    assert refused(good)  # it served
    # of an account, not of an operator, and at another name
    _add(boss, ME, Manager())
    boss.cookies.clear()
    ask = _asked(boss.get("/admin/login").text)
    held = next(iter(manager.held))
    stranger = boss.post("/admin/login/passkey", data={"credential": manager.get(ask, ADMIN, held)})
    assert stranger.status_code == 401 and "does not open these pages" in stranger.text
    elsewhere = _browser(app, "https://other.example.org")
    assert "data-passkey" not in elsewhere.get("/account/login").text
    asked = asked.replace(json.loads(asked)["rpId"], "other.example.org")
    refusal = elsewhere.post(
        "/account/login/passkey", data={"credential": manager.get(asked, "https://other.example.org", held)}
    )
    assert refusal.status_code == 401
    cross = client.post("/account/login/passkey", data={"credential": good}, headers={"sec-fetch-site": "cross-site"})
    assert cross.status_code == 403


def test_many_refused_passkeys_shut_the_door_of_that_address(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea, manager = _signed(app), Manager()
    _add(lea, SECURITY, manager)
    client = _browser(app, host="198.51.100.7")
    for _ in range(20):
        assert client.post("/account/login/passkey", data={"credential": "{}"}).status_code == 401
    assert _enter(client, "/account", manager).status_code == 429
    assert _enter(lea, "/account", manager).status_code == 200


def test_a_copied_security_key_is_noticed(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea, manager = _signed(app), Manager("00000000-0000-0000-0000-000000000000", counts=True)
    _add(lea, SECURITY, manager)
    assert "on one device only" in lea.get("/account/security").text
    assert _enter(lea, "/account", manager).status_code == 200
    assert _enter(lea, "/account", manager).status_code == 200
    next(iter(manager.held.values()))["count"] = 0  # a copy, that counts from before
    assert _enter(lea, "/account", manager).status_code == 401


def test_where_none_can_be_made_the_page_says_why(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    client = _operator(app)  # http
    page = client.get("/admin/me").text
    assert "You are at bridge.lan" in page and f"{ME}/start" not in page
    assert _post(client, f"{ME}/start", "/admin/me").headers["location"] == "/admin/me"
    number = _browser(app, "https://192.168.1.2:8443", "192.168.1.9")
    number.post("/admin/login", data={"name": "boss", "password": PASSWORD})
    assert number.get("/admin/me").headers["location"] == "/account/me"
    assert "You are at 192.168.1.2:8443" in number.get("/account/security").text
    assert number.get("/admin/login/passkey").status_code == 404
    assert number.get("/.well-known/passkey-endpoints").status_code == 404


def test_a_passkey_of_the_name_from_before_is_shown_as_such(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _add(_signed(app), SECURITY, Manager())
    moved = _browser(app, "https://new.example.org")
    moved.post("/account/login", data={"name": "lea", "password": WORD})
    page = moved.get("/account/security").text
    assert f"only at {HERE.removeprefix('https://')}" in page and "Add a passkey" in page
    assert _add(moved, SECURITY, Manager()).status_code == 303
    assert "<strong>1Password 2</strong>" in moved.get("/account/security").text


# -- one's own --------------------------------------------------------------------------------------------------------


def test_a_passkey_is_renamed_and_removed(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea, manager = _signed(app), Manager()
    _add(lea, SECURITY, manager)
    page = lea.get("/account/security").text
    ident = re.findall(r'name="passkey" value="([^"]+)"', page)[0]
    renamed = _post(lea, f"{SECURITY}/rename", "/account/security", passkey=ident, name="  My   <phone> ")
    assert renamed.headers["location"].endswith("m=passkey_renamed")
    assert "<strong>My &lt;phone&gt;</strong>" in lea.get("/account/security").text
    for wrong in ({"passkey": ident, "name": " "}, {"passkey": "nope", "name": "x"}):
        assert _post(lea, f"{SECURITY}/rename", "/account/security", **wrong).headers["location"] == "/account/security"
    removed = _post(lea, f"{SECURITY}/remove", "/account/security", passkey=ident)
    assert removed.headers["location"].endswith("m=passkey_removed") and "passkey_removed" in _events(app)
    page = lea.get("/account/security").text
    known = json.loads(html.unescape(re.findall(r'data-passkeys-known="([^"]+)"', page)[0]))
    assert known["allAcceptedCredentialIds"] == []  # the manager forgets it
    assert "data-passkey" not in lea.get("/account/login").text
    assert _browser(app).get("/account/login/passkey").status_code == 404


def test_adding_one_needs_a_fresh_check_and_does_not_wait_for_ever(tmp_path: Path, clock: Clock) -> None:  # noqa: F811
    for path in (f"{ME}/start", f"{ME}/remove"):
        assert confirmed(path)
    app = _bridge(tmp_path)
    lea, manager = _signed(app), Manager()
    clock.ahead += second.FRESH_SECONDS
    asked = _post(lea, f"{SECURITY}/start", "/account/security")
    assert asked.status_code == 200 and "Confirm that it is you" in asked.text
    assert lea.get(SECURITY).headers["location"] == "/account/security"
    form = {"csrf": _csrf(asked.text), "held": re.findall(r'name="held" value="([^"]+)"', asked.text)[0]}
    assert lea.post(f"{SECURITY}/start", data={**form, "password": WORD}).headers["location"] == SECURITY
    page = lea.get(SECURITY).text
    app.state.people._sessions[lea.cookies["lb_signed"]].gate.adding = 0.0
    late = lea.post(SECURITY, data={"csrf": _csrf(page), "credential": manager.create(_asked(page), HERE)})
    assert late.headers["location"] == "/account/security" and not app.state.people.passkeys(
        app.state.accounts.user("lea")
    )


def test_a_passkey_confirms_a_change(tmp_path: Path, clock: Clock) -> None:  # noqa: F811
    app = _bridge(tmp_path)
    boss, manager = _boss(app), Manager()
    _add(boss, ME, manager)
    clock.ahead += second.FRESH_SECONDS
    app.state.accounts.create_user("mia", ())
    here, page = "/admin/accounts/mia/roles", "/admin/accounts/mia/access"
    asked = _post(boss, here, page, **{"role.observer": "1"})
    assert "Confirm with a passkey" in asked.text and 'autocomplete="current-password"' in asked.text
    form = {"csrf": _csrf(asked.text), "held": re.findall(r'name="held" value="([^"]+)"', asked.text)[0]}
    login = _asked(_browser(app, ADMIN, "192.168.1.9").get("/admin/login").text)
    wrong = boss.post(here, data={**form, "credential": manager.get(login, ADMIN)})
    assert wrong.status_code == 400 and "was not accepted" in wrong.text  # asked for to sign in, not for this
    done = boss.post(here, data={**form, "credential": manager.get(_asked(wrong.text), ADMIN)})
    assert done.status_code == 303 and app.state.people.roles_of(app.state.accounts.user("mia")) == ("observer",)
    assert _post(boss, here, page).status_code == 303


def test_the_passkey_of_somebody_else_confirms_nothing(tmp_path: Path, clock: Clock) -> None:  # noqa: F811
    app = _bridge(tmp_path)
    lea, zoe, hers = _signed(app), _signed(app, "zoe"), Manager()
    _add(zoe, SECURITY, hers)
    _add(lea, SECURITY, Manager())
    clock.ahead += second.FRESH_SECONDS
    asked = _post(lea, f"{SECURITY}/start", "/account/security")
    form = {"csrf": _csrf(asked.text), "held": re.findall(r'name="held" value="([^"]+)"', asked.text)[0]}
    credential = hers.get(_asked(asked.text), HERE, next(iter(hers.held)))
    assert lea.post(f"{SECURITY}/start", data={**form, "credential": credential}).status_code == 400


# -- beside the second factor -----------------------------------------------------------------------------------------


def test_a_passkey_stands_for_the_password_and_the_code(tmp_path: Path, clock: Clock) -> None:  # noqa: F811
    app = _bridge(tmp_path)
    boss, manager = _boss(app), Manager()
    _add(boss, ME, manager)
    secret, _ = _turn_on(boss, "/admin/me/two-factor", clock, "/admin/")
    assert _enter(boss, "/admin", manager).headers["location"] == "/admin/"
    assert boss.get("/account/security").status_code == 200
    boss.cookies.clear()
    boss.post("/admin/login?to=password", data={"name": "boss", "password": PASSWORD})
    page = boss.get("/admin/login/code").text
    assert "Use a passkey instead" in page and 'autocomplete="one-time-code"' in page
    asked = _asked(page, "/admin/login/passkey")
    assert [one["id"] for one in json.loads(asked)["allowCredentials"]] == list(manager.held)
    done = boss.post("/admin/login/passkey", data={"credential": manager.get(asked, ADMIN)})
    assert done.headers["location"] == "/admin/me"  # where the sign-in was going
    assert boss.get("/admin/login/code").headers["location"] == "/admin/login?late=1"
    _step(boss)
    assert boss.post("/admin/login/code", data={"code": _code(secret, clock)}).status_code == 303


def test_where_a_second_factor_is_compulsory_a_passkey_is_one(tmp_path: Path, clock: Clock) -> None:  # noqa: F811
    app = _bridge(tmp_path, two_factor=TwoFactor("everyone", 0, date.today()))
    lea, manager = _signed(app), Manager()
    assert lea.get("/account").headers["location"] == "/account/security/two-factor"
    page = lea.get("/account/security/two-factor").text
    assert "Or add a passkey" in page
    started = _post(lea, f"{SECURITY}/start", "/account/security/two-factor")
    page = lea.get(started.headers["location"]).text
    done = lea.post(SECURITY, data={"csrf": _csrf(page), "credential": manager.create(_asked(page), HERE)})
    assert done.status_code == 303 and lea.get("/account").status_code == 200

    step = _step(lea, "lea", WORD, "/account")  # the password alone opens nothing now
    assert "lb_step=" in step.headers["set-cookie"] and "lb_signed=" not in step.headers["set-cookie"]
    page = lea.get("/account/login/code").text
    assert "more than the password of lea" in page and "one-time-code" not in page
    credential = manager.get(_asked(page), HERE)
    assert lea.post("/account/login/passkey", data={"credential": credential}).status_code == 200
    page = lea.get("/account/security").text
    ident = re.findall(r'name="passkey" value="([^"]+)"', page)[0]
    kept = _post(lea, f"{SECURITY}/remove", "/account/security", passkey=ident)
    assert kept.status_code == 409 and "this passkey stands for it" in kept.text
    _turn_on(lea, "/account/security/two-factor", clock, "/account/security")
    assert _post(lea, f"{SECURITY}/remove", "/account/security", passkey=ident).status_code == 303


def test_where_a_passkey_stands_for_it_the_password_confirms_nothing(tmp_path: Path, clock: Clock) -> None:  # noqa: F811
    app = _bridge(tmp_path, two_factor=TwoFactor("everyone", 0, date.today()))
    lea, manager = _signed(app), Manager()
    started = _post(lea, f"{SECURITY}/start", "/account/security/two-factor")
    page = lea.get(started.headers["location"]).text
    lea.post(SECURITY, data={"csrf": _csrf(page), "credential": manager.create(_asked(page), HERE)})
    clock.ahead += second.FRESH_SECONDS
    asked = _post(lea, f"{SECURITY}/start", "/account/security")
    assert "Confirm with a passkey" in asked.text and "current-password" not in asked.text
    form = {"csrf": _csrf(asked.text), "held": re.findall(r'name="held" value="([^"]+)"', asked.text)[0]}
    refused = lea.post(f"{SECURITY}/start", data={**form, "password": WORD})
    assert refused.status_code == 200 and "Confirm with a passkey" in refused.text
    done = lea.post(f"{SECURITY}/start", data={**form, "credential": manager.get(_asked(refused.text), HERE)})
    assert done.headers["location"] == SECURITY


def test_a_compulsory_passkey_of_another_name_says_where_it_serves(tmp_path: Path) -> None:
    app = _bridge(tmp_path, two_factor=TwoFactor("everyone", 0, date.today()))
    lea = _signed(app)
    started = _post(lea, f"{SECURITY}/start", "/account/security/two-factor")
    page = lea.get(started.headers["location"]).text
    lea.post(SECURITY, data={"csrf": _csrf(page), "credential": Manager().create(_asked(page), HERE)})
    elsewhere = _browser(app, "https://other.example.org")
    elsewhere.post("/account/login", data={"name": "lea", "password": WORD})
    page = elsewhere.get("/account/login/code").text
    assert "serves at " + HERE.removeprefix("https://") in page and "data-ask" not in page
    assert elsewhere.get("/account").headers["location"] == "/account/login"


def test_who_has_no_password_here_has_no_passkey(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, provider = _sso(tmp_path, monkeypatch)
    app.state.people.use_link(_link(app), sso=("https://id.example.org", "u1", "lea"))
    browser = _browser(app)
    _back(browser, provider, browser.get("/account/login/oidc").headers["location"])
    assert browser.get("/account").status_code == 200
    assert "Passkeys" not in browser.get("/account/security").text
    assert _post(browser, f"{SECURITY}/start").headers["location"] == "/account/security"


# -- losing it --------------------------------------------------------------------------------------------------------


def test_a_reset_takes_the_passkeys_too_and_is_told(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, lea, manager = _boss(app), _signed(app), Manager()
    _colleague(boss, "mia", "manager")
    mia, hers = _browser(app, ADMIN, "192.168.1.11"), Manager()
    mia.post("/admin/login", data={"name": "mia", "password": PASSWORD})
    _add(mia, ME, hers)
    notices, who = app.state.notices, reader_of(app.state.accounts.user("lea"))
    notices.set(who, "security", APP, True)
    _add(lea, SECURITY, manager)
    page = boss.get("/admin/accounts/lea/access").text
    assert "Reset passkeys and two-factor sign-in" in page
    done = _post(boss, "/admin/accounts/lea/two-factor", "/admin/accounts/lea/access")
    assert "they sign in with their password alone" in boss.get(done.headers["location"]).text
    assert lea.get("/account").headers["location"] == "/account/login"
    assert "data-passkey" not in lea.get("/account/login").text
    lea.post("/account/login", data={"name": "lea", "password": WORD})
    assert "boss removed your passkeys" in lea.get("/account").text
    told = [what for line in notices.store.lines(who) for what in str(line.facts["what"]).split("\n")]
    assert told == ["passkey_removed", "passkey_added"]
    assert "How you sign in to your account changed." in lea.get("/account/notifications").text
    assert _post(boss, "/admin/accounts/mia/two-factor", "/admin/accounts/mia/access").status_code == 303
    assert mia.get("/admin/me").headers["location"] == "/admin/login"
    nothing = _post(boss, "/admin/accounts/mia/two-factor", "/admin/accounts/mia/access")
    assert nothing.status_code == 400 and "no passkey" in nothing.text


def test_the_command_line_brings_the_last_owner_back(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    app = _bridge(tmp_path)
    boss, lea = _boss(app), _signed(app)
    _add(boss, ME, Manager())
    _add(lea, SECURITY, Manager())
    state = tmp_path / "state"
    (state / "config.toml").write_text("schema = 1\n") if not (state / "config.toml").exists() else None
    where = ["--config", str(state / "config.toml")]
    assert __main__.main(["account", "reset-two-factor", "boss", *where]) == 0
    assert "The passkeys of boss are removed (1)." in capsys.readouterr().out
    assert __main__.main(["account", "reset-two-factor", "boss", *where]) == 1
    store = PeopleStore(state / "people.json")
    assert not store.passkeys(app.state.accounts.user("boss"))
    assert store.reset(app.state.accounts.user("lea"), "") == (False, 1)


def test_a_passkey_added_and_removed_is_told_by_e_mail(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    lea = _signed(app)
    _confirmed(app, box, lea)
    _add(lea, SECURITY, Manager())
    assert ["passkey was added" in mail.subject for mail in _leave(app, box)] == [True]
    ident = re.findall(r'name="passkey" value="([^"]+)"', lea.get("/account/security").text)[0]
    _post(lea, f"{SECURITY}/remove", "/account/security", passkey=ident)
    assert ["passkey was removed" in mail.subject for mail in _leave(app, box)] == [True]


# -- the rest ---------------------------------------------------------------------------------------------------------


def test_the_copy_of_an_account_names_its_passkeys_and_no_key(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea, manager = _signed(app), Manager()
    _add(lea, SECURITY, manager)
    said = app.state.people.sign_in(app.state.accounts.user("lea"))["passkeys"]
    assert [one["name"] for one in said] == ["1Password"] and next(iter(manager.held)) not in json.dumps(said)


def test_a_manager_finds_where_passkeys_are_looked_after(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _operator(app)
    boss = _browser(app, ADMIN, "192.168.1.9")
    # one account: over HTTPS its own pages look after its passkeys, wherever it signed in
    assert boss.get("/.well-known/passkey-endpoints").json()["enroll"] == f"{ADMIN}/account/login?to=password"
    _signed(app)
    page = _browser(app).get("/.well-known/passkey-endpoints").json()["manage"]
    assert page == f"{HERE}/account/login?to=password"


def test_no_more_than_so_many_and_nothing_odd_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(passkeys, "MOST", 1)
    app = _bridge(tmp_path)
    lea = _signed(app)
    assert _add(lea, SECURITY, Manager()).status_code == 303
    refused = _add(lea, SECURITY, Manager())
    assert refused.status_code == 400 and "was not kept" in refused.text
    path = tmp_path / "state" / "people.json"
    data = json.loads(path.read_text())
    data["people"][0]["passkeys"] = "written by something else"
    path.write_text(json.dumps(data))
    who = app.state.accounts.user("lea")
    store = PeopleStore(path)
    assert store.passkeys(who) == [] and store.passkey_user(who) is None and not store.any_passkey("x")
