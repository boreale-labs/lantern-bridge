# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What Resend tells of a message after it took it: it came back, or its reader called it spam.

Resend posts it to `PATH`, signed as Svix signs (https://docs.svix.com/receiving/verifying-payloads/how-manual). Anybody
can post there, so a call is worth nothing before its signature is checked, over the very bytes that came:

- without a secret kept for it, the address does not exist;
- what the headers alone show to be wrong or old is refused before the body is read; a body is short, soon there, and
  only so many are read at once, so a flood costs little and leaves nothing behind;
- a call older or newer than `TOLERANCE` is refused, and the same one is heard once (`Store.returned`);
- nobody is refused for the calls of another: behind a proxy they may share an address, and Resend's would be lost;
- a call may be about the message of another program of the same Resend account: it is one of ours when it carries the
  mark the bridge put on it (`ways.TAG`).

What it says is a person's: no log holds more than the kind of a message and the first characters of its id.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import hashlib
import hmac
import json
import logging
import re
import sqlite3
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from email.utils import parseaddr
from typing import TYPE_CHECKING

from fastapi import FastAPI, Request
from fastapi.responses import Response
from starlette.requests import ClientDisconnect

from lantern_bridge.mail.store import COMPLAINT, REFUSED
from lantern_bridge.mail.ways import TAG

if TYPE_CHECKING:
    from lantern_bridge.mail import Mail

log = logging.getLogger("lantern_bridge.mail")

PATH = "/webhooks/resend"
#: The events to choose at Resend; any other is thanked for and dropped.
EVENTS = ("email.bounced", "email.complained", "email.suppressed")
#: Seconds between the clock of Resend and this one, as the libraries of Svix have it.
TOLERANCE = 300
#: Bytes of a call, seconds to send it, and how many are read at once.
MOST, SOON, AT_ONCE = 64 * 1024, 10.0, 64
#: Seconds between two lines of the log about calls that are refused.
QUIET = 600.0

_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")  # no dot: it is what separates the parts that are signed
_TIME = re.compile(r"[0-9]{1,12}")
#: What a server says of the message, not of the address: the next one may arrive.
_OF_THE_MESSAGE = ("messagerejected", "contentrejected", "attachmentrejected", "messagetoolarge")


def signing_key(secret: str) -> bytes | None:
    """The key in a signing secret as Resend shows it (`whsec_…`); None for anything else."""
    given = secret.strip()
    if not given.startswith("whsec_"):
        return None
    try:
        key = base64.b64decode(given.removeprefix("whsec_"), validate=True)
    except (binascii.Error, ValueError):
        return None
    return key if 16 <= len(key) <= 128 else None


@dataclass(frozen=True, slots=True)
class Seal:
    """The three headers of a call."""

    id: str
    at: str
    signatures: str = field(repr=False)

    @classmethod
    def of(cls, headers: Mapping[str, str]) -> Seal | None:
        ident, at, said = (headers.get(f"svix-{name}", "") for name in ("id", "timestamp", "signature"))
        good = _ID.fullmatch(ident) and _TIME.fullmatch(at) and 0 < len(said) <= 2048
        return cls(ident, at, said) if good else None

    def timely(self, now: float) -> bool:
        return abs(now - int(self.at)) <= TOLERANCE

    def signs(self, key: bytes, body: bytes) -> bool:
        """Whether one of the signatures is right: there are two while Resend changes the secret."""
        right = base64.b64encode(hmac.digest(key, f"{self.id}.{self.at}.".encode() + body, hashlib.sha256))
        found = False
        for one in self.signatures.split():
            version, _, given = one.partition(",")
            found |= version == "v1" and hmac.compare_digest(given.encode("utf-8", "replace"), right)
        return found


@dataclass(frozen=True, slots=True)
class Return:
    """A message of ours that came back."""

    letter: str  # its id
    to: str = field(repr=False)
    why: str  # a word of `ways.WHY`
    stops: str = ""  # what it means for the address: REFUSED, COMPLAINT or nothing


def read(body: bytes) -> Return | None:
    """What a call says; None when it is not about a message of the bridge, or says nothing to act on."""
    try:
        said = json.loads(body)
    except (ValueError, RecursionError):
        return None
    data = said.get("data") if isinstance(said, dict) else None
    if not isinstance(data, dict) or said.get("type") not in EVENTS:
        return None
    tags, to = data.get("tags"), data.get("to")
    if isinstance(tags, list):  # as they were sent
        tags = {str(x.get("name")): x.get("value") for x in tags if isinstance(x, dict)}
    letter = tags.get(TAG) if isinstance(tags, dict) else None
    first = to[0] if isinstance(to, list) and to else to
    if not isinstance(letter, str) or not isinstance(first, str):
        return None
    address = parseaddr(first)[1]
    if said["type"] == "email.complained":
        return Return(letter, address, "complaint", COMPLAINT)
    if said["type"] == "email.suppressed":
        return Return(letter, address, "suppressed", REFUSED)
    bounce = data.get("bounce")
    bounce = bounce if isinstance(bounce, dict) else {}
    kind, more = (str(bounce.get(key, "")).lower() for key in ("type", "subType"))
    if kind != "permanent" or more in _OF_THE_MESSAGE:
        return Return(letter, address, "later")
    return Return(letter, address, "suppressed" if "suppress" in more else "back", REFUSED)


class Door:
    """Where the calls come in. Lives with `Mail`, through the reloads of the settings."""

    def __init__(self, mail: Mail) -> None:
        self.mail = mail
        self.heard: float | None = None  # when Resend last called, and when a call was last refused
        self.refused: float | None = None
        self._reading = 0
        self._logged = 0.0

    def again(self) -> None:
        """The secret changed: what was said of the former one no longer holds."""
        self.heard = self.refused = None
        self._logged = 0.0

    def _refuse(self, status: int, why: str) -> Response:
        now = time.time()
        self.refused = now
        if now - self._logged >= QUIET:
            self._logged = now
            log.warning("a call to %s was refused: %s", PATH, why)
        return Response(status_code=status)

    async def take(self, request: Request) -> Response:
        key = await asyncio.to_thread(self.mail.signing_key)
        if key is None:
            return Response(status_code=404)
        seal = Seal.of(request.headers)
        if seal is None:
            return Response(status_code=400)  # not even one of Resend's: anybody's noise
        if not seal.timely(time.time()):
            return self._refuse(400, "it is too old, or the clock of this machine is wrong")
        size = request.headers.get("content-length", "0")
        if not size.isdecimal() or int(size[:12]) > MOST:
            return Response(status_code=413)
        if self._reading >= AT_ONCE:
            return Response(status_code=503, headers={"Retry-After": "5"})
        self._reading += 1
        try:
            async with asyncio.timeout(SOON):
                body = bytearray()
                async for chunk in request.stream():
                    body += chunk
                    if len(body) > MOST:
                        return Response(status_code=413)
        except (TimeoutError, ClientDisconnect):
            return Response(status_code=408)
        finally:
            self._reading -= 1
        if not seal.signs(key, bytes(body)):
            return self._refuse(400, "its signature is not the one of the secret kept here")
        self.heard, self.refused = time.time(), None
        found = read(bytes(body))
        if found is not None and not await asyncio.to_thread(self.mail.returned, seal.id, found):
            return Response(status_code=503, headers={"Retry-After": "60"})  # Resend calls again
        return Response(status_code=204)

    def standing(self) -> dict[str, float | None]:
        """For the page of the settings."""
        kept = None
        with contextlib.suppress(sqlite3.Error):
            kept = self.mail.store.last_heard()
        return {"heard": max(filter(None, (self.heard, kept)), default=None), "refused": self.refused}


def mount(app: FastAPI, door: Door) -> None:
    @app.post(PATH, include_in_schema=False)
    async def resend(request: Request) -> Response:
        """The events of Resend."""
        return await door.take(request)
