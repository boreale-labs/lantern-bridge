# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""How long it takes to answer many game requests at once, with as many consoles connected.

    uv run python tools/bench_answers.py [--requests 500,1000] [--kept 4000]

Each request is of another account, whose console holds its stream of events open and who chose to be told of answers
there too: the most work an answer can give. The bridge keeps `--kept` requests in all. For each number, a real server on this
machine is asked twice over HTTP: by the API, which answers them all (in several calls when one may not name so many),
and by the arrival of a game they all asked for; then the messages of the consoles are written. It prints how long the answers took, when the last console heard of its
own, and the longest another request waited meanwhile. The consoles are another process of the same machine: the figures
compare two versions of the code, they do not promise a speed.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import http.client
import json
import multiprocessing
import shutil
import sys
import tempfile
import time
from collections.abc import Sequence
from contextlib import closing
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

from bench_api import serve, settings
from lantern.server.accounts import utc
from lantern.server.title_requests import StoredRequest

from lantern_bridge.admin import presets
from lantern_bridge.api import BASE
from lantern_bridge.api.people_answers import MOST_ANSWERED
from lantern_bridge.app import make_app
from lantern_bridge.notice_events import reader_of
from lantern_bridge.notices import APP, CONSOLE, GATHER

UID = "6f1c7a52-3f0e-4a57-9a55-0d6f3e1b2c4d"
COMING = "0100BEEF00010000"  # the game that arrives
WAIT = 120.0  # seconds, for the consoles to hear


# -- the consoles, in a process of their own ---------------------------------------------------------------------------


