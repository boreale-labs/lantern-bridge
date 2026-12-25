# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Two bridges with one identity: what is left when a copy comes back on another machine and the first one still runs.

The consoles know a bridge by its id, so both would serve them, each with its own accounts, messages and saves. Every
bridge answers `PATH` with its id, which anybody reaching it already reads in the handshake, and `instance`, a word
drawn each time it starts. A bridge that finds its own id beside another `instance` is not alone. `restored` counts the
restorations each one comes from: the higher one is the newer, so the other is the one to stop.

It looks an hour apart, where a twin can be met: at the addresses the settings give for this bridge, and on the local
network when the bridge announces itself there. A bridge neither reaches is not seen: the restoration's own text says
to stop the old one first.
"""

from __future__ import annotations

import logging
import secrets
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx
from lantern.discovery import discover

from lantern_bridge.config import Config

log = logging.getLogger("lantern_bridge.twins")

PATH = "/.well-known/lantern-bridge"
SCHEMA = 1
SOON, EVERY = 90.0, 3600.0  # seconds before the first look, and between two
#: One lost answer does not make a twin disappear.
FORGET = 3
_MOST = 4096  # bytes of an answer


def card(uid: str, instance: str, restored: int, closed: bool = False) -> dict[str, Any]:
    """What a bridge answers at `PATH`. `closed`: another one took its place, and it serves nobody (`standby`)."""
    return {"schema": SCHEMA, "uid": uid, "instance": instance, "restored": restored, "closed": closed}


@dataclass(frozen=True, slots=True)
class Twin:
    address: str  # where it answered
    instance: str
    restored: int


def addresses(config: Config) -> list[str]:
    """The addresses the settings give for this bridge, without a path."""
    given = [config.mail.site, config.about.account_url]
    if config.sign_in is not None and config.sign_in.oidc is not None:
        given.append(config.sign_in.oidc.public_url)
    found = []
    for address in given:
        parts = urlsplit(address or "")
        if parts.scheme in ("http", "https") and parts.netloc:
            found.append(f"{parts.scheme}://{parts.netloc}")
    return list(dict.fromkeys(found))


def ask(address: str, uid: str, client: httpx.Client) -> Twin | None:
    """The bridge of this id that serves at an address; None when there is none, or when it does not say."""
    try:
        with client.stream("GET", address.rstrip("/") + PATH) as reply:
            if reply.status_code != 200:
                return None
            body = b""
            for chunk in reply.iter_bytes():
                body += chunk
                if len(body) > _MOST:
                    return None
        said = httpx.Response(200, content=body).json()
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        return None
    if not isinstance(said, dict) or said.get("uid") != uid or said.get("closed") is True:
        return None
    schema, instance, restored = said.get("schema"), said.get("instance"), said.get("restored")
    if not isinstance(schema, int) or isinstance(schema, bool) or not 1 <= schema <= SCHEMA:
        return None
    if not isinstance(instance, str) or not 1 <= len(instance) <= 64:
        return None
    count = restored if isinstance(restored, int) and not isinstance(restored, bool) else 0
    return Twin(address, instance, count)


def _client() -> httpx.Client:
    # Nothing is sent, and what is read is public: the certificate, often one the machine alone knows, proves nothing.
    return httpx.Client(timeout=5.0, follow_redirects=False, verify=False, headers={"User-Agent": "lantern-bridge"})  # noqa: S501


def on_the_network(uid: str) -> list[str]:
    """The addresses that answered the network's "who is there" with this id."""
    try:
        return [found.url for found in discover(timeout=2.0) if found.uid == uid]
    except (OSError, ValueError):
        return []


def look(
    config: Config,
    instance: str = "",
    *,
    client: httpx.Client | None = None,
    network: Callable[[str], Iterable[str]] = on_the_network,
) -> Twin | None:
    """Another bridge that lives with the id of these settings, or None."""
    asked = client or _client()
    try:
        places = addresses(config) + (list(network(config.uid)) if config.announce else [])
        for address in dict.fromkeys(places):
            found = ask(address, config.uid, asked)
            if found is not None and found.instance != instance:
                return found
    finally:
        if client is None:
            asked.close()
    return None


class Lookout:
    """Looks by itself, and remembers what it saw. One for the process: a change of settings makes no new bridge."""

    def __init__(self, config: Config, look: Callable[[Config, str], Twin | None] = look) -> None:
        self.config, self.instance, self._look = config, secrets.token_hex(8), look
        self.twin: Twin | None = None
        self._missed = 0

    def check(self) -> Twin | None:
        found = self._look(self.config, self.instance)
        if found is not None:
            if self.twin is None or self.twin.instance != found.instance:
                log.warning("another bridge answers with the identity of this one, at %s", found.address)
            self.twin, self._missed = found, 0
        elif self.twin is not None:
            self._missed += 1
            if self._missed >= FORGET:
                self.twin, self._missed = None, 0
        return self.twin

    def run(self, stop: threading.Event) -> None:
        wait = SOON
        while not stop.wait(wait):
            self.check()
            wait = SOON if self._missed else EVERY
