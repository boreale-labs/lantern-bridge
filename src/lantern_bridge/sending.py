# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""How the files of the library leave the bridge: the SDK's answer, its bytes sent our way.

The SDK decides everything of the answer (who may have the file, the range, the headers). Its adapter then holds a
thread for as long as a file waits for its bytes, which is nothing for a disk and very long for a shop. Here a file of
a shop comes through `game_cache`, whose waiting holds no thread. Both ways are timed, piece by piece (`network`), and
leave no faster than the console may take them (`pacing`). The waiting line (`line`) is told when each begins and ends.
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
from lantern.digest import digest_sha256
from lantern.server import LanternApp, ServerRequest, ServerResponse
from lantern.server.fastapi import to_request, to_response
from lantern.server.http import FileBody, ProblemError, problem_response
from starlette.types import Receive, Scope, Send

from lantern_bridge.game_cache import TAKES, GameCache, Remote, Sending
from lantern_bridge.line import GIVEN, HOW, Line, Ticket
from lantern_bridge.mirroring import BLOBS, CHUNKS, Mirroring
from lantern_bridge.network import Flow, Network, network_of
from lantern_bridge.pacing import ASKING, Pacer, Turn
from lantern_bridge.sources.lantern import COPY
from lantern_bridge.sources.tinfoil import Later, UpstreamError

log = logging.getLogger("lantern_bridge.sending")

#: Where the traffic says which machine a request comes from (`TrafficMiddleware`).
MACHINE = "lantern_bridge.machine"
#: Likewise, the account of that machine.
ACCOUNT = "lantern_bridge.account"
#: Pieces of files decided or read at once. They have threads of their own, so that a page or a small answer never waits
#: behind them.
READS = 40
#: Bytes of a folder's file read at once. A console that reads slower than the disk holds about two of these per
#: connection: with 1 MiB, the SDK's size, 2 000 consoles held 1.6 GB on some runs.
PIECE = 512 * 1024
#: Seconds after which a file is asked for again, while the library is being filled: at the start, or after a change of
#: the settings.
FILLING = 3


#: What an answer that sends no file says, for the measurements: refused, or the bridge failed.
_REFUSED = (401, 403, 429)


class _Disk:
    """The bytes of a file of a folder, read by a thread. The same shape as `game_cache.Sending`.

    Going to a thread and back costs as much as reading a piece: none is asked to say that there is nothing left."""

    def __init__(self, body: FileBody, threads: CapacityLimiter) -> None:
        self._pieces, self.length, self._threads = iter(body), body.length, threads
        self._left = self.length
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
        self,
        sending: Sending | _Disk,
        body: AsyncIterator[bytes],
        answer: ServerResponse,
        flow: Flow,
        turn: Turn,
        *,
        over: Callable[[], None],
    ) -> None:
        super().__init__(body, status_code=answer.status, headers=dict(answer.headers.items()))
        self._sending, self._flow, self._turn, self._over = sending, flow, turn, over

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._sending.close()
            self._turn.end()
            self._flow.end()
            self._over()


async def _timed(
    sending: Sending | _Disk, flow: Flow, turn: Turn, took: Callable[[int], bool] | None = None
) -> AsyncIterator[bytes]:
    """The bytes as they come, each when its turn comes. What happens between two of them is their way out. `took`: told
    how many left, and says whether the others may."""
    pieces, begun, left = aiter(sending), False, sending.length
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
            left -= size
            if took is not None and not took(size) and left > 0:
                flow.failed("refused")
                log.info("a file stopped on the way: the bridge that took it may not go on")
                raise UpstreamError("the link was cut, or this bridge had all it may take in the month")


