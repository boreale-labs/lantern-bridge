# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Three bridges at once: `home` and `cabin`, of one owner, and `pal`, a friend's. Each reads the two others."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import pytest
from lantern.server.app_common import ROUTES

from lantern_bridge.mirroring import BLOBS, CHUNKS
from lantern_bridge.shares import EVERYTHING, GAMES
from lantern_bridge.sources.lantern import CHANNEL
from lantern_bridge.sources.tinfoil import UpstreamError
from neighbourhood import Bridge, Net, net, sha
from test_shares import LAMP, MOSS, TIDE, give, let
from test_standby import Duo, shut

__all__ = ["net"]

KITE = "0100ABCD000B0000"
BLOCK = 1 << 20


class Trio:
    """`home` gives `pal` Calm Tide, and keeps Moss Town for itself and `cabin`."""

    def __init__(self, net: Net, folder: Path) -> None:
        self.net = net
        self.home = Bridge(net, folder, "home", reads=("cabin",), friends=("pal",))
        self.cabin = Bridge(net, folder, "cabin", reads=("home",), friends=("pal",))
        self.pal = Bridge(net, folder, "pal", friends=("home", "cabin"))
        self.all = (self.home, self.cabin, self.pal)
        self.tide = self.home.put("Calm Tide", TIDE)
        self.moss = self.home.put("Moss Town", MOSS)
        self.lamp = self.cabin.put("Lamp Post", LAMP)
        self.kite = self.pal.put("Red Kite", KITE)
        give(self.home, GAMES, "pal", titles=frozenset({TIDE}))
        give(self.cabin, EVERYTHING, "pal")
        give(self.pal, EVERYTHING, "home")
        give(self.pal, EVERYTHING, "cabin")
        for bridge in self.all:
            bridge.runtime.cycle()
        for reader in self.all:
            for other in self.all:
                if other is not reader:
                    reader.join(other, reader.name)
        let(self.pal, "home", everyone=True)
        let(self.pal, "cabin", everyone=True)
        self.look()

    def look(self, times: int = 3) -> None:
        for _ in range(times):
            for bridge in self.all:
                bridge.look()


@pytest.fixture
def trio(net: Net, tmp_path: Path) -> Trio:
    return Trio(net, tmp_path)


def test_a_triangle_gives_each_game_once_and_from_its_own_bridge(trio: Trio) -> None:
    assert trio.home.names() == trio.cabin.names() == ["Calm Tide", "Lamp Post", "Moss Town", "Red Kite"]
    assert trio.pal.names() == ["Calm Tide", "Lamp Post", "Red Kite"]
    for bridge in trio.all:
        for source in bridge.runtime.shops:
            assert bridge.error(source) is None
    # what one takes goes through one bridge: the third is asked for no file
    trio.net.asked.clear()
    assert trio.pal.take("Calm Tide").content == trio.tide
    assert [p for p in trio.net.paths("home") if "/files/" in p]
    assert not [p for p in trio.net.paths("cabin") if "/files/" in p]
    # and one that leaves its own bridge is nowhere: no other keeps it alive in a list
    next(trio.pal.games.iterdir()).unlink()
    trio.pal.runtime.cycle()
    trio.look()
    assert all("Red Kite" not in bridge.names() for bridge in trio.all)


def _routes(names: dict[str, str]) -> Iterator[str]:
    """Every address of the library one can read, with each of these names wherever one goes."""
    for route in ROUTES:
        if "GET" in route.methods and route.handler != "events":  # which never ends
            for name in names.values() if "{}" in route.pattern else ("",):
                path = "/api/lantern/v1/" + "/".join(name if p == "{}" else p for p in route.pattern)
                yield from (path, path + "?platform=switch")
    yield f"/api/lantern/v1/titles?platform=switch&ids={names['title']}"
    yield f"/api/lantern/v1/apps?platform=switch&q={names['name']}"
    yield f"/api/lantern/v1/apps?platform=switch&title_id={names['title']}"
    yield f"{BLOBS}{names['sha256']}"
    yield f"{CHUNKS}{names['sha256']}"
    yield CHANNEL


