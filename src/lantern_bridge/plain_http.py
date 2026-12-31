# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Plain HTTP on a local network (SPEC.md § 2.6).

What is shared by the door (`plain_door.py`), the health checks and the pages: which address is of a local network,
and what came in plain HTTP.

The bridge serves HTTP and leaves HTTPS to a proxy. Unless its owner turned `plain_http` on, it answers Lantern in
HTTPS alone, and to the machine itself. Behind a proxy it judges the scheme and the address of its client, which it
learns from a proxy of `trusted_proxies` only: a request forwarded by any other is refused, so that a public proxy
never passes for a machine of the house.
"""

from __future__ import annotations

import ipaddress
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

#: Why a request is refused: the option is off; the address is not of a local network; a proxy the settings do not name
#: forwards it; a proxy they name does not say whom it speaks for.
OFF, FAR, PROXY, SILENT = "off", "far", "proxy", "silent"

#: `10/8`, `172.16/12`, `192.168/16` (RFC 1918), `100.64/10` (RFC 6598), `fc00::/7`, `fe80::/10` and loopback. No other
#: address is of a local network, `169.254/16` included.
LOCAL = tuple(
    ipaddress.ip_network(one)
    for one in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
    )
)
log = logging.getLogger("lantern_bridge.plain_http")

#: How many refusals are remembered, the latest first.
MOST = 8


def _address(text: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        address = ipaddress.ip_address((text or "").partition("%")[0])
    except ValueError:
        return None
    mapped = address.ipv4_mapped if isinstance(address, ipaddress.IPv6Address) else None
    return mapped or address


def is_local_network(text: str | None) -> bool:
    address = _address(text)
    return address is not None and any(address in network for network in LOCAL)


def is_loopback(text: str | None) -> bool:
    address = _address(text)
    return address is not None and address.is_loopback


@dataclass(frozen=True, slots=True)
class Refusal:
    why: str  # OFF, FAR, PROXY or SILENT
    peer: str  # who connected to the bridge
    client: str  # whom the request is from, as far as it can be said
    at: float = 0.0


class Watch:
    """What came in plain HTTP since the settings were last read, for the pages to say: nothing is kept on disk."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self.refusals: tuple[Refusal, ...] = ()
        self.consoles: frozenset[str] = frozenset()  # the devices whose last signed call came in plain HTTP

    def refused(self, refusal: Refusal) -> None:
        new = all((one.why, one.peer) != (refusal.why, refusal.peer) for one in self.refusals)
        if new and refusal.why == PROXY and is_local_network(refusal.peer):
            network = f"{refusal.peer}/{128 if ':' in refusal.peer else 32}"
            log.warning(
                "A request was refused: a proxy that the settings do not name forwards it in plain HTTP. "
                'If %s is your reverse proxy, add this line to the settings file: trusted_proxies = ["%s"]',
                refusal.peer,
                network,
            )
        kept = [one for one in self.refusals if (one.why, one.peer) != (refusal.why, refusal.peer)]
        self.refusals = (replace(refusal, at=self.clock()), *kept)[:MOST]

    def came(self, device: str, plain: bool) -> bool:
        """Notes how a device came; True the first time it comes in plain HTTP."""
        if plain and device not in self.consoles:
            self.consoles |= {device}
            return True
        if not plain and device in self.consoles:
            self.consoles -= {device}
        return False
