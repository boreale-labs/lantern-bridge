# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""How much the API may be asked, and what it answers to a caller that asks too much, too slowly, or for
what is not there."""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from lantern.models import RatingCap

from lantern_bridge.admin.netguard import counted_by
from lantern_bridge.api import BASE, limits, routes
from lantern_bridge.api.rights import BRIDGE_RIGHTS
from lantern_bridge.api.routes import _Route
from test_api import MEMBERS, STATUS, TOKEN, _bearer, _client, _code, _made, _store
from test_api_reading import _shelf


@pytest.fixture(autouse=True)
def _quiet() -> Iterator[None]:
    yield
    logging.getLogger("lantern_bridge").handlers.clear()


def _limits(client: TestClient) -> limits.Limits:
    found: limits.Limits = client.app.state.api.state.limits  # type: ignore[attr-defined]
    return found


def _members(client: TestClient, count: int, **changes: Any) -> list[dict[str, str]]:
    accounts = client.app.state.accounts  # type: ignore[attr-defined]
    accounts.create_user("lea", ("library", "requests"))
    if changes:
        accounts.update_user("lea", **changes)
    owner = accounts.user("lea")
    return [
        _bearer(_store(client).create(f"n{n}", MEMBERS, made_by="lea", owner=owner, member_rights=MEMBERS)[0])
        for n in range(count)
    ]


# -- in a minute -------------------------------------------------------------------------------------


def test_an_answer_says_what_is_left(tmp_path: Path) -> None:
    client = _client(tmp_path)
    headers = _made(client, *BRIDGE_RIGHTS)
    for left in (119, 118):
        answer = client.get(STATUS, headers=headers)
        assert answer.headers["ratelimit-policy"] == '"token";q=120;w=60, "address";q=600;w=60'
        assert re.fullmatch(
            rf'"token";a={left};w=(59|60), "address";a={left + 480};w=(59|60)', answer.headers["ratelimit"]
        )
    same = client.get(TOKEN, headers=headers).headers["etag"]
    known = client.get(TOKEN, headers=headers | {"If-None-Match": same})
    assert known.status_code == 304 and known.headers["ratelimit"].startswith('"token";a=116')


def test_what_is_heavy_is_asked_a_few_times_a_minute_and_the_rest_goes_on(tmp_path: Path) -> None:
    client = _client(tmp_path)
    headers, other = (
        _made(client, *BRIDGE_RIGHTS),
        _bearer(_store(client).create("Other", BRIDGE_RIGHTS, made_by="boss")[0]),
    )
    asked = {"do": "freeze", "accounts": ["nobody"], "dry_run": True}
    for _ in range(limits.HEAVY[0]):
        assert client.post(f"{BASE}/accounts/group", headers=headers, json=asked).status_code == 200
    answer = client.post(f"{BASE}/devices/group", headers=headers, json={"do": "revoke", "devices": ["x"]})
    assert _code(answer) == (429, "slow_down") and 1 <= int(answer.headers["retry-after"]) <= 60
    assert answer.headers["ratelimit"].startswith('"heavy";a=0;')
    still = client.get(STATUS, headers=headers)
    assert still.status_code == 200 and '"token";a=109;' in still.headers["ratelimit"]  # the refused one is not counted
    assert client.post(f"{BASE}/accounts/group", headers=other, json=asked).status_code == 200


def test_every_route_that_reaches_many_or_starts_long_work_is_heavy(tmp_path: Path) -> None:
    app = _client(tmp_path).app.state.api  # type: ignore[attr-defined]
    heavy = {f"{m} {r.path}" for r in app.router.routes if isinstance(r, _Route) and r.heavy for m in r.methods or ()}
    assert heavy == {
        "PATCH /settings",
        "POST /accounts/group",
        "POST /devices/group",
        "POST /invitations",
        "POST /library/inbox/{number}/undo",
        "POST /library/rehash",
        "POST /mirrors/{mirror}/copy-again",
        "POST /requests/answers",
        "POST /sources/{source_id}/rehash",
        "POST /sources/{source_id}/test",
        "PUT /library/homebrew/repositories/{owner}/{name}",
        "PUT /maintenance",
        "DELETE /library/homebrew/repositories/{owner}/{name}",
        "PUT /library/homebrew/sources/{source}/homebrew/{homebrew}",
        "DELETE /library/homebrew/sources/{source}/homebrew/{homebrew}",
    }


def test_the_tokens_of_an_account_are_counted_together(tmp_path: Path) -> None:
    client = _client(tmp_path, member_rights=MEMBERS)
    first, second, third = _members(client, 3)
    bridge = _made(client)
    for headers in (first, second):
        for _ in range(limits.TOKEN[0]):
            assert client.get(TOKEN, headers=headers).status_code == 200
    answer = client.get(TOKEN, headers=third)
    assert _code(answer) == (429, "slow_down") and "account" in answer.json()["detail"]
    assert client.get(TOKEN, headers=bridge).status_code == 200


def test_an_address_is_counted_whatever_its_tokens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(tmp_path)
    monkeypatch.setattr(_limits(client).address, "count", 3)
    for n in range(3):
        headers = _bearer(_store(client).create(f"n{n}", BRIDGE_RIGHTS, made_by="boss")[0])
        assert client.get(TOKEN, headers=headers).status_code == 200
    assert _code(client.get(TOKEN, headers=headers)) == (429, "slow_down")


def test_an_ipv6_network_is_one_caller() -> None:
    assert counted_by("2001:db8:1:2::7") == counted_by("2001:db8:1:2:ffff::9") != counted_by("2001:db8:1:3::7")
    assert counted_by("::ffff:192.0.2.7") == counted_by("192.0.2.7") == "192.0.2.7" and counted_by("?") == "?"


def test_a_change_of_the_settings_starts_no_count_again(tmp_path: Path) -> None:
    client = _client(tmp_path)
    headers, before = _made(client, *BRIDGE_RIGHTS), _limits(client)
    motd = f"{BASE}/settings"
    assert client.patch(motd, headers=headers, json={"general": {"motd": "one"}}).json()["applied"] is True
    assert _limits(client) is before
    answer = client.patch(motd, headers=headers, json={"general": {"motd": "two"}})
    assert '"heavy";a=8;' in answer.headers["ratelimit"]


def test_the_operators_are_told_once_of_an_address_that_tries_tokens(tmp_path: Path) -> None:
    client = _client(tmp_path)
    history = client.app.state.runtime.history  # type: ignore[attr-defined]
    for n in range(2 * limits.WRONG[0]):
        client.get(STATUS, headers=_bearer(f"lbr_{n}"))
    lines = [e for _, e in history.lines(kinds={"signin_blocked"}, limit=10)]
    assert [e.detail for e in lines] == ["too many wrong tokens (API)"]
    now = time.monotonic() + limits.WRONG[1] + 1  # a script left with a revoked token does it all day
    _limits(client).wrong.clock = lambda: now
    for n in range(limits.WRONG[0]):
        assert client.get(STATUS, headers=_bearer(f"lbr_{n}")).status_code == 401
    assert history.count_events(kinds={"signin_blocked"}) == 1


# -- at once -----------------------------------------------------------------------------------------


class _Slow:
    """Stands for a long reading of the journal, and says how many went on at once."""

    def __init__(self, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
        history = client.app.state.runtime.history  # type: ignore[attr-defined]
        self.lock, self.now, self.most, self.go = threading.Lock(), 0, 0, threading.Event()
        count = history.count_events

        def slow(**asked: Any) -> int:
            with self.lock:
                self.now += 1
                self.most = max(self.most, self.now)
            self.go.wait(20)
            with self.lock:
                self.now -= 1
            found: int = count(**asked)
            return found

        monkeypatch.setattr(history, "count_events", slow)


def _wire(client: TestClient) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=client.app, client=("127.0.0.1", 5000)), base_url="http://bridge"
    )


async def _until(done: Any) -> None:
    async with asyncio.timeout(10):
        while not done():  # noqa: ASYNC110 (threads change what it looks at)
            await asyncio.sleep(0.01)


def test_a_token_that_asks_a_hundred_things_at_once_leaves_the_threads_to_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(tmp_path)
    slow, headers = _Slow(client, monkeypatch), _made(client, "journal.read")
    others = [_bearer(_store(client).create(f"n{n}", BRIDGE_RIGHTS, made_by="boss")[0]) for n in range(6)]

    async def play() -> None:
        async with _wire(client) as wire:
            asked = [asyncio.create_task(wire.get(f"{BASE}/journal", headers=headers)) for _ in range(100)]
            await _until(lambda: slow.now == limits.AT_ONCE)
            asked += [asyncio.create_task(wire.get(f"{BASE}/journal", headers=o)) for o in others for _ in range(10)]
            await _until(lambda: slow.now == limits.AT_ONCE_IN_ALL)
            began = time.monotonic()
            console = await wire.get("/api/lantern/v1/apps")
            assert (
                console.status_code == 401 and time.monotonic() - began < 2
            )  # answered, by a thread it did not wait for
            slow.go.set()
            assert {a.status_code for a in await asyncio.gather(*asked)} == {200}  # those that waited had their turn
        assert slow.most == limits.AT_ONCE_IN_ALL
        assert not _limits(client).turns._own

    asyncio.run(play())


def test_a_request_does_not_wait_for_its_turn_for_ever(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(tmp_path)
    monkeypatch.setattr(limits, "PATIENCE", 0.2)
    slow, tokens = (
        _Slow(client, monkeypatch),
        [_bearer(_store(client).create(f"n{n}", BRIDGE_RIGHTS, made_by="boss")[0]) for n in range(5)],
    )

    async def play() -> None:
        async with _wire(client) as wire:
            full = limits.AT_ONCE_IN_ALL // limits.AT_ONCE
            asked = [
                asyncio.create_task(wire.get(f"{BASE}/journal", headers=t))
                for t in tokens[:full]
                for _ in range(limits.AT_ONCE)
            ]
            await _until(lambda: slow.now == limits.AT_ONCE_IN_ALL)
            own, everybody = await asyncio.gather(
                wire.get(f"{BASE}/journal", headers=tokens[0]), wire.get(f"{BASE}/journal", headers=tokens[full])
            )
            assert _code(own) == (429, "slow_down") and _code(everybody) == (503, "unavailable")
            assert own.headers["retry-after"] == everybody.headers["retry-after"] == "5"
            slow.go.set()
            assert {a.status_code for a in await asyncio.gather(*asked)} == {200}
            assert (await wire.get(f"{BASE}/journal", headers=tokens[full])).status_code == 200

    asyncio.run(play())


def test_a_body_that_does_not_come_is_not_waited_for(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(tmp_path)
    headers = _made(client, *BRIDGE_RIGHTS)
    monkeypatch.setattr(routes, "BODY_TIME", 0.1)

    async def body() -> Any:
        yield b"{"
        await asyncio.sleep(5)

    async def play() -> None:
        async with _wire(client) as wire:
            assert _code(await wire.post(f"{BASE}/accounts", headers=headers, content=body())) == (408, "too_slow")

    asyncio.run(play())


# -- what is asked, and what is answered ----------------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["/devices?acount=lea", "/token?token=1", "/journal?kind=scan&kind=login", "/library/titles?Q=a"]
)
def test_a_filter_nobody_knows_is_refused_and_not_passed_over(tmp_path: Path, path: str) -> None:
    client = _client(tmp_path)
    assert _code(client.get(BASE + path, headers=_made(client, *BRIDGE_RIGHTS))) == (400, "bad_request")


@pytest.mark.parametrize(
    "body",
    [
        b"[" * 60000,
        b'{"accounts":["lea"],"devices":' + b"9" * 5000 + b"}",
        rb'{"accounts":["\ud800"]}',
        b'{"accounts":["lea"],"note":"\\u0000"}',
        b'{"accounts":["lea"],"admin":true}',
        b"\xff\xfe",
        b"NaN",
    ],
)
def test_a_body_made_to_break_something_is_a_bad_request(tmp_path: Path, body: bytes) -> None:
    client = _client(tmp_path)
    headers = _made(client, *BRIDGE_RIGHTS) | {"Content-Type": "application/json"}
    answer = client.post(f"{BASE}/invitations", headers=headers, content=body)
    assert _code(answer) == (400, "bad_request") and "Traceback" not in answer.text


def test_every_answer_has_the_headers_a_browser_keeps_to(tmp_path: Path) -> None:
    client = _client(tmp_path)
    good, answers = _made(client), []
    answers += [client.get(STATUS, headers=good), client.get(STATUS), client.get(f"{BASE}/nowhere")]
    answers += [client.get(f"{BASE}/openapi.json"), client.get(STATUS, headers=good | {"Host": "bridge.example.org"})]
    assert [a.status_code for a in answers] == [200, 401, 404, 200, 403]
    for answer in answers:
        assert answer.headers["x-content-type-options"] == "nosniff"
        assert answer.headers["content-security-policy"] == "default-src 'none'; frame-ancestors 'none'"
        assert answer.headers["referrer-policy"] == "no-referrer"


def test_the_description_costs_a_304_and_is_not_given_without_end(tmp_path: Path) -> None:
    client = _client(tmp_path)
    where = f"{BASE}/openapi.json"
    first = client.get(where)
    again = client.get(where, headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304 and not again.content
    for _ in range(limits.DESCRIPTION[0] - 2):
        client.get(where)
    assert _code(client.get(where)) == (429, "slow_down")
    assert client.get(STATUS, headers=_made(client)).status_code == 200


def test_under_an_age_limit_a_hidden_game_is_asked_for_like_one_that_is_not_there(tmp_path: Path) -> None:
    client = TestClient(_shelf(tmp_path), base_url="http://bridge", client=("127.0.0.1", 50000))
    grown, held = _made(client, "library.read"), "0100CCCC00000000"
    assert client.get(f"{BASE}/library/titles/{held}", headers=grown).json()["name"] == "Calm Tide"
    accounts = client.app.state.accounts  # type: ignore[attr-defined]
    for name, cap, named in (("ada", None, True), ("tom", RatingCap(age=3, unrated="hide"), False)):
        accounts.create_user(name, ("library", "requests"))
        accounts.update_user(name, rating_cap=cap)
        theirs = {"owner": accounts.user(name), "member_rights": MEMBERS}
        headers = _bearer(_store(client).create("Script", MEMBERS, made_by=name, **theirs)[0])
        assert client.get(f"{BASE}/library/titles/{held}", headers=headers).status_code == (200 if named else 404)
        made = client.post(f"{BASE}/requests", headers=headers, json={"title_id": held}).json()
        other = client.post(f"{BASE}/requests", headers=headers, json={"title_id": "0100999900000000"}).json()
        listed = client.get(f"{BASE}/requests", headers=headers).json()["items"]
        assert ("name" in made) is named and sum("name" in one for one in listed) == int(named)
        assert set(made) - {"name"} == set(other)
    desk = _bearer(_store(client).create("Desk", ("requests.read",), made_by="boss")[0])
    everybody = client.get(f"{BASE}/requests", headers=desk).json()["items"]
    assert sum(one.get("name") == "Calm Tide" for one in everybody) == 2  # the operators know what is asked
