# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The webhooks: what an event says, where a call may go, and what becomes of one that fails."""

from __future__ import annotations

import ipaddress
import json
import os
import shutil
import socket
import sqlite3
import ssl
import subprocess
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lantern_bridge import addresses, hook_health, hook_store, webhooks
from lantern_bridge.admin import watching
from lantern_bridge.app import make_app
from lantern_bridge.config import Config, FolderSource, load, save
from lantern_bridge.hook_events import FAMILIES, ITEMS, MAX_BODY, NAMING, TYPES, Gatherer, Item, body, of_line
from lantern_bridge.hook_store import DONE, DROPPED, FAILED, WAITING, Delivery, HookError, Store
from lantern_bridge.webhooks import Webhooks, retry_after, sign

UID = "0c9c2a8e-5d3a-4c7e-8b0a-6f1d2e3c4b5a"
HERE = "127.0.0.1"


def _until(true: Callable[[], object], seconds: float = 8.0) -> None:
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end, "it never came"
        time.sleep(0.01)


class Receiver:
    """A real server on this machine, that answers what it is told to."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, str], bytes]] = []
        self.answers: list[int] = []  # the next ones; 200 once there are none
        self.headers: dict[str, str] = {}
        self.hang = 0.0
        self.under_way = self.most = 0
        lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                with lock:
                    outer.under_way += 1
                    outer.most = max(outer.most, outer.under_way)
                content = self.rfile.read(int(self.headers["Content-Length"]))
                time.sleep(outer.hang)
                with lock:
                    outer.under_way -= 1
                    outer.calls.append((self.path, {k.lower(): v for k, v in self.headers.items()}, content))
                    code = outer.answers.pop(0) if outer.answers else 200
                self.send_response(code)
                for name, value in outer.headers.items():
                    self.send_header(name, value)
                self.end_headers()

            def log_message(self, *_: object) -> None:
                pass

        self.server = ThreadingHTTPServer((HERE, 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def url(self, path: str = "/hook/secret-path", host: str = "receiver.test") -> str:
        return f"http://{host}:{self.port}{path}"

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(content) for _, _, content in self.calls]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def receiver() -> Iterator[Receiver]:
    one = Receiver()
    yield one
    one.close()


Made = Callable[..., Webhooks]


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Made]:
    made: list[Webhooks] = []

    def make(**how: Any) -> Webhooks:
        # Time enough for a busy machine, and less than `_until` waits: a call that is late is made again, and counted.
        given = {"gather": 0.02, "steps": (0.02, 0.02), "timeout": 6.0, "resolve": lambda _host, _port: [HERE], **how}
        made.append(Webhooks(tmp_path, **given))
        return made[-1]

    yield make
    for one in made:
        one.close()


def _states(one: Webhooks, ident: str) -> list[str]:
    return [d.state for d in one.store.deliveries(ident)]


# -- what is sent ----------------------------------------------------------------------------------------------------


def test_the_signature_is_the_one_of_standard_webhooks() -> None:
    """The example of its libraries' own tests."""
    secret = "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"
    content = b'{"test": 2432232314}'
    signed = sign(secret, "msg_p5jXN8AQM9LWM0D4loKWxJek", 1614265330, content)
    assert signed == "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="


def test_a_call_is_signed_and_says_what_happened(engine: Made, receiver: Receiver) -> None:
    one = engine()
    to = one.store.add("Home", receiver.url(), ["device.paired"], [HERE])
    one.start()
    one.tell("device.paired", {"account": "lea", "device": "Salon"})
    one.tell("device.revoked", {"account": "lea", "device": "Salon"})  # nobody chose it
    _until(lambda: receiver.calls)
    path, headers, content = receiver.calls[0]
    assert path == "/hook/secret-path" and headers["host"] == f"receiver.test:{receiver.port}"
    assert headers["content-type"] == "application/json"
    stamp = int(headers["webhook-timestamp"])
    assert abs(stamp - time.time()) < 5
    assert headers["webhook-signature"] == sign(to.secret, headers["webhook-id"], stamp, content)
    said = json.loads(content)
    assert said["schema"] == 1 and said["type"] == "device.paired" and said["timestamp"].endswith("Z")
    assert said["data"] == {"count": 1, "items": [{"account": "lea", "device": "Salon"}]}
    _until(lambda: _states(one, to.id) == [DONE])
    sent = one.store.deliveries(to.id)[0]
    assert sent.code == 200 and sent.attempts == 1 and sent.ms is not None and sent.event == headers["webhook-id"]
    assert [e.type for e in one.store.after(0)] == ["device.paired"]  # what nobody chose is not kept


def test_a_secret_that_was_replaced_signs_for_a_day_more(engine: Made, receiver: Receiver) -> None:
    one = engine()
    old = one.store.add("Home", receiver.url(), ["backup.done"], [HERE])
    new = one.store.renew_secret(old.id)
    assert new.secret != old.secret and new.secrets(time.time()) == [new.secret, old.secret]
    assert new.secrets(time.time() + hook_store.OLD_SECRET + 1) == [new.secret]
    one.start()
    one.tell("backup.done", {})
    _until(lambda: receiver.calls)
    _, headers, content = receiver.calls[0]
    ident, stamp = headers["webhook-id"], int(headers["webhook-timestamp"])
    assert headers["webhook-signature"].split() == [sign(s, ident, stamp, content) for s in (new.secret, old.secret)]


