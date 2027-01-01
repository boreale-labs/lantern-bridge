# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Several bridges on one network that lives in the memory of the test, reading each other over it."""

from __future__ import annotations

import hashlib
import random
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient
from lantern.uid import new_uid

from lantern_bridge.app import make_app
from lantern_bridge.config import Config, FolderSource, LanternSource, Source
from lantern_bridge.neighbours import Attempt, Link, Links
from lantern_bridge.reload import Reloadable
from lantern_bridge.runtime import Runtime
from lantern_bridge.sources.lantern import LanternShop

PASSWORD = "correct horse battery staple"


def game(name: str, size: int = 1_500_000) -> bytes:
    """The bytes of a made-up game: always the same for a name."""
    return random.Random(name).randbytes(size)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Net(httpx.BaseTransport):
    """What carries the requests: to a bridge by its name, unless it is off, or something answers in its place."""

    def __init__(self) -> None:
        self.hosts: dict[str, TestClient] = {}
        self.off: set[str] = set()
        self.instead: Callable[[httpx.Request], httpx.Response | None] = lambda _request: None
        self.asked: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        request.read()
        if (other := self.instead(request)) is not None:
            other.read()
            headers = [(k, v) for k, v in other.headers.multi_items() if k != "content-encoding"]
            return httpx.Response(other.status_code, headers=headers, stream=httpx.ByteStream(other.content))
        host = request.url.host
        if host in self.off or host not in self.hosts:
            raise httpx.ConnectError("nobody there", request=request)
        headers = [(k, v) for k, v in request.headers.multi_items() if k != "accept-encoding"]
        headers.append(("accept-encoding", "identity"))
        answer = self.hosts[host].request(request.method, str(request.url), headers=headers, content=request.content)
        return httpx.Response(
            answer.status_code,
            headers=answer.headers.multi_items(),
            stream=httpx.ByteStream(answer.content),
            request=request,
        )

    def paths(self, host: str = "") -> list[str]:
        return [r.url.path for r in self.asked if not host or r.url.host == host]


class Bridge:
    """A bridge of the test, with a folder of its own."""

    def __init__(
        self,
        net: Net,
        folder: Path,
        name: str,
        reads: tuple[str, ...] = (),
        friends: tuple[str, ...] = (),
        **settings: Any,
    ) -> None:
        self.net, self.name, self.folder = net, name, folder / name
        self.games = self.folder / "games"
        self.games.mkdir(parents=True)
        sources: list[Source] = [FolderSource("folder", self.games)]
        sources += [LanternSource(x, f"https://{x}/", friend=x in friends) for x in (*reads, *friends)]
        config = Config(
            uid=new_uid(),
            name=f"Bridge {name}",
            sources=sources,
            **{"atlas": False, "admin_lan_only": False, **settings},
        )
        self.app: Reloadable = make_app(config, self.folder / "state", run=False)
        self.client = TestClient(self.app, base_url=f"https://{name}")
        net.hosts[name] = self.client

    @property
    def runtime(self) -> Runtime:
        found: Runtime = self.app.state.runtime
        return found

    @property
    def links(self) -> Links:
        return self.runtime.links

    @property
    def lantern(self) -> Any:
        return self.app.state.admin_pages.lantern

    @property
    def accounts(self) -> Any:
        return self.app.state.accounts

    def operator(self) -> TestClient:
        """A browser an operator of this bridge is signed in with."""
        client = TestClient(self.app, base_url=f"https://{self.name}", follow_redirects=False)
        code = self.app.state.admin.setup_code()
        client.post("/admin/setup", data={"code": code, "name": "boss", "password": PASSWORD})
        return client

    def shop(self, source: str) -> LanternShop:
        found = self.runtime.shops[source]
        assert isinstance(found, LanternShop)
        return found

    def put(self, title: str, app_id: str, version: int = 0) -> bytes:
        data = game(f"{title}{version}")
        (self.games / f"{title} [{app_id}][v{version}].nsp").write_bytes(data)
        return data

    def invite(self, user: str = "neighbour", scopes: tuple[str, ...] = ("library",)) -> str:
        if self.accounts.user(user) is None:
            self.accounts.create_user(user, scopes)
        code: str = self.accounts.create_invitation(user, scopes, "2999-01-01T00:00:00Z", 1).code
        return code

    def join(self, other: Bridge, user: str = "neighbour") -> Link:
        """Lets this bridge in at another one, by an invitation."""
        source = next(s for s in self.runtime.config.sources if s.id == other.name)
        assert isinstance(source, LanternSource)
        shop = self.runtime.open_shop(source)
        assert isinstance(shop, LanternShop)
        ended(self.links.begin(other.name, shop, self.runtime.config.name, other.invite(user)))
        link = self.links.get(other.name)
        assert link is not None
        return link

    def take(self, name: str, *, first: int | None = None, headers: dict[str, str] | None = None) -> httpx2.Response:
        """What a console of this bridge gets when it downloads a game."""
        if self.accounts.user("console") is None:
            self.accounts.create_user("console", ["library"])
            self.accounts.add_token("console-token", "console", "Handheld", ["library"])
        app = next(a for a in self.runtime.projection.library.apps() if a.name == name)
        ranged = {"Range": f"bytes={first}-"} if first is not None else {}
        sent = {"Authorization": "Bearer console-token", **ranged, **(headers or {})}
        answer: httpx2.Response = self.client.get(f"{app.file}", headers=sent)
        return answer

    def look(self) -> None:
        """Reads every source again, now."""
        for source in self.runtime.shops:
            self.runtime.read_now(source)
        self.runtime.cycle()

    def names(self) -> list[str]:
        return sorted(app.name or "" for app in self.runtime.projection.library.apps())

    def error(self, source: str) -> str | None:
        return self.runtime.stats.sources[source].error


def ended(attempt: Attempt, state: str = "done") -> Attempt:
    until = time.monotonic() + 20
    while attempt.going and time.monotonic() < until:
        time.sleep(0.01)
    assert attempt.state == state, attempt
    return attempt


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch) -> Net:
    net = Net()
    usual = LanternShop.__init__

    def on_the_net(self: LanternShop, *args: Any, **kwargs: Any) -> None:
        usual(self, *args, **{"client": httpx.Client(transport=net), **kwargs})

    monkeypatch.setattr(LanternShop, "__init__", on_the_net)
    return net
