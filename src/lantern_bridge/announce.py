# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Being found on the local network (Lantern § 4.1).

A client that has no address to type asks the network: a datagram on UDP 47115 (the SDK's responder answers it
with the server's uid, name, port and base) and a DNS-SD advertisement, ``_lantern._tcp``, with the TXT keys
``uid``, ``path`` and ``v``. Both are hints and nothing more: a client trusts the bridge only through TLS and
pairing, and the answer carries what the handshake already gives anyone who reaches the server (its name and uid).

The announcement tells the HTTPS port a client must use, which is the port of the reverse proxy in front of the
bridge, not the one the bridge listens on (``announce_port``, 443 by default). Docker's default network hides the
LAN from the container: the multicast never leaves it, so the bridge says so in its log and
docs/administration.md says how to publish the announcement (host network).

Nothing here is needed to serve: a failure to bind, to find an address or to import the DNS-SD package is logged and
the bridge goes on without that half.
"""

from __future__ import annotations

import contextlib
import logging
import socket
import threading
from typing import Any

from lantern.discovery import PORT
from lantern.server import LanternApp
from lantern.server.discovery import DiscoveryResponder, advertise_dnssd

log = logging.getLogger("lantern_bridge.announce")

_PROBES = (("192.0.2.1", socket.AF_INET), ("2001:db8::1", socket.AF_INET6))  # documentation addresses: nothing is sent


def lan_addresses() -> list[str]:
    """The addresses this host would use to reach a local network: the source address of a routed UDP socket (it
    sends nothing), one per family that has a route. Empty without any network."""
    found: list[str] = []
    for target, family in _PROBES:
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as sock:
                sock.connect((target, 9))
                address = str(sock.getsockname()[0]).partition("%")[0]
        except OSError:
            continue
        if address and not address.startswith(("0.", "::")) and address not in found:
            found.append(address)
    return found


class Announcer:
    """The datagram responder and the DNS-SD advertisement of one Lantern server, started and stopped with it."""

    def __init__(self, app: LanternApp, https_port: int, *, udp_port: int = PORT) -> None:
        self.app = app
        self.https_port = https_port
        self.udp_port = udp_port
        self.responder: DiscoveryResponder | None = None
        self.zeroconf: Any = None
        self._thread: threading.Thread | None = None
        self._stopped = threading.Event()

    def start(self) -> None:
        """Binds the responder now (a failure is logged) and registers the advertisement in a thread: the
        registration waits for the network's probes for about a second and must not hold the start."""
        try:
            # Every interface: clients ask with the limited broadcast (255.255.255.255), which a socket bound to one
            # address never hears, and a home server often has several networks. Only local addresses are answered.
            self.responder = DiscoveryResponder(
                self.app,
                self.https_port,
                port=self.udp_port,
                host="0.0.0.0",  # noqa: S104
            ).start()
            log.info(
                "answering discovery datagrams on UDP %d (announced HTTPS port %d)",
                self.responder.port,
                self.https_port,
            )
        except OSError as error:
            log.warning("discovery datagrams are not answered: %s", error)
        self._thread = threading.Thread(target=self._advertise, name="lantern-bridge-dnssd", daemon=True)
        self._thread.start()

    def _advertise(self) -> None:
        addresses = lan_addresses()
        if not addresses:
            log.warning("no network address found: the bridge is not advertised with DNS-SD")
            return
        try:
            zeroconf = advertise_dnssd(self.app, self.https_port, addresses)
        except ImportError as error:
            log.warning("DNS-SD is not advertised: %s", error)
            return
        except Exception as error:  # noqa: BLE001 - zeroconf raises OSError, NonUniqueNameException, more
            log.warning("DNS-SD is not advertised: %s", error)
            return
        if self._stopped.is_set():  # stopped while registering
            with contextlib.suppress(Exception):
                zeroconf.close()
            return
        self.zeroconf = zeroconf
        log.info("advertised as _lantern._tcp on %s, HTTPS port %d", ", ".join(addresses), self.https_port)
        log.debug("a bridge in a container on Docker's default network is advertised with the container's address")

    def stop(self) -> None:
        self._stopped.set()
        if self.responder is not None:
            self.responder.stop()
            self.responder = None
        if self._thread is not None:
            self._thread.join(timeout=5)
        if self.zeroconf is not None:
            with contextlib.suppress(Exception):
                self.zeroconf.close()
            self.zeroconf = None