def test_events_of_one_type_are_one_call(engine: Made, receiver: Receiver) -> None:
    one = engine(gather=0.3)
    one.store.add("Home", receiver.url(), ["device.paired", "device.revoked"], [HERE])
    one.start()
    for n in range(200):
        one.tell("device.paired", {"account": f"user{n}", "device": "Switch"})
    one.tell("device.revoked", {"account": "lea", "device": "Switch"})
    _until(lambda: len(receiver.calls) == 2)
    said = {b["type"]: b["data"] for b in receiver.bodies()}
    assert said["device.paired"]["count"] == 200 and len(said["device.paired"]["items"]) == ITEMS
    assert said["device.revoked"]["count"] == 1


def test_a_body_stays_small_whatever_is_in_it() -> None:
    gathered = Gatherer(0)
    items: list[Item] = [{"account": "é" * 5000, "device": "x" * 5000} for _ in range(ITEMS + 30)]
    gathered.add("device.paired", items, len(items))
    text = body(gathered.take()[0], {"uid": UID, "name": "Shelf", "version": "1"})
    assert len(text.encode()) <= MAX_BODY
    data = json.loads(text)["data"]
    assert data["count"] == ITEMS + 30 and 0 < len(data["items"]) < ITEMS


def test_the_families_name_every_type_once() -> None:
    assert len(TYPES) == sum(len(kinds) for kinds in FAMILIES.values())
    assert all(kind.startswith(f"{family}.") for family, kinds in FAMILIES.items() for kind in kinds)
    assert TYPES >= NAMING


# -- where it may go -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("93.184.215.14", addresses.PUBLIC),
        ("2606:2800:21f:cb07:6820:80da:af6b:8b2c", addresses.PUBLIC),
        ("64:ff9b::5db8:d70e", addresses.PUBLIC),  # 93.184.215.14 for an IPv6-only network
        ("192.168.1.20", addresses.LOCAL),
        ("10.0.0.1", addresses.LOCAL),
        ("172.31.255.1", addresses.LOCAL),
        ("127.0.0.53", addresses.LOCAL),
        ("100.101.102.103", addresses.LOCAL),
        ("::1", addresses.LOCAL),
        ("fd12:3456::1", addresses.LOCAL),
        ("::ffff:192.168.1.20", addresses.LOCAL),
        ("169.254.169.254", addresses.NEVER),
        ("169.254.10.10", addresses.NEVER),
        ("::ffff:169.254.169.254", addresses.NEVER),
        ("64:ff9b::a9fe:a9fe", addresses.NEVER),
        ("64:ff9b::7f00:1", addresses.NEVER),
        ("fe80::1", addresses.NEVER),
        ("fd00:ec2::254", addresses.NEVER),
        ("100.100.100.200", addresses.NEVER),
        ("168.63.129.16", addresses.NEVER),
        ("0.0.0.0", addresses.NEVER),
        ("::", addresses.NEVER),
        ("::7f00:1", addresses.NEVER),
        ("2002:7f00:1::", addresses.NEVER),
        ("2001:0:7f00:1::", addresses.NEVER),
        ("224.0.0.1", addresses.NEVER),
        ("ff02::1", addresses.NEVER),
        ("255.255.255.255", addresses.NEVER),
        ("240.0.0.1", addresses.NEVER),
        ("198.18.0.1", addresses.NEVER),
        ("192.0.2.1", addresses.NEVER),
    ],
)
def test_every_kind_of_address(text: str, kind: str) -> None:
    assert addresses.kind(ipaddress.ip_address(text)) == kind


def test_a_name_with_several_addresses_is_called_at_those_it_may() -> None:
    def judge(*found: str, https: bool = False, agreed: Sequence[str] = ()) -> addresses.Verdict:
        return addresses.judge(found, 8123, https=https, agreed=agreed, own_port=8080)

    # a machine of the house often gives its link-local address too
    both = judge("fe80::1%eth0", "192.168.1.20", agreed=["192.168.1.20"])
    assert both.usable == ("192.168.1.20",) and both.why is None
    assert judge("192.168.1.20").why == addresses.NOT_AGREED and judge("192.168.1.20").local == ("192.168.1.20",)
    assert judge("192.168.1.21", agreed=["192.168.1.20"]).why == addresses.NOT_AGREED  # that one, not the network
    assert judge("93.184.215.14").why == addresses.NOT_HTTPS
    assert judge("93.184.215.14", "10.0.0.1", https=True).usable == ("93.184.215.14",)
    assert judge("169.254.169.254", https=True, agreed=["169.254.169.254"]).why == addresses.FORBIDDEN
    assert judge().why == addresses.FORBIDDEN


def test_the_bridge_does_not_call_itself(engine: Made, receiver: Receiver) -> None:
    one = engine(port=receiver.port)
    to = one.store.add("Me", receiver.url(), ["backup.done"], [HERE])
    one.start()
    one.tell("backup.done", {})
    _until(lambda: _states(one, to.id) == [FAILED])
    assert one.store.deliveries(to.id)[0].why == addresses.ITSELF and receiver.calls == []


