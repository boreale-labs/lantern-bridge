# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The key of the certificate the bridge meets at its own https address, when the settings name none (tls.py): a
reverse proxy holds the certificate, and the approval pages have nothing to compare otherwise.

Only the address the settings give is asked, never one a request came by; the certificate is verified, and what
answers must be this very bridge. In doubt nothing is kept. What the bridge sees from inside may differ from what a
console sees (a name of the local network, a CDN, several certificates): the pages say where the key was read, and
it goes into no link, which a console would pin.
"""

from __future__ import annotations

import logging
import threading
from urllib.parse import urlsplit

import httpx
from lantern.spki import short, spki_sha256

from lantern_bridge import twins
from lantern_bridge.channel import address_of
from lantern_bridge.config import Config

log = logging.getLogger("lantern_bridge.serving_key")

AGAIN = 3600.0  # seconds between two readings, to follow a renewal
SOON = 60.0  # after one that gave nothing
_MOST = 4096  # bytes of the card


class ServingKey:
    """The last reading; `read` in a thread of its own, never while a page is made."""

    def __init__(self, config: Config, *, transport: httpx.BaseTransport | None = None) -> None:
        named = config.tls_spki is not None or config.tls_certificate is not None
        self.address = None if named else address_of(config)
        self.uid = config.uid
        self.transport = transport
        self.found: str | None = None  # the short fingerprint

    @property
    def host(self) -> str:
        return urlsplit(self.address or "").netloc

    def read(self) -> str | None:
        found = None
        if self.address is not None:
            try:
                found = self._ask()
            except (httpx.HTTPError, httpx.InvalidURL, ValueError, OSError) as error:
                log.debug("the certificate at this bridge's address cannot be read: %s", type(error).__name__)
        self.found = found
        return found

    def _ask(self) -> str | None:
        assert self.address is not None  # noqa: S101
        with (
            httpx.Client(timeout=5.0, follow_redirects=False, transport=self.transport) as client,
            client.stream("GET", self.address.rstrip("/") + twins.PATH) as reply,
        ):
            stream = reply.extensions.get("network_stream")
            tls_of = stream.get_extra_info("ssl_object") if stream is not None else None
            der = tls_of.getpeercert(binary_form=True) if tls_of is not None else None
            body = b""
            for chunk in reply.iter_bytes():
                body += chunk
                if len(body) > _MOST:
                    return None
            if reply.status_code != 200 or not der:
                return None
        said = httpx.Response(200, content=body).json()
        if not isinstance(said, dict) or said.get("uid") != self.uid:
            return None
        return short(spki_sha256(der))

    def run(self, stop: threading.Event) -> None:
        if self.address is None:
            return
        wait = 5.0  # the server is not listening yet when the threads start
        while not stop.wait(wait):
            wait = AGAIN if self.read() is not None else SOON
