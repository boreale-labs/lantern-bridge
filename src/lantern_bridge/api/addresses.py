# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The addresses a token may be limited to. No list: the token is taken from wherever the API answers. A list only
narrows that: ``lan_only`` and HTTPS are looked at first, by the gate.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Collection

#: Addresses or networks in one list.
MOST = 16


def parse(text: str | Collection[str]) -> tuple[str, ...]:
    """A list as typed (spaces, commas or lines) in its one form, each address or network once. ValueError with the
    part that is neither; more than `MOST` of them is the caller's to say."""
    parts = text.replace(",", " ").split() if isinstance(text, str) else list(text)
    found: dict[str, None] = {}
    for part in parts:
        if "%" in part:  # a zone means something on one machine only
            raise ValueError(part)
        try:
            network = ipaddress.ip_network(part.strip(), strict=False)
        except ValueError:
            raise ValueError(part) from None
        alone = network.prefixlen == network.max_prefixlen
        found[str(network.network_address) if alone else str(network)] = None
    return tuple(found)


def allows(networks: Collection[str], address: str) -> bool:
    """Whether a token limited to `networks` is taken from `address`. One that cannot be read is nobody's."""
    if not networks:
        return True
    try:
        client = ipaddress.ip_address(address.split("%", maxsplit=1)[0])
    except ValueError:
        return False
    if isinstance(client, ipaddress.IPv6Address) and client.ipv4_mapped is not None:
        client = client.ipv4_mapped
    return any(client in ipaddress.ip_network(one) for one in networks)


def narrows(new: Collection[str], old: Collection[str]) -> bool:
    """Whether `new` lets in nothing that `old` did not."""
    if not old:
        return True
    if not new:
        return False
    had = [ipaddress.ip_network(one) for one in old]

    def inside(one: str) -> bool:
        network = ipaddress.ip_network(one)
        return any(
            network.version == other.version and network.subnet_of(other)  # type: ignore[arg-type]
            for other in had
        )

    return all(inside(one) for one in new)
