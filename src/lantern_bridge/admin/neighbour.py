# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Another Lantern server on the page of the sources: how the bridge stands with it, and asking it to let the bridge in.

The page shows what a console would show: a code, that somebody approves over there. With an invitation there is
nothing to approve. The code of an invitation is used at once and written nowhere; the settings only hold the address.

A server that moved says so itself (`lantern_bridge.channel`). The new address is shown, and used only once somebody
here said so and the same server answered at it: the token goes there from then on.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import Response
from lantern.client import invitation_link
from lantern.http import plain_http_allowed

from lantern_bridge.config import Config, ConfigError, LanternSource, Source
from lantern_bridge.sealing import SealError
from lantern_bridge.sources.lantern import OTHER_SERVER, SAID, WAITS, LanternShop
from lantern_bridge.sources.tinfoil import UpstreamError, origin

if TYPE_CHECKING:
    from lantern_bridge.admin import Admin
    from lantern_bridge.admin.auth import Session
    from lantern_bridge.runtime import Runtime

log = logging.getLogger("lantern_bridge.admin")

NOT_AN_INVITATION = "This is not the code of an invitation, nor its link."
NOT_THERE = "The same server does not answer at the new address: nothing was changed."
NOT_WRITTEN = "The connection could not be written: see the logs."
NOT_HTTPS = "A Lantern server is reached over https."
FIXED = (NOT_HTTPS, NOT_AN_INVITATION, NOT_THERE, NOT_WRITTEN)


@dataclass(frozen=True, slots=True)
class Standing:
    """What the page says of a server. `state`: `on`, `off` (nobody connected it, or it is over), `asking` or
    `waiting` (for its code to be approved)."""

    state: str
    name: str = ""
    unmet: bool = False  # nobody connected it since it is in the settings, or since it changed
    code: str = ""
    fingerprint: str = ""
    until: float = 0.0
    approve: str | None = None  # the page of the server where the code is approved
    error: str = ""  # why the last try failed
    passed_on: int = 0
    version: str | None = None
    moved: str | None = None  # the address the server says is its own now


def standing(runtime: Runtime, source: Source) -> Standing | None:
    """How the bridge stands with this source; None for one that is not a Lantern server."""
    if not isinstance(source, LanternSource):
        return None
    link, attempt, shop = runtime.links.get(source.id), runtime.links.attempt(source.id), runtime.shops.get(source.id)
    name = link.name if link is not None else ""
    seen = runtime.stats.sources.get(source.id)
    unmet = link is None or (seen is not None and seen.reachable is False and seen.error in WAITS)
    if attempt is not None and attempt.going:
        if attempt.state == "asking" or attempt.invited:
            return Standing("asking", name, unmet)
        there = attempt.verify if _same(attempt.verify, source.url) else None
        return Standing(
            "waiting", name, unmet, attempt.code, attempt.fingerprint, attempt.until, approve=there
        )  # fmt: skip
    error = attempt.error if attempt is not None and attempt.state == "failed" else ""
    over = seen is not None and seen.reachable is False and seen.error in SAID
    if link is None or over or not isinstance(shop, LanternShop):
        return Standing("off", name, unmet, error=error)
    said = shop.neighbour.address
    moved = said if said is not None and not _same(said, source.url) else None
    return Standing("on", name, error=error, passed_on=shop.passed_on, version=shop.version, moved=moved)


def _same(one: str, other: str) -> bool:
    try:
        return plain_http_allowed(one) and origin(one) == origin(other)
    except ValueError:
        return False


def read_form(fields: dict[str, str]) -> dict[str, str]:
    """The form with the address and the invitation told apart: the link of an invitation holds both, and the key of a
    server that no authority vouches for. ConfigError when what is there is no invitation."""
    where, typed = fields.get("where", "").strip(), fields.get("invitation", "").strip()
    out = {**fields, "where": where, "invitation": typed, "pin_spki": ""}
    if typed.lower().startswith("https://"):
        link = typed
    elif "invitation=" in where:
        link = where
    else:
        if where:
            parts = urlsplit(where if "://" in where else f"https://{where}")
            if not plain_http_allowed(url := f"{parts.scheme}://{parts.netloc}/"):
                raise ConfigError(NOT_HTTPS)
            out["where"] = url
        if typed and not 16 <= len(typed.replace("-", "").replace(" ", "")) <= 32:
            raise ConfigError(NOT_AN_INVITATION)
        return out
    try:
        read = invitation_link(link)
    except ValueError:
        raise ConfigError(NOT_AN_INVITATION) from None
    return {**out, "where": read.url, "invitation": read.code, "pin_spki": read.spki or ""}


