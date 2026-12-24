# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""How the files of the library leave the bridge: the SDK's answer, its bytes sent our way.

The SDK decides everything of the answer (who may have the file, the range, the headers). Its adapter then holds a
thread for as long as a file waits for its bytes, which is nothing for a disk and very long for a shop. Here a file of
a shop comes through `game_cache`, whose waiting holds no thread. Both ways are timed, piece by piece (`network`).
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator, Callable, Generator
from functools import lru_cache

from fastapi import FastAPI, Request
from fastapi.responses import Response, StreamingResponse
from lantern.server import LanternApp, ServerRequest, ServerResponse
from lantern.server.fastapi import to_request, to_response
from lantern.server.http import FileBody, ProblemError, problem_response
from starlette.concurrency import run_in_threadpool
from starlette.types import Receive, Scope, Send

from lantern_bridge.game_cache import GameCache, Remote, Sending
from lantern_bridge.network import Flow, Network
from lantern_bridge.sources.tinfoil import UpstreamError

log = logging.getLogger("lantern_bridge.sending")

#: Where the traffic says which machine a request comes from (`TrafficMiddleware`).
MACHINE = "lantern_bridge.machine"


#: What an answer that sends no file says, for the measurements: refused, or the bridge failed.
_REFUSED = (401, 403, 429)


class _Disk:
    """The bytes of a file of a folder, read by a thread. The same shape as `game_cache.Sending`.

    Going to a thread and back costs as much as reading a piece: none is asked to say that there is nothing left."""

    def __init__(self, body: FileBody) -> None:
        self._pieces, self._left = iter(body), body.length
        self.disk = self.shop = 0.0

    def _next(self) -> bytes | None:
        began = time.perf_counter()
        try:
            return next(self._pieces, None)
        finally:
            self.disk += time.perf_counter() - began

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while self._left > 0 and (data := await run_in_threadpool(self._next)) is not None:
            self._left -= len(data)
            yield data

    def close(self) -> None:
        if isinstance(self._pieces, Generator):
            self._pieces.close()


class _Answer(StreamingResponse):
    """An answer that lets go of its file however it ends: whole, cut, or left by the console."""

    def __init__(
        self, sending: Sending | _Disk, body: AsyncIterator[bytes], answer: ServerResponse, flow: Flow
    ) -> None:
        super().__init__(body, status_code=answer.status, headers=dict(answer.headers.items()))
        self._sending, self._flow = sending, flow

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._sending.close()
            self._flow.end()


async def _timed(sending: Sending | _Disk, flow: Flow) -> AsyncIterator[bytes]:
    """The bytes as they come. What happens between two of them is their way out."""
    pieces, begun = aiter(sending), False
    while True:
        asked, disk, shop = time.perf_counter(), sending.disk, sending.shop
        try:
            data = await anext(pieces, None)
        except UpstreamError as error:
            flow.failed("source")
            if begun:  # too late to say it: the answer stops short, and the console asks again
                log.warning("a file stopped on the way: %s", error)
            raise
        except OSError:
            flow.failed("server")
            raise
        here = time.perf_counter()
        flow.got(here - asked, disk=sending.disk - disk, shop=sending.shop - shop)
        if data is None:
            return
        if not begun:
            begun = True
            flow.first()
        yield data
        flow.gave(len(data), time.perf_counter() - here)


async def _from(first: bytes, rest: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    yield first
    async for data in rest:
        yield data


def include_files(
    app: FastAPI, lantern: LanternApp, cache: GameCache, network: Network, source_of: Callable[[str], str]
) -> None:
    """Serve the files of `lantern` from `app`; to be called before the SDK's own `include`, which has the rest.
    `source_of`: the source a file of this machine belongs to, by its path."""

    owner = lru_cache(maxsize=4096)(source_of)  # asked for each piece of a file, of which a console takes thousands

    async def files(request: Request) -> Response:
        client = request.client.host if request.client else ""
        flow = network.flow(str(request.scope.get(MACHINE, "")), client)
        response: Response | None = None
        try:
            response = await _answer(request, flow)
            return response
        finally:
            if not isinstance(response, _Answer):  # which ends it itself, once sent
                flow.end()

    async def _answer(request: Request, flow: Flow) -> Response:
        converted = await to_request(request, lantern.body_limit)
        if isinstance(converted, ServerResponse):
            return to_response(converted)
        asked = time.perf_counter()

        def decide() -> tuple[ServerResponse, float]:
            began = time.perf_counter()
            return lantern.handle(converted), time.perf_counter() - began

        answer, took = await run_in_threadpool(decide)
        body = answer.body
        if not isinstance(body, FileBody):
            if answer.status in _REFUSED:
                flow.failed("refused")
            elif answer.status >= 500:
                flow.failed("server")
            return to_response(answer)
        remote = body.source if isinstance(body.source, Remote) else None
        flow.decided(
            remote.source if remote is not None else owner(body.path),
            body.length,
            remote=remote is not None,
            waited=time.perf_counter() - asked - took,
            took=took,
        )
        if remote is None:
            read = _Disk(body)
            return _Answer(read, _timed(read, flow), answer, flow)
        return await _remote(converted, answer, remote, body, flow)

    async def _remote(
        request: ServerRequest, answer: ServerResponse, remote: Remote, body: FileBody, flow: Flow
    ) -> Response:
        sending = cache.send(remote, body.start, body.length, flow.machine)
        pieces = _timed(sending, flow)
        try:  # the first bytes before the headers: a shop that does not answer can still be said
            first = await anext(pieces)
        except (UpstreamError, StopAsyncIteration) as error:
            sending.close()
            if isinstance(error, StopAsyncIteration):  # a shop that gave nothing, and no reason
                flow.failed("source")
            log.warning("source %s: a file cannot be sent: %s", remote.source, error)
            why = ProblemError(502, "bad_gateway", "The library this file comes from does not answer now.")
            return to_response(problem_response(request, why))
        except BaseException:
            sending.close()
            raise
        return _Answer(sending, _from(first, pieces), answer, flow)

    app.add_api_route(lantern.base + "/v1/files/{rest:path}", files, methods=["GET", "HEAD"], include_in_schema=False)