def test_a_name_that_changes_its_address_is_not_followed_home(engine: Made, receiver: Receiver) -> None:
    """Agreed for one address, then the name leads to another machine of the house: nothing goes there."""
    leads = ["192.168.77.1"]
    one = engine(resolve=lambda _host, _port: list(leads))
    assert one.look(receiver.url()).local == ("192.168.77.1",)
    to = one.store.add("Home", receiver.url(), ["backup.done"], ["192.168.77.1"])
    leads[:] = [HERE]
    one.start()
    one.tell("backup.done", {})
    _until(lambda: _states(one, to.id) == [FAILED])
    assert one.store.deliveries(to.id)[0].why == addresses.NOT_AGREED and receiver.calls == []
    one.store.change(to.id, agreed=[HERE])  # somebody agrees to the new one
    assert one.store.again(one.store.deliveries(to.id)[0].id, to.id)
    one.changed()
    _until(lambda: _states(one, to.id) == [DONE])


def test_the_name_is_looked_up_once_for_a_call(engine: Made, receiver: Receiver) -> None:
    """The address that was judged is the one that is called: a name that answers something else the second time (DNS
    rebinding) is never asked a second time."""
    asked: list[str] = []

    def resolve(host: str, _port: int) -> list[str]:
        asked.append(host)
        return [HERE] if len(asked) == 1 else ["169.254.169.254"]

    one = engine(resolve=resolve)
    to = one.store.add("Home", receiver.url(), ["backup.done"], [HERE])
    one.start()
    one.tell("backup.done", {})
    _until(lambda: _states(one, to.id) == [DONE])
    assert asked == ["receiver.test"] and len(receiver.calls) == 1


def test_a_redirect_is_a_failure_and_is_not_followed(engine: Made, receiver: Receiver) -> None:
    other = Receiver()
    receiver.answers, receiver.headers = [302, 307, 308], {"Location": other.url("/inside", HERE)}
    one = engine()
    to = one.store.add("Home", receiver.url(), ["backup.done"], [HERE])
    one.start()
    one.tell("backup.done", {})
    _until(lambda: _states(one, to.id) == [FAILED])
    other.close()
    sent = one.store.deliveries(to.id)[0]
    assert sent.why == "redirect" and sent.code == 308 and len(receiver.calls) == 3 and other.calls == []


def test_the_proxy_of_the_environment_is_not_used(
    engine: Made, receiver: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It would look the name up by itself, and go where it leads."""
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    one = engine()
    one.store.add("Home", receiver.url(), ["backup.done"], [HERE])
    one.start()
    one.tell("backup.done", {})
    _until(lambda: receiver.calls)


def test_the_certificate_is_checked_for_the_name(engine: Made, receiver: Receiver) -> None:
    """HTTPS to something that does not speak it, or whose certificate is another's, is a failure said as such."""
    one = engine(steps=())
    to = one.store.add("Home", receiver.url().replace("http:", "https:"), ["backup.done"], [HERE])
    one.start()
    one.tell("backup.done", {})
    _until(lambda: _states(one, to.id) == [FAILED])
    assert one.store.deliveries(to.id)[0].why == "tls" and receiver.calls == []


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl makes the certificate")
def test_https_asks_for_the_certificate_of_the_name(engine: Made, tmp_path: Path) -> None:
    """The call goes to an address, yet the certificate is asked for, and checked, by the name."""
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:P-256",
            "-nodes",
            "-days",
            "2",
            "-subj",
            "/CN=receiver.test",
            "-addext",
            "subjectAltName=DNS:receiver.test",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
    )
    secure = Receiver()
    served = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    served.load_cert_chain(cert, key)
    asked: list[str | None] = []
    served.sni_callback = lambda _link, name, _context: asked.append(name)
    secure.server.socket = served.wrap_socket(secure.server.socket, server_side=True)
    # One try each: a busy machine must not take the second of the other tests for a receiver that does not answer
    one = engine(tls=ssl.create_default_context(cafile=str(cert)), steps=(), timeout=6.0)
    right = one.store.add("Right", secure.url().replace("http:", "https:"), ["backup.done"], [HERE])
    wrong = one.store.add("Wrong", secure.url(host="other.test").replace("http:", "https:"), ["backup.done"], [HERE])
    one.start()
    one.tell("backup.done", {})
    _until(lambda: _states(one, right.id) == [DONE] and _states(one, wrong.id) == [FAILED])
    assert one.store.deliveries(wrong.id)[0].why == "tls_name" and len(secure.calls) == 1
    assert sorted(map(str, asked)) == ["other.test", "receiver.test"]
    secure.close()


# -- what becomes of a failure ---------------------------------------------------------------------------------------