def ask(runtime: Runtime, source: LanternSource, invitation: str = "") -> None:
    """Asks a server to let the bridge in, under the name of the bridge."""
    shop = runtime.open_shop(source)
    if isinstance(shop, LanternShop):
        runtime.links.begin(source.id, shop, runtime.config.name[:64], invitation or None)


def let_go(runtime: Runtime, source: LanternSource) -> None:
    """Forgets a server that left the settings, and gives it its access back."""
    try:
        link = runtime.links.forget(source.id)
    except OSError as error:
        log.error("source %s: its access could not be forgotten: %s", source.id, error)
        return
    if link is not None and _same(link.url, source.url):
        shop = runtime.open_shop(source)
        if isinstance(shop, LanternShop):
            runtime.links.leave(link, shop)


def _move(runtime: Runtime, source: LanternSource, to: str) -> LanternSource:
    """The source at its new address, once the same server answered there. ConfigError when it did not."""
    link = runtime.links.get(source.id)
    there = dataclasses.replace(source, url=to, pin_spki=None, refuse_spki=None)
    shop = runtime.open_shop(there)
    try:
        if link is None or not isinstance(shop, LanternShop) or shop.greet().uid != link.uid:
            raise UpstreamError(OTHER_SERVER)
        runtime.links.keep(dataclasses.replace(link, url=there.url))
    except UpstreamError as error:
        log.info("source %s: not moved to the address it gives: %s", source.id, error)
        raise ConfigError(NOT_THERE) from None
    except (OSError, SealError) as error:
        log.error("source %s: its new address could not be kept: %s", source.id, error)
        raise ConfigError(NOT_WRITTEN) from None
    finally:
        shop.close()
    return there


def routes(
    router: APIRouter,
    admin: Admin,
    *,
    authed: Callable[[Request], Awaitable[tuple[Session | None, dict[str, str], Response | None]]],
    redirect: Callable[[str, Request], Response],
    sources_view: Callable[..., Response],
) -> None:
    def at(sid: str) -> LanternSource | None:
        """The server as the bridge runs with it: one that is only in the file is not read yet."""
        return next((s for s in admin.runtime.config.sources if s.id == sid and isinstance(s, LanternSource)), None)

    def back(fields: dict[str, str], sid: str) -> str:
        """The page the form was on: that of the sources, or that of the link."""
        return f"/bridges/from/{sid}" if fields.get("back") == "bridges" else "/sources"

    def wrong(request: Request, session: Session | None, status: int, text: str) -> Response:
        return sources_view(request, session, status, error=admin.tr(request)(text))

    @router.post("/config/sources/{sid}/connect")
    async def connect(sid: str, request: Request) -> Response:
        """Asks the server to let the bridge in: with a code to approve there, or an invitation."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        if (source := at(sid)) is None:
            return wrong(request, session, 404, "No such source.")
        try:
            read = read_form({"invitation": fields.get("invitation", "")})
            if read["where"] and not _same(read["where"], source.url):
                raise ConfigError(NOT_AN_INVITATION)  # that of another server
        except ConfigError as error:
            return wrong(request, session, 400, str(error))
        await asyncio.to_thread(ask, admin.runtime, source, read["invitation"])
        admin.audit(session, [sid], "asked to be let in")
        return redirect(f"{back(fields, sid)}?m=connecting", request)

    @router.post("/config/sources/{sid}/connect/stop")
    async def stop(sid: str, request: Request) -> Response:
        _, fields, refused = await authed(request)
        if refused is not None:
            return refused
        admin.runtime.links.give_up(sid)
        return redirect(back(fields, sid), request)

    @router.post("/config/sources/{sid}/address")
    async def address(sid: str, request: Request) -> Response:
        """Follows a server to the address it says is its own now."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        source = at(sid)
        now = standing(admin.runtime, source) if source is not None else None
        if source is None or now is None or now.moved is None or now.moved != fields.get("to"):
            return wrong(request, session, 409, NOT_THERE)
        before = admin.runtime.links.get(sid)

        def edit(config: Config) -> str | None:
            for n, one in enumerate(config.sources):
                if one.id == sid and isinstance(one, LanternSource):
                    config.sources[n] = there
                    return None
            return "No such source."

        try:
            there = await asyncio.to_thread(_move, admin.runtime, source, now.moved)
            try:
                await admin.change(edit, session, "address of a server")
            except (ConfigError, OSError):
                if before is not None:
                    admin.runtime.links.keep(before)
                raise
        except (ConfigError, OSError) as error:
            text = str(error) if isinstance(error, ConfigError) else NOT_WRITTEN
            return wrong(request, session, 400, text)
        return redirect(f"{back(fields, sid)}?m=saved", request)
