# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""How the files of the library leave the bridge: the SDK's answer, its bytes sent our way.

The SDK decides everything of the answer (who may have the file, the range, the headers). Its adapter then holds a
thread for as long as a file waits for its bytes, which is nothing for a disk and very long for a shop. Here a file of
a shop comes through `game_cache`, whose waiting holds no thread.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.responses import Response, StreamingResponse
from lantern.server import LanternApp, ServerRequest, ServerResponse
from lantern.server.fastapi import to_request, to_response
from lantern.server.http import FileBody, ProblemError, problem_response
from starlette.concurrency import run_in_threadpool
from starlette.types import Receive, Scope, Send

from lantern_bridge.game_cache import GameCache, Remote, Sending
from lantern_bridge.sources.tinfoil import UpstreamError

log = logging.getLogger("lantern_bridge.sending")

#: Where the traffic says which machine a request comes from (`TrafficMiddleware`).
MACHINE = "lantern_bridge.machine"


class _Answer(StreamingResponse):
    """An answer that lets go of its file however it ends: whole, cut, or left by the console."""

    def __init__(self, sending: Sending, body: AsyncIterator[bytes], answer: ServerResponse) -> None:
        super().__init__(body, status_code=answer.status, headers=dict(answer.headers.items()))
        self._sending = sending

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._sending.close()


async def _from(first: bytes, rest: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    yield first
    try:
        async for data in rest:
            yield data
    except UpstreamError as error:  # too late to say it: the answer stops short, and the console asks again
        log.warning("a file stopped on the way: %s", error)
        raise


def include_files(app: FastAPI, lantern: LanternApp, cache: GameCache) -> None:
    """Serve the files of `lantern` from `app`; to be called before the SDK's own `include`, which has the rest."""

    async def files(request: Request) -> Response:
        converted = await to_request(request, lantern.body_limit)
        if isinstance(converted, ServerResponse):
            return to_response(converted)
        answer: ServerResponse = await run_in_threadpool(lantern.handle, converted)
        body = answer.body
        if not isinstance(body, FileBody) or not isinstance(body.source, Remote):
            return to_response(answer)
        return await _remote(converted, answer, body.source, body, str(request.scope.get(MACHINE, "")))

    async def _remote(
        request: ServerRequest, answer: ServerResponse, remote: Remote, body: FileBody, who: str
    ) -> Response:
        sending = cache.send(remote, body.start, body.length, who)
        pieces = aiter(sending)
        try:  # the first bytes before the headers: a shop that does not answer can still be said
            first = await anext(pieces)
        except (UpstreamError, StopAsyncIteration) as error:
            sending.close()
            log.warning("source %s: a file cannot be sent: %s", remote.source, error)
            why = ProblemError(502, "bad_gateway", "The library this file comes from does not answer now.")
            return to_response(problem_response(request, why))
        except BaseException:
            sending.close()
            raise
        return _Answer(sending, _from(first, pieces), answer)

    app.add_api_route(lantern.base + "/v1/files/{rest:path}", files, methods=["GET", "HEAD"], include_in_schema=False)
