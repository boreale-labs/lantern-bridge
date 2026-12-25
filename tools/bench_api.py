# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""How long the lists of the API take on a big bridge: many accounts, consoles, tokens, journal lines, and a big library.

    uv run python tools/bench_api.py [--consoles 100,200,500,1000,2000] [--titles 5000]

A real server on this machine answers real requests, one at a time, then eight at once. The bridge is made of a fake
library (tools/bench.py) and, for each number of consoles: two accounts for three consoles, a token of the API for each
account, 90 days of traffic of every console, fifty journal lines per console up to the most the bridge keeps, 400 days
of counts whose detail grows with the consoles, two requests and ten messages per console, and an announcement. tools/bench.py runs it each night with 1 500 consoles.
"""

from __future__ import annotations

import argparse
import http.client
import json
import shutil
import sqlite3
import statistics
import sys
import tempfile
import threading
import time
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import uvicorn
from lantern.models import RatingCap
from lantern.server.accounts import utc
from lantern.server.messages import StoredMessage
from lantern.server.title_requests import StoredRequest

from lantern_bridge.admin import presets
from lantern_bridge.api import BASE
from lantern_bridge.api.rights import MEMBER_RIGHTS
from lantern_bridge.app import make_app
from lantern_bridge.config import ApiPlan, Config, FolderSource
from lantern_bridge.fleet import KEEP_DAYS as COUNTED_DAYS
from lantern_bridge.history import KEEP_DAYS, MAX_EVENTS

SIZES = (100, 200, 500, 1000, 2000)
ROUNDS = 12  # how often each address is asked, one at a time
AT_ONCE = 8
KINDS = ("paired", "revoked", "scan", "login", "message_sent", "renamed")
#: What is asked: a name, an address (`{consoles}`: how many there are), and whether a member asks (theirs is a child's account, with an age limit).
ASKED = (
    ("status", "/status", False),
    ("sources", "/sources", False),
    ("traffic, 90 days", f"/traffic?days={KEEP_DAYS}", False),
    ("titles", "/library/titles?page_size=500", False),
    ("titles, a search", "/library/titles?q=harbor", False),
    ("titles, a member", "/library/titles?page_size=500", True),
    ("arrivals", "/library/arrivals?page_size=500", False),
    ("issues", "/library/issues?page_size=500", False),
    ("journal", "/journal?page_size=500", False),
    ("journal, a family", "/journal?family=accounts&page_size=500", False),
    ("journal, an account", "/journal?subject=person-7&page_size=500", False),
    ("statistics", "/statistics", False),
    ("statistics, 400 days", f"/statistics/days?days={COUNTED_DAYS}", False),
    ("accounts", "/accounts?page_size=500", False),
    ("consoles", "/devices?page_size=500", False),
    ("consoles, a search", "/devices?q=person-7", False),
    ("requests", "/requests?page_size=500", False),
    ("messages", "/messages?page_size=500", False),
    ("messages, an account", "/messages?account=person-7&page_size=500", False),
    ("recipients", "/messages/m-all-{consoles}/recipients?page_size=500", False),
    ("conversations", "/conversations?page_size=500", False),
)
#: The lists read to their last page.
WHOLE = (
    ("titles", "/library/titles?page_size=500"),
    ("journal", "/journal?page_size=500"),
    ("messages", "/messages?page_size=500"),
)


def _write_to(app: Any, n: int, name: str, now: float) -> None:
    """What the console `n` asked for, and what was said with its account."""
    asks, messages = app.state.runtime.asks, app.state.runtime.messages
    created = utc(datetime.fromtimestamp(now - 3600, UTC))
    for k in range(2):
        asks.add(StoredRequest(f"r-{n}-{k}", name, "switch", f"01{n * 2 + k:09X}0000A", "open", created))
    for k in range(10):
        ident, sender = f"m-{n}-{k}", "server" if k % 2 else "account"
        author = "" if sender == "server" else name
        messages.add(
            StoredMessage(ident, sender, author, name, ident, created, f"Message {k} of console {n}."),
            [name] if k % 2 else (),
        )


def fill(app: Any, state: Path, before: int, consoles: int) -> None:
    """From `before` consoles to `consoles`."""
    accounts, now = app.state.accounts, time.time()
    today = datetime.now(UTC).date()
    # A thread would still be writing hundreds of lines to the journal when it is filled below, and could keep it locked
    app.state.runtime.messages.wrote = None
    devices = []
    for n in range(before, consoles):
        name = f"person-{n * 2 // 3}"
        if accounts.user(name) is None:
            person = accounts.create_user(name, presets.PRESETS["full"])
            accounts.tokens.create(
                f"Token {n}", ["library.read"], made_by=name, owner=person, member_rights=tuple(MEMBER_RIGHTS)
            )
        devices.append(accounts.issue(name, f"Console {n}", presets.PRESETS["full"])[1].id)
        _write_to(app, n, name, now)
    everybody, ident = [u.name for u in accounts.users()], f"m-all-{consoles}"
    said = StoredMessage(ident, "server", "", None, ident, utc(datetime.now(UTC)), "Welcome to everybody.")
    app.state.runtime.messages.add(said, everybody)
    with closing(sqlite3.connect(state / "activity.sqlite3")) as db, db:
        db.executemany(
            "INSERT INTO days VALUES (?, ?, 40, 5000000, 0)",
            (
                ((today - timedelta(days=back)).isoformat(), f"device:{one}")
                for back in range(KEEP_DAYS)
                for one in devices
            ),
        )
        held = db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        lines = min(consoles * 50, MAX_EVENTS) - held
        db.executemany(
            "INSERT INTO events (ts, kind, subject, detail, actor) VALUES (?, ?, ?, ?, 'boss')",
            (
                (
                    now - (lines - n) * 60,
                    KINDS[n % len(KINDS)],
                    f"person-{n % max(1, consoles * 2 // 3)}",
                    f"Console {n}",
                )
                for n in range(lines)
            ),
        )
    counts: dict[tuple[str, str, str], int] = {("consoles", "", ""): consoles, ("stale", "", ""): consoles // 20}
    counts.update({(what, s, ""): consoles // 3 for what in ("games", "homebrew") for s in ("late", "current")})
    counts.update({(what, "unknown", ""): 1 for what in ("games", "homebrew")})
    counts.update({("firmware", "", f"{n // 4}.{n % 4}.0"): 1 + consoles // (n + 2) for n in range(40)})
    counts.update({("app", f"App {n % 60}", f"1.{n}"): 1 + consoles // (n + 2) for n in range(consoles // 5)})
    counts.update({("module", f"Module {n % 60}", f"1.{n}"): 1 + consoles // (n + 2) for n in range(consoles // 5)})
    for back in range(COUNTED_DAYS):
        app.state.runtime.counts.write(today - timedelta(days=back), counts)


@contextmanager
def serve(app: Any) -> Iterator[int]:
    """The bridge on a free port of this machine."""
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error", lifespan="off"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    try:
        yield server.servers[0].sockets[0].getsockname()[1]
    finally:
        server.should_exit = True
        thread.join()


class Asker:
    """A program with its tokens: a token makes 120 requests a minute at most, so it takes another every hundred."""

    def __init__(self, app: Any, port: int) -> None:
        self.app, self.port, self.lock = app, port, threading.Lock()
        self.used: dict[bool, tuple[str, int]] = {}
        if app.state.accounts.user("child") is None:
            app.state.accounts.create_user("child", presets.PRESETS["full"])
            app.state.accounts.update_user("child", rating_cap=RatingCap(age=12))

    def _token(self, member: bool) -> str:
        with self.lock:
            token, left = self.used.get(member, ("", 0))
            if not left:
                rights = ["library.read"] if member else ["library.read", "status.read", "journal.read"]
                how = (
                    {"owner": self.app.state.accounts.user("child"), "member_rights": tuple(MEMBER_RIGHTS)}
                    if member
                    else {}
                )
                if not member:
                    rights += ["statistics.read", "people.read", "requests.read", "messages.read"]
                name = f"Bench {time.monotonic_ns()}"
                token, left = self.app.state.accounts.tokens.create(name, rights, made_by="boss", **how)[0], 100
            self.used[member] = (token, left - 1)
            return token

    def ask(self, address: str, member: bool = False) -> tuple[float, Any]:
        """How long one request takes (ms), and its answer."""
        headers = {"Authorization": f"Bearer {self._token(member)}"}
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)) as line:
            began = time.perf_counter()
            line.request("GET", BASE + address, headers=headers)
            answer = line.getresponse()
            body = answer.read()
            took = (time.perf_counter() - began) * 1000
        if answer.status != 200:
            raise RuntimeError(f"{address}: {answer.status} {body[:200]!r}")
        return took, json.loads(body)

    def walk(self, address: str) -> tuple[float, int]:
        """The slowest page of a list read to its end (ms), and how many items it has."""
        slowest, items, cursor = 0.0, 0, ""
        while True:
            took, page = self.ask(address + cursor)
            slowest, items = max(slowest, took), items + len(page["items"])
            if "next" not in page:
                return slowest, items
            cursor = f"&cursor={page['next']}"


def measure(config: Config, state: Path, sizes: Sequence[int]) -> dict[int, dict[str, float]]:
    """For each number of consoles, the figures: the middle one and the slowest of each address, alone and with others."""
    out: dict[int, dict[str, float]] = {}
    app = make_app(config, state, run=False)
    app.state.runtime.cycle(batch=0)
    before = 0
    with serve(app) as port, ThreadPoolExecutor(AT_ONCE) as pool:
        asker = Asker(app, port)
        for quota in (app.state.api.state.limits.address, app.state.api.state.limits.account):
            quota.count = 1_000_000  # all of this comes from one address
        first = asker.ask("/library/titles")[0]
        print(f"the first list after a start: {first:.0f} ms")
        for size in sizes:
            fill(app, state, before, size)
            before, slowest, crowded = size, 0.0, []
            print(f"\n{size} consoles              alone: middle  slowest   {AT_ONCE} at once: middle  slowest (ms)")
            for name, asked, member in ASKED:
                address = asked.format(consoles=size)
                alone = sorted(asker.ask(address, member)[0] for _ in range(ROUNDS))
                many = sorted(pool.map(lambda _, a=address, m=member: asker.ask(a, m)[0], range(AT_ONCE * 5)))
                print(
                    f"  {name:<24} {statistics.median(alone):12.1f} {alone[-1]:8.1f} "
                    f"{statistics.median(many):19.1f} {many[-1]:8.1f}"
                )
                slowest = max(slowest, statistics.median(alone))
                crowded.append(statistics.median(many))
            pages = 0.0
            for name, address in WHOLE:
                took, items = asker.walk(address)
                print(f"  {name}, to the end: slowest page {took:.1f} ms, {items} items")
                pages = max(pages, took)
            out[size] = {
                "api_first_ms": first,
                "api_list_ms": slowest,
                "api_crowded_ms": max(crowded),
                "api_page_ms": pages,
            }
    app.state.runtime.stop()
    app.state.accounts.close()
    return out


def main() -> int:
    from bench import UID, make

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--consoles", default=",".join(map(str, SIZES)), help="how many, from the fewest to the most")
    parser.add_argument("--titles", type=int, default=5_000)
    args = parser.parse_args()
    work = Path(tempfile.mkdtemp(prefix="lantern-bench-api-"))
    try:
        make(work / "games", args.titles)
        config = settings(UID, work / "games")
        app = make_app(config, work / "state", run=False)
        app.state.runtime.cycle(batch=1_000_000)
        app.state.runtime.stop()
        app.state.accounts.close()
        measure(config, work / "state", sorted(int(n) for n in args.consoles.split(",")))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


def settings(uid: str, games: Path) -> Config:
    """The bridge of the bench: the API on, for members too, and nothing asked of the internet."""
    api = ApiPlan(True, True, tuple(MEMBER_RIGHTS))
    return Config(
        uid=uid, name="Bench", sources=[FolderSource("games", games)], atlas=False, update_check=False, api=api
    )


if __name__ == "__main__":
    sys.exit(main())
