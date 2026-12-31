# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The application behind ``/api/bridge/v1``: its routes, and the OpenAPI description made from them.

A route is added with ``Routes.add``, which takes the right it asks for; one added any other way opens to nobody.
Answers are models, so the description cannot say something
else than what is sent; a field without a value is left out.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable, Coroutine
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from lantern.server.accounts import utc
from lantern.server.http import ProblemError
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import Message

from lantern_bridge import build as this_build
from lantern_bridge import health, sheet_images
from lantern_bridge.admin import netguard
from lantern_bridge.api import BASE
from lantern_bridge.api.door import Caller, Door, Gate, LacksRight, problem
from lantern_bridge.api.limits import HEAVY, Limits
from lantern_bridge.api.live import EventStream, Live
from lantern_bridge.api.paging import Pages
from lantern_bridge.api.rights import BOTH

if TYPE_CHECKING:
    from lantern_bridge.accounts import BridgeAccounts
    from lantern_bridge.admin import Admin
    from lantern_bridge.api.tokens import Token
    from lantern_bridge.config import Config
    from lantern_bridge.runtime import Runtime
    from lantern_bridge.webhooks import Webhooks

DESCRIPTION = "/openapi.json"
#: The most bytes the body of a request may hold.
MOST_BODY = 64 << 10
#: What a 304 repeats of the answer it stands for.
_KEPT = ("ETag", "Cache-Control", "Vary", "RateLimit-Policy", "RateLimit")
#: Seconds it may take to come.
BODY_TIME = 15.0
#: The seconds an image has to come.
UPLOAD_TIME = 60.0


def stamp(seconds: float) -> str:
    """A time as the documents write it: UTC, to the second."""
    return utc(datetime.fromtimestamp(seconds, UTC))


# -- the documents ---------------------------------------------------------------------------------


class Document(BaseModel):
    """What every answer starts with. A new field keeps `schema`: a reader skips what it does not know."""

    model_config = ConfigDict(populate_by_name=True)
    schema_: int = Field(default=1, alias="schema", description="The version of this document's form.")


class Asked(BaseModel):
    """What a request says in its body. A field nobody knows is refused: it may be one of these, misspelt."""

    model_config = ConfigDict(extra="forbid")


class Problem(Document):
    """An error, as RFC 9457 writes it. `code` is the one to test."""

    type: str
    title: str
    status: int
    code: str
    detail: str | None = None
    language: str | None = None


class TokenSheet(Document):
    """The token the request was made with."""

    id: str
    name: str
    account: str | None = Field(None, description="The member whose token it is; absent for a token of the bridge.")
    rights: list[str] = Field(description="What it may do now.")
    created: str
    expires: str | None = Field(None, description="Absent: it has no end.")
    networks: list[str] | None = Field(
        None, description="The addresses and networks it is taken from. Absent: any the API answers to."
    )
    sources: list[str] | None = Field(
        None, description="The sources it is limited to, by their id. Absent: every source."
    )
    accounts: list[str] | None = Field(
        None, description="The accounts it is limited to, those that are still there. Absent: every account."
    )


class Check(BaseModel):
    kind: str = Field(description="What was looked at: `source`, `scan`, `index`, `disk`, `atlas`, `backup`…")
    source: str | None = Field(None, description="The source it is about, by its id.")
    status: Literal["ok", "warn", "fail"]
    problem: str | None = Field(
        None,
        description="Why it is not ok: `unread`, `unreachable`, `certificate`, `access`, `failing`, `slow`, `stale`, "
        "`damaged`, `rebuilt`, `unreadable`, `low`, `full` or `none`. More may come.",
    )


class Library(BaseModel):
    titles: int = Field(description="Games offered now.")
    apps: int = Field(description="Games, updates and add-ons offered now.")
    hashed: int = Field(description="Files whose hash is known.")
    pending: int = Field(description="Files still to be hashed: they are not offered yet.")


class Status(Document):
    """The state of the bridge."""

    name: str
    version: str
    update: str | None = Field(None, description="A newer release, when there is one.")
    status: Literal["ok", "warn", "fail"] = Field(description="The worst of the checks.")
    checks: list[Check]
    library: Library


class Origin(BaseModel):
    uid: str
    name: str
    version: str


class Happened(BaseModel):
    count: int = Field(description="How many there were: events of a type are gathered for ten seconds.")
    items: list[dict[str, str | int]] = Field(description="The first 50 at most; `docs/webhooks.md` says the fields.")