def _said(bridge: Bridge, names: dict[str, str]) -> list[tuple[str, int, str]]:
    """What `pal` is answered at each address, without the names it gave itself and what changes at each request."""
    who = {"Authorization": "Bearer pal-token"}
    found = []
    for path in _routes(names):
        answer = bridge.client.get(path, headers=who)
        text = path + "\n" + answer.content.decode("latin-1")
        for key, name in names.items():
            text = text.replace(name, f"<{key}>")
        text = re.sub(r'"(cursor|next|since|state|time|now|id|instance|last_used)":"[^"]*"', "", text)
        found.append((text.partition("\n")[0], answer.status_code, text.partition("\n")[2]))
    return found


def _names(title_id: str, name: str, digest: str) -> dict[str, str]:
    return {"title": title_id, "name": quote(name), "sha256": digest, "app": "a_" + digest[:12]}


def test_a_game_that_is_not_shared_is_found_by_no_route_of_any_bridge(trio: Trio) -> None:
    """Moss Town is at `home`, and `cabin` has its bytes too: whatever `pal` asks, and whichever name of it it knows,
    each of the two answers as about a game that does not exist."""
    assert trio.cabin.take("Moss Town").content == trio.moss
    app = next(a for a in trio.home.runtime.projection.library.apps() if a.title_id == MOSS)
    real = _names(MOSS, "Moss Town", sha(trio.moss))
    assert app.sha256 == real["sha256"]
    real["file"] = app.file.rsplit("/", 1)[-1]
    made_up = _names("0100ABCD00FF0000", "Lost Cove", "7" * 64)
    made_up["file"] = made_up["app"] if real["file"] == real["app"] else "7" * len(real["file"])
    shown = _names(TIDE, "Calm Tide", sha(trio.tide))
    shared = next(a for a in trio.home.runtime.projection.library.apps() if a.title_id == TIDE)
    shown["file"] = shared.file.rsplit("/", 1)[-1]
    for bridge in (trio.home, trio.cabin):
        bridge.accounts.add_token("pal-token", "pal", "Their bridge", ["library"])
        there, nowhere = _said(bridge, real), _said(bridge, made_up)
        assert len(there) > 60 and any(status == 200 for _, status, _ in there)
        for one, other in zip(there, nowhere, strict=True):
            assert one == other, bridge.name
            assert "Moss Town" not in one[2] and trio.moss[:64].decode("latin-1") not in one[2]
    differs = [a[0] for a, b in zip(_said(trio.home, shown), _said(trio.home, made_up), strict=True) if a != b]
    assert len(differs) >= 5, differs  # the same questions about a game that is shared do find it


def test_a_link_cut_during_a_download_ends_it_and_the_others_go_on(trio: Trio) -> None:
    net = trio.net
    wide = b"".join(bytes([n]) * BLOCK for n in range(48))
    (trio.home.games / "Wide Bay [0100ABCD000D0000][v0].nsp").write_bytes(wide)
    trio.home.runtime.cycle()
    give(trio.home, EVERYTHING, "pal")
    trio.look()
    let(trio.pal, "home", everyone=True)

    def cut(request: httpx.Request) -> httpx.Response | None:
        """`home` lets `pal` in no more once the first piece of the game went."""
        if "/files/" not in request.url.path or request.url.host != "home":
            return None
        net.instead = lambda _request: None
        whole = net.handle_request(request)
        trio.home.accounts.delete_user("pal")
        return whole

    def whole_at_pal() -> bool:
        try:
            return trio.pal.take("Wide Bay").content == wide
        except UpstreamError:  # too late to say it: the console sees its download stop
            return False

    net.instead = cut
    assert not whole_at_pal()
    net.instead = lambda _request: None
    net.asked.clear()
    assert not whole_at_pal()  # nor does it go on where it was
    trio.pal.look()
    assert trio.pal.names() == ["Lamp Post", "Red Kite"]  # neither does `cabin` give it in the place of `home`
    assert trio.cabin.take("Wide Bay").content == wide
    assert trio.pal.take("Lamp Post").content == trio.lamp


