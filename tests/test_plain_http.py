# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Plain HTTP on a local network (SPEC.md § 2.6): off until asked, never from the internet, and never through a proxy
the settings do not name."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.signatures import DeviceKey

from lantern_bridge import health, plain_door, plain_http
from lantern_bridge.admin import attention, netguard
from lantern_bridge.app import make_app
from lantern_bridge.config import ConfigError, load, load_or_create
from test_admin import _admin

VECTORS = Path(__file__).parent.parent / "sdk/spec/vectors/server-addresses.json"
HOUSE, FAR = "192.168.1.20", "203.0.113.50"
PROXY = "172.18.0.5"


def _bridge(tmp_path: Path, settings: str = "") -> Any:
    games = tmp_path / "games"
    games.mkdir(exist_ok=True)
    config = tmp_path / "config.toml"
    source = f'[[sources]]\nid = "games"\nkind = "folder"\npath = "{games.as_posix()}"\n'
    config.write_text(
        f'name = "Shelf"\natlas = false\n{settings}\n\n{source}',
        encoding="utf-8",
    )
    return make_app(load_or_create(config), tmp_path / "state", run=False, config_path=config)


def _client(app: Any, host: str, base: str = "http://bridge.lan") -> TestClient:
    return TestClient(app, base_url=base, client=(host, 50000))


@pytest.mark.skipif(not VECTORS.exists(), reason="the SDK's own submodules are not checked out")
def test_the_specification_says_which_address_is_of_a_local_network() -> None:
    cases = json.loads(VECTORS.read_text(encoding="utf-8"))["cases"]
    assert cases
    for case in cases:
        if case["local"] is not None:
            assert plain_http.is_local_network(case["address"]) is case["local"], case["name"]


@pytest.mark.parametrize(
    ("peer", "headers", "why"),
    [
        (HOUSE, [], plain_http.OFF),
        ("fd12:3456:789a::1", [], plain_http.OFF),
        ("fe80::1%eth0", [], plain_http.OFF),
        ("127.0.0.1", [], None),
        ("::1", [], None),
        ("::ffff:127.0.0.1", [], None),
        (FAR, [], plain_http.FAR),
        ("2001:db8::7", [], plain_http.FAR),
        ("::ffff:203.0.113.9", [], plain_http.FAR),
        ("169.254.1.2", [], plain_http.FAR),
        ("unix", [], plain_http.FAR),
        # a proxy nobody named, on this machine or in the house: what it forwards may come from anywhere
        ("127.0.0.1", [("x-forwarded-for", FAR)], plain_http.PROXY),
        (HOUSE, [("x-forwarded-for", HOUSE)], plain_http.PROXY),
        (HOUSE, [("forwarded", f"for={FAR}")], plain_http.PROXY),
        (HOUSE, [("x-forwarded-proto", "https")], plain_http.PROXY),
        (HOUSE, [("x-real-ip", FAR)], plain_http.PROXY),
        # a named proxy: its client is judged
        (PROXY, [("x-forwarded-for", HOUSE)], plain_http.OFF),
        (PROXY, [("x-forwarded-for", FAR)], plain_http.FAR),
        (PROXY, [("x-forwarded-for", f"{HOUSE}, {FAR}")], plain_http.FAR),
        (PROXY, [("x-forwarded-for", HOUSE), ("x-forwarded-for", FAR)], plain_http.FAR),
        (PROXY, [("x-forwarded-for", "[2001:db8::7]:443")], plain_http.FAR),
        (PROXY, [("x-forwarded-for", "not an address")], plain_http.FAR),
        (PROXY, [("x-forwarded-for", "127.0.0.1")], plain_http.OFF),
        (PROXY, [("x-forwarded-proto", "http")], plain_http.SILENT),
        (PROXY, [("forwarded", f"for={FAR}")], plain_http.SILENT),
        (PROXY, [], plain_http.OFF),
    ],
)
def test_a_plain_request_is_judged_by_its_client(peer: str, headers: list[tuple[str, str]], why: str | None) -> None:
    trusted = netguard.parse_networks(["172.18.0.0/16"])
    off = plain_door.judge(peer, headers, trusted, allowed=False)
    assert (off.why if off else None) == why
    # turned on, a machine of the house is answered, and nothing else changes
    on = plain_door.judge(peer, headers, trusted, allowed=True)
    assert (on.why if on else None) == (None if why == plain_http.OFF else why)


