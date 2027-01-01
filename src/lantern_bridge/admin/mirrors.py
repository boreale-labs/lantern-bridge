# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The page of the mirrors: the machines the consoles are sent to, those that ask to be one, and the servers this bridge
is itself a mirror of (`lantern_bridge.mirrors`, `lantern_bridge.mirroring`).

Accepting one says where consoles are sent, and hands whole games over to that machine: a person does it, at the address
the page shows them. What changed since the page was drawn is not accepted by surprise: the form gives the address back.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import Response

from lantern_bridge import services as registry
from lantern_bridge.config import LINE_MBPS, Config, ConfigError, LanternSource, Source, mirror_address
from lantern_bridge.mirroring import BASE
from lantern_bridge.mirrors import Coverage

if TYPE_CHECKING:
    from lantern_bridge.admin import Admin
    from lantern_bridge.admin.auth import Session
    from lantern_bridge.runtime import Runtime

log = logging.getLogger("lantern_bridge.admin")

CHANGED = "This mirror changed since the page was drawn: look at it again."
WRONG_LINE = "What its line can send is a whole number of Mb/s."
NOT_WRITTEN = "This could not be saved: the disk of the server does not take it."

#: What each gesture makes of a mirror (None: forgotten), the word of the journal, and what the page says then.
_DEEDS: dict[str, tuple[str | None, str, str]] = {
    "accept": ("on", "mirror_accepted", "mirror_on"),
    "pause": ("paused", "mirror_paused", "mirror_paused"),
    "resume": ("on", "mirror_accepted", "mirror_on"),
    "refuse": ("refused", "mirror_refused", "mirror_refused"),
    "forget": (None, "mirror_removed", "mirror_forgotten"),
    "again": ("again", "mirror_emptied", "mirror_again"),
}
DONE = {
    "mirror_on": "Accepted: its copies come, then the consoles are sent there.",
    "mirror_paused": "Paused: no console is sent there any more. It keeps its copies.",
    "mirror_refused": "Refused: it erases its copies.",
    "mirror_again": "It erases its copies and takes them again. This bridge gives the games itself meanwhile.",
    "mirror_planned": "Saved: the next consoles are sent accordingly.",
    "mirror_forgotten": "Forgotten. If that machine still asks, it waits here again.",
    "mirror_of": "Saved. Somebody now accepts this bridge as a mirror over there.",
    "mirror_of_none": "This bridge is no longer a mirror of that server: the copies are erased.",
}


@dataclass(frozen=True, slots=True)
class Serving:
    """This bridge as the mirror of a server. `state`: `waiting`, `on`, `paused`, `refused` or `error`."""

    source: str
    name: str
    url: str
    state: str
    error: str = ""
    heard: float | None = None
    held: int = 0
    wanted: int = 0
    size: int = 0


def serving(runtime: Runtime, source: Source) -> Serving | None:
    """How this bridge serves as a mirror of this source; None when it does not."""
    if not isinstance(source, LanternSource) or source.mirror is None:
        return None
    link = runtime.links.get(source.id)
    name = link.name if link is not None and link.name else source.id
    mirroring = runtime.mirroring
    origin = mirroring.origin(source.id) if mirroring is not None else None
    if mirroring is None or origin is None:
        return Serving(source.id, name, source.mirror, "waiting")
    held = mirroring.held(origin)
    state = "error" if origin.error else origin.state
    size = sum(copy.size for copy in held)
    return Serving(
        source.id, name, source.mirror, state, origin.error, origin.heard, len(held), len(origin.copies), size
    )


def all_served(runtime: Runtime) -> list[Serving]:
    return [one for source in runtime.config.sources if (one := serving(runtime, source)) is not None]


@dataclass(frozen=True, slots=True)
class Passes:
    """What the consoles have for the days this bridge does not answer."""

    days: int  # 0: they get no pass
    taken: int  # the mirrors that take them
    among: int
    left: Coverage | None

    @property
    def packed(self) -> int:
        """The part of the files that are compressed, in hundredths."""
        return round(100 * self.left.packed / self.left.files) if self.left is not None and self.left.files else 0


def passes(runtime: Runtime) -> Passes | None:
    """None without a mirror: there is nothing to say of them yet."""
    accepted = runtime.mirrors.accepted() if runtime.mirrors is not None else []
    if runtime.mirrors is None or not accepted:
        return None
    off = "offline" in runtime.unusable or not registry.on(runtime.config, "offline")
    days = 0 if off else runtime.config.offline.days
    taken = sum(m.takes_passes and m.standing == "on" for m in accepted)
    return Passes(days, taken, len(accepted), runtime.mirrors.coverage())


def place(url: str) -> str:
    """The address of a mirror as a person gave it: without the path that is the same for all."""
    return url.removesuffix(BASE)


def suggested(address: str | None) -> str:
    """What to propose as the address of this bridge, when it is one that consoles elsewhere may reach."""
    if not address:
        return ""
    parts = urlsplit(address)
    try:
        return mirror_address(f"{parts.scheme}://{parts.netloc}/") if parts.scheme == "https" else ""
    except ConfigError:
        return ""


