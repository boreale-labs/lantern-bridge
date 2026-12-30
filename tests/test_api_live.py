# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The stream of events: who is sent what, how a client that was cut goes on, and what one costs the bridge."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from lantern.uid import new_uid

from lantern_bridge.api import BASE, live
from lantern_bridge.api.door import Caller
from lantern_bridge.api.live import EventStream, Live, chosen
from lantern_bridge.api.rights import RIGHTS
from lantern_bridge.api.tokens import FILE, TokenStore
from lantern_bridge.app import make_app
from lantern_bridge.config import ApiPlan, Config, load, save
from lantern_bridge.hook_events import FAMILIES, TEST, TYPES
from lantern_bridge.hook_store import Store
from lantern_bridge.webhooks import Webhooks

EVENTS = f"{BASE}/events"


def _until(true: Callable[[], object], seconds: float = 8.0) -> None:
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end, "it did not come"
        time.sleep(0.01)


class Bridge:
    """A bridge that answers on a real port: a stream has no end, which the test client waits for."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.path = folder / "config.toml"
        self.write()
        self.app = make_app(load(self.path), folder, run=False, config_path=self.path)
        self.server = uvicorn.Server(uvicorn.Config(self.app, port=0, log_level="warning", lifespan="off"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        _until(lambda: self.server.started)
        self.port: int = self.server.servers[0].sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"

    def write(self, **api: Any) -> None:
        plan = ApiPlan(enabled=True, **api)
        save(self.path, Config(uid=new_uid(), name="Shelf", api=plan, announce=False, atlas=False, update_check=False))

    @property
    def engine(self) -> Webhooks:
        found: Webhooks = self.app.state.webhooks
        return found

    @property
    def tokens(self) -> TokenStore:
        found: TokenStore = self.app.state.accounts.tokens
        return found

    @property
    def live(self) -> Live:
        found: Live = self.app.state.api.state.live
        return found

    def token(self, *rights: str, name: str = "Script") -> str:
        return self.tokens.create(name, rights or ("status.read",), made_by="boss")[0]

    def tell(self, kind: str, **item: Any) -> None:
        self.engine.tell(kind, item)
        self.engine._write_down(everything=True)

    def ask(self, secret: str, last: str | None = None, **query: str) -> httpx.Response:
        """A request that is refused."""
        return httpx.get(self.url + EVENTS, headers=_headers(secret, last), params=query)

    @contextmanager
    def follow(self, secret: str, last: str | None = None, **query: str) -> Iterator[Reader]:
        with (
            httpx.Client(timeout=10) as client,
            client.stream("GET", self.url + EVENTS, headers=_headers(secret, last), params=query) as answer,
        ):
            assert answer.status_code == 200, answer.read()
            reader = Reader(answer)  # held here: its lines close the connection when nobody holds them
            yield reader

    def close(self) -> None:
        self.server.should_exit = True
        self.server.force_exit = True
        self.thread.join(10)
        self.app.state.runtime.close()
        self.app.state.accounts.close()
        self.engine.close()


class Reader:
    def __init__(self, answer: httpx.Response) -> None:
        self.answer = answer
        self.lines = answer.iter_lines()
        self.comments: list[str] = []
        self.ready = self.next()
        assert self.ready["event"] == "ready"

    def next(self) -> dict[str, str]:
        """The next event; StopIteration when the stream is over."""
        found: dict[str, str] = {}
        while True:
            line = next(self.lines)
            if line.startswith(":"):
                self.comments.append(line[1:].strip())
            elif line:
                name, _, value = line.partition(": ")
                found[name] = value
            elif "data" in found:
                return found

    def over(self) -> str:
        """Reads to the end, which nothing but comments may come before; why it ended."""
        with pytest.raises(StopIteration):
            raise AssertionError(self.next())
        return self.comments[-1]


def _headers(secret: str, last: str | None) -> dict[str, str]:
    return {"Authorization": f"Bearer {secret}"} | ({"Last-Event-ID": last} if last is not None else {})


@pytest.fixture
def bridge(tmp_path: Path) -> Iterator[Bridge]:
    one = Bridge(tmp_path)
    yield one
    one.close()
    logging.getLogger("lantern_bridge").handlers.clear()


# -- what is sent ----------------------------------------------------------------------------------------------------


def test_what_happens_is_sent_as_a_webhook_would_say_it(bridge: Bridge) -> None:
    with bridge.follow(bridge.token()) as reader:
        assert reader.answer.headers["content-type"].startswith("text/event-stream")
        assert reader.answer.headers["cache-control"] == "no-store" and "etag" not in reader.answer.headers
        assert "backup.done" in json.loads(reader.ready["data"])["types"]
        bridge.tell("source.down", source="games\u2028two")
        got = reader.next()
        assert got["event"] == "source.down" and "\u2028" not in got["data"]
        said = json.loads(got["data"])
        assert said["schema"] == 1 and said["type"] == "source.down" and said["bridge"]["name"] == "Shelf"
        assert said["data"] == {"count": 1, "items": [{"source": "games\u2028two"}]}
        kept = bridge.engine.store.after(0)
        assert said == json.loads(kept[-1].body)


def test_every_event_asks_for_a_right_there_is() -> None:
    assert set(live.RIGHTS) == TYPES and set(live.RIGHTS.values()) <= set(RIGHTS) and TEST not in live.RIGHTS
    for kind in (*FAMILIES["account"], *FAMILIES["device"], *FAMILIES["pairing"]):
        assert live.RIGHTS[kind] == "people.read"
    assert chosen(None, ["messages.read"]) == set(FAMILIES["message"])
    assert chosen("library, task.failed,", ["library.read", "status.read"]) == {*FAMILIES["library"], "task.failed"}


def test_a_token_is_sent_only_what_its_rights_open(bridge: Bridge) -> None:
    with bridge.follow(bridge.token("status.read")) as reader:
        bridge.tell("account.created", account="lea")
        bridge.tell("message.received", account="lea")
        bridge.tell("bridge.token_created", token="Other")
        bridge.engine.store.record(TEST, time.time(), "{}")
        bridge.tell("backup.done")
        assert reader.next()["event"] == "backup.done"


def test_a_stream_may_ask_for_a_few_types_and_never_for_more_than_its_rights(bridge: Bridge) -> None:
    secret = bridge.token("status.read", "library.read")
    with bridge.follow(secret, types="library,backup.failed") as reader:
        for kind in ("backup.done", "source.up", "backup.failed", "library.added"):
            bridge.tell(kind)
        assert [reader.next()["event"], reader.next()["event"]] == ["backup.failed", "library.added"]
    for types, status in (("account", 403), ("nothing", 400), (",", 400), (TEST, 400)):
        assert bridge.ask(secret, types=types).status_code == status
    refused = bridge.ask(bridge.token("library.write", name="Mute"))
    assert (refused.status_code, refused.json()["code"]) == (403, "forbidden")


def test_a_members_token_opens_no_stream(bridge: Bridge) -> None:
    bridge.write(member_rights=("library.read",))
    owner = bridge.app.state.accounts.create_user("lea", ("library",))
    secret, _ = bridge.tokens.create(
        "Mine", ["library.read"], made_by="lea", owner=owner, member_rights=["library.read"]
    )
    assert bridge.ask(secret).status_code == 403


# -- going on after a cut --------------------------------------------------------------------------------------------


def test_a_client_that_was_cut_misses_nothing_and_has_nothing_twice(
    bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live, "BATCH", 3)  # more than one reading
    secret = bridge.token()
    with bridge.follow(secret) as reader:
        last = reader.ready["id"]
    for number in range(10):
        bridge.tell("source.down", source=f"s{number}")
        bridge.tell("account.created", account="lea")
    had: list[str] = []
    while len(had) < 10:
        with bridge.follow(secret, last) as reader:
            assert reader.ready["id"] == last
            for _ in range(4 if len(had) < 8 else 2):
                got = reader.next()
                last = got["id"]
                had.append(json.loads(got["data"])["data"]["items"][0]["source"])
    assert had == [f"s{number}" for number in range(10)]


def test_events_that_come_while_clients_read_reach_each_once_and_in_order(bridge: Bridge) -> None:
    secret, count = bridge.token(), 120

    def write() -> None:
        for number in range(count):
            bridge.tell("source.down", source=str(number))

    with bridge.follow(secret) as one, bridge.follow(secret) as two:
        writer = threading.Thread(target=write)
        writer.start()
        for reader in (one, two):
            got = [json.loads(reader.next()["data"])["data"]["items"][0]["source"] for _ in range(count)]
            assert got == [str(number) for number in range(count)]
        writer.join()


def test_an_id_that_may_hide_a_hole_is_refused(bridge: Bridge) -> None:
    secret, store = bridge.token(), bridge.engine.store
    with bridge.follow(secret) as reader:
        start = reader.ready["id"]
    run = start.partition("-")[0]
    for _ in range(3):
        bridge.tell("backup.done")
    for wrong, status in (
        ("12", 400),
        ("x" * 3000, 400),
        (f"{run}-99", 410),  # never given
        ("0" * 12 + "-1", 410),  # of another file
    ):
        assert bridge.ask(secret, wrong).status_code == status
    with sqlite3.connect(bridge.folder / "api-events.sqlite3") as db:
        db.execute("DELETE FROM events WHERE seq <= 2")
    assert bridge.ask(secret, f"{run}-1").json()["code"] == "gone"
    with bridge.follow(secret, f"{run}-2") as reader:
        assert reader.next()["id"] == f"{run}-3"
    store.prune(time.time() + 30 * 86400)
    assert store.span() == (run, 4, 3)
    assert bridge.ask(secret, f"{run}-2").status_code == 410
    with bridge.follow(secret, f"{run}-3") as reader:  # all of it was read: nothing is missing
        assert reader.ready["id"] == f"{run}-3"


def test_a_run_lasts_as_long_as_every_event_is_kept(tmp_path: Path) -> None:
    store = Store(tmp_path / "events.sqlite3")
    store.run(True)
    first = store.span()[0]
    store.close()
    store = Store(tmp_path / "events.sqlite3")
    store.run(True)
    assert store.span()[0] == first  # a restart hides nothing
    store.run(False)
    store.run(True)
    assert store.span()[0] != first
    assert store.follow(first, 0, TYPES, 10) is None
    store.close()


def test_events_are_kept_for_the_streams_only_while_the_api_is_on(tmp_path: Path) -> None:
    for enabled in (True, False):
        config = Config(uid=new_uid(), api=ApiPlan(enabled=enabled))
        app = make_app(config, tmp_path, run=False)
        assert app.state.webhooks.wanted("account.created") is enabled
        app._close(app.current)
        app.state.webhooks.close()


def test_a_client_sent_nothing_is_told_where_it_is(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live, "MARK", 0.0)
    monkeypatch.setattr(live, "BEAT", 0.05)
    with bridge.follow(bridge.token()) as reader:
        bridge.tell("account.created", account="lea")
        again = reader.next()
        assert again["event"] == "ready" and again["id"].endswith("-1") and "lea" not in again["data"]
        bridge.tell("backup.done")
        assert reader.next()["event"] == "backup.done"
        time.sleep(0.2)
        bridge.tell("backup.done")
        reader.next()
        assert "" in reader.comments  # signs of life


# -- the token -------------------------------------------------------------------------------------------------------


def test_a_revoked_token_loses_its_streams_and_the_others_do_not(bridge: Bridge) -> None:
    with bridge.follow(bridge.token(name="Stays")) as stays, bridge.follow(bridge.token(name="Goes")) as goes:
        elsewhere = TokenStore(bridge.folder / FILE)  # as the command line does it, in another process
        elsewhere.revoke(next(t.id for t in elsewhere.page() if t.name == "Goes"))
        elsewhere.close()
        bridge.tell("backup.done")  # at once: this one is not sent any more
        began = time.monotonic()
        assert "token" in goes.over()
        assert time.monotonic() - began < 3
        assert stays.next()["event"] == "backup.done"


def test_what_happens_after_a_revocation_is_never_sent_even_in_the_middle_of_a_reading(
    bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live, "CHECK", 60.0)  # the readings alone
    door = bridge.live.door
    look, looks = door.again, []

    def again(caller: Caller) -> Caller | None:
        found = look(caller)
        looks.append(found)
        if len(looks) == 1:  # it was good when it was looked at, and is revoked right after
            bridge.tokens.revoke(caller.token.id)
            bridge.tell("backup.done")
        return found

    monkeypatch.setattr(door, "again", again)
    with bridge.follow(bridge.token()) as reader:
        assert "token" in reader.over()
    assert looks[0] is not None and looks[-1] is None


def test_a_token_that_expires_loses_its_stream_though_nothing_happens(bridge: Bridge) -> None:
    with bridge.follow(bridge.token()) as reader:
        with sqlite3.connect(bridge.folder / FILE) as db:
            db.execute("UPDATE tokens SET expires = 1")
        assert "token" in reader.over()
    _until(lambda: not bridge.live.streams and bridge.live._watching is None)
    assert bridge.engine.heard == []


# -- what it costs ---------------------------------------------------------------------------------------------------


def test_one_stream_too_many_takes_the_place_of_the_oldest(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live, "PER_TOKEN", 2)
    secret = bridge.token()
    with bridge.follow(secret) as one, bridge.follow(secret) as two, bridge.follow(secret) as three:
        assert "more than 2" in one.over()
        bridge.tell("backup.done")
        assert two.next()["event"] == three.next()["event"] == "backup.done"


def test_there_are_so_many_streams_in_all(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live, "TOTAL", 2)
    with bridge.follow(bridge.token(name="a")), bridge.follow(bridge.token(name="b")):
        refused = bridge.ask(bridge.token(name="c"))
        assert (refused.status_code, refused.json()["code"]) == (429, "slow_down")
        assert int(refused.headers["retry-after"]) > 0
    _until(lambda: not bridge.live.streams)
    with bridge.follow(bridge.token(name="d")):
        pass


def _stuck(bridge: Bridge, secret: str) -> socket.socket:
    """A client that opens a stream and reads nothing of it."""
    plug = socket.socket()
    plug.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    plug.connect(("127.0.0.1", bridge.port))
    plug.sendall(f"GET {EVENTS} HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer {secret}\r\n\r\n".encode())
    return plug


def _crowd(bridge: Bridge, body: str) -> None:
    """More events than the buffers of the system take, in one write: one by one, a slow disk lets a stream stall."""
    events = [(f"evt_crowd_{n}", "source.down", time.time(), body) for n in range(600)]
    with bridge.engine.store._write() as db:
        db.executemany("INSERT INTO events (id, type, ts, body) VALUES (?,?,?,?)", events)


def test_a_client_that_does_not_read_holds_nobody_back_and_is_cut(
    bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live, "STALLED", 1.0)
    secret, big = bridge.token(name="Stuck"), "x" * 190
    plug = _stuck(bridge, secret)
    _until(lambda: bridge.live.streams)
    stuck: EventStream = bridge.live.streams[0]
    with bridge.follow(bridge.token(name="Reads")) as reader:
        _crowd(bridge, json.dumps({"data": [big] * 80}))
        bridge.tell("backup.done")
        began = time.monotonic()
        while reader.next()["event"] != "backup.done":
            pass
        assert time.monotonic() - began < 8
        assert httpx.get(f"{bridge.url}{BASE}/status", headers=_headers(secret, None)).status_code == 200
        _until(lambda: stuck.why is not None)
        assert stuck.why is not None and "nothing was read" in stuck.why
        assert stuck.seq < 600 and stuck in bridge.live.streams  # it keeps its place, and only that
    plug.close()
    _until(lambda: stuck not in bridge.live.streams)


def test_a_stuck_client_whose_token_is_revoked_is_sent_nothing_more(bridge: Bridge) -> None:
    plug = _stuck(bridge, bridge.token())
    _until(lambda: bridge.live.streams)
    stuck = bridge.live.streams[0]
    _crowd(bridge, json.dumps({"data": "x" * 16000}))
    bridge.tell("backup.done")
    _until(lambda: stuck.seq > 0)
    bridge.tokens.revoke(stuck.caller.token.id)
    _until(lambda: stuck.why is not None, 3)
    with plug:
        plug.settimeout(5)
        read = b""
        while not read.endswith(b"0\r\n\r\n"):  # what was on its way, then the end
            read += plug.recv(1 << 20)
    assert b"closed: the token is no longer good" in read and b"backup.done" not in read.partition(b"event: source")[2]


def test_a_stream_is_no_transfer_going_on(bridge: Bridge) -> None:
    with bridge.follow(bridge.token()):
        assert not bridge.app.state.runtime.traffic.active


# -- the life of the bridge ------------------------------------------------------------------------------------------


def test_new_settings_send_the_clients_to_the_new_server(bridge: Bridge) -> None:
    secret = bridge.token()
    with bridge.follow(secret) as reader:
        old = bridge.live
        assert old._loop is not None
        bridge.write(lan_only=False)
        assert asyncio.run_coroutine_threadsafe(bridge.app.reload(), old._loop).result(20) is None
        assert "settings" in reader.over()
    assert bridge.live is not old
    bridge.tell("backup.done")
    with bridge.follow(secret, reader.ready["id"]) as reader:
        kinds = [reader.next()["event"]]
        while kinds[-1] != "backup.done":
            kinds.append(reader.next()["event"])


def test_events_that_cannot_be_read_end_the_stream(bridge: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    secret = bridge.token()

    def broken(*_: object) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    with bridge.follow(secret) as reader:
        monkeypatch.setattr(bridge.engine.store, "follow", broken)
        bridge.tell("backup.done")
        assert reader.over() == "closed: the events cannot be read"
    monkeypatch.setattr(bridge.engine.store, "span", broken)
    assert bridge.ask(secret).status_code == 503


@pytest.mark.skipif(sys.platform == "win32", reason="no SIGTERM there")
def test_an_open_stream_does_not_keep_the_bridge_from_stopping(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    save(
        path,
        Config(uid=new_uid(), api=ApiPlan(enabled=True), announce=False, atlas=False, update_check=False),
    )
    store = TokenStore(tmp_path / FILE)
    secret, _ = store.create("Script", ["status.read"], made_by="boss")
    store.close()
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    command = [sys.executable, "-m", "lantern_bridge", "serve", "--config", str(path), "--port", str(port)]
    with (tmp_path / "log").open("w") as log:
        process = subprocess.Popen(
            [*command, "--host", "127.0.0.1"], stdout=log, stderr=log, env=os.environ | {"PYTHONUNBUFFERED": "1"}
        )
    url = f"http://127.0.0.1:{port}{EVENTS}"

    def up() -> bool:
        try:
            return httpx.get(f"http://127.0.0.1:{port}{BASE}/status").status_code == 401
        except httpx.HTTPError:
            return False

    try:
        _until(up, 30)
        with httpx.stream("GET", url, headers=_headers(secret, None), timeout=20) as answer:
            assert answer.status_code == 200
            process.send_signal(signal.SIGTERM)
            process.wait(20)
    finally:
        process.kill()
        process.wait()
    assert Store(tmp_path / "api-events.sqlite3").span()[2] >= 1  # it was closed properly: the last events are written