def test_a_failed_call_is_made_again_with_the_same_id(engine: Made, receiver: Receiver) -> None:
    receiver.answers = [500, 404]
    one = engine()
    to = one.store.add("Home", receiver.url(), ["backup.done"], [HERE])
    one.start()
    one.tell("backup.done", {})
    _until(lambda: _states(one, to.id) == [DONE])
    assert len(receiver.calls) == 3 and len({h["webhook-id"] for _, h, _ in receiver.calls}) == 1
    assert len({content for _, _, content in receiver.calls}) == 1
    after = one.store.destination(to.id)
    assert after is not None and after.failures == 0 and after.failing_since is None


def _failed(one: Webhooks, ident: str) -> Delivery:
    """Settles a delivery that failed, without any call."""
    found = one.store.next_for(ident, time.time() + 1e9)
    to = one.store.destination(ident)
    assert found is not None and to is not None
    one._settle(to, found[0], webhooks._Answer(500, "status"), 12)
    return one.store.deliveries(ident)[0]


def test_the_tries_are_spread_over_eighteen_hours(engine: Made) -> None:
    one = engine(steps=webhooks.STEPS)
    to = one.store.add("Home", "http://receiver.test/", ["backup.done"], [HERE])
    one.store.record("backup.done", time.time(), "{}")
    rests = []
    for step in webhooks.STEPS:
        began = time.time()
        left = _failed(one, to.id)
        assert left.state == WAITING
        assert began + step * 0.79 <= left.next_at <= time.time() + step * 1.21
        rests.append((one.store.destination(to.id) or to).resume_at - time.time())
    assert 17 * 3600 < sum(webhooks.STEPS) < 18 * 3600
    assert rests[0] < 7 and max(rests) <= webhooks.REST_MAX * 1.21  # an event that comes later never waits for hours
    assert _failed(one, to.id).state == FAILED


def test_a_receiver_says_when_to_come_back(engine: Made, receiver: Receiver) -> None:
    receiver.answers, receiver.headers = [503], {"Retry-After": "120"}
    one = engine()
    to = one.store.add("Home", receiver.url(), ["backup.done"], [HERE])
    one.start()
    one.tell("backup.done", {})
    _until(lambda: receiver.calls and one.store.deliveries(to.id)[0].attempts == 1)
    after = one.store.destination(to.id)
    assert after is not None and 110 < after.resume_at - time.time() < 121
    assert 110 < one.store.deliveries(to.id)[0].next_at - time.time() < 121


def test_what_retry_after_may_say() -> None:
    assert retry_after("90", 0) == 90 and retry_after("Thu, 01 Jan 1970 00:02:00 GMT", 60) == 60
    assert retry_after("Thu, 01 Jan 1970 00:02:00 GMT", 500) == 0
    assert retry_after("99999999999999999999", 0) == webhooks.RETRY_AFTER_MAX
    assert [retry_after(v, 0) for v in (None, "", "soon", "-5", "²")] == [None] * 5


def test_a_receiver_that_is_gone_is_turned_off(engine: Made, receiver: Receiver) -> None:
    receiver.answers = [410]
    one = engine()
    to = one.store.add("Home", receiver.url(), ["backup.done"], [HERE])
    one.start()
    one.tell("backup.done", {})
    _until(one.in_trouble)
    assert one.in_trouble()[0].off_because == "gone" and _states(one, to.id) == [FAILED]
    one.tell("backup.done", {})
    time.sleep(0.1)
    assert len(receiver.calls) == 1 and one.store.after(1) == []  # nobody wants it any more
    back = one.store.turn(to.id, True)
    assert back.enabled and back.off_because is None and one.in_trouble() == []


def test_days_of_failures_turn_a_destination_off(engine: Made) -> None:
    one = engine(steps=())
    to = one.store.add("Home", "http://receiver.test/", ["backup.done"], [HERE])
    for _ in range(3):
        one.store.record("backup.done", time.time(), "{}")
    _failed(one, to.id)
    assert one.in_trouble() == []
    assert one.store._db is not None
    one.store._db.execute("UPDATE destinations SET failing_since = failing_since - ?", (webhooks.GIVE_UP,))
    one.store._cache = None
    _failed(one, to.id)
    assert [d.off_because for d in one.in_trouble()] == ["failing"]
    assert sorted(_states(one, to.id)) == [DROPPED, FAILED, FAILED]  # what waited is given up with it


def _lived(one: Webhooks, ident: str, days: dict[int, tuple[int, int]]) -> None:
    """What became of its calls, as so many days ago: how many it took, and how many were lost."""
    now = time.time()
    with one.store._write() as db:
        db.execute("UPDATE destinations SET since = 0 WHERE id = ?", (ident,))
        for ago, (taken, lost) in days.items():
            for n in range(taken + lost):
                at, state = now - ago * 86400 - (0 if ago else 60) + n, DONE if n < taken else FAILED
                seq = db.execute(
                    "INSERT INTO events (id, type, ts, body) VALUES (?, 'backup.done', ?, '{}')", (f"{ago}-{n}", at)
                ).lastrowid
                db.execute(
                    "INSERT INTO deliveries (event, destination, state, next_at, last_at) VALUES (?,?,?,0,?)",
                    (seq, ident, state, at),
                )