async def _console(port: int, token: str, ready: list[str], heard: list[float]) -> None:
    """One console: opens its stream, and notes when it hears of an answer."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(
        f"GET /api/lantern/v1/events HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer {token}\r\n"
        "Accept: text/event-stream\r\n\r\n".encode()
    )
    try:
        while line := await reader.readline():
            if line.startswith(b"event: ready"):
                ready.append(token)
            elif line.startswith(b"event: request"):
                heard.append(time.monotonic())
    finally:
        writer.close()


async def _other(port: int, waits: list[tuple[float, float]]) -> None:
    """Somebody else, who asks for something small all along: when, and for how long."""
    while True:
        began = time.monotonic()
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"GET /api/lantern/v1/info HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        await reader.read()
        writer.close()
        waits.append((began, time.monotonic() - began))
        await asyncio.sleep(0.01)


async def _play(port: int, tokens: Sequence[str], pipe: Connection) -> None:
    ready, heard, waits = list[str](), list[float](), list[tuple[float, float]]()

    async def until(done: list[Any], many: int) -> None:
        end = time.monotonic() + WAIT
        while len(done) < many and time.monotonic() < end:  # noqa: ASYNC110 (the streams fill it)
            await asyncio.sleep(0.005)

    streams = []
    for n, token in enumerate(tokens):
        streams.append(asyncio.create_task(_console(port, token, ready, heard)))
        if n % 50 == 49:  # they do not all come in the same instant
            await asyncio.sleep(0.05)
    await until(ready, len(tokens))
    pipe.send(len(ready))
    asking = asyncio.create_task(_other(port, waits))
    while (many := await asyncio.to_thread(pipe.recv)) is not None:
        await until(heard, many)
        pipe.send((list(heard), list(waits)))
        heard.clear()
        waits.clear()
    for task in (asking, *streams):
        task.cancel()


def _consoles(port: int, tokens: Sequence[str], pipe: Connection) -> None:
    asyncio.run(_play(port, tokens, pipe))


# -- the bridge --------------------------------------------------------------------------------------------------------


def _fill(app: Any, many: int, kept: int) -> list[str]:
    """`many` accounts with a console each, who want to hear of answers, two open requests each (one of them for the game
    to come), and older ones up to `kept`. The tokens of the consoles."""
    accounts, notices, asks = app.state.accounts, app.state.notices, app.state.runtime.asks
    tokens = []
    for n in range(many):
        user = accounts.create_user(f"person-{n}", presets.PRESETS["full"])
        tokens.append(accounts.issue(user.name, f"Console {n}", presets.PRESETS["full"])[0])
        for channel in (APP, CONSOLE):
            notices.set(reader_of(user), "request_answered", channel, True)
    rows = [(f"api-{n}", n, f"01{n:09X}0000A", "open") for n in range(many)]
    rows += [(f"come-{n}", n, COMING, "open") for n in range(many)]
    rows += [(f"old-{n}", n % many, f"02{n:09X}0000A", "done") for n in range(max(0, kept - 2 * many))]
    for ident, n, title, status in rows:
        super(type(asks), asks).add(StoredRequest(ident, f"person-{n}", "switch", title, status, utc(), name="A game"))
    return tokens


def _by_api(port: int, token: str, ids: Sequence[str]) -> None:
    for start in range(0, len(ids), MOST_ANSWERED):
        body = json.dumps({"requests": ids[start : start + MOST_ANSWERED], "answer": "declined", "reason": "Not now"})
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=600)) as line:
            line.request(
                "POST",
                BASE + "/requests/answers",
                body,
                {"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            )
            answer = line.getresponse()
            said = json.loads(answer.read())
        if answer.status != 200 or any(x["result"] != "answered" for x in said["items"]):
            raise RuntimeError(f"{answer.status} {str(said)[:200]}")


def _write(app: Any, here: Connection) -> None:
    """The messages of the consoles, which leave a minute after the answers, all at once."""
    began = time.monotonic()
    app.state.notices.turn(time.time() + 2 * GATHER)
    done = time.monotonic()
    here.send(0)
    waits = here.recv()[1]
    during = [took for at, took in waits if began <= at + took and at <= done]
    told = sum(bool(app.state.runtime.messages.notes(u.name)) for u in app.state.accounts.users())
    print(
        f"  {'the messages':<20} written in  {(done - began) * 1000:8.0f} ms, for {told} accounts; another request "
        f"waited {max(during, default=0.0) * 1000:.0f} ms at most"
    )


def measure(work: Path, many: int, kept: int) -> None:
    games = work / "games"
    games.mkdir(parents=True)
    (games / "Moss Garden [0100ABCD00020000][v0].nsp").write_bytes(b"moss" * 100)
    app = make_app(settings(UID, games), work / "state", run=False)
    app.state.runtime.cycle(batch=100)
    tokens = _fill(app, many, kept)
    token = app.state.accounts.tokens.create("Bench", ["requests.answer"], made_by="boss")[0]
    here, there = multiprocessing.get_context("spawn").Pipe()
    with serve(app) as port:
        player = multiprocessing.get_context("spawn").Process(target=_consoles, args=(port, tokens, there), daemon=True)
        player.start()
        connected = here.recv()
        print(f"\n{many} requests, {max(kept, 2 * many)} kept, {connected} of {many} consoles connected")
        time.sleep(1.0)

        def arrive() -> None:
            (games / f"Harbor Days [{COMING}][v0].nsp").write_bytes(b"harbor" * 100)
            app.state.runtime.cycle(batch=100)

        for name, act in (
            ("by the API", lambda: _by_api(port, token, [f"api-{n}" for n in range(many)])),
            ("a game that arrives", arrive),
        ):
            began = time.monotonic()
            act()
            done = time.monotonic()
            here.send(connected)
            heard, waits = here.recv()
            last = max(heard, default=began)
            during = [took for at, took in waits if began <= at + took and at <= max(done, last)]
            print(
                f"  {name:<20} answered in {(done - began) * 1000:8.0f} ms, {len(heard)} consoles told, the last after "
                f"{(last - began) * 1000:8.0f} ms; another request waited {max(during, default=0.0) * 1000:.0f} ms at most"
            )
            left = sum(r.status == "open" for r in app.state.runtime.asks.requests())
            told = sum(len(app.state.notices.store.lines(who)) for who in app.state.notices.store.everyone())
            print(f"  {'':<20} {left} requests still open, {told} accounts told on the pages")
        _write(app, here)
        here.send(None)
        player.join(10)
        with contextlib.suppress(Exception):
            player.kill()
        app.state.admin_pages.lantern.shutdown()
    app.state.runtime.stop()
    app.state.accounts.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--requests", default="500,1000", help="how many are answered at once, and consoles connected")
    parser.add_argument("--kept", type=int, default=4_000, help="how many requests the bridge keeps")
    args = parser.parse_args()
    work = Path(tempfile.mkdtemp(prefix="lantern-bench-answers-"))
    try:
        for many in (int(n) for n in args.requests.split(",")):
            measure(work / str(many), many, args.kept)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
