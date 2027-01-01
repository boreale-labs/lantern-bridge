# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The other bridges of the same owner that the consoles of this one may go on with (Lantern spec § 26).

**Copying the accounts.** For each source that is a `companion`, the bridge says who its accounts are (`copied` is the
other end, which somebody accepts): within seconds of a change, and once a minute all the same, so that a console
revoked here is revoked there too. No token and no password leaves.

**Naming it.** Once it said that the accounts are there, the consoles of these accounts are told of it, with the
addresses it answered at with the same identity: the one its settings give, and the one this bridge reads it at. A
certificate no authority vouches for is told with its key when somebody pinned it, and not told at all otherwise. A
console then asks for an invitation, that the other bridge makes for it alone (`Companions.invite`): the code is
written nowhere.

**The other way**, a bridge that holds the copies names the main one to the consoles that came from it, and to no
other: they learn there where it is when its address changed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from math import inf
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from lantern._base import JSONObject, JSONValue
from lantern.models import Companion
from lantern.server.companions import CompanionAsk, CompanionAway, CompanionCode

from lantern_bridge import __version__
from lantern_bridge.config import LanternSource
from lantern_bridge.copied import EVERY, RIGHTS, SOON, TALK, Copied
from lantern_bridge.sources.certificates import Guard
from lantern_bridge.sources.lantern import LanternShop
from lantern_bridge.sources.tinfoil import Later, UpstreamError

if TYPE_CHECKING:
    from lantern_bridge.accounts import BridgeAccounts
    from lantern_bridge.runtime import Runtime

log = logging.getLogger("lantern_bridge.companions")

#: Seconds between two looks at what changed here, and at the addresses of the other bridge.
LOOK, ADDRESSES = 5.0, 3600.0
#: Why the consoles are not told of a bridge that has the accounts, as the pages translate it.
PLAIN, UNPINNED = "plain", "unpinned"


@dataclass(eq=False, slots=True)
class Place:
    """A bridge where the accounts of this one are copied."""

    source: LanternSource
    shop: LanternShop = field(repr=False)
    name: str = ""
    uid: str = ""
    state: str = ""  # `waiting`, `on`, `refused`, `itself`, `superseded`; empty before it answered
    error: str = ""
    heard: float | None = None
    clashes: list[str] = field(default_factory=list)  # the accounts that are somebody else's over there
    placed: frozenset[str] = frozenset()  # those that are copied
    asked: tuple[str, ...] = ()  # the consoles it wants to hear of
    urls: tuple[str, ...] = ()
    spki: str | None = None
    unnamed: str = ""  # why the consoles are not told
    due: float = -inf
    looked: tuple[str, float] = ("", -inf)  # the address it gives, and when it was looked at
    sent: str = ""

    @property
    def named(self) -> bool:
        return self.state == "on" and bool(self.urls)