@pytest.mark.parametrize(
    ("days", "off"),
    [
        (dict.fromkeys(range(1, 6), (1, 2)), "losing"),  # some get through, most do not, day after day
        (dict.fromkeys(range(1, 6), (2, 1)), None),  # more are taken than lost
        ({6: (3, 0), 5: (3, 0), 1: (0, 40)}, None),  # a bad day, however much is lost in it
        (dict.fromkeys(range(1, 5), (0, 9)), None),  # a single outage has its own delay
    ],
)
def test_one_that_keeps_losing_its_calls_is_turned_off(
    engine: Made, days: dict[int, tuple[int, int]], off: str | None
) -> None:
    one = engine(steps=())
    to = one.store.add("Home", "http://receiver.test/", ["backup.done"], [HERE])
    _lived(one, to.id, days)
    one.store.record("backup.done", time.time(), "{}")
    _failed(one, to.id)
    found = one.store.destination(to.id)
    assert found is not None and (found.off_because, found.enabled) == (off, off is None)
    if off is None:
        return
    assert (found.off_why, found.off_code) == ("status", 500) and found.off_at is not None
    one.resume(to.id)  # what was lost before is forgiven: the next failure is not the last straw
    one.store.record("backup.done", time.time(), "{}")
    _failed(one, to.id)
    again = one.store.destination(to.id)
    assert again is not None and again.enabled and again.off_at is None


def test_a_dead_one_for_which_much_waits_is_turned_off_too(engine: Made) -> None:
    """It is tried every five minutes whatever waits: none of its calls may have its last try in days."""
    one = engine(steps=webhooks.STEPS)
    to = one.store.add("Home", "http://receiver.test/", ["backup.done"], [HERE])
    for _ in range(3):
        one.store.record("backup.done", time.time(), "{}")
    _failed(one, to.id)

    def lately(failures: int) -> None:
        with one.store._write() as db:
            db.execute(
                "UPDATE destinations SET failures = ?, failing_since = ?", (failures, time.time() - webhooks.GIVE_UP)
            )

    lately(1)
    _failed(one, to.id)
    assert one.in_trouble() == []  # nothing happened for days, then a first try fails: it may be back in a minute
    lately(webhooks.ENOUGH)
    _failed(one, to.id)
    assert [d.off_because for d in one.in_trouble()] == ["failing"]


def test_how_one_does_is_said_in_a_word(engine: Made) -> None:
    one = engine(steps=(60.0,))
    to = one.store.add("Home", "http://receiver.test/", ["backup.done"], [HERE])

    def how(later: float = 0.0) -> tuple[str, bool]:
        found = one.store.destination(to.id)
        assert found is not None
        said = hook_health.look(one.store, found, time.time() + later)
        return said.state, said.trouble

    assert how() == ("idle", False)
    one.store.record("backup.done", time.time(), "{}")
    _failed(one, to.id)
    assert how() == ("failing", False) and how(hook_health.LASTING + 1) == ("failing", True)
    one.store.turn(to.id, False)
    assert how() == ("paused", False)
    one.store.turn(to.id, True)
    _lived(one, to.id, {3: (1, hook_health.FEW)})
    assert how() == ("losing", True)
    _lived(one, to.id, {2: (hook_health.FEW, 0)})
    one.store.record("backup.done", time.time(), "{}")
    found, home = one.store.next_for(to.id, time.time()), one.store.destination(to.id)
    assert found is not None and home is not None
    one._settle(home, found[0], webhooks._Answer(204, None), 12)
    assert how() == ("ok", False)


def test_another_try_does_not_wait(engine: Made, receiver: Receiver) -> None:
    receiver.answers, receiver.headers = [503], {"Retry-After": "3600"}
    one = engine()
    to = one.store.add("Home", receiver.url(), ["backup.done"], [HERE])
    one.start()
    one.tell("backup.done", {})
    _until(lambda: receiver.calls and one.store.deliveries(to.id)[0].attempts == 1)
    assert one.store.again(one.store.deliveries(to.id)[0].id, to.id)
    one.changed()
    _until(lambda: _states(one, to.id) == [DONE])
    assert one.store.deliveries(to.id)[0].attempts == 2


def test_nobody_listening_is_said_as_such(engine: Made) -> None:
    with socket.create_server((HERE, 0)) as taken:
        port = taken.getsockname()[1]
    one = engine(steps=(), timeout=9.0)  # Windows asks again for two seconds before it gives up
    to = one.store.add("Home", f"http://receiver.test:{port}/", ["backup.done"], [HERE])
    one.start()
    one.tell("backup.done", {})
    _until(lambda: _states(one, to.id) == [FAILED])
    assert one.store.deliveries(to.id)[0].why == "refused"


def test_a_file_written_before_is_given_what_it_lacks(tmp_path: Path) -> None:
    path = tmp_path / hook_store.FILE
    store = Store(path)
    to = store.add("Home", "https://example.org/", ["backup.done"])
    store.close()
    with sqlite3.connect(path) as db:
        for column in hook_store._LATER:
            db.execute(f"ALTER TABLE destinations DROP COLUMN {column}")
    db.close()
    store = Store(path)
    (kept,) = store.destinations()
    assert kept.id == to.id and (kept.since, kept.taken_at, kept.off_at) == (0.0, None, None)
    store.close()