def routes(
    router: APIRouter,
    admin: Admin,
    *,
    authed: Callable[[Request], Awaitable[tuple[Session | None, dict[str, str], Response | None]]],
    redirect: Callable[[str, Request], Response],
    done: dict[str, str],
    sources_view: Callable[..., Response],
) -> None:
    def view(request: Request, session: Session | None, status: int = 200, error: str = "") -> Response:
        t, runtime = admin.tr(request), admin.runtime
        said = done.get(request.query_params.get("m", ""))
        mirrors, cache = runtime.mirrors, runtime.cache
        found = mirrors.all() if mirrors is not None else []
        return admin.page(
            request,
            "_mirrors.html" if request.query_params.get("fragment") else "mirrors.html",
            session,
            status=status,
            active="mirrors",
            asking=[m for m in found if m.standing in ("waiting", "moved")],
            found=[m for m in found if m.standing not in ("waiting", "moved")],
            served=all_served(runtime),
            locked=mirrors is not None and mirrors.locked is not None,
            passes=passes(runtime),
            keeps=cache is not None and cache.standing().on,
            open_to_all=runtime.config.public,
            itself=admin.address(request) or str(request.base_url).rstrip("/"),
            shown_at=place,
            networks=sorted({*runtime.config.networks.values(), *(name for m in found for name in m.places)}),
            taken={name: m.name for m in found if m.state == "on" for name in m.places},
            named=set(runtime.config.networks.values()),
            most_mbps=LINE_MBPS,
            message=t(said) if said else None,
            error=t(error) if error else None,
        )

    @router.get("/mirrors")
    async def page(request: Request) -> Response:
        """The machines that give this bridge's games in its place, and the servers it does that for."""
        session, _, refused = await authed(request)
        return refused if refused is not None else await asyncio.to_thread(view, request, session)

    @router.post("/mirrors/{device}/plan")
    async def plan(device: str, request: Request) -> Response:
        """Says what the line of a mirror can send, and the networks whose consoles are sent there and nowhere else."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        mirrors, names = admin.runtime.mirrors, set(admin.runtime.config.networks.values())
        typed = fields.get("mbps", "").strip() or "0"
        if not re.fullmatch(r"[0-9]{1,9}", typed) or int(typed) > LINE_MBPS:
            return await asyncio.to_thread(view, request, session, 400, WRONG_LINE)
        places = [name for key, name in fields.items() if key.startswith("place-") and name in names]
        try:
            kept = await asyncio.to_thread(mirrors.plan, device, places, int(typed)) if mirrors is not None else None
        except OSError as error:
            log.error("the mirrors could not be written: %s", error)
            return await asyncio.to_thread(view, request, session, 500, NOT_WRITTEN)
        if kept is None:
            return await asyncio.to_thread(view, request, session, 409, CHANGED)
        admin.runtime.history.event("mirror_changed", kept.account, kept.name, actor=session.name)
        return redirect("/mirrors?m=mirror_planned", request)

    @router.post("/mirrors/{device}/{deed}")
    async def decide(device: str, deed: str, request: Request) -> Response:
        """Accepts a mirror at the address the page showed, pauses it, refuses it or forgets it."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        mirrors = admin.runtime.mirrors
        one = next((m for m in mirrors.all() if m.device == device), None) if mirrors is not None else None
        if mirrors is None or one is None or deed not in _DEEDS:
            return await asyncio.to_thread(view, request, session, 404, CHANGED)
        state, kind, said = _DEEDS[deed]
        if state == "on" and fields.get("url") != (one.moved or one.url):
            return await asyncio.to_thread(view, request, session, 409, CHANGED)
        try:
            if state is None:
                kept = mirrors.remove(device)
            elif state == "again":
                kept = mirrors.again(device)
            else:
                kept = await asyncio.to_thread(mirrors.set, device, state)
        except OSError as error:
            log.error("the mirrors could not be written: %s", error)
            return await asyncio.to_thread(view, request, session, 500, NOT_WRITTEN)
        if kept is None:
            return await asyncio.to_thread(view, request, session, 409, CHANGED)
        detail = f"{kept.name}: {place(kept.url)}" if state == "on" else kept.name
        admin.runtime.history.event(kind, kept.account, detail, actor=session.name)
        return redirect(f"/mirrors?m={said}", request)

    @router.post("/config/sources/{sid}/mirror")
    async def serve(sid: str, request: Request) -> Response:
        """Makes this bridge a mirror of a server, at the address typed; without one, it stops being one."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        typed = fields.get("mirror", "").strip()

        def edit(config: Config) -> str | None:
            for n, source in enumerate(config.sources):
                if source.id == sid and isinstance(source, LanternSource):
                    config.sources[n] = replace(source, mirror=mirror_address(typed) if typed else None)
                    return None
            return "No such source."

        try:
            await admin.change(edit, session, "mirror of a server")
        except (ConfigError, OSError) as error:
            text = str(error) if isinstance(error, ConfigError) else NOT_WRITTEN
            return sources_view(request, session, 400, error=admin.tr(request)(text))
        return redirect(f"/sources?m={'mirror_of' if typed else 'mirror_of_none'}", request)