class Companions:
    """Shared by the settings' reloads, so that the consoles are told the same through one."""

    def __init__(self, copied: Copied) -> None:
        self.copied = copied
        self._lock = threading.Lock()
        self.places: dict[str, Place] = {}
        self.runtime: Runtime | None = None
        self.accounts: BridgeAccounts | None = None
        self._main = ("", -inf)  # the address of the main bridge that was looked at, and when
        self._main_url = ""  # where it answered as itself
        #: Set by the application while the service is off: nothing is told, to the other bridge or to the consoles.
        self.off = False

    def configure(self, runtime: Runtime, accounts: BridgeAccounts) -> None:
        """Takes the settings and the shops of a runtime that is about to run."""
        found: dict[str, Place] = {}
        for source in runtime.config.sources:
            shop = runtime.shops.get(source.id)
            if isinstance(source, LanternSource) and source.companion and isinstance(shop, LanternShop):
                one = self.places.get(source.id)
                if one is None or (one.source.url, one.source.pin_spki) != (source.url, source.pin_spki):
                    one = Place(source, shop)
                one.source, one.shop, one.due = source, shop, -inf
                found[source.id] = one
        self.runtime, self.accounts, self.places = runtime, accounts, {} if self.off else found

    def run(self, stop: threading.Event) -> None:
        while not stop.wait(LOOK):
            try:
                self.turn()
            except Exception:
                log.exception("the accounts could not be copied")

    def turn(self) -> None:
        if self.off:
            return
        with self._lock:
            for one in list(self.places.values()):
                self._tell(one)
            self._look_at_main()

    # -- the copies of the accounts ------------------------------------------------------------------------------

    def _document(self, one: Place) -> JSONObject:
        runtime, accounts = self.runtime, self.accounts
        assert runtime is not None  # noqa: S101
        assert accounts is not None  # noqa: S101
        from lantern_bridge.channel import address_of

        rows: list[JSONValue] = []
        for user in sorted(accounts.users(), key=lambda u: u.name):
            scopes: list[JSONValue] = [s for s in user.scopes if s in RIGHTS]
            if not scopes or runtime.shares.of(user.name) is not None:  # nobody plays with it
                continue
            row: JSONObject = {
                "name": user.name,
                "scopes": scopes,
                "state": "frozen" if user.frozen else "active",
                "created": user.created,
            }
            if user.rating_cap is not None:
                row["rating_cap"] = user.rating_cap.to_json()
            rows.append(row)
        consoles: dict[str, JSONValue] = {}
        for ident in one.asked:
            device = accounts.device(ident)
            if device is None:
                consoles[ident] = None
                continue
            consoles[ident] = {
                "scopes": [*device.scopes],
                "suspended": device.frozen,
                "rating_cap": device.rating_cap.to_json() if device.rating_cap is not None else None,
            }
        return {
            "schema": TALK,
            "uid": runtime.config.uid,
            "name": runtime.config.name,
            "version": __version__,
            "address": address_of(runtime.config),
            "number": runtime.standby.record.restorations if runtime.standby is not None else 0,
            "accounts": rows,
            "consoles": consoles,
        }

    def _tell(self, one: Place) -> None:
        document = self._document(one)
        mark = hashlib.sha256(json.dumps(document, sort_keys=True).encode()).hexdigest()
        now = time.monotonic()
        if now < one.due and (mark == one.sent or one.error):
            return
        one.due = now + EVERY
        try:
            said = one.shop.copy_accounts(document)
            if isinstance(said, dict) and said.get("schema") == TALK:
                asked = one.asked
                self._heard(one, said, document)
                one.sent, one.error, one.heard = mark, "", time.time()
                if one.asked != asked:
                    one.sent = ""  # what it now wants to hear is said at the next look
            else:
                one.error = "the other bridge answered something else"
        except UpstreamError as error:
            one.error = str(error)
            one.due = now + max(EVERY, error.seconds if isinstance(error, Later) else 0.0)
            log.info("the accounts were not copied to %s: %s", one.source.id, error)

    def _heard(self, one: Place, said: dict[str, Any], document: JSONObject) -> None:
        def texts(key: str) -> list[str]:
            value = said.get(key)
            return [x for x in value if isinstance(x, str)] if isinstance(value, list) else []

        one.state, one.name = str(said.get("state") or ""), str(said.get("name") or "")[:64] or one.source.id
        if one.state != "on":
            one.placed, one.clashes, one.asked = frozenset(), [], ()
            if one.state == "waiting":
                one.due = time.monotonic() + SOON
            return
        rows: Any = document["accounts"]
        one.clashes, one.asked = texts("clashes"), tuple(sorted(set(texts("consoles"))))
        self._look(one)
        one.placed = frozenset(row["name"] for row in rows) - set(one.clashes)

    # -- where the consoles reach it -----------------------------------------------------------------------------

    def _answers(self, address: str, pin: str | None, uid: str) -> bool:
        """Whether this very bridge answers at an address, behind a certificate an authority vouches for, or the pinned
        one."""
        assert self.runtime is not None  # noqa: S101
        shop = self.runtime.open_shop(LanternSource("companion", address, pin_spki=pin), Guard())
        try:
            return isinstance(shop, LanternShop) and shop.greet().uid == uid
        except UpstreamError as error:
            log.debug("%s does not answer as the bridge it should be: %s", address, error)
            return False
        finally:
            shop.close()

    def _look(self, one: Place) -> None:
        runtime = self.runtime
        link = runtime.links.get(one.source.id) if runtime is not None else None
        if runtime is None or link is None:
            one.urls = ()
            return
        given, now = one.shop.neighbour.address or "", time.monotonic()
        if one.uid == link.uid and one.looked[0] == given and now - one.looked[1] < ADDRESSES:
            return
        known, pin = _https(one.source.url), one.source.pin_spki
        standing = runtime.certificate(one.source)
        trusted = standing is not None and standing.state != "pinned"  # until the bridge stops: a console cannot follow
        urls: list[str] = []
        spki: str | None = None
        if given and given.rstrip("/") != (known or "") and self._answers(given, None, link.uid):
            urls.append(given.rstrip("/"))
            if known is not None and pin is None and not trusted:
                urls.append(known)
        elif known is not None and not trusted:
            urls, spki = [known], pin
            if pin is not None and given and given.rstrip("/") != known and self._answers(given, pin, link.uid):
                urls.insert(0, given.rstrip("/"))
        one.uid, one.looked, one.urls, one.spki = link.uid, (given, now), tuple(urls), spki
        one.unnamed = "" if urls else PLAIN if known is None else UNPINNED

    def _look_at_main(self) -> None:
        """Whether the main bridge answers at the address it gives. While it is down, the last one that did stays."""
        main, now = self.copied.main, time.monotonic()
        given = main.address if main is not None else ""
        if main is None or not given:
            self._main, self._main_url = ("", -inf), ""
        elif self._main[0] != given or now - self._main[1] >= ADDRESSES:
            self._main = (given, now)
            if self._answers(given, None, main.uid):
                self._main_url = given.rstrip("/")

    # -- what the consoles are told ------------------------------------------------------------------------------

    def companions(self, user: str, device: str) -> Sequence[Companion]:
        if self.off:
            return []
        found = [
            Companion(uid=one.uid, name=one.name, urls=[*one.urls], spki=one.spki)
            for one in list(self.places.values())
            if one.named and user in one.placed
        ]
        if self._main_url and self.accounts is not None and self.copied.main is not None:
            main = self.copied.there(self.accounts.device(device))
            if main is not None:
                found.append(Companion(uid=main.uid, name=main.name, urls=[self._main_url]))
        return found

    def invite(self, ask: CompanionAsk) -> CompanionCode:
        one = next((p for p in list(self.places.values()) if p.named and p.uid == ask.companion.uid), None)
        if one is None:  # the main bridge, which gives its invitations itself
            raise CompanionAway("no invitation is asked of the main bridge", retry_after=3600)
        document: JSONObject = {
            "schema": TALK,
            "user": ask.user,
            "device": ask.device,
            "device_name": ask.device_name,
            "scopes": [*ask.scopes],
            "rating_cap": ask.rating_cap.to_json() if ask.rating_cap is not None else None,
        }
        try:
            said = one.shop.invite(document)
        except UpstreamError as error:
            seconds = int(error.seconds) if isinstance(error, Later) else 60
            raise CompanionAway(f"{one.source.id}: {error}", retry_after=min(max(seconds, 1), 3600)) from error
        code, expires = (said.get("code"), said.get("expires")) if isinstance(said, dict) else (None, None)
        if not isinstance(code, str) or not isinstance(expires, str):
            raise CompanionAway(f"{one.source.id}: the other bridge answered something else")
        one.asked = tuple(sorted({*one.asked, ask.device}))
        if self.runtime is not None:
            self.runtime.history.event("companion_invited", ask.user, f"{ask.device_name or ''}: {one.name}"[:200])
        return CompanionCode(code, expires)


def _https(address: str) -> str | None:
    """The origin of an https address, None for another one."""
    parts = urlsplit(address)
    return f"https://{parts.netloc}" if parts.scheme == "https" and parts.netloc else None