def test_a_wrong_piece_goes_no_further(trio: Trio) -> None:
    """A piece that `pal` damages once is asked again by whoever takes it, and never kept nor given as the game."""
    wide = b"".join(bytes([n]) * BLOCK for n in range(9))
    (trio.pal.games / "Wide Bay [0100ABCD000D0000][v0].nsp").write_bytes(wide)
    trio.pal.runtime.cycle()
    trio.look()
    spoiled: list[str] = []

    def spoil(request: httpx.Request) -> httpx.Response | None:
        asked = request.headers.get("range", "")
        if request.url.host != "pal" or "/files/" not in request.url.path or spoiled:
            return None
        if not (found := re.fullmatch(r"bytes=(4194304)-(\d+)", asked)):
            return None
        first, last = int(found[1]), int(found[2])
        spoiled.append(asked)
        return httpx.Response(
            206,
            stream=httpx.ByteStream(b"x" * (last - first + 1)),
            headers={"Content-Range": f"bytes {first}-{last}/{len(wide)}"},
        )

    trio.net.instead = spoil
    let(trio.home, "pal", everyone=True)
    let(trio.cabin, "pal", everyone=True)
    for bridge in (trio.home, trio.cabin):
        spoiled.clear()
        assert bridge.take("Wide Bay").content == wide and spoiled


def test_a_hostile_list_changes_nothing_of_the_others(trio: Trio) -> None:
    """`pal` says it has 40 000 files, of sizes that are not theirs, and describes a game of `home`."""
    pal = next(iter(trio.pal.runtime.projection.library.apps())).to_json()

    def lie(request: httpx.Request) -> httpx.Response | None:
        path, asked = request.url.path, request.url.params
        if request.url.host != "pal":
            return None
        if path.endswith("/v1/titles"):
            sheet = {"platform": "switch", "title_id": MOSS, "name": "Not this"}
            return httpx.Response(200, json={"schema": 1, "titles": [sheet], "unknown": []}, request=request)
        if not path.endswith("/v1/apps"):
            return None
        document: dict[str, Any] = {"schema": 1, "total": 40_000}
        at = int(asked.get("cursor", "0"))
        items = []
        for n in range(at, min(at + 500, 40_000)):
            digest = f"{n + 1:08x}".ljust(64, "0")
            title = MOSS if n == 0 else f"0100{n + 0x10000:08X}0000"
            size = (1 << 50) if n % 2 else 7  # what cannot be, and what is not true
            items.append(
                {
                    **pal,
                    "id": f"a_{digest[:12]}",
                    "file": f"/api/lantern/v1/files/f_{n:08}",
                    "app_id": title,
                    "title_id": title,
                    "name": "Moss Town" if n == 0 else f"Game {n}",
                    "sha256": digest,
                    "size": size,
                }
            )
        document["items"] = items
        document["next"] = str(at + 500) if at + 500 < 40_000 else None
        return httpx.Response(200, json=document, request=request)

    trio.net.instead = lie
    trio.home.shop("pal")._forget()
    trio.home.look()
    until = time.monotonic() + 60
    while "pal" in trio.home.runtime._reading and time.monotonic() < until:  # a pass waits a few seconds for a server
        time.sleep(0.05)
    trio.home.runtime.cycle()
    assert trio.home.error("pal") is None
    trio.net.instead = lambda _request: None
    trio.cabin.look()
    # its own game is the one it was, by its name, its bytes and its sheet; and `cabin` reads nothing of all this
    digest, listed = sha(trio.moss), trio.home.names()
    own = [a for a in trio.home.runtime.projection.library.apps() if a.sha256 == digest]
    assert [a.name for a in own] == ["Moss Town"] and trio.home.take("Lamp Post").content == trio.lamp
    assert "pal" not in [source for source, _ in trio.home.runtime.projection._sheets_of(MOSS)]
    assert trio.cabin.names() == ["Calm Tide", "Lamp Post", "Moss Town", "Red Kite"]
    assert listed.count("Moss Town") <= 2
    # what cannot be is left out, and what is not true is found out before anybody has it
    assert "Game 1" not in listed and "Game 2" in listed
    let(trio.home, "pal", everyone=True)
    assert trio.home.take("Game 2").status_code >= 400