def test_off_by_default_a_console_of_the_house_is_refused(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console = _client(app, HOUSE)
    for method, path in (
        ("GET", "/.well-known/lantern"),
        ("GET", "/api/lantern/v1"),
        ("GET", "/api/lantern/v1/apps"),
        ("POST", "/api/lantern/v1/pairing"),
        ("GET", "/api/link/v1"),
    ):
        answer = console.request(method, path)
        assert (answer.status_code, answer.json()["code"]) == (403, "https_required"), path
        assert answer.headers["content-type"].startswith("application/problem+json")
    assert _client(app, "127.0.0.1").get("/.well-known/lantern").status_code == 200  # the machine itself
    assert _client(app, HOUSE, "https://bridge.lan").get("/.well-known/lantern").status_code == 200


def test_turned_on_the_house_is_answered_and_tokens_are_bound(tmp_path: Path) -> None:
    app = _bridge(tmp_path, "plain_http = true")
    console = _client(app, HOUSE)
    hello = console.get("/.well-known/lantern").json()
    assert hello["auth"]["bearer_only"] is False
    body = {"schema": 1, "device": "Mira's console", "scopes": ["library"]}
    refused = console.post("/api/lantern/v1/pairing", json=body)
    assert (refused.status_code, refused.json()["code"]) == (400, "key_required")
    key = DeviceKey.generate()
    with_key = {**body, "key": {"alg": "ed25519", "public_key": base64.b64encode(key.public).decode()}}
    assert console.post("/api/lantern/v1/pairing", json=with_key).status_code == 200
    for host in (FAR, "2001:db8::7"):
        answer = _client(app, host).get("/.well-known/lantern")
        assert (answer.status_code, answer.json()["code"]) == (403, "https_required")
    # over HTTPS nothing is bound
    secure = _client(app, HOUSE, "https://bridge.lan").get("/.well-known/lantern").json()
    assert secure["auth"]["bearer_only"] is True


def test_a_bridge_behind_a_named_https_proxy_loses_nothing(tmp_path: Path) -> None:
    app = _bridge(tmp_path, 'trusted_proxies = ["172.18.0.0/16"]')
    forwarded = {"x-forwarded-proto": "https", "x-forwarded-for": FAR}
    hello = _client(app, PROXY).get("/.well-known/lantern", headers=forwarded)
    assert hello.status_code == 200 and hello.json()["auth"]["bearer_only"] is True
    plain = {"x-forwarded-proto": "http", "x-forwarded-for": FAR}
    assert _client(app, PROXY).get("/.well-known/lantern", headers=plain).status_code == 403


def test_the_bridge_says_what_to_set_when_it_refuses(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    runtime = app.state.runtime
    forwarded = {"x-forwarded-proto": "https", "x-forwarded-for": FAR}
    assert _client(app, PROXY).get("/.well-known/lantern", headers=forwarded).status_code == 403
    check = next(c for c in health.run(runtime) if c.name == "https")
    assert (check.status, check.code) == (health.WARN, plain_http.PROXY)
    item = next(item for one, item in attention.checks(runtime) if one.name == "https")
    assert item.fields["line"] == 'trusted_proxies = ["172.18.0.5/32"]'


def test_the_pages_show_what_to_set(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    app = _bridge(tmp_path)
    admin = _admin(TestClient(app, client=("127.0.0.1", 50000), follow_redirects=False))
    forwarded = {"x-forwarded-proto": "https", "x-forwarded-for": FAR}
    assert _client(app, PROXY).get("/.well-known/lantern", headers=forwarded).status_code == 403
    assert 'trusted_proxies = ["172.18.0.5/32"]' in caplog.text
    # whoever runs the bridge is not shut out with the consoles: the administration answers through that same proxy
    assert _client(app, PROXY).get("/admin/login", headers=forwarded).status_code == 200
    for path in ("/admin/", "/admin/status"):
        page = admin.get(path, follow_redirects=True)
        assert page.status_code == 200, path
        assert "trusted_proxies = [&#34;172.18.0.5/32&#34;]" in page.text, path


def test_a_stranger_from_outside_raises_no_alarm(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    assert _client(app, FAR).get("/.well-known/lantern").status_code == 403
    assert not [c for c in health.run(app.state.runtime) if c.name == "https"]


def test_discovery_needs_an_https_port(tmp_path: Path) -> None:
    for settings, announced in (
        ("", True),
        ("plain_http = true", False),
        ('plain_http = true\ntrusted_proxies = ["172.18.0.0/16"]', True),
    ):
        app = _bridge(tmp_path, settings)
        assert (app.state.runtime.announcer is not None) is announced, settings


def test_the_setting_is_kept_and_read(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('plain_http = "yes"\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        load(config)
    config.write_text("plain_http = true\n", encoding="utf-8")
    assert load(config).plain_http and "plain_http = true" in load(config).to_toml()
    config.write_text("", encoding="utf-8")
    assert not load(config).plain_http and "plain_http" not in load(config).to_toml()


def test_a_proxy_on_the_machine_is_believed_as_the_web_server_believes_it(tmp_path: Path) -> None:
    """`served` is what uvicorn runs: a proxy on 127.0.0.1 works over HTTPS, its plain requests judged by their
    client."""
    app = plain_door.served(_bridge(tmp_path, "plain_http = true"))
    proxy = TestClient(app, base_url="http://bridge.lan", client=("127.0.0.1", 50000))

    def asked(forwarded_for: str, proto: str) -> int:
        told = {"x-forwarded-for": forwarded_for, "x-forwarded-proto": proto}
        return int(proxy.get("/.well-known/lantern", headers=told).status_code)

    assert asked(FAR, "https") == 200
    assert asked(HOUSE, "http") == 200
    assert asked(FAR, "http") == 403
