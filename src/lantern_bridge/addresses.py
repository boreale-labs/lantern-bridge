# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Which addresses the bridge may call when somebody else's name says where.

A webhook goes to an address an administrator typed, and a name can lead anywhere: to the machine next to the bridge,
to the page where a hosting provider keeps its secrets, to the bridge itself; and it can lead somewhere else tomorrow.
So the name is not judged, the address it gives is, each time, and the call goes to that very address (`webhooks.py`).

- An address of the internet: over HTTPS only.
- An address of the house (private, `localhost`, Tailscale): only when it was agreed to, that one, for that
  destination. HTTP is fine there.
- Never: link-local addresses (`169.254.169.254` is one), the other places where a cloud keeps its metadata, what is
  no address of a machine (multicast, reserved...), and the bridge itself.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Collection, Iterable
from dataclasses import dataclass

Address = ipaddress.IPv4Address | ipaddress.IPv6Address

PUBLIC, LOCAL, NEVER = "public", "local", "never"

_LOCAL = tuple(
    ipaddress.ip_network(net)
    for net in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "127.0.0.0/8",
        "100.64.0.0/10",  # Tailscale, and a provider's own network
        "::1/128",
        "fc00::/7",
    )
)
#: Where a cloud keeps what it knows of a machine, its keys included, outside of the link-local addresses.
_METADATA = frozenset(
    ipaddress.ip_address(text) for text in ("fd00:ec2::254", "100.100.100.200", "168.63.129.16", "192.0.0.192")
)
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
#: The only part of IPv6 where machines of the internet are, less the old tunnels, which hide an IPv4 address.
_UNICAST = ipaddress.ip_network("2000::/3")
_TUNNELS = (ipaddress.ip_network("2002::/16"), ipaddress.ip_network("2001::/32"))


def kind(address: Address) -> str:
    """`PUBLIC`, `LOCAL` or `NEVER`."""
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return kind(address.ipv4_mapped)
        if address in _NAT64:  # an IPv4 address of the internet as an IPv6-only network sees it, and nothing else
            inside = kind(ipaddress.IPv4Address(int(address) & 0xFFFFFFFF))
            return PUBLIC if inside == PUBLIC else NEVER
    if address in _METADATA:
        return NEVER
    if any(address in net for net in _LOCAL):
        return LOCAL
    if isinstance(address, ipaddress.IPv6Address) and (
        address not in _UNICAST or any(address in net for net in _TUNNELS)
    ):
        return NEVER
    return PUBLIC if address.is_global and not address.is_multicast and not address.is_reserved else NEVER


def parse(text: str) -> Address:
    """An address as the resolver gives it (`fe80::1%eth0`); an IPv4 address written as IPv6 is the IPv4 one."""
    address = ipaddress.ip_address(text.partition("%")[0])
    mapped = address.ipv4_mapped if isinstance(address, ipaddress.IPv6Address) else None
    return mapped or address


def of_this_machine(address: Address) -> bool:
    """Whether this machine answers at this address: only then can a socket take it."""
    if address.is_loopback:
        return True
    family = socket.AF_INET if address.version == 4 else socket.AF_INET6
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as probe:
            probe.bind((str(address), 0))
    except OSError:
        return False
    return True


#: Why an address is not called; the first of these that applies to an address of a name is the one that is said.
ITSELF, NOT_AGREED, NOT_HTTPS, FORBIDDEN = "itself", "local_address", "https_required", "forbidden_address"


@dataclass(frozen=True, slots=True)
class Verdict:
    usable: tuple[str, ...]  # the addresses to call, in the order the name gave them
    why: str | None  # when there is none: one of the reasons above
    local: tuple[str, ...]  # the addresses of the house among them, agreed to or not, for a person to agree to


def judge(
    addresses: Iterable[str], port: int, *, https: bool, agreed: Collection[str], own_port: int | None
) -> Verdict:
    """What may be called of the addresses a name gave. One that may not is left out: the call never goes to it."""
    usable: list[str] = []
    local: list[str] = []
    reasons: set[str] = set()
    for text in dict.fromkeys(addresses):
        address = parse(text)
        what, plain = kind(address), str(address)
        if what == NEVER:
            reasons.add(FORBIDDEN)
        elif port == own_port and of_this_machine(address):
            reasons.add(ITSELF)
        elif what == LOCAL:
            local.append(plain)
            if plain in agreed:
                usable.append(plain)
            else:
                reasons.add(NOT_AGREED)
        elif https:
            usable.append(plain)
        else:
            reasons.add(NOT_HTTPS)
    why = next((r for r in (ITSELF, NOT_AGREED, NOT_HTTPS, FORBIDDEN) if r in reasons), FORBIDDEN)
    return Verdict(tuple(usable), None if usable else why, tuple(local))
