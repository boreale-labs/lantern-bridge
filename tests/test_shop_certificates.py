# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A shop with a certificate nobody vouches for: nothing is sent to it until someone accepts its key.

The shops here are real HTTPS servers on this machine, with certificates made for the test by `openssl`.
"""

from __future__ import annotations

import json
import shutil
import ssl
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from lantern.server import MemoryLibrary
from lantern.spki import short, spki_sha256
from lantern.uid import new_uid

from lantern_bridge import admin as admin_package
from lantern_bridge import health
from lantern_bridge.admin import attention
from lantern_bridge.admin.i18n import FR
from lantern_bridge.app import make_app
from lantern_bridge.config import Config, ConfigError, OwnfoilSource, ShopSource, TinfoilSource, load, save
from lantern_bridge.runtime import Runtime
from lantern_bridge.sources import certificates
from lantern_bridge.sources.aerofoil import AeroFoil
from lantern_bridge.sources.certificates import Door, Guard, Untrusted
from lantern_bridge.sources.ownfoil import Ownfoil
from lantern_bridge.sources.tinfoil import CertificateBlocked, Shop, UpstreamError
from test_admin import _admin, _csrf

pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="the certificates are made by openssl")

NAME = "Calm Tide [0100CCCC00000000][v0].nsp"
INDEX = json.dumps({"files": [{"url": f"games/{NAME}", "size": 10}]}).encode()


@dataclass(frozen=True)
class Pair:
    """A certificate and its key."""

    cert: Path
    key: Path

    @property
    def spki(self) -> str:
        return spki_sha256(self.cert.read_text())


def _openssl(*args: str) -> None:
    subprocess.run(["openssl", *args], check=True, capture_output=True)


class Forge:
    """Makes certificates: self-signed ones, and ones an authority of the test signs."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.authority = self.self_signed("authority", name="Test authority", ca=True)

    def _key(self, name: str) -> Path:
        path = self.folder / f"{name}.key"
        if not path.exists():
            _openssl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(path))
        return path

    def self_signed(self, file: str, *, name: str = "shop", ca: bool = False, key: str = "") -> Pair:
        pair = Pair(self.folder / f"{file}.pem", self._key(key or file))
        extra = "keyUsage=critical,keyCertSign,cRLSign" if ca else "subjectAltName=IP:127.0.0.1"
        _openssl(
            *("req", "-x509", "-new", "-key", str(pair.key), "-out", str(pair.cert), "-days", "30"),
            *("-subj", f"/CN={name}", "-addext", extra),
        )
        return pair

    def signed(self, file: str, *, key: str = "", address: str = "127.0.0.1") -> Pair:
        """A certificate the test's authority signs."""
        pair, request, ext = Pair(self.folder / f"{file}.pem", self._key(key or file)), *self._files(file)
        _openssl("req", "-new", "-key", str(pair.key), "-out", str(request), "-subj", "/CN=shop")
        ext.write_text(
            f"subjectAltName=IP:{address}\nauthorityKeyIdentifier=keyid\nsubjectKeyIdentifier=hash\n"
            "basicConstraints=CA:FALSE\n"
        )
        _openssl(
            *("x509", "-req", "-in", str(request), "-out", str(pair.cert), "-days", "30", "-extfile", str(ext)),
            *("-CA", str(self.authority.cert), "-CAkey", str(self.authority.key), "-set_serial", str(time.time_ns())),
        )
        return pair

    def _files(self, file: str) -> tuple[Path, Path]:
        return self.folder / f"{file}.csr", self.folder / f"{file}.ext"


@pytest.fixture(scope="module")
def forge(tmp_path_factory: pytest.TempPathFactory) -> Forge:
    return Forge(tmp_path_factory.mktemp("certificates"))


