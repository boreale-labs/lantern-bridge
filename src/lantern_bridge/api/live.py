# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""``GET /events``: what the webhooks tell, as a stream (server-sent events) for a program nobody can call.

The events are those the engine of the webhooks writes down (`webhooks.py`), read from its file. A stream keeps nothing
but its place in that file, so what a client costs does not grow with what happens, nor with how slowly it reads:

- it reads ``BATCH`` events at a time, and the next ones once those are gone;
- a client that takes nothing for ``STALLED`` seconds is cut. It comes back with ``Last-Event-ID`` and misses nothing;
- a token has ``PER_TOKEN`` streams: one more takes the place of its oldest, which is often a connection that died
  without a word. There are ``TOTAL`` in all, those that are ending included.

An id is a place in the file and the run it belongs to (`hook_store.Store.run`). One whose place is erased, or of
another run, answers 410: events may have been missed, and the client is told rather than left to believe it has all.

The token is looked at after each reading, before anything of it is sent, and every ``CHECK`` seconds: one that is
revoked, by a page or from a terminal, loses its streams at once, even one that is stuck in the middle of a sending.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import sqlite3
import time
from collections.abc import Awaitable, Callable, Collection
from typing import TYPE_CHECKING, Any

from lantern.server.http import ProblemError
from lantern.server.pairing import slow_down
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from lantern_bridge.api.door import Caller, Door, LacksRight, problem
from lantern_bridge.hook_events import FAMILIES, TYPES
from lantern_bridge.hook_store import HookError, Kept

if TYPE_CHECKING:
    from lantern_bridge.webhooks import Webhooks

log = logging.getLogger("lantern_bridge.api")

PER_TOKEN = 4
TOTAL = 100
BATCH = 10
#: Seconds between two signs of life, when nothing happens.
BEAT = 15.0
#: Seconds a client may take to make room for what it is sent.
STALLED = 30.0
#: Seconds between two looks at the tokens of the open streams.
CHECK = 1.0
#: A client that is sent none of the events that happen is told where it is this often, for its id not to grow old.
MARK = 3600.0
#: Milliseconds a client is asked to wait before it comes back, at random between the two: a hundred that are cut
#: together do not come back together.
RETRY = (2000, 6000)

_ID = re.compile(r"([0-9a-f]{12})-([0-9]{1,18})", re.ASCII)
#: Ends of lines for some readers, though not for JSON.
_LINES = str.maketrans({c: f"\\u{ord(c):04x}" for c in "\x85\u2028\u2029"})

_FAMILY_RIGHTS = {
    "library": "library.read",
    "source": "status.read",
    "request": "requests.read",
    "wish": "people.read",
    "pairing": "people.read",
    "device": "people.read",
    "account": "people.read",
    "message": "messages.read",
    "maintenance": "status.read",
    "task": "status.read",
    "backup": "status.read",
    "inbox": "inbox.read",
    "homebrew": "library.read",
    "bridge": "status.read",
    "mirror": "status.read",
}
#: The right each event asks for: the one that reads the same thing elsewhere in the API.
RIGHTS: dict[str, str] = {kind: _FAMILY_RIGHTS[family] for family, kinds in FAMILIES.items() for kind in kinds} | {
    "bridge.settings_changed": "settings.read",
    "bridge.signin_blocked": "journal.read",
    "bridge.token_created": "journal.read",
    "bridge.token_revoked": "journal.read",
    "bridge.webhook_off": "settings.read",
}

Send = Callable[[Any], Awaitable[None]]


def chosen(asked: str | None, rights: Collection[str]) -> frozenset[str]:
    """The types a stream carries: those the rights open, or those `asked` for (types or families, with commas)."""
    if asked is None:
        kinds = frozenset(kind for kind in TYPES if RIGHTS[kind] in rights)
        if not kinds:
            raise ProblemError(403, "forbidden", "This token has no right that opens an event.")
        return kinds
    named: set[str] = set()
    for word in filter(None, (w.strip() for w in asked.split(","))):
        if word not in TYPES and word not in FAMILIES:
            raise ProblemError(400, "bad_request", "types: no such event or family.")
        named.update(FAMILIES.get(word, (word,)))
    if not named:
        raise ProblemError(400, "bad_request", "types: name at least one event or family.")
    if lacking := sorted({RIGHTS[kind] for kind in named} - set(rights)):
        raise LacksRight(f"This token lacks the right {', '.join(lacking)}.", lacking[0])
    return frozenset(named)