async def _from(first: bytes, rest: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    yield first
    async for data in rest:
        yield data


class Sender:
    """Sends the files that something decided to give: timed, each at its pace, through the cache when they are far."""

    def __init__(
        self,
        cache: GameCache,
        *,
        network: Network,
        pacer: Pacer,
        source_of: Callable[[str], str],
        line: Line | None = None,
        meter: Callable[[str], Callable[[int], bool] | None] | None = None,
    ) -> None:
        """`source_of`: the source a file of this machine belongs to, by its path. `line`: the waiting line, for the
        files it was asked about. `meter`: what counts the bytes a linked bridge takes, by its account, and ends it."""
        self.cache, self.network, self.pacer, self.line, self.meter = cache, network, pacer, line, meter
        self.owner = lru_cache(maxsize=4096)(source_of)  # asked for each piece of a file, of which a console takes many
        self.threads = CapacityLimiter(READS)

    async def answer(
        self,
        request: Request,
        decide: Callable[[ServerRequest], ServerResponse],
        *,
        machine: str,
        account: str = "",
        asks: bool = True,
        body_limit: int = 0,
        waits: Callable[[], bool] = lambda: False,
        ended: Callable[[], object] | None = None,
    ) -> Response:
        """`machine`: who takes it, which has one turn for all it takes. `asks`: it counts as having asked for the game.
        `waits`: whether a 503 is no failure of the bridge now. `ended`: called once a file it decided to send is sent,
        or is not going to be."""
        client = request.client.host if request.client else ""
        flow = self.network.flow(machine, client)
        response: Response | None = None
        sends = behind = False
        ticket: Ticket | None = None
        begun: tuple[Ticket, int, int] | None = None  # as the line was told

        def over() -> None:
            nonlocal sends, begun
            if begun is not None and self.line is not None:
                (known, start, length), begun = begun, None
                self.line.end(known, flow, start, length)
            if sends and ended is not None:
                sends = False
                ended()

        try:
            converted = await to_request(request, body_limit)
            if isinstance(converted, ServerResponse):
                return to_response(converted)
            asked = time.perf_counter()

            def decided() -> tuple[ServerResponse, float]:
                nonlocal sends, ticket, behind
                began = time.perf_counter()
                ASKING.set(machine)  # in the context of this thread alone
                GIVEN.set(None)
                HOW.set("")
                answer = decide(converted)
                ticket, behind = GIVEN.get(), HOW.get() == "linked"
                sends = isinstance(answer.body, FileBody)
                return answer, time.perf_counter() - began

            answer, took = await to_thread.run_sync(decided, limiter=self.threads)
            body = answer.body
            if not isinstance(body, FileBody):
                if answer.status in _REFUSED:
                    flow.failed("refused")
                elif answer.status >= 500 and not (
                    answer.status == 503 and (waits() or answer.headers.get("Lantern-Pace"))  # it waits its turn
                ):
                    flow.failed("server")
                return to_response(answer)
            remote = body.source if isinstance(body.source, Remote) else None
            flow.decided(
                remote.source if remote is not None else self.owner(body.path),
                body.length,
                remote=remote is not None,
                waited=time.perf_counter() - asked - took,
                took=took,
            )
            if ticket is not None and self.line is not None:
                begun = ticket, body.start, body.length
                self.line.begin(ticket, flow, body.start, body.length)
            place = self.network.names.of(network_of(client))
            turn = self.pacer.turn(machine, account, place, body.length, behind=behind)
            count = self.meter(account) if behind and self.meter is not None else None
            if remote is None:
                if asks and body.length >= TAKES and (sha256 := digest_sha256(answer.headers.get("Repr-Digest"))):
                    self.cache.asked(sha256, machine)
                body.chunk = PIECE
                read = _Disk(body, self.threads)
                response = _Answer(read, _timed(read, flow, turn, count), answer, flow, turn, over=over)
                return response
            sending = self.cache.send(remote, body.start, body.length, machine if asks else "")
            response = await self._remote(converted, answer, sending, flow=flow, turn=turn, over=over, took=count)
            return response
        finally:
            if not isinstance(response, _Answer):  # which ends it itself, once sent
                flow.end()
                over()

    @staticmethod
    async def _remote(
        request: ServerRequest,
        answer: ServerResponse,
        sending: Sending,
        *,
        flow: Flow,
        turn: Turn,
        over: Callable[[], None],
        took: Callable[[int], bool] | None,
    ) -> Response:
        remote, pieces = sending.remote, _timed(sending, flow, turn, took)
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
        return _Answer(sending, _from(first, pieces), answer, flow, turn, over=over)


def include_files(app: FastAPI, lantern: LanternApp, sender: Sender, *, listed: Callable[[], bool]) -> None:
    """Serve the files of `lantern` from `app`; to be called before the SDK's own `include`, which has the rest.
    `listed`: whether the library was filled once: until then, a file it does not know is one to ask again for."""

    async def files(request: Request) -> Response:
        known = listed()  # looked at first: it may be filled meanwhile

        def decide(asked: ServerRequest) -> ServerResponse:
            answer = lantern.handle(asked)
            if known or answer.status != 404:
                return answer
            later = {"Retry-After": str(FILLING)}
            why = ProblemError(503, "unavailable", "The library is being read again; ask again.", headers=later)
            return problem_response(asked, why)

        return await sender.answer(
            request,
            decide,
            machine=str(request.scope.get(MACHINE, "")),
            account=str(request.scope.get(ACCOUNT, "")),
            asks=COPY not in request.headers,
            body_limit=lantern.body_limit,
            waits=lambda: not known or lantern.maintenance.active,
        )

    app.add_api_route(lantern.base + "/v1/files/{rest:path}", files, methods=["GET", "HEAD"], include_in_schema=False)


def include_mirror(app: FastAPI, mirroring: Mirroring, sender: Sender) -> None:
    """Serve the copies this machine keeps for another bridge, and the digests of their pieces. Who takes them is
    somebody of that bridge: only their address is used, for as long as the answer lasts, to give each its part."""

    async def blobs(request: Request) -> Response:
        client = request.client.host if request.client else ""
        return await sender.answer(
            request, mirroring.answer, machine=f"addr:{client}", asks=False, ended=mirroring.done
        )

    for path in (BLOBS, CHUNKS):
        app.add_api_route(path + "{sha256}", blobs, methods=["GET", "HEAD"], include_in_schema=False)