@dataclass
class Server:
    """An HTTPS shop that notes every request it reads; its certificate can be changed while it runs."""

    pair: Pair
    port: int = 0
    asked: list[tuple[str, str | None]] = field(default_factory=list)  # (path, Authorization)
    handshakes: int = 0
    stop: Callable[[], None] = lambda: None

    @property
    def url(self) -> str:
        return f"https://127.0.0.1:{self.port}/"


@pytest.fixture
def serve() -> Iterator[Callable[[Pair], Server]]:
    made: list[Server] = []

    def start(pair: Pair) -> Server:
        server = Server(pair)

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self) -> None:
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.load_cert_chain(server.pair.cert, server.pair.key)
                server.handshakes += 1
                self.request = context.wrap_socket(self.request, server_side=True)
                super().setup()

            def do_GET(self) -> None:
                server.asked.append((self.path, self.headers.get("Authorization")))
                self.send_response(200)
                self.send_header("Content-Length", str(len(INDEX)))
                self.end_headers()
                self.wfile.write(INDEX)

            def log_message(self, *_: object) -> None:
                pass

        class Quiet(ThreadingHTTPServer):
            daemon_threads = True

            def handle_error(self, *_: object) -> None:
                pass  # a refused certificate ends the handshake: that is the point

        http = Quiet(("127.0.0.1", 0), Handler)
        server.port = http.server_address[1]
        threading.Thread(target=http.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

        def stop() -> None:
            http.shutdown()
            http.server_close()

        server.stop = stop
        made.append(server)
        return server

    yield start
    for server in made:
        server.stop()


def _source(server: Server, pin: str | None = None, refuse: str | None = None) -> TinfoilSource:
    return TinfoilSource("shop", server.url, "me", "SHOP_TEST_PASSWORD", pin_spki=pin, refuse_spki=refuse)


def _shop(server: Server, guard: Guard, pin: str | None = None, refuse: str | None = None) -> Shop:
    door = Door(guard, _source(server).server, pin, refuse)
    return Shop(server.url, user="me", password="secret", door=door)


# The door.


def test_an_unknown_certificate_is_refused_and_nothing_is_sent(forge: Forge, serve: Callable[[Pair], Server]) -> None:
    pair = forge.self_signed("plain")
    server, guard = serve(pair), Guard()
    shop = _shop(server, guard)
    with pytest.raises(CertificateBlocked, match=r"^its certificate is not recognised, it is self-signed") as raised:
        shop.get(server.url)
    assert short(pair.spki) in str(raised.value)
    seen = guard.seen(_source(server).server)
    assert seen is not None and (seen.spki, seen.changed) == (pair.spki, False)
    with pytest.raises(CertificateBlocked):
        list(shop.stream("games/x"))
    assert server.asked == []  # not a path, not a login


def test_a_recognised_certificate_is_read_as_before(
    forge: Forge, serve: Callable[[Pair], Server], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", str(forge.authority.cert))
    server, guard = serve(forge.signed("good")), Guard()
    assert _shop(server, guard).get(server.url) == INDEX
    assert guard.seen(_source(server).server) is None and server.handshakes == 1  # no look on the side


def test_a_certificate_for_another_address_says_so(
    forge: Forge, serve: Callable[[Pair], Server], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", str(forge.authority.cert))
    server, guard = serve(forge.signed("elsewhere", address="192.0.2.7")), Guard()
    with pytest.raises(CertificateBlocked, match="made for another address"):
        _shop(server, guard).get(server.url)
    assert server.asked == []


def test_a_pinned_key_is_accepted_and_its_renewed_certificate_too(
    forge: Forge, serve: Callable[[Pair], Server]
) -> None:
    pair = forge.self_signed("renewed")
    server, guard = serve(pair), Guard()
    assert _shop(server, guard, pair.spki).get(server.url) == INDEX
    server.pair = forge.self_signed("renewed-again", key="renewed")  # another certificate, the same key
    assert server.pair.cert.read_text() != pair.cert.read_text()
    assert _shop(server, guard, pair.spki).get(server.url) == INDEX
    assert server.asked[0][1] is not None  # the login goes to the key that was accepted


def test_another_key_after_a_pin_blocks_the_shop(forge: Forge, serve: Callable[[Pair], Server]) -> None:
    old, new = forge.self_signed("old"), forge.self_signed("new")
    server, guard = serve(new), Guard()
    with pytest.raises(CertificateBlocked, match="changed"):
        _shop(server, guard, old.spki).get(server.url)
    seen = guard.seen(_source(server).server)
    assert seen is not None and seen.changed and not seen.recognised and seen.spki == new.spki
    assert server.asked == []


def test_a_recognised_certificate_does_not_pass_over_a_pin_but_the_page_can_say_it_is(
    forge: Forge, serve: Callable[[Pair], Server], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", str(forge.authority.cert))
    server, guard = serve(forge.signed("official")), Guard()
    with pytest.raises(CertificateBlocked, match="changed"):
        _shop(server, guard, forge.self_signed("former").spki).get(server.url)
    seen = guard.seen(_source(server).server)
    assert seen is not None and seen.recognised
    assert server.asked == []


def test_trust_for_now_ends_when_it_is_taken_back_open_connections_included(
    forge: Forge, serve: Callable[[Pair], Server]
) -> None:
    pair = forge.self_signed("passing")
    server, guard = serve(pair), Guard()
    key = _source(server).server
    shop = _shop(server, guard)
    guard.trust(key, pair.spki)
    assert shop.get(server.url) == INDEX and shop.get(server.url) == INDEX
    assert server.handshakes == 1  # one connection, kept open
    guard.forget(key)
    with suppress(CertificateBlocked, UpstreamError):
        shop.get(server.url)
    with pytest.raises(CertificateBlocked):
        shop.get(server.url)
    assert len(server.asked) == 2


def test_a_decision_does_not_follow_a_source_to_another_address(forge: Forge, serve: Callable[[Pair], Server]) -> None:
    pair = forge.self_signed("moved")
    first, second, guard = serve(pair), serve(pair), Guard()
    guard.trust(_source(first).server, pair.spki)
    assert _shop(first, guard).get(first.url) == INDEX
    with pytest.raises(CertificateBlocked):
        _shop(second, guard).get(second.url)


def test_a_refused_key_says_it_was_refused(forge: Forge, serve: Callable[[Pair], Server]) -> None:
    pair = forge.self_signed("unwanted")
    server = serve(pair)
    with pytest.raises(CertificateBlocked, match="was refused"):
        _shop(server, Guard(), refuse=pair.spki).get(server.url)


def test_an_aerofoil_login_and_an_ownfoil_feed_wait_for_the_key_too(
    forge: Forge, serve: Callable[[Pair], Server]
) -> None:
    server, guard = serve(forge.self_signed("others")), Guard()
    key = _source(server).server
    aero = AeroFoil(server.url, user="me", password="secret", door=Door(guard, key))
    for call in (aero.cheats, aero.saves):  # the first signs in with a form, the second with a Basic login
        with pytest.raises(CertificateBlocked):
            call()
    shop, stop = Ownfoil(server.url, user="me", password="secret", door=Door(guard, key)), threading.Event()
    before = server.handshakes
    feed = threading.Thread(target=shop.watch, args=(lambda: None, stop), daemon=True)
    feed.start()
    for _ in range(200):
        if server.handshakes >= before + 2:  # the refused one, and the look
            break
        time.sleep(0.02)
    stop.set()
    feed.join(5)
    assert not feed.is_alive() and server.handshakes >= before + 2 and server.asked == []


def test_a_door_never_hands_over_a_connection_it_could_not_check() -> None:
    door = Door(Guard(), ("shop", "shop.test", 443), "ab" * 32)
    with pytest.raises(Untrusted):
        door.wrap_bio(ssl.MemoryBIO(), ssl.MemoryBIO(), server_hostname="shop.test")
    # The context itself stays a strict one: a caller that would go around `wrap_socket` gets the usual check
    assert door.verify_mode is ssl.CERT_REQUIRED and door.check_hostname


# The settings.


def _config(tmp_path: Path, source: TinfoilSource | OwnfoilSource) -> Path:
    path = tmp_path / "state" / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    save(path, Config(uid=new_uid(), atlas=False, update_check=False, sources=[source]))
    return path


def test_the_keys_are_kept_in_the_settings(tmp_path: Path) -> None:
    source = OwnfoilSource("own", "https://own.test/", pin_spki="ab" * 32, refuse_spki="cd" * 32)
    path = _config(tmp_path, source)
    assert load(path).sources == [source]
    path.write_text(path.read_text().replace("ab" * 32, ":".join(["AB"] * 32)))
    assert load(path).sources == [source]  # as openssl prints it


@pytest.mark.parametrize(
    ("url", "keys"),
    [
        ("https://own.test/", 'pin_spki = "abc"'),
        ("https://own.test/", "pin_spki = 3"),
        ("https://own.test/", f'pin_spki = "{"ab" * 32}"\nrefuse_spki = "{"ab" * 32}"'),
        ("http://own.test/", f'pin_spki = "{"ab" * 32}"'),
    ],
)
def test_a_key_that_cannot_be_is_refused(tmp_path: Path, url: str, keys: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text(f'schema = 1\n[[sources]]\nid = "own"\nkind = "ownfoil"\nurl = "{url}"\n{keys}\n')
    with pytest.raises(ConfigError):
        load(path)


# The runtime and the pages.


def test_a_blocked_shop_is_down_at_once_and_asks_for_a_decision(
    forge: Forge, serve: Callable[[Pair], Server], tmp_path: Path
) -> None:
    server = serve(forge.self_signed("blocked"))
    runtime = Runtime(Config(uid=new_uid(), atlas=False, sources=[_source(server)]), tmp_path, MemoryLibrary())
    try:
        runtime.cycle()
        assert runtime.stats.sources["shop"].reachable is False  # no three tries: it is not a hiccup
        assert [e.kind for e in runtime.history.events()].count("source_down") == 1
        assert health.overall(health.run(runtime)) == health.FAIL
        item = attention.collect(runtime, [], False)[0]
        assert "not recognised" in item.text and item.href == "/admin/sources#certificates"
    finally:
        runtime.stop()


def _pages(tmp_path: Path, server: Server, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, Path]:
    monkeypatch.setenv("SHOP_TEST_PASSWORD", "secret")
    path = _config(tmp_path, _source(server))
    app = make_app(load(path), tmp_path / "state", run=False, config_path=path)
    client = _admin(TestClient(app, client=("127.0.0.1", 50000), follow_redirects=False))
    _cycle(client)
    return client, path


def _cycle(client: TestClient) -> bool | None:
    runtime = client.app.state.runtime  # type: ignore[attr-defined]
    runtime.cycle()
    reachable: bool | None = runtime.stats.sources["shop"].reachable
    return reachable


def _decide(client: TestClient, action: str, spki: str) -> int:
    csrf = _csrf(client.get("/admin/sources").text)
    data = {"csrf": csrf, "action": action, "spki": spki}
    reply = client.post("/admin/config/sources/shop/certificate", data=data)
    return int(reply.status_code)


def test_the_page_warns_then_pins_then_blocks_a_changed_key(
    forge: Forge, serve: Callable[[Pair], Server], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, new = forge.self_signed("page-old"), forge.self_signed("page-new")
    server = serve(old)
    client, path = _pages(tmp_path, server, monkeypatch)
    page = client.get("/admin/sources").text
    assert short(old.spki) in page and old.spki in page and "Trust this time" in page and "Pin this key" in page
    assert server.asked == []
    assert _decide(client, "pin", new.spki) == 409  # not the key the shop shows
    assert _decide(client, "pin", old.spki) == 303
    assert load(path).sources[0].pin_spki == old.spki  # type: ignore[union-attr]
    assert _cycle(client) is True and len(server.asked) == 1
    assert "Stop trusting it" in client.get("/admin/sources").text

    server.pair = new
    client.app.state.runtime.shops["shop"].close()  # type: ignore[attr-defined]  # the shop restarted
    client.post("/admin/config/undo", data={"csrf": _csrf(client.get("/admin/sources").text)})  # no pin…
    client.post("/admin/config/undo", data={"csrf": _csrf(client.get("/admin/sources").text)})  # …and again the pin
    assert _cycle(client) is False and len(server.asked) == 1
    page = client.get("/admin/sources").text
    assert short(new.spki) in page and short(old.spki) in page and "no longer shows the key you trusted" in page

    assert _decide(client, "refuse", new.spki) == 303
    assert _cycle(client) is False and len(server.asked) == 1
    source = load(path).sources[0]
    assert isinstance(source, ShopSource) and (source.pin_spki, source.refuse_spki) == (old.spki, new.spki)
    assert "You refused this key" in client.get("/admin/sources").text
    assert _decide(client, "pin", new.spki) == 303  # a refusal can be taken back
    assert _cycle(client) is True
    source = load(path).sources[0]
    assert isinstance(source, ShopSource) and (source.pin_spki, source.refuse_spki) == (new.spki, None)
    assert _decide(client, "forget", new.spki) == 303
    assert _cycle(client) is False


def test_trust_this_time_writes_nothing_and_outlives_a_reload_not_a_restart(
    forge: Forge, serve: Callable[[Pair], Server], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pair = forge.self_signed("page-once")
    server = serve(pair)
    client, path = _pages(tmp_path, server, monkeypatch)
    before = path.read_text()
    assert _decide(client, "once", pair.spki) == 303
    assert path.read_text() == before
    assert _cycle(client) is True
    csrf = _csrf(client.get("/admin/config").text)
    client.post("/admin/config/settings", data={"csrf": csrf, "name": "Another name", "rate": "0"})
    assert _cycle(client) is True
    page = client.get("/admin/sources").text
    assert "trusted until a restart" in page
    again = make_app(load(path), tmp_path / "state", run=False, config_path=path)
    again.state.runtime.cycle()
    assert again.state.runtime.stats.sources["shop"].reachable is False


def test_only_an_administrator_decides_and_the_action_must_exist(
    forge: Forge, serve: Callable[[Pair], Server], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lantern_bridge.admin.permissions import minimum

    pair = forge.self_signed("page-roles")
    client, _ = _pages(tmp_path, serve(pair), monkeypatch)
    assert minimum("POST", "/admin/config/sources/shop/certificate") == "admin"
    assert _decide(client, "always", pair.spki) == 404
    assert client.post("/admin/config/sources/shop/certificate", data={"action": "pin"}).status_code == 403


def test_trying_a_shop_that_is_not_saved_shows_its_key_and_remembers_nothing(
    forge: Forge, serve: Callable[[Pair], Server], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pair = forge.self_signed("page-try")
    known, other = serve(forge.self_signed("page-known")), serve(pair)
    client, _ = _pages(tmp_path, known, monkeypatch)
    form = {"csrf": _csrf(client.get("/admin/sources").text), "kind": "ownfoil", "id": "shop", "where": other.url}
    page = client.post("/admin/config/sources/probe", data=form).text
    assert short(pair.spki) in page and other.asked == []
    assert short(pair.spki) not in client.get("/admin/sources").text


def test_the_reasons_and_the_pages_words_are_translated() -> None:
    for text in certificates.REASONS:
        assert text in FR, text


def test_every_block_of_the_style_sheet_is_closed() -> None:
    """One left open in a media query silently drops the rules after it for the people it does not match."""
    sheet = Path(admin_package.__file__).parent / "static" / "app.css"
    assert sheet.read_text().count("{") == sheet.read_text().count("}")
