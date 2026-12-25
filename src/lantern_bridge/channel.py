# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What a bridge says to another one that reads it, and to nobody else: ``GET /api/link/v1``.

The answer is for whoever may see the library, with the same signed request as the rest: its `version`, the `address`
its people reach it at when the settings say it (a move is then proposed over there, never followed by itself), and
`linked`: which of its games come from another Lantern server. The reader leaves those, so that no game goes through two
bridges, and no two bridges ask each other for the same file for ever (`sources.lantern`). A reader that does not look
is stopped at the file.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import FastAPI, Request
from fastapi.responses import Response
from lantern.server import LanternApp, ServerRequest, ServerResponse
from lantern.server.fastapi import to_request, to_response
from lantern.server.http import ProblemError, json_response, problem_response
from starlette.concurrency import run_in_threadpool

from lantern_bridge import __version__
from lantern_bridge.sources.lantern import CHANNEL, CHANNEL_SCHEMA, PLATFORM, SCOPE

if TYPE_CHECKING:
    from lantern_bridge.config import Config
    from lantern_bridge.runtime import Runtime


def address_of(config: Config) -> str | None:
    """The address people reach this bridge at, as the settings say it; never the one a request came to."""
    known = [config.mail.site, config.sign_in.oidc.public_url if config.sign_in and config.sign_in.oidc else ""]
    return next((x.rstrip("/") + "/" for x in known if x.startswith("https://")), None)


def mount(app: FastAPI, lantern: LanternApp, runtime: Runtime) -> None:
    def answer(request: ServerRequest) -> ServerResponse:
        try:
            account = lantern.account(request)
            lantern.check_signature(request, account)
            if account.state == "anonymous":
                raise ProblemError(401, "unauthorized", "Send a token.", headers={"WWW-Authenticate": "Bearer"})
            lantern.allow(account, SCOPE)
            hidden = lantern.hides(account)  # what an age limit hides is not named here either
        except ProblemError as error:
            return problem_response(request, error)
        return json_response(
            request,
            {
                "schema": CHANNEL_SCHEMA,
                "version": __version__,
                "address": address_of(runtime.config),
                "linked": [
                    app_id
                    for app_id, title in sorted(runtime.projection.passed_on().items())
                    if not hidden(PLATFORM, title)
                ],
            },
        )

    async def channel(request: Request) -> Response:
        converted = await to_request(request, lantern.body_limit)
        if isinstance(converted, ServerResponse):
            return to_response(converted)
        return to_response(await run_in_threadpool(answer, converted))

    app.add_api_route(CHANNEL, channel, methods=["GET"], include_in_schema=False)
