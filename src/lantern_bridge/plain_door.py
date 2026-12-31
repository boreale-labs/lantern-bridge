# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Who is answered in plain HTTP (SPEC.md § 2.6); `plain_http.py` says why.

`Door` runs behind `netguard.ForwardedScheme`, which has already made `https` of what a trusted proxy says it ended.

A proxy on the machine itself is believed without being named, as it always was: the web server does that before the
bridge sees the request (`served`), and writes the client it was told in the place of the proxy. `served` keeps who
connected, so that the door judges a same-machine proxy as one it trusts, and not its client as a proxy.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import Any

from fastapi.responses import JSONResponse
from lantern.server.http import ProblemError
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from lantern_bridge.admin import netguard
from lantern_bridge.mirroring import BLOBS, CHUNKS
from lantern_bridge.plain_http import FAR, OFF, PROXY, SILENT, Refusal, Watch, is_local_network, is_loopback

__all__ = ["FORWARDED", "PEER", "Door", "is_loopback", "judge", "served"]

#: What a proxy writes about the request it forwards.
FORWARDED = ("forwarded", "x-forwarded-for", "x-forwarded-proto", "x-forwarded-host", "x-real-ip")


def judge(
    peer: str | None,
    headers: Sequence[tuple[str, str]],
    trusted: Sequence[netguard.Network],
    *,
    allowed: bool,
) -> Refusal | None:
    """What a request in plain HTTP is refused for; None: it is answered. `headers`: names in lower case."""
    peer = peer or "?"
    named = {name for name, _ in headers if name in FORWARDED}
    client = peer
    if netguard.within(peer, trusted):
        chain = [value for name, value in headers if name == "x-forwarded-for"]
        if chain:
            client = netguard.client_address(peer, chain, trusted)
        elif named:
            return Refusal(SILENT, peer, "?")
    elif named:
        return Refusal(PROXY, peer, "?")
    if is_loopback(client) and is_loopback(peer):
        return None  # the machine itself
    if not is_local_network(client):
        return Refusal(FAR, peer, client)
    return None if allowed else Refusal(OFF, peer, client)


def _guarded(path: str, base: str) -> bool:
    """Lantern, and the channel of the linked bridges, which carries the same tokens. What a mirror gives is not of
    this (SPEC.md § 19)."""
    if path.startswith((BLOBS, CHUNKS)):
        return False
    return path == "/.well-known/lantern" or any(
        path == one or path.startswith(one + "/") for one in (base + "/v1", "/api/link")
    )


#: Who connected, in the scope of a request: the web server may write the client of a proxy over it.
PEER = "lantern_bridge.peer"
_MACHINE = netguard.parse_networks(["127.0.0.0/8", "::1/128"])


def served(app: Any) -> Any:
    """`app` as the web server is to run it, with `proxy_headers` off: what it would do by itself, the peer kept."""
    believed = ProxyHeadersMiddleware(app, trusted_hosts=os.environ.get("FORWARDED_ALLOW_IPS") or "127.0.0.1")

    async def keeping(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] in ("http", "websocket"):
            scope = {**scope, PEER: scope.get("client")}
        await believed(scope, receive, send)

    return keeping


_SAID = {
    OFF: "This server answers over HTTPS only.",
    FAR: "Plain HTTP is answered on the local network only.",
    PROXY: "A proxy this server does not know forwards this request: its owner has to name it in trusted_proxies.",
    SILENT: "The proxy in front of this server does not say whom it forwards: it has to send X-Forwarded-For.",
}


class Door:
    def __init__(
        self, app: Any, *, base: str, trusted: Sequence[netguard.Network], allowed: bool, watch: Watch
    ) -> None:
        self.app, self.base, self.trusted, self.allowed, self.watch = app, base, trusted, allowed, watch

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http" and scope.get("scheme") == "http" and _guarded(str(scope["path"]), self.base):
            connected = scope.get(PEER) or scope.get("client")
            peer = connected[0] if connected else None
            headers = [(k.decode("latin-1").lower(), v.decode("latin-1")) for k, v in scope["headers"]]
            if (refusal := judge(peer, headers, [*self.trusted, *_MACHINE], allowed=self.allowed)) is not None:
                self.watch.refused(refusal)
                error = ProblemError(403, "https_required", _SAID[refusal.why])
                response = JSONResponse(
                    error.document(),
                    error.status,
                    headers={"Cache-Control": "no-store"},
                    media_type="application/problem+json",
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