def test_a_receiver_that_hangs_is_left_after_a_while(engine: Made, receiver: Receiver) -> None:
    receiver.hang = 3.0
    one = engine(timeout=0.2, steps=())
    to = one.store.add("Home", receiver.url(), ["backup.done"], [HERE])
    one.start()
    one.tell("backup.done", {})
    _until(lambda: _states(one, to.id) == [FAILED], 2.0)
    assert one.store.deliveries(to.id)[0].why == "timeout"


def test_an_answer_that_drips_does_not_hold_the_call(engine: Made) -> None:
    """A byte now and then keeps every read alive: the whole call has its time, not each read."""
    server = socket.create_server((HERE, 0))
    stop = threading.Event()

    def drip() -> None:
        link, _ = server.accept()
        with link:
            link.sendall(b"HTTP/1.1 200 OK\r\nX-Slow: ")
            while not stop.wait(0.05):
                try:
                    link.sendall(b"a")
                except OSError:
                    return

    threading.Thread(target=drip, daemon=True).start()
    one = engine(timeout=0.4, steps=())
    url = f"http://receiver.test:{server.getsockname()[1]}/"
    to = one.store.add("Home", url, ["backup.done"], [HERE])
    one.start()
    one.tell("backup.done", {})
    _until(lambda: _states(one, to.id) == [FAILED], 3.0)
    stop.set()
    server.close()
    assert one.store.deliveries(to.id)[0].why == "timeout"


# -- a thousand consoles ---------------------------------------------------------------------------------------------


def test_dead_receivers_hold_back_neither_the_bridge_nor_the_others(engine: Made, receiver: Receiver) -> None:
    dead = Receiver()
    dead.hang = 30.0
    one = engine(gather=0.05, timeout=0.5, steps=webhooks.STEPS)
    kinds = ["device.paired", "account.created", "account.changed"]
    for n in range(8):
        one.store.add(f"Dead {n}", dead.url(f"/{n}"), kinds, [HERE])
    well = one.store.add("Well", receiver.url(), kinds, [HERE])
    one.start()
    began = time.monotonic()
    slowest = 0.0
    for n in range(1500):
        for kind in kinds:
            at = time.perf_counter()
            one.tell(kind, {"account": f"user{n}", "device": "Switch"})
            slowest = max(slowest, time.perf_counter() - at)
    told = time.monotonic() - began
    most = 0

    def all_there() -> bool:
        nonlocal most
        most = max(most, len(one._running))
        return sum(int(b["data"]["count"]) for b in receiver.bodies()) == 4500

    _until(all_there, 20.0)
    dead.close()
    assert told < 5.0 and slowest < 1.0  # it is only noted
    assert len(receiver.calls) < 300  # not one call for each thing
    assert receiver.most == 1 and 1 < most <= webhooks.PARALLEL
    assert set(_states(one, well.id)) <= {DONE, WAITING}


def test_no_more_than_so_many_wait_for_a_destination(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook_store, "MAX_WAITING", 5)
    store = Store(tmp_path / "events.sqlite3")
    to = store.add("Home", "https://example.org/", ["backup.done"])
    for n in range(12):
        store.record("backup.done", time.time(), json.dumps({"n": n}))
    assert [d.state for d in store.deliveries(to.id)] == [WAITING] * 5 + [DROPPED] * 7  # the oldest are given up
    store.close()


def test_the_events_do_not_pile_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = Store(tmp_path / "events.sqlite3")
    to = store.add("Home", "https://example.org/", ["backup.done"])
    now = time.time()
    store.record("backup.done", now - 8 * 86400, "{}")
    for _ in range(9):
        store.record("backup.done", now, "{}")
    assert store.prune(now) == 1 and len(store.deliveries(to.id)) == 9  # what was sent of it goes with it
    monkeypatch.setattr(hook_store, "MAX_EVENTS", 4)
    assert store.prune(now) == 5 and [e.seq for e in store.after(0)] == [7, 8, 9, 10]
    store.close()


# -- what is kept ----------------------------------------------------------------------------------------------------


def test_what_waits_leaves_at_the_next_start(tmp_path: Path, receiver: Receiver) -> None:
    first = Webhooks(tmp_path, gather=60.0)
    first.store.add("Home", receiver.url(), ["backup.done", "bridge.started"], [HERE])
    first.start()
    first.tell("backup.done", {})
    first.close()  # nothing had left: ten seconds were not over
    assert receiver.calls == []
    second = Webhooks(tmp_path, gather=60.0, resolve=lambda _host, _port: [HERE])
    second.start()
    _until(lambda: len(receiver.calls) == 2)
    second.close()
    assert {b["type"] for b in receiver.bodies()} == {"backup.done", "bridge.started"}


def test_the_file_is_private_and_a_newer_one_is_left_alone(tmp_path: Path) -> None:
    path = tmp_path / hook_store.FILE
    store = Store(path)
    store.add("Home", "https://example.org/secret-path", ["backup.done"])
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    store.close()
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version = 2")
    db.close()
    before = path.read_bytes()
    one = Webhooks(tmp_path)
    one.start()
    one.tell("backup.done", {})
    assert not one.store.usable and one.store.destinations() == [] and one._thread is None
    with pytest.raises(HookError, match="off"):
        one.store.add("Other", "https://example.org/", ["backup.done"])
    one.close()
    assert path.read_bytes() == before


