# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""How the files of the library leave the bridge: the SDK's answer, its bytes sent our way.

The SDK decides everything of the answer (who may have the file, the range, the headers). Its adapter then holds a
thread for as long as a file waits for its bytes, which is nothing for a disk and very long for a shop. Here a file of
a shop comes through `game_cache`, whose waiting holds no thread. Both ways are timed, piece by piece (`network`), and
leave no faster than the console may take them (`pacing`).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable, Generator
from functools import lru_cache
from math import ceil

from anyio import CapacityLimiter, to_thread
from fastapi import FastAPI, Request
from fastapi.responses import Response, StreamingResponse
from lantern.server import LanternApp, ServerRequest, ServerResponse
from lantern.server.fastapi import to_request, to_response
from lantern.server.http import FileBody, ProblemError, problem_response
from starlette.types import Receive, Scope, Send

from lantern_bridge.game_cache import GameCache, Remote, Sending
from lantern_bridge.network import Flow, Network, network_of
from lantern_bridge.pacing import ASKING, Pacer, Turn
from lantern_bridge.sources.tinfoil import Later, UpstreamError

log = logging.getLogger("lantern_bridge.sending")

#: Where the traffic says which machine a request comes from (`TrafficMiddleware`).
MACHINE = "lantern_bridge.machine"
#: Likewise, the account of that machine.
ACCOUNT = "lantern_bridge.account"
#: Pieces of files decided or read at once. They have threads of their own, so that a page or a small answer never waits
#: behind them.
READS = 40
#: Seconds after which a file is asked for again, while the library is being filled: at the start, or after a change of
#: the settings.
FILLING = 3


#: What an answer that sends no file says, for the measurements: refused, or the bridge failed.
_REFUSED = (401, 403, 429)


class _Disk:
    """The bytes of a file of a folder, read by a thread. The same shape as `game_cache.Sending`.

    Going to a thread and back costs as much as reading a piece: none is asked to say that there is nothing left."""

    def __init__(self, body: FileBody, threads: CapacityLimiter) -> None:
        self._pieces, self._left, self._threads = iter(body), body.length, threads
        self.disk = self.shop = 0.0

    def _next(self) -> bytes | None:
        began = time.perf_counter()
        try:
            return next(self._pieces, None)
        finally:
            self.disk += time.perf_counter() - began

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while self._left > 0 and (data := await self._read()) is not None:
            self._left -= len(data)
            yield data

    async def _read(self) -> bytes | None:
        return await to_thread.run_sync(self._next, limiter=self._threads)

    def close(self) -> None:
        if isinstance(self._pieces, Generator):
            self._pieces.close()


class _Answer(StreamingResponse):
    """An answer that lets go of its file however it ends: whole, cut, or left by the console."""

    def __init__(
        self, sending: Sending | _Disk, body: AsyncIterator[bytes], answer: ServerResponse, flow: Flow, turn: Turn
    ) -> None:
        super().__init__(body, status_code=answer.status, headers=dict(answer.headers.items()))
        self._sending, self._flow, self._turn = sending, flow, turn

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._sending.close()
            self._turn.end()
            self._flow.end()


async def _timed(sending: Sending | _Disk, flow: Flow, turn: Turn) -> AsyncIterator[bytes]:
    """The bytes as they come, each when its turn comes. What happens between two of them is their way out."""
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
        flow.got(time.perf_counter() - asked, disk=sending.disk - disk, shop=sending.shop - shop)
        if data is None:
            return
        if not begun:
            begun = True
            flow.first()
        at = 0
        while at < len(data):
            size = turn.size(len(data) - at)
            if (pause := turn.take(size)) > 0:
                began = time.perf_counter()
                await asyncio.sleep(pause)
                flow.held(time.perf_counter() - began, limited=turn.limited)
            leaves = time.perf_counter()
            yield data if size == len(data) else data[at : at + size]
            flow.gave(size, time.perf_counter() - leaves)
            at += size


async def _from(first: bytes, rest: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    yield first
    async for data in rest:
        yield data


def include_files(
    app: FastAPI,
    lantern: LanternApp,
    cache: GameCache,
    *,
    network: Network,
    pacer: Pacer,
    source_of: Callable[[str], str],
    listed: Callable[[], bool],
) -> None:
    """Serve the files of `lantern` from `app`; to be called before the SDK's own `include`, which has the rest.
    `source_of`: the source a file of this machine belongs to, by its path. `listed`: whether the library was filled
    once: until then, a file it does not know is one to ask again for."""

    owner = lru_cache(maxsize=4096)(source_of)  # asked for each piece of a file, of which a console takes thousands

    threads = CapacityLimiter(READS)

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
        asked, known = time.perf_counter(), listed()  # looked at first: it may be filled meanwhile

        def decide() -> tuple[ServerResponse, float]:
            began = time.perf_counter()
            ASKING.set(flow.machine)  # in the context of this thread alone
            return lantern.handle(converted), time.perf_counter() - began

        answer, took = await to_thread.run_sync(decide, limiter=threads)
        body = answer.body
        if answer.status == 404 and not known:
            why = ProblemError(
                503, "unavailable", "The library is being read again; ask again.", headers={"Retry-After": str(FILLING)}
            )
            return to_response(problem_response(converted, why))
        if not isinstance(body, FileBody):
            if answer.status in _REFUSED:
                flow.failed("refused")
            elif answer.status >= 500 and not (answer.status == 503 and lantern.maintenance.active):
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
        place = network.names.of(network_of(request.client.host if request.client else ""))
        turn = pacer.turn(flow.machine, str(request.scope.get(ACCOUNT, "")), place, body.length)
        if remote is None:
            read = _Disk(body, threads)
            return _Answer(read, _timed(read, flow, turn), answer, flow, turn)
        return await _remote(converted, answer, remote, body, flow=flow, turn=turn)

    async def _remote(
        request: ServerRequest, answer: ServerResponse, remote: Remote, body: FileBody, *, flow: Flow, turn: Turn
    ) -> Response:
        sending = cache.send(remote, body.start, body.length, flow.machine)
        pieces = _timed(sending, flow, turn)
        try:  # the first bytes before the headers: a shop that does not answer can still be said
            first = await anext(pieces)
        except (UpstreamError, StopAsyncIteration) as error:
            sending.close()
            turn.end()
            if isinstance(error, StopAsyncIteration):  # a shop that gave nothing, and no reason
                flow.failed("source")
            log.warning("source %s: a file cannot be sent: %s", remote.source, error)
            why = ProblemError(502, "bad_gateway", "The library this file comes from does not answer now.")
            if isinstance(error, Later):  # the console waits as long as the bridge has to
                seconds = {"Retry-After": str(ceil(error.seconds))}
                why = ProblemError(
                    503, "unavailable", "The library this file comes from asks for time.", headers=seconds
                )
            return to_response(problem_response(request, why))
        except BaseException:
            sending.close()
            turn.end()
            raise
        return _Answer(sending, _from(first, pieces), answer, flow, turn)

    app.add_api_route(lantern.base + "/v1/files/{rest:path}", files, methods=["GET", "HEAD"], include_in_schema=False)
