# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Being found on the local network: the setting, the datagram answer, the advertisement (spec § 4.1)."""

from __future__ import annotations

import json
import socket
import sys
from pathlib import Path

import pytest
from lantern.server import LanternApp, MemoryLibrary
from lantern.server import discovery as sdk_discovery
from zeroconf import ServiceInfo

from lantern_bridge import announce
from lantern_bridge.announce import Announcer, lan_addresses
from lantern_bridge.config import Config, ConfigError, load, save

UID = "0c9c2a8e-5d3a-4c7e-8b0a-6f1d2e3c4b5a"


def test_announce_is_on_by_default_on_the_proxys_port_and_is_kept_in_the_file(tmp_path: Path) -> None:
    config = Config(uid=UID)
    assert config.announce is True and config.announce_port == 443
    path = tmp_path / "config.toml"
    save(path, Config(uid=UID, announce=False, announce_port=8443))
    text = path.read_text()
    assert "announce = false" in text and "announce_port = 8443" in text
    again = load(path)
    assert again.announce is False and again.announce_port == 8443
    path.write_text(f'uid = "{UID}"\n')
    assert load(path).announce is True  # a file written before the setting existed


@pytest.mark.parametrize(
    "line", ['announce = "yes"', "announce_port = 0", "announce_port = 70000", "announce_port = true"]
)
def test_a_wrong_announce_setting_is_refused(tmp_path: Path, line: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text(f'uid = "{UID}"\n{line}\n')
    with pytest.raises(ConfigError):
        load(path)


def test_the_responder_answers_a_datagram_with_the_announced_port() -> None:
    app = LanternApp(MemoryLibrary(), uid=UID, name="Shelf")
    announcer = Announcer(app, 8443, udp_port=0)
    announcer.start()
    try:
        assert announcer.responder is not None
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(2)
            sock.sendto(b'{"schema":1,"lantern":"discover"}', ("127.0.0.1", announcer.responder.port))
            reply = json.loads(sock.recvfrom(2048)[0])
    finally:
        announcer.stop()
    assert reply["lantern"] == "server" and reply["uid"] == UID and reply["port"] == 8443 and reply["name"] == "Shelf"


def test_the_advertisement_is_registered_and_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[int, list[str]]] = []

    class Zc:
        closed = False

        def close(self) -> None:
            self.closed = True

    zc = Zc()

    def advertise(app: object, port: int, addresses: list[str]) -> Zc:
        calls.append((port, addresses))
        return zc

    monkeypatch.setattr(announce, "advertise_dnssd", advertise)
    monkeypatch.setattr(announce, "lan_addresses", lambda: ["192.168.1.20"])
    announcer = Announcer(LanternApp(MemoryLibrary(), uid=UID, name="Shelf"), 443, udp_port=0)
    announcer.start()
    announcer._thread.join(5)  # type: ignore[union-attr]
    assert calls == [(443, ["192.168.1.20"])] and announcer.zeroconf is zc
    announcer.stop()
    assert zc.closed and announcer.zeroconf is None


def test_a_host_without_address_or_package_still_starts(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(announce, "lan_addresses", list)
    announcer = Announcer(LanternApp(MemoryLibrary(), uid=UID, name="Shelf"), 443, udp_port=0)
    announcer.start()
    announcer._thread.join(5)  # type: ignore[union-attr]
    announcer.stop()
    assert announcer.zeroconf is None and "not advertised" in caplog.text


def test_lan_addresses_gives_addresses_or_nothing() -> None:
    for address in lan_addresses():
        socket.inet_pton(socket.AF_INET6 if ":" in address else socket.AF_INET, address)


def test_the_records_uid_is_the_servers(monkeypatch: pytest.MonkeyPatch) -> None:
    """The TXT record says who the server is (L-4.1-4): a client never takes the instance name for a uid."""
    records: list[dict[bytes, bytes | None]] = []

    class Zc:
        def register_service(self, info: ServiceInfo) -> None:
            records.append(dict(info.properties))

        def close(self) -> None: ...

    monkeypatch.setattr(sdk_discovery, "open_zeroconf", lambda *_: Zc())
    monkeypatch.setattr(announce, "lan_addresses", lambda: ["192.168.1.20"])
    announcer = Announcer(LanternApp(MemoryLibrary(), uid=UID, name="Shelf"), 443, udp_port=0)
    announcer.start()
    announcer._thread.join(5)  # type: ignore[union-attr]
    announcer.stop()
    assert [r[b"uid"] for r in records] == [UID.encode()]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="how the limited broadcast is heard is the system's")
def test_the_limited_broadcast_is_heard() -> None:
    """A client's default question goes to 255.255.255.255, which a socket bound to one address does not hear."""
    announcer = Announcer(LanternApp(MemoryLibrary(), uid=UID, name="Shelf"), 443, udp_port=0)
    announcer.start()
    try:
        assert announcer.responder is not None
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(2)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            try:
                sock.sendto(b'{"schema":1,"lantern":"discover"}', ("255.255.255.255", announcer.responder.port))
                data = sock.recvfrom(2048)[0]
            except TimeoutError:
                raise
            except OSError as error:
                pytest.skip(f"no network to broadcast on ({error})")
    finally:
        announcer.stop()
    assert json.loads(data)["uid"] == UID
