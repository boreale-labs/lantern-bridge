# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The page a device's QR code opens (`verify_complete`): who may approve there, what it shows, and that a code is
good once and for ten minutes. Each test follows the address the bridge itself gave, as a phone does."""

from __future__ import annotations

import re
import ssl
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.spki import short, spki_sha256
from lantern.uid import new_uid

from lantern_bridge.app import make_app
from lantern_bridge.config import Config, ConfigError, load, parse_text, save
from test_admin import PASSWORD, _admin, _as, _client, _colleague
from test_roles import _team

SPKI = "3f9a1c07b2e455d0" + "ab" * 24
SHORT = "3F9A 1C07 B2E4 55D0"
#: A throwaway self-signed certificate (P-256, CN=shelf.example.org): only its public half was kept.
CERTIFICATE = """-----BEGIN CERTIFICATE-----
MIIBjTCCATOgAwIBAgIUGZKH3pnpKEMe3onXcPSfBwcytNIwCgYIKoZIzj0EAwIw
HDEaMBgGA1UEAwwRc2hlbGYuZXhhbXBsZS5vcmcwHhcNMjYxMjIxMjI1ODUwWhcN
MzYxMjE4MjI1ODUwWjAcMRowGAYDVQQDDBFzaGVsZi5leGFtcGxlLm9yZzBZMBMG
ByqGSM49AgEGCCqGSM49AwEHA0IABAyI+T1aw3a0mHKH314pM8w5ReWM6QF+iBtT
Mbp0rf0emnYELTbj1pNZaMepwFBNM3iK1Ogduck+UkOSTLGqhryjUzBRMB0GA1Ud
DgQWBBSsti7FFBhmRVlNTk+J42gT9dPRljAfBgNVHSMEGDAWgBSsti7FFBhmRVlN
Tk+J42gT9dPRljAPBgNVHRMBAf8EBTADAQH/MAoGCCqGSM49BAMCA0gAMEUCIQCN
uGp1f6AJ9T9JZmEK60nerivrkhp6QlGejGc8MvX6jgIgBn3JsWR2M/soKupCnqIW
XV6IBQnp75tV1GVP5DhL7kI=
-----END CERTIFICATE-----"""


def _served(tmp_path: Path, host: str = "127.0.0.1", base: str = "http://testserver", **settings: Any) -> TestClient:
    config = Config(uid=new_uid(), name="Test shelf", atlas=False, **settings)
    app = make_app(config, tmp_path / "state", run=False)
    return TestClient(app, base_url=base, client=(host, 50000), follow_redirects=False)


def _ask(client: TestClient, device: str = "Switch", **headers: str) -> dict[str, Any]:
    started = client.post(
        "/api/lantern/v1/pairing", json={"schema": 1, "device": device, "scopes": ["library"]}, headers=headers
    )
    assert started.status_code == 200, started.text
    return dict(started.json())


def _path(url: str) -> str:
    return re.sub(r"^https?://[^/]+", "", url)


def _open(client: TestClient, asked: dict[str, Any]) -> Any:
    """What the phone shows once it opened the QR code and went on."""
    first = client.get(_path(asked["verify_complete"]))
    assert first.status_code == 200, "a route of the protocol is never a redirect (L-2.4-1)"
    onward = re.search(r'<a class="go" href="(/admin/pair[^"]*)"', first.text)
    assert onward, first.text
    return client.get(onward.group(1), follow_redirects=True)


def _form(html: str) -> tuple[str, dict[str, str]]:
    """The approval form as the page has it: its address and the fields it would send."""
    form = re.search(r'<form method="post" action="(/admin/pairings/pr_[^"]+)".*?</form>', html, re.S)
    assert form, html
    csrf = re.search(r'name="csrf" value="([^"]+)"', form.group(0))
    user = re.search(r'name="user"[^>]* value="([^"]+)"', form.group(0))
    assert csrf and user
    return form.group(1), {"csrf": csrf.group(1), "user": user.group(1), "preset": "full"}


def _collect(client: TestClient, asked: dict[str, Any]) -> int:
    return int(client.get(_path(asked["poll"])).status_code)


def test_the_qr_code_leads_to_a_page_that_approves_the_device(tmp_path: Path) -> None:
    client = _admin(_served(tmp_path, tls_spki=SPKI))
    asked = _ask(client, "Kitchen <b>Switch</b>")
    page = _open(client, asked)
    assert page.status_code == 200 and "Kitchen &lt;b&gt;Switch" in page.text
    assert asked["code"] in page.text and SHORT in page.text  # both to compare with the device (L-5.3-2)
    assert "Asks for: Library" in page.text
    assert _collect(client, asked) == 202  # opening the page approved nothing (L-5.2-11)
    action, fields = _form(page.text)
    done = client.post(action, data={**fields, "decision": "approve"}, follow_redirects=True)
    assert done.status_code == 200 and 'data-state="approved"' in done.text


def test_the_device_gets_its_token_after_the_page_approved_it(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    asked = _ask(client)
    action, fields = _form(_open(client, asked).text)
    client.post(action, data={**fields, "decision": "approve"})
    token = client.get(_path(asked["poll"]))
    assert token.status_code == 200 and token.json()["scopes"] == ["library"]
    assert _collect(client, asked) == 410  # given once


def test_the_first_console_of_who_only_ran_the_bridge_gives_their_account_its_rights(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    accounts, held = client.app.state.accounts, client.app.state.people  # type: ignore[attr-defined]
    assert accounts.user("boss").scopes == ()
    asked = _ask(client)
    action, fields = _form(_open(client, asked).text)
    assert 'value="family"' in _open(client, asked).text  # an account with no right is not the one offered
    done = client.post(action, data={**fields, "user": "Boss", "preset": "guest", "decision": "approve"})
    assert done.status_code == 303 and client.get(_path(asked["poll"])).json()["scopes"] == ["library"]
    assert accounts.user("boss").scopes == ("library",) and accounts.user("Boss") is None  # whatever the capitals
    assert held.roles_of(accounts.user("boss")) == ("owner",)
    # the next one changes nothing of what the account holds
    again = _ask(client)
    action, fields = _form(_open(client, again).text)
    client.post(action, data={**fields, "user": "boss", "preset": "full", "decision": "approve"})
    assert accounts.user("boss").scopes == ("library",)
    # and somebody who may not change the owner's account does not give it rights this way
    lea = accounts.create_user("lea", ())
    held.give(lea, ("owner",))
    held.set_password(lea, PASSWORD, None)
    _colleague(client, "max", "manager")
    manager = _as(client, "max")
    last = _ask(client)
    action, fields = _form(_open(manager, last).text)
    refused = manager.post(action, data={**fields, "user": "lea", "preset": "full", "decision": "approve"})
    assert refused.status_code == 403 and accounts.user("lea").scopes == ()
    assert _collect(client, last) == 202


def test_a_stranger_signs_in_first_and_comes_back_to_the_device(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    client.cookies.clear()
    asked = _ask(client)
    page = _open(client, asked)
    assert page.url.path == "/admin/login" and "Sign in to approve the device" in page.text
    assert "Switch" not in page.text and "/admin/pairings/" not in page.text
    signed = client.post("/admin/login", data={"name": "boss", "password": PASSWORD})
    assert signed.headers["location"] == "/admin/pair?code=" + asked["code"].replace("-", "")
    assert asked["code"] in client.get(signed.headers["location"]).text
    client.cookies.delete("lb_signed")
    assert client.post("/admin/login", data={"name": "boss", "password": PASSWORD}).headers["location"] == "/admin/"


def test_the_way_back_after_the_sign_in_is_only_ever_a_code(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    for bad in ("//evil.example.org", "../../x", "AAAA", "A" * 40):
        client.cookies.clear()
        client.cookies.set("lb_pair", bad, path="/admin")
        done = client.post("/admin/login", data={"name": "boss", "password": PASSWORD})
        assert done.headers["location"] == "/admin/", bad
    client.cookies.clear()
    assert 'href="/admin/pair"' in client.get("/pair", params={"code": "//evil.example.org"}).text


def test_the_first_page_shows_the_key_before_any_password_and_does_not_judge_the_code(tmp_path: Path) -> None:
    client = _served(tmp_path, tls_spki=SPKI)
    asked = _ask(client)
    page = client.get(_path(asked["verify_complete"]))
    assert SHORT in page.text and asked["code"] in page.text and "Switch" not in page.text
    unknown = client.get("/pair", params={"code": "2222-2222"}).text
    assert unknown.replace("2222", "") == page.text.replace(asked["code"].replace("-", ""), "").replace(
        asked["code"], "-"
    )


def test_approving_needs_a_session_a_role_and_the_form_of_the_page(tmp_path: Path) -> None:
    boss = _admin(_client(tmp_path))
    asked = _ask(boss)
    action, fields = _form(_open(boss, asked).text)
    approve = {**fields, "decision": "approve"}
    for forged in ({**approve, "csrf": "x"}, {k: v for k, v in approve.items() if k != "csrf"}):
        assert boss.post(action, data=forged).status_code == 403
    assert boss.post(action, data=fields).status_code == 400  # no decision is not a yes
    assert boss.get(action).status_code == 405  # a link cannot approve
    stranger = TestClient(boss.app, client=("127.0.0.1", 50001), follow_redirects=False)
    assert stranger.post(action, data=approve).headers["location"] == "/admin/login"
    assert _collect(boss, asked) == 202


def test_an_observer_cannot_open_it_and_a_manager_can(tmp_path: Path) -> None:
    team = _team(tmp_path)
    asked = _ask(team["owner"])
    page = _open(team["observer"], asked)
    assert page.status_code == 403 and "/admin/pairings/pr_" not in page.text
    _, fields = _form(_open(team["manager"], asked).text)
    assert fields["csrf"]


def test_a_code_is_good_once(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    for decision, said in (("approve", "Approved"), ("refuse", "Refused")):
        asked = _ask(client)
        action, fields = _form(_open(client, asked).text)
        data = {**fields, "decision": decision}
        assert said in client.post(action, data=data, follow_redirects=True).text
        again = client.post(action, data={**data, "decision": "approve"}, follow_redirects=True)
        assert "has expired or was already answered" in again.text
        assert _open(client, asked).status_code == 404
    assert len(client.app.state.accounts.devices()) == 1  # type: ignore[attr-defined]


def test_a_code_expires_even_with_its_page_open(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    asked = _ask(client)
    assert asked["expires"] <= 600
    action, fields = _form(_open(client, asked).text)
    desk = client.app.state.admin_pages.lantern.desk  # type: ignore[attr-defined]
    now = desk.clock()
    desk.clock = lambda: now + 601
    late = client.post(action, data={**fields, "decision": "approve"}, follow_redirects=True)
    assert "has expired or was already answered" in late.text
    assert _open(client, asked).status_code == 404 and _collect(client, asked) == 410
    assert client.app.state.accounts.devices() == []  # type: ignore[attr-defined]


def test_a_code_is_typed_in_any_case_and_wrong_ones_are_counted(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    asked = _ask(client)
    typed = asked["code"].lower().replace("-", " ")
    assert client.get("/admin/pair").status_code == 200  # nothing typed yet: the field, and no try counted
    assert asked["code"] in client.get("/admin/pair", params={"code": typed}).text
    for _ in range(10):
        assert client.get("/admin/pair", params={"code": "2222-2222"}).status_code == 404
    blocked = client.get("/admin/pair", params={"code": typed})
    assert blocked.status_code == 429 and int(blocked.headers["retry-after"]) > 0
    assert asked["code"] not in blocked.text


def test_from_outside_the_page_says_the_key_and_what_to_do_and_nothing_of_the_code(tmp_path: Path) -> None:
    client = _served(tmp_path, host="8.8.8.8", base="https://testserver", tls_spki=SPKI)
    asked = _ask(client)
    page = client.get(_path(asked["verify_complete"]))
    assert page.status_code == 200 and "/admin" not in page.text
    assert SHORT in page.text and asked["code"] in page.text and "<form" not in page.text
    unknown = client.get("/pair", params={"code": "2222-2222"})  # the same page: it does not tell a good code
    assert unknown.text.replace("2222-2222", asked["code"]) == page.text
    assert "<script" not in client.get("/pair", params={"code": "<script>"}).text
    assert client.get(_path(asked["verify_complete"]), headers={"accept-language": "fr"}).text.count("Clé de ce") == 1
    assert "default-src 'none'" in page.headers["content-security-policy"]


def test_an_invitation_link_says_where_to_type_its_code(tmp_path: Path) -> None:
    page = _client(tmp_path).get("/pair", params={"invitation": "ABCDEFGHJKLMNPQR"})
    assert page.status_code == 200 and "ABCD-EFGH-JKLM-NPQR" in page.text and "invitation" in page.text


def test_the_key_is_the_one_of_the_certificate_and_follows_its_renewal(tmp_path: Path) -> None:
    pem = tmp_path / "fullchain.pem"
    pem.write_text(CERTIFICATE + "\n" + CERTIFICATE)  # a chain: the first one is the server's
    client = _admin(_served(tmp_path, tls_certificate=str(pem)))
    _ask(client)
    assert short(spki_sha256(ssl.PEM_cert_to_DER_cert(CERTIFICATE))) in client.get("/admin/pairings").text
    pem.write_text("half written")
    page = client.get("/admin/pairings")
    assert page.status_code == 200 and "The bridge does not know it" in page.text


def test_without_a_certificate_named_the_page_says_so(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    page = _open(client, _ask(client))
    assert "The bridge does not know it" in page.text and "tls_certificate" in page.text


def test_behind_a_trusted_proxy_the_qr_code_is_an_https_address(tmp_path: Path) -> None:
    told = {"x-forwarded-proto": "https", "host": "shelf.example.org"}
    behind = _served(tmp_path / "a", host="172.18.0.2", trusted_proxies=["172.18.0.0/16"])
    assert _ask(behind, **told)["verify_complete"].startswith("https://shelf.example.org/pair?code=")
    stranger = _served(tmp_path / "b", host="172.19.0.2", trusted_proxies=["172.18.0.0/16"])
    refused = stranger.post("/api/lantern/v1/pairing", json={"schema": 1}, headers=told)  # not believed, nor answered
    assert (refused.status_code, refused.json()["code"]) == (403, "https_required")


def test_the_settings_of_the_key_are_checked_and_kept(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    save(path, Config(uid=new_uid(), tls_spki=SPKI, motd="Two new co-op games."))
    assert (load(path).tls_spki, load(path).motd) == (SPKI, "Two new co-op games.")
    colons = ":".join(re.findall("..", SPKI.upper()))
    assert parse_text(f'schema = 1\ntls_spki = "{colons}"\n').tls_spki == SPKI
    for bad in (
        'tls_spki = "abc"',
        "tls_spki = 3",
        'tls_certificate = "cert.pem"',
        "motd = 3",
        f'motd = "{"x" * 501}"',
    ):
        with pytest.raises(ConfigError):
            parse_text(f"schema = 1\n{bad}\n")
    with pytest.raises(ConfigError, match="keep one"):
        parse_text(f'schema = 1\ntls_spki = "{SPKI}"\ntls_certificate = "/c.pem"\n')


def test_the_message_of_the_day_is_set_from_the_settings_and_served(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    assert "motd" not in client.get("/.well-known/lantern").json()
    csrf = re.search(r'name="csrf" value="([^"]+)"', client.get("/admin/config").text)
    assert csrf
    form = {"csrf": csrf.group(1), "name": "Test shelf", "admin_lan_only": "on"}
    saved = client.post("/admin/config/general", data={**form, "motd": "  Two new   co-op games.  "})
    assert saved.status_code == 303, saved.text
    assert client.get("/.well-known/lantern").json()["motd"] == "Two new co-op games."
    client.post("/admin/config/general", data={**form, "motd": ""})
    assert "motd" not in client.get("/.well-known/lantern").json()


def test_a_request_its_console_stopped_asking_about_leaves_the_lists_but_its_code_still_works(tmp_path: Path) -> None:
    client = _client(tmp_path)
    _admin(client)
    asked = _ask(client)
    assert asked["code"] in client.get("/admin/pairings").text
    desk = client.app.state.admin_pages.lantern.desk  # type: ignore[attr-defined]
    entry = desk.by_code(asked["code"])
    entry.until -= 60  # asked a minute ago, never polled since
    assert asked["code"] not in client.get("/admin/pairings").text
    assert asked["code"] in client.get("/admin/pair", params={"code": asked["code"]}).text
    client.get(_path(asked["poll"]))
    assert asked["code"] in client.get("/admin/pairings").text
