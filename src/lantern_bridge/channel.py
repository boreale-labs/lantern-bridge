# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What a bridge says to another one that reads it, and to nobody else: ``GET /api/link/v1``.

The answer is for whoever may see the library, with the same signed request as the rest: its `version`, the `address`
its people reach it at when the settings say it (a move is then proposed over there, never followed by itself),
`spent_until`: when the reader may download again, once it had all it may take in a month, `asks`: whether it can be
asked for games, and `linked`: which of its games come from another Lantern server. The reader leaves those, so that no
game goes through two bridges, and no two bridges ask each other for the same file for ever (`sources.lantern`). A
reader that does not look is stopped at the file.

``POST /api/link/v1/mirror`` is where a bridge that would serve as a mirror of this one says so, and is told what to
hold (`mirrors`): the same request signed the same way, by a paired device alone. So is ``/api/link/v1/copy``, where a
bridge leaves its sealed copies: a ``POST`` says how it is and hears whether another took its place, a ``PUT`` brings a
piece of a copy, and a ``GET`` gives one back to the device that left it (`deposits`). ``POST /api/link/v1/ask`` is for
a bridge that was given an account here (`shares`) and no other: the games it would like (`asking`).

``POST /api/link/v1/accounts`` is where the main bridge of an owner says who its accounts are, once somebody here
accepted it, and hears of which consoles this one wants to know what became; ``POST /api/link/v1/invitation`` gives it
an invitation for one of its consoles (`copied`).
"""

from __future__ import annotations

import base64
import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from fastapi import FastAPI, Request
from fastapi.responses import Response
from lantern import LanternError
from lantern.http import Headers
from lantern.limits import load_json
from lantern.server import LanternApp, ServerRequest, ServerResponse
from lantern.server.accounts import utc
from lantern.server.fastapi import to_request, to_response
from lantern.server.http import ProblemError, json_response, not_found, problem_response
from lantern.server.library import Account
from starlette.concurrency import run_in_threadpool

from lantern_bridge import __version__, asking
from lantern_bridge.copied import MAX_SAID as MAX_PEOPLE
from lantern_bridge.copied import Copied
from lantern_bridge.deposits import ACCESS, COPY, Deposits, is_hash
from lantern_bridge.mirrors import Mirrors
from lantern_bridge.sources.lantern import (
    ACCOUNTS,
    ASK,
    CHANNEL,
    CHANNEL_SCHEMA,
    INVITATION,
    LEFT,
    MIRROR,
    PIECE,
    PLATFORM,
    SCOPE,
    SPENT,
)

if TYPE_CHECKING:
    from lantern_bridge.config import Config
    from lantern_bridge.runtime import Runtime


log = logging.getLogger("lantern_bridge.deposits")


def address_of(config: Config) -> str | None:
    """The address people reach this bridge at, as the settings say it; never the one a request came to."""
    known = [config.mail.site, config.sign_in.oidc.public_url if config.sign_in and config.sign_in.oidc else ""]
    return next((x.rstrip("/") + "/" for x in known if x.startswith("https://")), None)


#: The largest document a mirror sends: the hashes of all it may hold.
MAX_SAID = 1 << 20


def mount(
    app: FastAPI, lantern: LanternApp, runtime: Runtime, *, mirrors: Mirrors, deposits: Deposits, copied: Copied
) -> None:
    def caller(request: ServerRequest) -> tuple[Account, Callable[[str, str], bool]]:
        """Who asks, and what they may not see: what an age limit hides is not named here either."""
        account = lantern.account(request)
        lantern.check_signature(request, account)
        if account.state == "anonymous":
            raise ProblemError(401, "unauthorized", "Send a token.", headers={"WWW-Authenticate": "Bearer"})
        lantern.allow(account, SCOPE)
        return account, lantern.hides(account)

    def answer(request: ServerRequest) -> ServerResponse:
        try:
            account, hidden = caller(request)
        except ProblemError as error:
            return problem_response(request, error)
        until = runtime.shares.spent(account.name)
        return json_response(
            request,
            {
                "schema": CHANNEL_SCHEMA,
                "version": __version__,
                "address": address_of(runtime.config),
                SPENT: utc(datetime.fromtimestamp(until, UTC)) if until is not None else None,
                "asks": runtime.asks is not None and runtime.shares.of(account.name) is not None,
                "linked": [
                    app_id
                    for app_id, title in sorted(runtime.projection.passed_on().items())
                    if not hidden(PLATFORM, title)
                ],
            },
        )

    asked_one = threading.Lock()  # a list is compared with what is kept, then written: one at a time

    def asked(request: ServerRequest) -> ServerResponse:
        try:
            account, hidden = caller(request)
            if account.name is None or runtime.asks is None or runtime.shares.of(account.name) is None:
                raise not_found("No game is asked for here.")
            try:
                document = load_json(request.body, limit=lantern.body_limit, where="what a bridge asks for")
            except (LanternError, ValueError) as error:
                raise ProblemError(400, "bad_request", "This is not a JSON document.") from error
            with asked_one:
                said = asking.take(
                    runtime,
                    account.name,
                    document,
                    hidden,
                    lambda ident, status: lantern.answer_requests([ident], status),
                )
            if said is None:
                raise ProblemError(400, "bad_request", "This is not what a bridge asks for.")
        except ProblemError as error:
            return problem_response(request, error)
        return json_response(request, said)

    async def ask(request: Request) -> Response:
        converted = await to_request(request, lantern.body_limit)
        if isinstance(converted, ServerResponse):
            return to_response(converted)
        return to_response(await run_in_threadpool(asked, converted))

    async def channel(request: Request) -> Response:
        converted = await to_request(request, lantern.body_limit)
        if isinstance(converted, ServerResponse):
            return to_response(converted)
        return to_response(await run_in_threadpool(answer, converted))

    def mirrored(request: ServerRequest) -> ServerResponse:
        try:
            account, hidden = caller(request)
            if mirrors.off:  # down, not refused: a mirror keeps what it holds
                raise ProblemError(503, "unavailable", "No mirror is taken here now.")
            device = mirrors.device(account.device or "")
            if device is None or lantern.grant_public is None:
                raise not_found("No mirror is taken here.")
            try:
                document = load_json(request.body, limit=MAX_SAID, where="a mirror")
            except (LanternError, ValueError) as error:
                raise ProblemError(400, "bad_request", "This is not a JSON document.") from error
            key = base64.b64encode(lantern.grant_public).decode()
            said = mirrors.note(device, request.remote, document, uid=lantern.uid, key=key, hidden=hidden)
            if said is None:
                raise ProblemError(400, "bad_request", "This is not what a mirror says.")
        except ProblemError as error:
            return problem_response(request, error)
        return json_response(request, said)

    async def mirror(request: Request) -> Response:
        converted = await to_request(request, MAX_SAID)
        if isinstance(converted, ServerResponse):
            return to_response(converted)
        return to_response(await run_in_threadpool(mirrored, converted))

    def reported(request: ServerRequest) -> ServerResponse:
        try:
            if deposits.off:
                raise ProblemError(503, "unavailable", "No copy is taken here now.")
            device = deposits.device(caller(request)[0].device or "")
            if device is None:
                raise not_found("No copy is taken here.")
            try:
                document = load_json(request.body, limit=lantern.body_limit, where="a bridge")
            except (LanternError, ValueError) as error:
                raise ProblemError(400, "bad_request", "This is not a JSON document.") from error
            said = deposits.note(device, document, uid=lantern.uid, name=runtime.config.name)
            if said is None:
                raise ProblemError(400, "bad_request", "This is not what a bridge says.")
        except ProblemError as error:
            return problem_response(request, error)
        return json_response(request, said)

    def piece(request: ServerRequest) -> ServerResponse:
        """A piece of a copy that comes, or goes back."""
        try:
            if deposits.off and request.method == "PUT":  # a copy already left can still be taken back
                raise ProblemError(503, "unavailable", "No copy is taken here now.")
            device = deposits.device(caller(request)[0].device or "")
            one = deposits.get(device.id) if device is not None and not device.frozen else None
            sha256 = request.path.rpartition("/")[2]
            if one is None or one.state != "on" or not is_hash(sha256):
                raise not_found("No copy is taken here.")

            def number(key: str) -> int:
                value = request.query.get(key, "0")
                if not value.isascii() or not value.isdigit() or len(value) > 18:
                    raise ProblemError(400, "bad_request", f"`{key}` is a number.")
                return int(value)

            offset = number("offset")
            if request.method != "PUT":
                if (data := deposits.piece(one, sha256, offset)) is None:
                    raise not_found("This copy is not here.")
                headers = {"Content-Type": "application/octet-stream", "Content-Length": str(len(data))}
                return ServerResponse(200, Headers({**headers, "Cache-Control": "no-store"}), data)
            kind = request.query.get("kind", "")
            if kind not in (COPY, ACCESS):
                raise ProblemError(400, "bad_request", "`kind` says what this is.")
            if (number("number"), request.query.get("machine", "")) != (one.number, one.holder):
                raise ProblemError(409, "conflict", "Another bridge took the place of this one.")
            said = deposits.take(
                one,
                sha256,
                offset,
                request.body,
                kind=kind,
                size=number("size"),
                at=number("at"),
                last=request.query.get("last") == "1",
            )
        except ProblemError as error:
            return problem_response(request, error)
        except OSError as error:
            log.error("a copy could not be written: %s", error.strerror or type(error).__name__)
            return problem_response(request, ProblemError(503, "unavailable", headers={"Retry-After": "600"}))
        return json_response(request, said)

    async def report(request: Request) -> Response:
        converted = await to_request(request, lantern.body_limit)
        if isinstance(converted, ServerResponse):
            return to_response(converted)
        return to_response(await run_in_threadpool(reported, converted))

    def people(request: ServerRequest, invites: bool) -> ServerResponse:
        """The main bridge says who its accounts are, or asks for an invitation."""
        what = "No account is copied here."
        try:
            if copied.off:
                raise ProblemError(503, "unavailable", "No account is copied here now.")
            device = mirrors.device(caller(request)[0].device or "")
            if device is None or device.frozen:
                raise not_found(what)
            try:
                document = load_json(request.body, limit=MAX_PEOPLE, where="the accounts of a bridge")
                if invites:
                    said = copied.invite(device, document)
                else:
                    said = copied.note(device, document, uid=lantern.uid, name=runtime.config.name)
            except (LanternError, ValueError) as error:
                raise ProblemError(400, "bad_request", "This is not what a bridge says.") from error
            if said is None:
                raise (
                    not_found(what) if invites else ProblemError(400, "bad_request", "This is not what a bridge says.")
                )
        except ProblemError as error:
            return problem_response(request, error)
        except OSError as error:
            log.error("the copied accounts could not be written: %s", error.strerror or type(error).__name__)
            return problem_response(request, ProblemError(503, "unavailable", headers={"Retry-After": "600"}))
        response = json_response(request, said, 201 if invites else 200)
        response.headers["Cache-Control"] = "no-store"
        return response

    async def named(request: Request) -> Response:
        converted = await to_request(request, MAX_PEOPLE)
        if isinstance(converted, ServerResponse):
            return to_response(converted)
        return to_response(await run_in_threadpool(people, converted, False))

    async def invited(request: Request) -> Response:
        converted = await to_request(request, lantern.body_limit)
        if isinstance(converted, ServerResponse):
            return to_response(converted)
        return to_response(await run_in_threadpool(people, converted, True))

    async def copy(request: Request) -> Response:
        converted = await to_request(request, PIECE)
        if isinstance(converted, ServerResponse):
            return to_response(converted)
        return to_response(await run_in_threadpool(piece, converted))

    app.add_api_route(LEFT, report, methods=["POST"], include_in_schema=False)
    app.add_api_route(LEFT + "/{sha256}", copy, methods=["GET", "PUT"], include_in_schema=False)
    app.add_api_route(ACCOUNTS, named, methods=["POST"], include_in_schema=False)
    app.add_api_route(INVITATION, invited, methods=["POST"], include_in_schema=False)
    app.add_api_route(ASK, ask, methods=["POST"], include_in_schema=False)
    app.add_api_route(CHANNEL, channel, methods=["GET"], include_in_schema=False)
    app.add_api_route(MIRROR, mirror, methods=["POST"], include_in_schema=False)