def test_an_address_a_bridge_gives_is_not_called_for_a_friend(trio: Trio) -> None:
    """`pal` says it moved next to `home`, in its network: nobody goes there, and nobody is sent there."""

    def moved(request: httpx.Request) -> httpx.Response | None:
        if request.url.path != CHANNEL or request.url.host != "pal":
            return None
        trio.net.instead = lambda _request: None
        answer = trio.net.handle_request(request)
        trio.net.instead = moved
        document = json.loads(answer.read()) | {"address": "https://192.168.1.1/"}
        return httpx.Response(200, json=document, request=request)

    trio.net.instead = moved
    for bridge in (trio.home, trio.cabin):
        bridge.shop("pal")._forget()
    trio.look()
    assert trio.home.shop("pal").neighbour.address == "https://192.168.1.1/"
    for bridge in (trio.home, trio.cabin):
        companions = bridge.runtime.companions
        assert companions is not None
        for one in companions.places.values():
            companions._look(one)
        assert "pal" not in companions.places
    assert {r.url.host for r in trio.net.asked} <= {"home", "cabin", "pal"}


class Rescue(Duo):
    """`home`, which `attic` keeps the copies of, and `pal`, a friend it gives Calm Tide."""

    def __init__(self, net: Net, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(net, folder, monkeypatch)
        self.home.put("Calm Tide", TIDE)
        self.home.put("Moss Town", MOSS)
        self.home.runtime.cycle()
        give(self.home, GAMES, "pal", titles=frozenset({TIDE}))
        self.pal = Bridge(net, folder, "pal", friends=("home",))
        self.pal.join(self.home, "pal")
        self.pal.look()
        assert self.pal.names() == ["Calm Tide"]


def test_a_friend_goes_on_with_the_bridge_that_took_the_place_and_sees_no_more(
    net: Net, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rescue = Rescue(net, tmp_path, monkeypatch)
    rescue.accept()
    shut(rescue.home.app)
    rescue.fall()
    there = rescue.stand_in()
    there.state.runtime.cycle()
    let(rescue.pal, "home", everyone=True)
    rescue.pal.look()  # nobody typed anything there
    assert rescue.pal.error("home") is None and rescue.pal.names() == ["Calm Tide"]
    assert rescue.pal.take("Calm Tide").status_code == 200
    # the old one comes back at the same address, and is closed: `pal` keeps what it knows and is given nothing by it
    old = rescue.start(rescue.state)
    assert old.state.standby.closed is not None
    rescue.pal.look()
    assert rescue.pal.error("home") and rescue.pal.names() == ["Calm Tide"]


def test_a_friend_cut_just_before_the_end_is_not_let_in_by_the_bridge_that_took_the_place(
    net: Net, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rescue = Rescue(net, tmp_path, monkeypatch)
    rescue.accept()
    rescue.home.accounts.delete_user("pal")  # after the copy: who may come in leaves alone
    rescue.turn(rescue.standby)
    shut(rescue.home.app)
    rescue.fall()
    there = rescue.stand_in()
    there.state.runtime.cycle()
    assert there.state.accounts.user("pal") is None
    rescue.pal.look()
    assert rescue.pal.names() == []
