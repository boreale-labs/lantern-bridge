# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A console that has a pass takes its games from a mirror while the bridge is down, and only those it may read."""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import replace
from email.utils import parsedate_to_datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from lantern.client import LanternClient
from lantern.errors import NotFound
from lantern.http import Headers
from lantern.offline import KeptPermit
from lantern.server import ServerRequest
from lantern.server.library import Account
from lantern.server.offline import MirrorQuery
from lantern.signatures import DeviceKey
from lantern.uid import new_uid

from lantern_bridge import holding, passes
from lantern_bridge import mirroring as other_end
from lantern_bridge.config import ApiPlan, ConfigError, OfflinePlan, parse_text
from lantern_bridge.dated import Dated
from lantern_bridge.mirroring import BASE, BLOBS, CHUNKS, Mirroring
from lantern_bridge.mirrors import NO_LIST, Mirror, Mirrors
from lantern_bridge.network import Names
from lantern_bridge.shares import EVERYTHING
from neighbourhood import Net, net, sha
from test_mirrors import AT, Pair, listen, pair, until
from test_shares import give

__all__ = ["net", "pair"]


class Console:
    """A console of `home`, whose token is bound to its key as one that paired by itself."""

    def __init__(self, pair: Pair, name: str = "Handheld", user: str = "console") -> None:
        self.pair, self.key = pair, DeviceKey.generate()
        accounts = pair.home.accounts
        if accounts.user(user) is None:
            accounts.create_user(user, ["library"])
        self.device = accounts.add_token(f"token-{name}", user, name, ["library"], key=self.key.public)
        usual = pair.far.shop("home").stranger()
        self.client: LanternClient = LanternClient(
            "https://home/", token=f"token-{name}", key=self.key, platform="switch", transport=usual.transport
        )
        self.kept: KeptPermit | None = None

    def visit(self) -> KeptPermit:
        """What the console does when its app opens while the bridge answers."""
        self.client.handshake()
        self.kept = self.client.permit(None)
        assert self.kept is not None
        return self.kept

    def headers(self, data: bytes, uri: str, **how: Any) -> dict[str, str]:
        assert self.kept is not None
        return self.kept.headers(how.pop("key", self.key), sha(data), how.pop("method", "GET"), uri, "0" * 64, **how)

    def ask(self, data: bytes, *, path: str = BLOBS, proof_of: bytes | None = None, **how: Any) -> httpx.Response:
        """A request to the mirror on the pass alone."""
        target = path + sha(data)
        more = how.pop("headers", {})
        headers = self.headers(proof_of or data, how.pop("uri", AT + target), **how) | more
        answer: httpx.Response = self.pair.far.client.get(target, headers=headers)
        return answer


@pytest.fixture
def often(monkeypatch: pytest.MonkeyPatch) -> None:
    """A minute has gone at each request: the mirror asks what was withdrawn."""
    monkeypatch.setattr("lantern.offline.ASK_EVERY", 0.0)


@pytest.fixture
def console(pair: Pair) -> Console:
    """A console with a pass, and a mirror that holds Zoe, and not Ivo."""
    pair.home.take("Zoe")
    pair.accept()
    pair.full(pair.zoe)
    found = Console(pair)
    found.visit()
    return found


# -- the bridge is down ------------------------------------------------------------------------------------------------


