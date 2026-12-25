# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What a bridge started by another one, on the same machine, is told by it (`standin`): how to reach it without going
out, and which proxies stand before both.

A machine often cannot reach itself at the address the world knows it by. The stand-in then speaks to its host at a
loopback address, with the same `Host` and the same signature, and a word that only the two know, by which the host
takes the scheme of the address that was called. All of it comes in one variable of the environment, for one start.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from lantern_bridge.config import Config

VARIABLE = "LANTERN_BRIDGE_STAND_IN"
HEADER = "Lantern-Bridge-Stand-In"
#: What this process gives to those it starts.
WORD = secrets.token_urlsafe(32)


@dataclass(frozen=True, slots=True)
class Host:
    """The bridge that started this one."""

    name: str = ""
    door: str = ""  # http://127.0.0.1:8080
    word: str = field(default="", repr=False)
    origins: tuple[str, ...] = ()  # the addresses it is known by: `https://host` or `https://host:port`
    proxies: tuple[str, ...] = ()

    def dump(self) -> str:
        said = {"name": self.name, "door": self.door, "word": self.word}
        return json.dumps({"schema": 1, **said, "origins": self.origins, "proxies": self.proxies})


def read(text: str | None) -> Host | None:
    """What the variable says; None when it is not there, or not one this version understands."""
    try:
        said = json.loads(text or "")
    except ValueError:
        return None
    if not isinstance(said, dict) or said.get("schema") != 1:
        return None

    def texts(key: str) -> tuple[str, ...]:
        found = said.get(key)
        return tuple(x for x in found if isinstance(x, str)) if isinstance(found, list) else ()

    name, door, word = (str(said.get(key) or "") for key in ("name", "door", "word"))
    return Host(name, door, word, texts("origins"), texts("proxies"))


#: Who started this process, when a bridge did.
HOST = read(os.environ.get(VARIABLE))


def origin(url: httpx.URL | str) -> str:
    url = httpx.URL(url)
    return f"{url.scheme}://{url.netloc.decode('ascii')}".lower()


class Transport(httpx.HTTPTransport):
    """Carries the requests for the host to its loopback address."""

    def __init__(self, host: Host) -> None:
        super().__init__()
        self.host = host

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        door = httpx.URL(self.host.door)
        if request.url.scheme == "https":
            request.headers[HEADER] = self.host.word
        request.url = request.url.copy_with(scheme=door.scheme, host=door.host, port=door.port)
        return super().handle_request(request)


def client(url: str, timeout: Any) -> httpx.Client | None:
    """What reads `url`, when it is the host of this bridge; None: it is reached as any other."""
    if HOST is None or not HOST.door or origin(url) not in HOST.origins:
        return None
    return httpx.Client(timeout=timeout, follow_redirects=False, transport=Transport(HOST))


def proxies_of(config: Config) -> list[str]:
    """The proxies a bridge believes: those of its settings, and those of the machine it stands in on."""
    return [*config.trusted_proxies, *(HOST.proxies if HOST is not None else ())]


def known(given: str | None) -> bool:
    """Whether a request comes from a bridge this process started."""
    return given is not None and hmac.compare_digest(given.encode("latin-1", "replace"), WORD.encode())