class Event(Document):
    """What the `data` of an event holds: the same as a webhook is sent."""

    type: str
    timestamp: str
    bridge: Origin
    data: Happened


# -- the routes --------------------------------------------------------------------------------------


async def _bounded(request: Request, most: int = MOST_BODY, seconds: float | None = None) -> Request:
    """The request with its body read, never past `most` bytes."""
    read, seconds = bytearray(), BODY_TIME if seconds is None else seconds
    try:
        async with asyncio.timeout(seconds):
            async for chunk in request.stream():
                read += chunk
                if len(read) > most:
                    raise ProblemError(413, "too_large", f"The body of this request is {most} bytes at most.")
    except TimeoutError:
        raise ProblemError(
            408, "too_slow", f"The body of this request has {seconds:.0f} seconds to come.", title="Too slow"
        ) from None
    body, given = bytes(read), False

    async def receive() -> Message:
        nonlocal given
        if given:
            return await request.receive()
        given = True
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(request.scope, receive)


def _etag(body: bytes) -> str:
    return f'"{hashlib.sha256(body).hexdigest()[:32]}"'


def _known_etag(request: Request, etag: str) -> bool:
    """Whether the caller has this document already."""
    known = [t.strip().removeprefix("W/") for t in ",".join(request.headers.getlist("if-none-match")).split(",")]
    return etag in known or "*" in known


class _Route(APIRoute):
    """A route of the API. The door comes before anything of the request is read, its body included; a route that
    was given no check opens to nobody. A filter it does not know is refused: misspelt and passed over, it would
    answer with everything, or do more than was asked. Its documents carry an ETag: asked again with it, one that
    did not change costs a 304."""

    check: Callable[[Request], Caller] | None = None
    right: str | None = None
    members = heavy = upload = False
    keeps: tuple[str, ...] = ()
    turns: Callable[[str], AbstractAsyncContextManager[None]]
    tell: Callable[[Token, str, str], None]

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()
        filters = {field.alias for field in self.dependant.query_params}

        async def guarded(request: Request) -> Response:
            if self.check is None:
                raise RuntimeError(f"{self.path} asks for no right")
            request.state.caller = caller = await run_in_threadpool(self.check, request)
            for name in request.query_params:
                if name not in filters:
                    raise ProblemError(400, "bad_request", f"{name[:32]!a}: this address has no such filter.")
                if len(request.query_params.getlist(name)) > 1:
                    raise ProblemError(400, "bad_request", f"{name}: give it once.")
            whole = request if request.method == "GET" or self.upload else await _bounded(request)
            async with self.turns(caller.token.id):
                if self.upload:  # an image is read in its turn: only a few are held at once
                    whole = await _bounded(request, sheet_images.MAX_IMAGE, UPLOAD_TIME)
                try:
                    answer = await handler(whole)
                except LacksRight as error:  # a right the route looks at itself
                    self.tell(caller.token, "right", error.right)
                    raise
            answer.headers.update(caller.counted.headers())
            if isinstance(answer, EventStream):
                return answer  # it says its own, and has no end to be known by
            answer.headers.setdefault("Cache-Control", "private, no-cache")
            answer.headers.setdefault("Vary", "Authorization")
            if request.method != "GET" or answer.status_code != 200:
                return answer
            answer.headers["ETag"] = etag = _etag(bytes(answer.body))
            if not _known_etag(request, etag):
                return answer
            return Response(status_code=304, headers={k: answer.headers[k] for k in _KEPT if k in answer.headers})

        return guarded


_IMAGE_BODY = {
    "required": True,
    "description": "The bytes of the image, which are what says its type.",
    "content": {
        kind: {"schema": {"type": "string", "format": "binary"}} for kind in sorted(sheet_images.TYPES.values())
    },
}