def test_a_console_with_a_pass_takes_its_game_from_the_mirror_while_the_bridge_is_down(
    pair: Pair, console: Console
) -> None:
    assert console.kept is not None and console.kept.lists(sha(pair.zoe)) and console.kept.lists(sha(pair.ivo))
    assert console.kept.exp - console.kept.iat == 7 * 86400
    assert console.ask(pair.zoe).content == pair.zoe  # and this is how the bridge learns that it takes passes
    assert pair.mirror.takes_passes and pair.mirror.asked_at is not None
    assert [m.url for m in console.visit().mirrors] == [f"{AT}{BASE}"]
    pair.net.off.add("home")
    pair.turn()
    whole = console.ask(pair.zoe)
    assert (whole.status_code, whole.content) == (200, pair.zoe)
    assert whole.headers["cache-control"].startswith("private") and "vary" not in whole.headers
    part = console.ask(pair.zoe, headers={"Range": "bytes=1000-1999"})  # a download the outage cut goes on
    assert (part.status_code, part.content) == (206, pair.zoe[1000:2000])
    assert pair.mirroring.active == 0
    missing = console.ask(pair.ivo)
    assert missing.status_code == 404  # it may have it, and this mirror does not hold it


def test_the_digests_of_the_pieces_come_on_the_same_pass(
    pair: Pair, console: Console, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pair.mirroring.cache, "chunk_index", lambda _sha256: b'{"schema":1}')
    pair.net.off.add("home")
    monkeypatch.setattr("lantern.offline.ASK_EVERY", 1e9)
    assert console.ask(pair.zoe).status_code == 403  # this mirror never had a list yet: it serves nobody
    pair.net.off.clear()
    monkeypatch.setattr("lantern.offline.ASK_EVERY", 0.0)
    assert console.ask(pair.zoe, path=CHUNKS).content == b'{"schema":1}'
    assert console.ask(pair.ivo, path=CHUNKS).status_code == 404
    refused = pair.far.client.get(CHUNKS + sha(pair.zoe))
    assert refused.status_code == 403
    monkeypatch.setattr(pair.mirroring.cache, "chunk_index", lambda _sha256: None)
    assert console.ask(pair.zoe, path=CHUNKS).status_code == 404


def test_a_mirror_that_starts_again_without_its_bridge_goes_on_and_one_that_knows_nothing_does_not(
    pair: Pair, console: Console, tmp_path: Path
) -> None:
    assert console.ask(pair.zoe).status_code == 200
    pair.net.off.add("home")
    state = tmp_path / "far" / "state"
    kept = json.loads((state / holding.FILE).read_text("utf-8"))
    assert kept["schema"] == 1 and list(kept["servers"]) == [pair.home.lantern.uid]
    roles = pair.far.runtime.roles()

    def again() -> int:
        mirroring = Mirroring(state, pair.far.app.state.cache)
        mirroring.configure(roles)
        path = BLOBS + sha(pair.zoe)
        request = ServerRequest(
            "GET", path, headers=Headers(console.headers(pair.zoe, AT + path)), target=path, remote="198.51.100.7"
        )
        answer = mirroring.answer(request)
        return answer.status

    assert again() == 200
    (state / holding.FILE).write_text(json.dumps({**kept, "schema": 2}), "utf-8")
    assert again() == 403  # written by a newer bridge: read as absent, and never written over
    assert json.loads((state / holding.FILE).read_text("utf-8"))["schema"] == 2
    (state / holding.FILE).unlink()
    assert again() == 403


# -- what was withdrawn ------------------------------------------------------------------------------------------------


@pytest.mark.usefixtures("often")
def test_a_console_revoked_before_the_outage_has_nothing_and_one_revoked_during_it_until_the_bridge_is_back(
    pair: Pair, console: Console
) -> None:
    other = Console(pair, "Other")
    other.visit()
    assert console.ask(pair.zoe).status_code == other.ask(pair.zoe).status_code == 200
    pair.home.accounts.revoke(console.device.id)
    assert console.ask(pair.zoe).status_code == 403 and other.ask(pair.zoe).status_code == 200
    pair.net.off.add("home")
    assert console.ask(pair.zoe).status_code == 403  # what the mirror heard, it keeps
    pair.home.accounts.revoke(other.device.id)
    assert other.ask(pair.zoe).status_code == 200  # what the settings say: until its pass ends, or the bridge is back
    pair.net.off.clear()
    assert other.ask(pair.zoe).status_code == 403