def frame(ident: str, name: str, data: str) -> str:
    return f"id: {ident}\nevent: {name}\ndata: {data.translate(_LINES)}\n\n"


class EventStream(Response):
    """The answer of ``GET /events``. It takes its place among the streams when it begins, and leaves it when the
    connection is over."""

    media_type = "text/event-stream"

    def __init__(self, live: Live, caller: Caller, kinds: frozenset[str], run: str, seq: int) -> None:
        super().__init__(headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
        del self.headers["content-length"]  # it has no end
        self.live, self.caller, self.kinds, self.run, self.seq = live, caller, kinds, run, seq
        self.news = asyncio.Event()
        self.why: str | None = None  # why the bridge ends it
        self._cut = asyncio.Event()

    def cut(self, why: str) -> None:
        if self.why is None:
            self.why = why
            self._cut.set()

    async def __call__(self, scope: Any, receive: Callable[[], Awaitable[Any]], send: Send) -> None:
        if (refused := self.live.enter(self)) is not None:
            await problem(refused)(scope, receive, send)
            return
        tasks: set[asyncio.Task[Any]] = set()
        try:
            await send({"type": "http.response.start", "status": 200, "headers": self.raw_headers})
            gone = asyncio.create_task(_gone(receive))
            talk, cut = asyncio.create_task(self._talk(send)), asyncio.create_task(self._cut.wait())
            tasks = {gone, talk, cut}
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if gone.done():
                return
            talk.cancel()
            await asyncio.gather(talk, return_exceptions=True)
            # What was still to be sent is dropped. The place is kept until the connection is over: a client that does
            # not even read this costs no more than that.
            last = {"type": "http.response.body", "body": f": {self.why}\n\n".encode(), "more_body": False}
            ending = asyncio.ensure_future(send(last))
            tasks.add(ending)
            await asyncio.wait({ending, gone}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self.live.leave(self)

    async def _talk(self, send: Send) -> None:
        """Sends what happens, until the stream is cut."""
        try:
            await self._tell(send)
        except TimeoutError:
            self.cut("closed: nothing was read for too long")
        except (sqlite3.Error, HookError) as error:
            log.error("a stream of events cannot be read: %s", type(error).__name__)
            self.cut("closed: the events cannot be read")
        except Exception:
            log.exception("a stream of events failed")
            self.cut("closed: an error of the bridge")

    async def _tell(self, send: Send) -> None:
        async def write(text: str) -> None:
            async with asyncio.timeout(STALLED):
                await send({"type": "http.response.body", "body": text.encode(), "more_body": True})

        def ready() -> str:
            document = {"schema": 1, "types": sorted(self.kinds)}
            return frame(f"{self.run}-{self.seq}", "ready", json.dumps(document, separators=(",", ":")))

        await write(f"retry: {random.randint(*RETRY)}\n{ready()}")  # noqa: S311  (no secret)
        told, wrote, marked = self.seq, time.monotonic(), time.monotonic()
        while True:
            self.news.clear()  # before the reading: what comes meanwhile makes another one
            found = await run_in_threadpool(self.live.read, self)
            if found is None:
                return  # `read` said why
            events, upto = found
            for one in events:
                await write(frame(f"{self.run}-{one.seq}", one.type, one.body))
                told = one.seq
                wrote = marked = time.monotonic()
            self.seq = upto
            if len(events) == BATCH:
                continue
            if told != upto and time.monotonic() - marked >= MARK:
                await write(ready())
                told = upto
                wrote = marked = time.monotonic()
            try:
                async with asyncio.timeout(max(0.0, wrote + BEAT - time.monotonic())):
                    await self.news.wait()
            except TimeoutError:
                await write(":\n\n")
                wrote = time.monotonic()


async def _gone(receive: Callable[[], Awaitable[Any]]) -> None:
    while (await receive())["type"] != "http.disconnect":
        pass


class Live:
    """The open streams of one server. Everything but `read` and `place` runs in the server's own loop."""

    def __init__(self, webhooks: Webhooks, door: Door) -> None:
        self.webhooks, self.door = webhooks, door
        self.streams: list[EventStream] = []  # the oldest first
        self._ended = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._watching: asyncio.Task[None] | None = None

    # -- opening one -----------------------------------------------------------------------------------------------

    def place(self, last: str | None) -> tuple[str, int]:
        """The run and the event a stream begins after: the last one the client had, or now."""
        try:
            run, first, newest = self.webhooks.store.span()
        except (sqlite3.Error, HookError):
            raise ProblemError(503, "unavailable", "The events cannot be read.") from None
        if last is None:
            return run, newest
        known = _ID.fullmatch(last)
        if known is None:
            raise ProblemError(400, "bad_request", "Last-Event-ID: not an id of this API.")
        seq = int(known[2])
        if known[1] != run or not first - 1 <= seq <= newest:
            raise ProblemError(
                410, "gone", "The events after this id are no longer all kept: read again, then connect without it."
            )
        return run, seq

    async def open(self, caller: Caller, asked: str | None, last: str | None) -> EventStream:
        kinds = chosen(asked, caller.rights)
        run, seq = await run_in_threadpool(self.place, last)
        return EventStream(self, caller, kinds, run, seq)

    def enter(self, stream: EventStream) -> ProblemError | None:
        """Gives a stream its place, or says why it has none."""
        if self._ended:  # the settings were applied just now: the next try reaches the new server
            return ProblemError(503, "unavailable", "The settings were just changed.", headers={"Retry-After": "1"})
        if len(self.streams) >= TOTAL:
            log.warning("a stream of events is refused: %d are open", TOTAL)
            return slow_down(BEAT, f"At most {TOTAL} streams at once.")
        same = [s for s in self.streams if s.caller.token.id == stream.caller.token.id]
        going = [s for s in same if s.why is None]
        if len(same) - len(going) >= PER_TOKEN:
            return slow_down(BEAT, "The last streams of this token are not over: it does not read them.")
        if len(going) >= PER_TOKEN:
            going[0].cut(f"closed: this token opened more than {PER_TOKEN} streams")
        self.streams.append(stream)
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
            self.webhooks.heard.append(self._heard)
        if self._watching is None:
            self._watching = asyncio.create_task(self._watch())
        log.debug("a stream of events opens (token %s, %d open)", stream.caller.token.id, len(self.streams))
        return None

    def leave(self, stream: EventStream) -> None:
        self.streams.remove(stream)
        log.debug("a stream of events is over (token %s): %s", stream.caller.token.id, stream.why or "the client left")
        if not self.streams and self._loop is not None:
            self.webhooks.heard.remove(self._heard)
            self._loop = None

    # -- while they are open ---------------------------------------------------------------------------------------

    def read(self, stream: EventStream) -> tuple[list[Kept], int] | None:
        """The next events of a stream and the place it is at then; None when it is over. The token is looked at once
        they are read: whatever happened after it was revoked is found with a token that is no longer good."""
        found = self.webhooks.store.follow(stream.run, stream.seq, stream.kinds, BATCH)
        if self.door.again(stream.caller) is None:
            self._over(stream, "closed: the token is no longer good")
            return None
        if found is None:
            self._over(stream, "closed: too far behind, events were erased")
        return found

    def _over(self, stream: EventStream, why: str) -> None:
        if (loop := self._loop) is not None:
            loop.call_soon_threadsafe(stream.cut, why)

    def _heard(self) -> None:
        """Events were written down; called from the thread of the webhooks."""
        if (loop := self._loop) is not None:
            loop.call_soon_threadsafe(self._news)

    def _news(self) -> None:
        for stream in self.streams:
            stream.news.set()

    async def _watch(self) -> None:
        """Ends the streams of the tokens that are no longer good, for as long as there are streams."""
        while self.streams:
            await asyncio.sleep(CHECK)
            callers = {s.caller.token.id: s.caller for s in self.streams if s.why is None}
            good = await run_in_threadpool(
                lambda held: {ident for ident, caller in held.items() if self.door.again(caller) is not None}, callers
            )
            for stream in self.streams:
                if (ident := stream.caller.token.id) in callers and ident not in good:
                    stream.cut("closed: the token is no longer good")
        self._watching = None

    def end(self) -> None:
        """Ends them all: another server takes over, and the clients come back to it."""
        self._ended = True
        for stream in self.streams:
            stream.cut("closed: the settings were changed")