class Routes:
    """Adds the routes, each with the right it asks for: the only way to add one that answers."""

    def __init__(self, app: FastAPI, door: Door) -> None:
        self.app, self.door = app, door

    def add(
        self,
        method: str,
        path: str,
        right: str | None,
        model: type[Document],
        *,
        members: bool = False,
        stream: bool = False,
        heavy: bool = False,
        status: int = 200,
        upload: bool = False,
        keeps: tuple[str, ...] = (),
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """A route. `right`: the one it asks for, or None for one any good token opens. `members`: see
        `Door.needs`. `stream`: it answers events, whose data are of this model. `heavy`: it makes the
        bridge work long, or reaches many at once, and a token has few of them a minute. `status`: 202 for what
        goes on after the answer. `upload`: its body is an image, and not a document. `keeps`: the limits of a
        token the route keeps to (`Door.needs`): none, and no limited token gets in. The function's name is the
        operation's, the first line of its text the summary."""

        def added(function: Callable[..., Any]) -> Callable[..., Any]:
            summary, _, more = (function.__doc__ or "").strip().partition("\n")
            asks = f"Right: `{right}`." if right is not None else "Any token."
            self.app.add_api_route(
                path,
                function,
                methods=[method],
                operation_id=function.__name__,
                summary=summary.rstrip("."),
                description="\n\n".join(
                    x
                    for x in (
                        " ".join(more.split()),
                        asks,
                        "Open to members' tokens." if members else "",
                        f"At most {HEAVY[0]} of these a minute." if heavy else "",
                        f"Open to tokens limited to some {' or '.join(keeps)}." if keeps else "",
                    )
                    if x
                ),
                response_model=None if stream else model,
                status_code=status,
                response_class=EventStream if stream else JSONResponse,
                response_model_exclude_none=True,
                responses={"default": {"model": Problem, "description": "An error."}}
                | ({200: {"model": model, "description": "The events, as they happen."}} if stream else {}),
                openapi_extra={"security": [{"token": [right] if right is not None else []}]}
                | ({"requestBody": _IMAGE_BODY} if upload else {}),
            )
            route = self.app.router.routes[-1]
            assert isinstance(route, _Route)  # noqa: S101
            route.check = self.door.needs(right, members=members, heavy=heavy, keeps=keeps)
            route.turns = self.door.limits.turns.turn
            route.tell = self.door.tell
            route.right, route.members, route.heavy, route.upload = right, members, heavy, upload
            route.keeps = keeps
            return function

        return added


def _status(runtime: Runtime) -> Status:
    counts, (apps, titles) = runtime.index.counts(), runtime.projection.served()
    checks = health.run(runtime)
    updates = runtime.updates
    # A check's detail stays out, its code says why: the detail may quote a path, or what a shop answered.
    return Status(
        name=runtime.config.name,
        version=this_build.label(),
        update=updates.latest if updates is not None and updates.available else None,
        status=health.overall(checks),  # type: ignore[arg-type]
        checks=[
            Check(kind=kind, source=source or None, status=check.status, problem=check.code or None)  # type: ignore[arg-type]
            for check in checks
            for kind, _, source in (check.name.partition(":"),)
        ],
        library=Library(titles=titles, apps=apps, hashed=counts["hashed"], pending=counts["pending"]),
    )


def _add_routes(routes: Routes, runtime: Runtime, live: Live) -> None:
    @routes.add("GET", "/status", "status.read", Status)
    def get_status() -> Status:
        """The state of the bridge.

        Its health, what it offers and the hashing still to do. It names no path and no address of a source.
        """
        return _status(runtime)

    @routes.add("GET", "/token", None, TokenSheet, members=True, keeps=BOTH)
    def get_token(request: Request) -> TokenSheet:
        """The token of this request.

        What it may do now and when it ends: enough for a program to check what it was given.
        """
        caller: Caller = request.state.caller
        token = caller.token
        return TokenSheet(
            id=token.id,
            name=token.name,
            account=token.account or None,
            rights=list(caller.rights),
            created=stamp(token.created),
            expires=stamp(token.expires) if token.expires is not None else None,
            networks=list(token.networks) or None,
            sources=sorted(caller.sources) if caller.sources is not None else None,
            accounts=sorted(caller.accounts) if caller.accounts is not None else None,
        )

    @routes.add("GET", "/events", None, Event, stream=True)
    async def get_events(
        request: Request,
        types: Annotated[
            str | None, Query(description="Types of events or families, with commas. Absent: all the token may have.")
        ] = None,
        last_event_id: Annotated[
            str | None, Header(description="The id of the last event received, to have those that came since.")
        ] = None,
    ) -> EventStream:
        """The events as they happen.

        A stream of server-sent events that does not end: `event` is the type, `data` the document a webhook is sent.
        `ready` comes first, and again now and then; it only gives an id to keep. A token is sent the events that the
        rights it has let it read elsewhere. An id too old to miss nothing answers 410.
        """
        return await live.open(request.state.caller, types, last_event_id)


# -- the application -------------------------------------------------------------------------------


def _describe(app: FastAPI) -> dict[str, Any]:
    """The OpenAPI document. It names no version of the bridge: it changes when the API does, and only then."""
    if app.openapi_schema is None:
        document = get_openapi(
            title="Lantern bridge",
            version="1",
            openapi_version="3.1.0",
            description="The bridge's own API, for scripts and other tools. Off until the settings turn it on.",
            license_info={"name": "MIT", "identifier": "MIT"},
            routes=app.routes,
            servers=[{"url": BASE}],
        )
        document["components"]["securitySchemes"] = {
            "token": {"type": "http", "scheme": "bearer", "description": "A token of the bridge (`lbr_…`)."}
        }
        for item in document["paths"].values():
            for operation in item.values():  # the framework writes every answer as plain JSON
                content = operation["responses"]["default"]["content"]
                _, schema = content.popitem()
                content["application/problem+json"] = schema
                done = next(answer for status, answer in operation["responses"].items() if status != "default")
                if (events := done["content"].get(EventStream.media_type)) is not None:
                    events["schema"].pop("type")  # "string", which the framework writes beside the document's own
        app.openapi_schema = document
    return app.openapi_schema


async def _known(_: Request, error: Exception) -> Response:
    """The errors a request may cause, as problem documents."""
    if isinstance(error, ProblemError):
        return problem(error)
    if isinstance(error, RequestValidationError):
        what = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()[:5])
        return problem(ProblemError(400, "bad_request", what))
    if isinstance(error, StarletteHTTPException):
        code = {404: "not_found"}.get(error.status_code, "bad_request")
        return problem(ProblemError(error.status_code, code, headers=error.headers))
    return problem(ProblemError(500, "internal_error"))


