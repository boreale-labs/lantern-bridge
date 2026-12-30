# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Whether an https address the operator has leads to this bridge, for the setup guide.

It asks the address for the card every bridge answers at `twins.PATH` and compares the id. A certificate the operator
made is as good as any: a console asks once whether its key is recognised, so it is said, not refused.
"""

from __future__ import annotations

from urllib.parse import urlsplit

import httpx

from lantern_bridge import twins

OK = "ok"  # this bridge, with a certificate every program accepts
OWN = "own"  # this bridge, with a certificate its machine alone vouches for
OTHER = "other"  # something answers, and it is not this bridge
SILENT = "silent"  # nothing answers
NOT_HTTPS = "not_https"

_MOST = 4096  # bytes of an answer


def origin(text: str) -> str:
    """`https://host[:port]` of what was typed (the scheme may be left out, a path is dropped); empty when it cannot be
    an https address."""
    text = text.strip()
    try:
        parts = urlsplit(text if "://" in text else f"https://{text}")
        port = parts.port
    except ValueError:
        return ""
    host = parts.hostname or ""
    if parts.scheme != "https" or not host or "@" in parts.netloc or any(c.isspace() for c in parts.netloc):
        return ""
    name = f"[{host}]" if ":" in host else host
    return f"https://{name}" + (f":{port}" if port not in (None, 443) else "")


def _ask(address: str, uid: str, *, verify: bool, transport: httpx.BaseTransport | None) -> str:
    """OK, OTHER, or SILENT, for one way of reading the certificate."""
    try:
        with (
            httpx.Client(timeout=5.0, follow_redirects=False, verify=verify, transport=transport) as client,
            client.stream("GET", address + twins.PATH, headers={"User-Agent": "lantern-bridge"}) as reply,
        ):
            body = b""
            for chunk in reply.iter_bytes():
                body += chunk
                if len(body) > _MOST:
                    return OTHER
            status = reply.status_code
        said = httpx.Response(200, content=body).json() if status == 200 else None
    except (httpx.HTTPError, httpx.InvalidURL):
        return SILENT
    except ValueError:
        return OTHER
    return OK if isinstance(said, dict) and said.get("uid") == uid else OTHER


def look(address: str, uid: str, *, transport: httpx.BaseTransport | None = None) -> str:
    """What answers at `address` (an `origin`)."""
    if not address:
        return NOT_HTTPS
    found = _ask(address, uid, verify=True, transport=transport)
    if found != SILENT:
        return found
    # Nothing is sent and the card is public: reading it without checking the certificate tells a self-made one apart.
    found = _ask(address, uid, verify=False, transport=transport)
    return OWN if found == OK else found