def test_a_linked_bridge_gets_no_pass_and_a_mirror_still_hears_what_was_withdrawn(pair: Pair, console: Console) -> None:
    """What a linked bridge takes is counted here, and limited: a mirror would count nothing."""
    give(pair.home, EVERYTHING, "pals")
    give(pair.home, EVERYTHING, "mirrors")  # the mirror is a linked bridge too
    theirs = Console(pair, "Theirs", "pals")
    with pytest.raises(NotFound):
        theirs.client.permit(None)
    listen(pair)
    assert console.visit().files


@pytest.mark.usefixtures("often")
def test_an_account_that_is_frozen_and_a_file_that_left_open_nothing(pair: Pair, console: Console) -> None:
    pair.accept()
    child = Console(pair, "Small", "child")
    child.visit()
    assert child.ask(pair.zoe).status_code == console.ask(pair.zoe).status_code == 200
    pair.home.accounts.update_user("child", state="frozen")
    assert child.ask(pair.zoe).status_code == 403 and console.ask(pair.zoe).status_code == 200
    copies = dict(pair.origin.copies)
    next(pair.home.games.glob("Zoe*")).unlink()
    pair.home.look()
    pair.origin.copies = copies
    assert console.ask(pair.zoe).status_code == 403


@pytest.mark.usefixtures("often")
def test_without_passes_every_one_of_before_is_worth_nothing(pair: Pair, console: Console) -> None:
    assert console.ask(pair.zoe).status_code == 200
    pair.home.lantern.offline_settings.on = False
    assert console.ask(pair.zoe).status_code == 403
    assert not console.client.handshake().features["offline"]


@pytest.mark.usefixtures("often")
def test_a_mirror_that_is_paused_or_not_let_in_any_more_takes_no_pass(pair: Pair, console: Console) -> None:
    assert console.ask(pair.zoe).status_code == 200
    pair.mirrors.set(pair.mirror.device, "paused")
    console.client.handshake()
    assert console.client.permit(None) is None  # there is no other mirror: a pass would open nothing
    pair.turn()
    assert console.ask(pair.zoe).status_code == 403
    pair.mirrors.set(pair.mirror.device, "on")
    pair.turn()
    assert console.ask(pair.zoe).status_code == 200
    pair.home.accounts.revoke(pair.mirror.device)
    assert console.ask(pair.zoe).status_code == 403


# -- who shows it ------------------------------------------------------------------------------------------------------