def build(runtime: Runtime, door: Door, live: Live, admin: Admin, accounts: BridgeAccounts) -> FastAPI:
    """The API without its gate."""
    from lantern_bridge.api import (
        inbox,
        kept,
        line,
        maintenance,
        mirrors,
        people,
        reading,
        settings,
        sheets,
        webhooks,
        writing,
    )  # they are written with what is above

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    app.router.route_class = _Route
    for error in (ProblemError, RequestValidationError, StarletteHTTPException, Exception):
        app.add_exception_handler(error, _known)
    routes = Routes(app, door)
    _add_routes(routes, runtime, live)
    reader = reading.add_routes(routes, runtime, accounts, lambda: Pages(door.tokens.cursor_key))
    writing.add_routes(routes, reader, admin)
    sheets.add_routes(routes, reader)
    kept.add_routes(routes, reader)
    inbox.add_routes(routes, reader)
    people.add_routes(routes, reader, admin, accounts)
    settings.add_routes(routes, runtime, admin)
    if runtime.maintenance is not None:  # the application always gives one
        maintenance.add_routes(routes, runtime, runtime.maintenance)
    if runtime.line is not None:  # likewise
        line.add_routes(routes, runtime, accounts, runtime.line)
    webhooks.add_routes(routes, reader)
    mirrors.add_routes(routes, runtime)
    app.state.live, app.state.limits = live, door.limits

    described = b""

    async def description(request: Request) -> Response:
        """The same for everybody, without a token: it is written once."""
        nonlocal described
        try:
            counted = door.limits.describe(netguard.counted_by(door.address(request)))
        except ProblemError as error:
            return problem(error)
        if not described:
            described = bytes(JSONResponse(_describe(app)).body)
        headers = {"Cache-Control": "no-cache", "ETag": _etag(described), **counted.headers()}
        if _known_etag(request, headers["ETag"]):
            return Response(status_code=304, headers=headers)
        return Response(described, headers=headers, media_type="application/json")

    app.add_route(DESCRIPTION, description, include_in_schema=False)  # the same for everybody, and public in docs/
    app.openapi = lambda: _describe(app)  # type: ignore[method-assign]
    return app


def mount(
    app: FastAPI,
    config: Config,
    runtime: Runtime,
    admin: Admin,
    accounts: BridgeAccounts,
    *,
    webhooks: Webhooks,
    limits: Limits | None = None,
) -> FastAPI | None:
    """Puts the API in the bridge when the settings turn it on. Off, there is nothing at its address."""
    webhooks.keep(config.api.enabled)
    if not config.api.enabled:
        return None
    door = Door(
        accounts.tokens,
        accounts,
        config.api.member_rights,
        admin.client,
        limits=limits,
        blocked=lambda: runtime.history.event("signin_blocked", detail="too many wrong tokens (API)"),
        refused=lambda token, why: runtime.history.event("token_refused", token.name, why, actor=f"API: {token.name}"),
    )
    api = build(runtime, door, Live(webhooks, door), admin, accounts)
    app.mount(BASE, Gate(api, config, admin))
    return api