def test_a_file_that_is_no_database_turns_the_webhooks_off(tmp_path: Path) -> None:
    (tmp_path / hook_store.FILE).write_bytes(b"not a database, not at all" * 50)
    one = Webhooks(tmp_path)
    one.tell("backup.done", {})
    assert not one.store.usable
    one.close()


def test_what_a_destination_may_be(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = Store(tmp_path / "events.sqlite3")

    def refused(code: str, name: str = "Home", url: str = "https://example.org/", types: Sequence[str] = ()) -> None:
        with pytest.raises(HookError) as error:
            store.add(name, url, types or ["backup.done"])
        assert error.value.code == code

    for bad in ("", "example.org", "ftp://example.org/", "https://", "https://example.org:99999/", "https://a b/"):
        refused("bad_address", url=bad)
    refused("bad_address", url="https://example.org/" + "a" * 3000)
    refused("credentials_in_address", url="https://user:pw@example.org/")
    refused("bad_name", name="  ")
    refused("unknown_event", types=["library.*"])
    with pytest.raises(HookError, match="no_event"):
        store.add("Home", "https://example.org/", [])
    monkeypatch.setattr(hook_store, "MAX_DESTINATIONS", 1)
    kept = store.add(" My   home ", "https://example.org/x#part", ["backup.done"], ["10.0.0.1"])
    assert kept.name == "My home" and kept.url == "https://example.org/x" and kept.host == "example.org"
    assert "whsec" not in repr(kept) and "example.org" not in repr(kept)
    refused("too_many")
    moved = store.change(kept.id, url="https://example.org/y")
    assert moved.agreed == frozenset() and moved.types == {"backup.done"}  # the agreement was for the other address
    store.remove(kept.id)
    assert store.destinations() == []
    with pytest.raises(HookError, match="unknown_destination"):
        store.change(kept.id, name="x")
    store.close()


def test_a_trial_goes_to_one_destination(engine: Made, receiver: Receiver) -> None:
    one = engine()
    to = one.store.add("Home", receiver.url("/a"), ["backup.done"], [HERE])
    one.store.add("Other", receiver.url("/b"), ["backup.done"], [HERE])
    one.start()
    event = one.test(to.id)
    _until(lambda: _states(one, to.id) == [DONE])
    assert [(path, h["webhook-id"]) for path, h, _ in receiver.calls] == [("/a", event)]
    assert receiver.bodies()[0]["type"] == "webhook.test"
    one.store.turn(to.id, False)
    with pytest.raises(HookError, match="turned_off"):
        one.test(to.id)


def test_a_deleted_account_is_no_longer_named(engine: Made) -> None:
    one = engine(gather=60.0)
    one.store.add("Home", "http://receiver.test/", ["device.paired", "account.created"], [HERE])
    one.tell("device.paired", {"account": "lea", "device": "A"}, {"account": "leah", "device": "B"})
    one._write_down(everything=True)
    one.tell("account.created", {"account": "lea"})
    one.forget("lea")
    one._write_down(everything=True)
    kept = [json.loads(e.body)["data"]["items"] for e in one.store.after(0)]
    assert kept == [[{"account": "leah", "device": "B"}], []]


def test_a_full_disk_loses_nothing(engine: Made, monkeypatch: pytest.MonkeyPatch) -> None:
    one = engine(gather=0.0)
    one.store.add("Home", "http://receiver.test/", ["device.paired"], [HERE])
    one.tell("device.paired", {"account": "lea", "device": "A"})

    def full(*_: object, **__: object) -> str:
        raise sqlite3.OperationalError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(one.store, "record", full)
        one._write_down(everything=True)
    one.tell("device.paired", {"account": "tom", "device": "B"})
    one._write_down(everything=True)
    data = json.loads(one.store.after(0)[0].body)["data"]
    assert data["count"] == 2 and [i["account"] for i in data["items"]] == ["lea", "tom"]


# -- the bridge tells ------------------------------------------------------------------------------------------------


def _bridge(tmp_path: Path) -> tuple[Any, Webhooks, Callable[[], dict[str, dict[str, Any]]]]:
    folder = tmp_path / "games"
    folder.mkdir()
    config = Config(uid=UID, name="Shelf", sources=[FolderSource("games", folder)])
    app = make_app(config, tmp_path / "state", run=False)
    one: Webhooks = app.state.webhooks
    one.store.add("All", "https://example.org/", TYPES)

    def told() -> dict[str, dict[str, Any]]:
        last = max((e.seq for e in one.store.after(0, 1000)), default=0)
        one._write_down(everything=True)
        return {e.type: json.loads(e.body) for e in one.store.after(last, 1000)}

    return app, one, told


def _close(app: Any) -> None:
    app.state.runtime.close()
    app.state.accounts.close()
    app.state.webhooks.close()


def test_a_scan_is_told_without_a_path(tmp_path: Path) -> None:
    app, _, told = _bridge(tmp_path)
    file = tmp_path / "games" / "Private Folder"
    file.mkdir()
    (file / "Some Game [0100ABCD00010000][v0].nsp").write_bytes(b"x")
    app.state.runtime.cycle()
    said = told()["library.added"]
    assert said["bridge"]["uid"] == UID and said["bridge"]["name"] == "Shelf"
    assert said["data"]["count"] == 1 and len(said["data"]["items"]) == 1
    item = said["data"]["items"][0]
    assert item["source"] == "games" and item["title_id"] == "0100ABCD00010000" and item["type"] == "base"
    text = json.dumps(said)
    assert "Private" not in text and ".nsp" not in text and str(tmp_path) not in text
    _close(app)


def test_accounts_devices_and_pairings_are_told_whoever_does_it(tmp_path: Path) -> None:
    app, _, told = _bridge(tmp_path)
    accounts, lantern = app.state.accounts, app.state.admin_pages.lantern
    accounts.create_user("lea", ["library"])
    entry = lantern.desk.start("Salon", ["library"], None)
    said = told()
    assert said["account.created"]["data"]["items"] == [{"account": "lea"}]
    assert said["pairing.waiting"]["data"]["items"] == [{"device": "Salon"}]
    assert entry.code not in json.dumps(said) and entry.poll not in json.dumps(said)
    lantern.desk.approve(entry, "lea")
    assert told()["device.paired"]["data"]["items"] == [{"account": "lea", "device": "Salon"}]
    lantern.revoke_device(accounts.devices("lea")[0].id)
    accounts.update_user("lea", state="frozen")
    assert set(told()) == {"device.revoked", "account.changed"}
    accounts.delete_user("lea")
    assert told()["account.deleted"]["data"]["items"] == [{"account": "lea"}]
    _close(app)


def test_the_journal_gives_no_detail_away(tmp_path: Path) -> None:
    app, _, told = _bridge(tmp_path)
    history = app.state.runtime.history
    for kind in ("source_down", "backup_failed", "settings", "signin_blocked", "message", "requested", "scan"):
        history.event(kind, "lea", "/srv/secret http://10.0.0.5/index", actor="root")
    said = told()
    assert set(said) == {
        "source.down",
        "backup.failed",
        "bridge.settings_changed",
        "bridge.signin_blocked",
        "message.received",
        "request.created",
    }
    assert "secret" not in json.dumps(said) and "10.0.0.5" not in json.dumps(said) and "root" not in json.dumps(said)
    assert all(of_line(line) is None for line in history.events(kind="scan"))
    _close(app)


def test_one_that_is_turned_off_is_told_to_all_who_watch(tmp_path: Path, receiver: Receiver) -> None:
    app, one, _ = _bridge(tmp_path)
    receiver.answers = [410]
    one._resolve = lambda _host, _port: [HERE]
    to = one.store.add("Lamp", receiver.url(), ["backup.done"], [HERE])
    one.start()
    one.test(to.id)
    history = app.state.runtime.history
    _until(lambda: history.events(kind="webhook_off"))
    (line,) = history.events(kind="webhook_off")
    assert (line.subject, line.detail) == ("Lamp", hook_store.OFF["gone"])
    found = of_line(line)
    assert found == ("bridge.webhook_off", {"webhook": "Lamp"})
    (seen,) = [p for p in watching.now(app.state.runtime, [], False)[0] if p.key.startswith("webhooks")]
    assert (seen.key, seen.count, seen.private, seen.name) == ("webhooks", 1, True, "")
    _close(app)


def test_the_health_is_told_when_it_changes(tmp_path: Path) -> None:
    app, one, told = _bridge(tmp_path)
    runtime = app.state.runtime
    runtime.cycle()  # the sources are not read yet when it begins
    runtime.cycle()
    assert "bridge.health_changed" not in told()
    before = one._health
    runtime.index_problems = ["damaged"]
    runtime.cycle()
    assert told()["bridge.health_changed"]["data"]["items"] == [{"status": "fail", "before": before}]
    _close(app)


def test_the_engine_runs_with_the_bridge_and_outlives_a_reload(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    path = state / "config.toml"
    save(path, Config(uid=UID, name="Shelf", announce=False, atlas=False, update_check=False))
    app = make_app(load(path), state, config_path=path)
    one: Webhooks = app.state.webhooks
    one.store.add("All", "http://example.org/", ["bridge.started", "account.created"])
    with TestClient(app) as client:
        thread, first = one._thread, app.current
        assert thread is not None and thread.is_alive()
        save(path, Config(uid=UID, name="Renamed", announce=False, atlas=False, update_check=False))
        assert client.portal is not None and client.portal.call(app.reload) is None
        assert app.current is not first and app.state.webhooks is one and one._thread is thread
        app.state.accounts.create_user("lea", ["library"])
    assert not thread.is_alive()
    kept = Store(state / hook_store.FILE)
    said = [json.loads(e.body) for e in kept.after(0)]
    kept.close()
    assert sorted(b["type"] for b in said) == ["account.created", "bridge.started"]  # started once, not twice
    assert {b["bridge"]["name"] for b in said} == {"Renamed"}
