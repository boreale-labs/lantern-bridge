"""Who may reach the administration pages, from where, under which name: the address of the client (behind a
proxy it is the proxy that is seen), the `Host` header, and whether the browser speaks HTTPS."""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Sequence
from typing import Any

from lantern_bridge import nearby

Network = ipaddress.IPv4Network | ipaddress.IPv6Network

#: Names that cannot be reached from outside: a DNS rebinding attack needs a name of the attacker's own.
_PRIVATE_SUFFIXES = (".local", ".lan", ".home", ".home.arpa", ".internal", ".localdomain", ".localhost")


def parse_networks(values: Iterable[str]) -> list[Network]:
    """Addresses and networks (`192.168.1.0/24`, `fd00::/8`, `10.0.0.5`); raises ValueError on a bad one."""
    return [ipaddress.ip_network(value.strip(), strict=False) for value in values]


def _address(text: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address((text or "").strip().split("%")[0])
    except ValueError:
        return None


def within(text: str | None, networks: Sequence[Network]) -> bool:
    address = _address(text)
    return address is not None and any(address in network for network in networks)


def _forwarded(text: str) -> str | None:
    """An address as a proxy writes it: some add its port (`192.0.2.7:4711`, `[2001:db8::7]:4711`)."""
    host = text.strip().strip('"')
    if host.startswith("["):
        host = host[1:].partition("]")[0]
    elif host.count(":") == 1:
        host = host.partition(":")[0]
    address = _address(host)
    mapped = address.ipv4_mapped if isinstance(address, ipaddress.IPv6Address) else None
    return str(mapped or address) if address is not None else None


def client_address(peer: str | None, forwarded: Sequence[str], trusted: Sequence[Network]) -> str:
    """The address of the client. `X-Forwarded-For` is believed only when the peer is a proxy we trust, and read
    from the right: the first address that is not one of ours is the client; a client cannot write past it.

    `forwarded` is every line of that header, in order: they are one list (RFC 9110 § 5.3), and a proxy may add its own
    line rather than go on with the one it was given. An address that cannot be read is nobody's (`?`), never the
    proxy's own, which is on the local network."""
    chain = [part for part in ",".join(forwarded).split(",") if part.strip()]
    if not within(peer, trusted) or not chain:
        return peer or "?"
    address = None
    for part in reversed(chain):
        if (address := _forwarded(part)) is None:
            return "?"
        if not within(address, trusted):
            return address
    return address or "?"


def counted_by(address: str) -> str:
    """What a limit counts by: an address, or the network of an IPv6 one (its owner has all of its /64)."""
    try:
        found = ipaddress.ip_address(address.partition("%")[0])
    except ValueError:
        return address
    if isinstance(found, ipaddress.IPv6Address):
        if found.ipv4_mapped is not None:
            return str(found.ipv4_mapped)
        return str(ipaddress.ip_network((found, 64), strict=False))
    return str(found)


def is_https(scheme: str, peer: str | None, forwarded_proto: str | None, trusted: Sequence[Network]) -> bool:
    if scheme == "https":
        return True
    return within(peer, trusted) and (forwarded_proto or "").split(",")[0].strip().lower() == "https"


def host_ok(header: str | None, allowed: Sequence[str]) -> bool:
    """Whether the `Host` header names this bridge. With a list, only those names. Without one, an address, a
    one-word name or a local suffix (`bridge.lan`): what a rebinding page on the internet cannot be called."""
    host = (header or "").strip().lower()
    if host.startswith("["):  # [::1]:8080
        host = host[1:].partition("]")[0]
    elif host.count(":") == 1:
        host = host.partition(":")[0]
    if not host:
        return False
    host = host.rstrip(".")
    if allowed:
        return host in {name.strip().lower().rstrip(".") for name in allowed}
    return _address(host) is not None or "." not in host or host.endswith(_PRIVATE_SUFFIXES)


def same_site_request(fetch_site: str | None, origin: str | None, host: str | None, forwarded_host: str | None) -> bool:
    """Whether a form was sent by one of our own pages (a page of another site cannot sign in, or set a preference).

    A modern browser says it in `Sec-Fetch-Site`; an older one gives an `Origin` to compare with the `Host` (or the
    one a trusted proxy forwards). A request with neither (a script, a test) is not a browser form and passes.
    """
    if fetch_site:
        return fetch_site.strip().lower() in ("same-origin", "none")
    if not origin:
        return True
    if origin == "null":
        return False
    name = origin.split("://", 1)[-1].lower()
    return name in {(host or "").lower(), (forwarded_host or "").lower()} - {""}


_WORD = nearby.HEADER.lower().encode()


class ForwardedScheme:
    """Gives a request the scheme its client used, when a proxy of `trusted_proxies` says it ended the TLS. Without
    it the address of the approval page (the QR code) would be `http://`, and the signature of a paired device,
    which covers the address it called, would never match. A bridge this one started calls it so too (`nearby`)."""

    def __init__(self, app: Any, trusted: Sequence[Network]) -> None:
        self.app, self.trusted = app, trusted

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http" and scope.get("scheme") == "http":
            word = next((v.decode("latin-1") for k, v in scope["headers"] if k == _WORD), None)
            if nearby.known(word):
                scope = {**scope, "scheme": "https"}
            peer = scope["client"][0] if scope.get("client") else None
            proto = next((v.decode("latin-1") for k, v in scope["headers"] if k == b"x-forwarded-proto"), None)
            if is_https("http", peer, proto, self.trusted):
                scope = {**scope, "scheme": "https"}
        await self.app(scope, receive, send)
