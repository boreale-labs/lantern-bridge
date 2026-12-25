# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A machine that is a mirror and nothing else: ``lantern-bridge mirror``.

No library, no accounts, no pages, no settings file: where the bridge is, where the consoles reach this machine, and a
folder. It is let in at the bridge as a console is (a code to approve there, written in the logs, or an invitation),
accepted on the bridge's page of the mirrors, then follows it by itself (`mirroring`). What it keeps in its folder is
its access (``links.json`` and the key it is sealed with), the key of the bridge's grants with the list of its copies
(``mirroring.json``), and the copies. Everything but the access is found again.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from lantern.uid import new_uid

from lantern_bridge.config import CachePlan, LanternSource
from lantern_bridge.game_cache import GameCache
from lantern_bridge.mirroring import Mirroring, Role
from lantern_bridge.neighbours import Attempt, Links
from lantern_bridge.network import Network
from lantern_bridge.pacing import Pacer
from lantern_bridge.sealing import Sealer
from lantern_bridge.sending import Sender, include_mirror
from lantern_bridge.sources.certificates import Door, Guard
from lantern_bridge.sources.lantern import FROZEN, NO_LIBRARY, NO_LONGER, LanternShop

log = logging.getLogger("lantern_bridge.mirroring")

#: The name of the bridge in the files of this machine.
SOURCE = "bridge"
#: Seconds before a request that failed is made again.
AGAIN = 30.0
#: More than any disk holds: the room is then what the disk has, but the tenth left free.
ALL = 1 << 20


@dataclass(frozen=True, slots=True)
class Plan:
    """What the command line says."""

    bridge: str  # the address of the bridge
    url: str  # where the consoles reach this machine
    name: str = "Mirror"
    invitation: str = ""
    bridge_spki: str | None = None  # the key of the bridge's certificate, when no authority vouches for it
    spki: str | None = None  # likewise, that of this machine
    gib: int = 0  # the most the copies take; 0: the disk, but a tenth
    folder: str | None = None  # of the copies; None: beside the rest
    rate: float = 0.0  # MiB a second read at the bridge at most; 0: no limit
    line_mbps: int = 0  # what the line of this machine sends; 0: unknown


class LoneMirror:
    def __init__(self, plan: Plan, state: Path) -> None:
        state.mkdir(parents=True, exist_ok=True)
        self.plan = plan
        self.links = Links(state, Sealer(state))
        self.cache = GameCache(state)
        self.cache.configure(CachePlan(gib=plan.gib or ALL, directory=plan.folder))
        self.cache.pace = int(plan.rate * (1 << 20))
        self.network, self.pacer = Network(state), Pacer()
        self.network.line = plan.line_mbps * 125_000
        self.cache.meter = self.network.read
        self.mirroring = Mirroring(state, self.cache)
        self.mirroring.sent, self.mirroring.line = lambda: self.network.sent, lambda: self.network.line
        self.mirroring.changed = self._changed
        self._guard, self._uid = Guard(), new_uid()
        self._source = LanternSource(SOURCE, plan.bridge, pin_spki=plan.bridge_spki)
        self._shop = self._open()
        self._stop = threading.Event()

    def _open(self) -> LanternShop:
        source = self._source
        door = Door(self._guard, source.server, source.pin_spki) if source.url.startswith("https:") else None
        return LanternShop(source.url, source=SOURCE, link=partial(self.links.get, SOURCE), uid=self._uid, door=door)

    def _changed(self) -> None:
        copies = self.mirroring.copies()
        self.cache.listed(copies, copies)
        self.cache.order(self.mirroring.orders())

    def start(self) -> None:
        self.cache.start()
        self.network.start()
        self.mirroring.configure([Role(SOURCE, self._shop, self.plan.url, self.plan.spki)], run=True)
        self._changed()
        threading.Thread(target=self._come_in, name="lantern-bridge-door", daemon=True).start()

    def _come_in(self) -> None:
        """Has the bridge let this machine in, then says how it goes, in the logs."""
        invitation, said = self.plan.invitation, ""
        while not self._stop.wait(1.0):
            link, origin = self.links.get(SOURCE), self.mirroring.origin(SOURCE)
            if link is None:
                attempt = self.links.begin(SOURCE, self._open(), self.plan.name[:64], invitation or None)
                self._wait(attempt)
                if attempt.state != "done":
                    log.warning("the bridge did not let this machine in: %s", attempt.error)
                    invitation = ""  # it serves once: what is left is a code to approve
                    self._stop.wait(AGAIN)
                continue
            if origin is None:
                continue
            if origin.error in (NO_LONGER, FROZEN, NO_LIBRARY):
                log.error("%s: start this mirror again to ask to be let in", origin.error)
                if origin.error == NO_LONGER:
                    self.links.forget(SOURCE)
                return
            now = origin.error or origin.state
            if now != said and (origin.error or origin.heard is not None):
                said = now
                if not origin.error:
                    log.info("%s", _STATES[origin.state])

    def _wait(self, attempt: Attempt) -> None:
        shown = ""
        while attempt.going and not self._stop.wait(0.2):
            if attempt.state == "waiting" and attempt.code and attempt.code != shown and not attempt.invited:
                shown = attempt.code
                log.warning(
                    "approve this mirror on the bridge: code %s, key %s, before %s (%s)",
                    attempt.code,
                    attempt.fingerprint,
                    time.strftime("%H:%M", time.localtime(attempt.until)),
                    attempt.verify,
                )

    def close(self) -> None:
        self._stop.set()
        self.links.close()
        self.mirroring.close()
        self._shop.close()
        self.cache.close()
        self.network.close()

    @property
    def standing(self) -> str:
        origin = self.mirroring.origin(SOURCE)
        if self.cache.trouble:
            return "warn"
        return "ok" if origin is not None and origin.state == "on" and not origin.error else "warn"


_STATES = {
    "waiting": "let in; now accept this mirror on the bridge: Sources, then Mirrors",
    "on": "accepted: the copies come, and the consoles with them",
    "paused": "paused on the bridge: no console is sent here",
    "refused": "refused on the bridge: nothing is copied",
}


def make_mirror(plan: Plan, state: Path) -> FastAPI:
    """The application of a lone mirror: its copies, whether it goes well, and nothing else."""
    mirror = LoneMirror(plan, state)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        mirror.start()
        try:
            yield
        finally:
            mirror.close()

    app = FastAPI(title="lantern-bridge mirror", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.mirror = mirror
    include_mirror(
        app,
        mirror.mirroring,
        Sender(mirror.cache, network=mirror.network, pacer=mirror.pacer, source_of=lambda _path: SOURCE),
    )

    @app.get("/healthz")
    async def healthz() -> Response:
        """Up, and whether all goes well; a bridge that is down is no reason to start this machine again."""
        return JSONResponse({"schema": 1, "status": mirror.standing})

    @app.get("/")
    async def home() -> Response:
        return PlainTextResponse("This is a mirror of a Lantern bridge: there is nothing to see here.\n")

    return app