def test_a_pass_opens_its_own_files_for_its_own_console_at_this_mirror_and_says_nothing_else(
    pair: Pair, console: Console, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert console.ask(pair.zoe).status_code == 200
    monkeypatch.setattr(other_end, "REFUSALS", (1000, 60.0))
    stranger = b"a game this server does not have"
    path = BLOBS + sha(pair.zoe)
    once = console.headers(pair.zoe, AT + path)
    assert pair.far.client.get(path, headers=once).status_code == 200
    said = [
        pair.far.client.get(path, headers=once),  # sent again
        console.ask(pair.zoe, proof_of=pair.ivo),  # the proof of another game
        console.ask(pair.zoe, key=DeviceKey.generate()),  # copied from another console
        console.ask(pair.zoe, uri="https://other" + path),  # made for another mirror, which passes it on
        console.ask(pair.zoe, method="HEAD"),
        console.ask(pair.zoe, headers={"Lantern-Permit": "nonsense"}),
        pair.far.client.get(BLOBS + sha(stranger), headers=once),
    ]
    assert [answer.status_code for answer in said] == [403] * len(said)
    assert len({answer.text for answer in said}) == 1  # not a word of what is held, nor of what was wrong
    assert all("www-authenticate" not in answer.headers for answer in said)


def test_a_console_whose_clock_is_wrong_is_told_the_time_and_does_not_wait(pair: Pair, console: Console) -> None:
    late = int(time.time()) - 3600
    for _ in range(other_end.REFUSALS[0] + 5):  # a club whose consoles all share one address
        refused = console.ask(pair.zoe, created=late)
        assert refused.status_code == 403
    told = parsedate_to_datetime(refused.headers["date"]).timestamp()
    assert abs(told - time.time()) < 5
    assert console.ask(pair.zoe, created=int(told)).status_code == 200


def test_a_mirror_whose_own_clock_is_late_goes_by_the_time_of_its_bridge(
    pair: Pair, console: Console, monkeypatch: pytest.MonkeyPatch
) -> None:
    pair.net.hosts["home"] = TestClient(Dated(pair.home.app), base_url="https://home")  # as `serve` runs it
    assert console.ask(pair.zoe).status_code == 200
    holder = pair.mirroring.holdings.holder("home")
    assert holder is not None
    monkeypatch.setattr(holder, "_clock", lambda: time.time() - 40 * 86400)
    answer = console.ask(pair.zoe)
    assert answer.status_code == 200
    assert abs(parsedate_to_datetime(answer.headers["date"]).timestamp() - time.time()) < 60


def test_nothing_is_taken_in_clear(pair: Pair, console: Console) -> None:
    role = pair.origin.role
    assert role is not None and pair.mirroring.holdings.holder("home") is not None
    pair.mirroring.configure([replace(role, url="http://192.168.1.2/")])
    assert pair.mirroring.holdings.holder("home") is None and console.ask(pair.zoe).status_code == 403
    assert holding.in_safety("https://a.example.org/") and holding.in_safety("http://127.0.0.1:8080/")
    assert not holding.in_safety("http://192.168.1.2/") and not holding.in_safety("ftp://127.0.0.1/")


def test_the_address_that_was_signed_is_the_one_of_the_settings(pair: Pair) -> None:
    post = holding.Post("u", b"k" * 32, "https://Games.example.org:443/mirror/api/mirror", None)
    assert post.uri(BLOBS + "ab", BASE) == "https://games.example.org/mirror/api/mirror/v1/blobs/sha256/ab"


# -- on the bridge -----------------------------------------------------------------------------------------------------


def test_a_bridge_that_forgot_what_it_signed_signs_with_another_key(tmp_path: Path) -> None:
    first = passes.signing_key(tmp_path)
    store = passes.open_offline(tmp_path)
    assert first is not None and store is not None
    store.close()
    assert passes.signing_key(tmp_path) == first
    (tmp_path / passes.FILE).unlink()
    assert passes.signing_key(tmp_path) != first


def test_a_file_of_a_newer_bridge_is_left_alone_and_no_pass_is_given(tmp_path: Path) -> None:
    with sqlite3.connect(tmp_path / passes.FILE) as db:
        db.execute("CREATE TABLE permits (id INTEGER)")
        db.execute("PRAGMA user_version = 99")
    db.close()
    before = (tmp_path / passes.FILE).read_bytes()
    assert passes.open_offline(tmp_path) is None and (tmp_path / passes.FILE).read_bytes() == before


def test_the_settings_of_the_passes() -> None:
    text = f'uid = "{new_uid()}"\n'
    config = parse_text(text)
    assert config.offline == OfflinePlan(7, False) and passes.settings_of(config.offline).lifetime == 604800
    config = parse_text(text + "[offline]\ndays = 30\npeers = true\nlater = 1\n")
    assert config.offline.table() == {"days": 30, "peers": True, "later": 1}
    off = passes.settings_of(OfflinePlan(0, True))
    assert not off.on and not off.peers
    for wrong in ("days = 31", "days = -1", "days = true", 'peers = "yes"'):
        with pytest.raises(ConfigError):
            parse_text(f"{text}[offline]\n{wrong}\n")


def _named(tmp_path: Path, address: str, **mirrors: dict[str, Any]) -> list[str]:
    found = Mirrors(tmp_path)
    found.device = lambda _id: SimpleNamespace(suspended=False)  # type: ignore[assignment,return-value]
    names = Names({"192.168.1.0/24": "Home", "10.1.0.0/16": "Club"})
    found.runtime = SimpleNamespace(network=SimpleNamespace(names=names))  # type: ignore[assignment]
    now = time.monotonic()
    for name, how in mirrors.items():
        usual = {"state": "on", "listens": True, "heard": now, "asked": now, "reached": True}
        found._found[name] = Mirror(name, **{"url": f"https://{name}.example.org/api/mirror", **usual, **how})
    account = Account(name="ada", scopes=frozenset({"library"}), device="d1")
    return [urlhost(m.url) for m in found.takers(MirrorQuery("switch", address, account))]


def urlhost(url: str) -> str:
    return url.split("/")[2].split(".", maxsplit=1)[0]


def test_a_pass_names_the_near_mirrors_first_and_only_those_that_take_it(tmp_path: Path) -> None:
    old = time.monotonic() - NO_LIST - 1
    named = _named(
        tmp_path,
        "192.168.1.20",
        far={"address": "203.0.113.9"},
        ill={"address": "192.168.1.8", "reached": False},
        near={"address": "192.168.1.9"},
        clear={"url": "http://192.168.1.7/api/mirror", "address": "192.168.1.7"},
        old={"listens": False},
        silent={"asked": old},
        wrong={"wrong": True},
        paused={"state": "paused"},
        moved={"moved": "https://elsewhere.example.org/api/mirror"},
    )
    assert named == ["near", "far", "ill"]


def test_a_network_that_has_its_own_mirror_is_told_of_that_one_alone(tmp_path: Path) -> None:
    placed = {"club": {"places": ("Club",)}, "far": {}}
    assert _named(tmp_path, "10.1.2.3", **placed) == ["club"]
    assert set(_named(tmp_path, "203.0.113.9", **placed)) == {"club", "far"}
    assert _named(tmp_path, "10.1.2.3", club={"places": ("Club",), "listens": False}, far={}) == []


def test_a_thousand_consoles_are_spread_and_each_is_told_of_eight_at_most(tmp_path: Path) -> None:
    many: dict[str, dict[str, Any]] = {f"m{n}": {} for n in range(20)}
    first = [_named(tmp_path, f"203.0.113.{n}", **many) for n in range(100)]
    assert all(len(named) == 8 for named in first) and len({named[0] for named in first}) > 10


def test_what_no_mirror_has_is_counted(pair: Pair) -> None:
    before = pair.mirrors.coverage()
    assert before is not None and (before.games, len(before.alone)) == (2, 2)
    pair.home.take("Zoe")
    pair.accept()
    pair.full(pair.zoe)
    pair.mirrors._counted = None
    found = pair.mirrors.coverage()
    assert found is not None and found.alone == {"0100000000020000"} and found.size == len(pair.ivo)
    assert (found.files, found.packed) == (2, 0)
    until(lambda: pair.mirrors.coverage() is found)


def test_the_api_says_who_takes_the_passes_and_what_no_mirror_has(
    net: Net, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pair = Pair(net, tmp_path, monkeypatch, api=ApiPlan(True, False, ()))
    pair.home.take("Zoe")
    pair.accept()
    pair.full(pair.zoe)
    listen(pair)
    secret = pair.home.accounts.tokens.create("Desk", ("status.read", "library.read"), made_by="boss")[0]
    api, who = "/api/bridge/v1", {"Authorization": f"Bearer {secret}"}
    said = pair.home.client.get(f"{api}/mirrors", headers=who).json()
    left = pair.home.client.get(f"{api}/library/titles?state=unmirrored", headers=who).json()
    assert said["items"][0]["passes"] is True and said["items"][0]["withdrawn_asked"]
    assert said["library"] == {"games": 2, "alone": 1, "size": len(pair.ivo), "files": 2, "compressed": 0}
    assert [t["name"] for t in left["items"]] == ["Ivo"]
