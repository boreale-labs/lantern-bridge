# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Which mirror a console is sent to: by what is left of each line, by the network somebody gave a mirror, and never to
one that fails; and what is said when one stops serving."""

from __future__ import annotations

import json
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from lantern.server.library import Account
from lantern.server.sources import SourceQuery

from lantern_bridge import health, metrics
from lantern_bridge import service_status as status
from lantern_bridge.admin import attention, words
from lantern_bridge.admin.i18n import FR
from lantern_bridge.api import BASE
from lantern_bridge.hook_events import MIRROR_CODES
from lantern_bridge.mirroring import mark
from lantern_bridge.mirrors import LOOK, PACE, SENT_THERE, STARTS, SURE, WHY, Mirror, Mirrors, read_said
from lantern_bridge.network import Names
from neighbourhood import net, sha
from test_api_reading import _bearer, _client, _shelf
from test_mirror_pages import Desk, desk
from test_mirrors import Pair, pair

__all__ = ["desk", "net", "pair"]
MB = 1_000_000
DATA = "a" * 64
WRITES = {("POST", f"/mirrors/x/{deed}"): ("mirrors.run", None) for deed in ("pause", "resume", "copy-again")}


class Park:
    """Mirrors that all hold one file, without a bridge around them."""

    def __init__(self, folder: Path, **networks: str) -> None:
        self.mirrors = Mirrors(folder)
        self.mirrors.device = lambda _ident: SimpleNamespace(suspended=False)  # type: ignore[assignment,return-value]
        self.usual: dict[str, float] = {}
        network = SimpleNamespace(names=Names({wide: name for name, wide in networks.items()}), usual=self._usual)
        self.mirrors.runtime = SimpleNamespace(network=network, history=None)  # type: ignore[assignment]

    def _usual(self, key: str) -> Any:
        rate = self.usual.get(key)
        return SimpleNamespace(rate=rate) if rate else None

    def add(self, name: str, address: str = "203.0.113.9", **how: Any) -> Mirror:
        one = Mirror(name, name, state="on", url=f"https://{name}/api/mirror", address=address, load="low")
        one.held, one.reached, one.proved, one.heard = frozenset({DATA}), True, True, time.monotonic()
        for key, value in how.items():
            setattr(one, key, value)
        self.mirrors._found[name] = one
        return one

    def ask(self, console: str = "one", address: str = "198.51.100.7") -> list[tuple[str, str]]:
        """The names of the mirrors given to a console, in order, with their load."""
        found = self.mirrors.sources(SourceQuery(DATA, 5, "switch", address, Account(device=console)))
        return [(s.url.split("/")[2], str(s.load)) for s in found]

    def first(self, consoles: int, address: str = "198.51.100.7") -> Counter[str]:
        return Counter(self.ask(f"console {n}", address)[0][0] for n in range(consoles))


# -- by what is left of each line -----------------------------------------------------------------------------------


def test_each_gets_consoles_by_what_its_line_has_left(tmp_path: Path) -> None:
    park = Park(tmp_path)
    park.add("wide", capacity=100_000 * MB, rate=0)
    park.add("thin", capacity=100_000 * MB, rate=75_000 * MB)  # as good a line, three quarters taken
    got = park.first(1000)
    assert 720 <= got["wide"] <= 880 and got["wide"] + got["thin"] == 1000


def test_a_burst_does_not_all_go_to_the_mirror_that_was_free_a_minute_ago(tmp_path: Path) -> None:
    park = Park(tmp_path)
    wide, thin = park.add("wide", capacity=2500 * MB, rate=0), park.add("thin", capacity=125 * MB, rate=0)
    got = park.first(200)  # nobody of these is in what the mirrors said
    assert thin.booked <= 125 * MB + PACE and got["thin"] <= 13
    assert wide.booked == pytest.approx(got["wide"] * PACE)
    # both full: they go on being named, last, and say so; the bridge serves the console if none takes it
    park.first(600)
    assert [load for _, load in park.ask("late")] == ["high", "high"]
    # the consoles that began long enough ago are in what it says now
    for one in (wide, thin):
        one.named = {who: (at - STARTS - 1, pace) for who, (at, pace) in one.named.items()}
        one.rate = 0
        one.count()
        assert one.booked == 0 and one.taking > 0
        one.named = {who: (at - SENT_THERE, pace) for who, (at, pace) in one.named.items()}
        one.count()
        assert one.taking == 0


def test_a_console_that_is_served_stays_where_it_is(tmp_path: Path) -> None:
    park = Park(tmp_path)
    one = park.add("only", capacity=20 * MB, rate=0)
    assert park.ask("a") == [("only", "low")] and park.ask("b") == [("only", "low")]
    assert one.full("198.51.100.7 c") and not one.full("198.51.100.7 a")
    assert park.ask("a") == [("only", "low")] and len(one.named) == 2 and one.booked == 2 * PACE
    assert park.ask("c") == [("only", "high")]


def test_a_console_counts_for_its_usual_speed(tmp_path: Path) -> None:
    park = Park(tmp_path)
    one = park.add("only", capacity=100 * MB, rate=0)
    park.usual["device:quick"] = 60 * MB
    park.ask("quick")
    park.ask("new")
    assert one.booked == 60 * MB + PACE


def test_a_mirror_next_door_is_left_only_when_it_can_take_no_more(tmp_path: Path) -> None:
    park = Park(tmp_path, club="198.51.100.0/24")
    near = park.add("near", "198.51.100.200", capacity=30 * MB, rate=0)
    park.add("far", "203.0.113.9", capacity=1000 * MB, rate=0)
    assert park.first(3) == {"near": 3}
    near.rate, near.booked = 30 * MB, 0
    assert [name for name, _ in park.ask("another")] == ["far", "near"]


def test_a_mirror_that_says_nothing_of_its_line_is_shared_by_its_load(tmp_path: Path) -> None:
    park = Park(tmp_path)
    park.add("calm")
    park.add("busy", load="medium")
    got = park.first(600)
    assert 340 <= got["calm"] <= 470
    said = {"schema": 1, "url": "https://far.example.org", "capacity": 5, "rate": 0}
    one = read_said(said)
    assert one is not None and (one.capacity, one.rate) == (5, 0)
    older = read_said({"schema": 1, "url": "https://far.example.org"})  # a mirror of the version before
    assert older is not None and (older.capacity, older.rate) == (0, None)


def test_what_somebody_typed_of_a_line_wins(tmp_path: Path) -> None:
    park = Park(tmp_path)
    one = park.add("one", capacity=1000 * MB, rate=0)
    assert park.mirrors.plan("one", (), 100) is one and one.most == 12_500_000
    assert park.mirrors.plan("one", (), 0) is one and one.most == 1000 * MB
    assert park.mirrors.plan("nobody", (), 0) is None


# -- a mirror for a network ----------------------------------------------------------------------------------------


def test_a_network_takes_its_games_at_its_mirror_and_nowhere_else(tmp_path: Path) -> None:
    park = Park(tmp_path, Club="198.51.100.0/24", Home="192.168.1.0/24")
    depot = park.add("depot", places=("Club", "Home"), capacity=1000 * MB, rate=0)
    park.add("near", "198.51.100.200", capacity=9000 * MB, rate=0)
    assert park.ask() == [("depot", "low")]
    assert park.ask(address="192.168.1.20") == [("depot", "low")]  # though it is far, and the console at home
    assert [name for name, _ in park.ask(address="192.0.2.1")] in (["near", "depot"], ["depot", "near"])
    for key, value in (("reached", False), ("wrong", True), ("heard", time.monotonic() - 999), ("held", frozenset())):
        was = getattr(depot, key)
        setattr(depot, key, value)
        assert park.ask() == [], key  # the bridge itself, not another mirror
        setattr(depot, key, was)
    depot.state = "paused"
    assert park.ask() == [("near", "low")]  # taken away by somebody: the network has the others again


def test_the_networks_of_a_mirror_follow_their_new_names(tmp_path: Path) -> None:
    park = Park(tmp_path)
    one: Any = park.add("depot", places=("Club", "Home"))
    before = {"198.51.100.0/24": "Club", "192.168.1.0/24": "Home"}
    park.mirrors.rename(before, {"198.51.100.0/24": "Town hall", "192.168.1.0/24": "Home"})
    assert one.places == ("Home", "Town hall")
    assert json.loads(park.mirrors.path.read_text())["mirrors"][0]["places"] == ["Home", "Town hall"]
    park.mirrors.rename({"198.51.100.0/24": "Town hall", "192.168.1.0/24": "Home"}, {"192.168.1.0/24": "Home"})
    assert one.places == ("Home",)


def test_what_was_decided_and_seen_is_there_after_a_restart(tmp_path: Path) -> None:
    park = Park(tmp_path)
    one = park.add("depot", places=("Club",), mbps=300, wrong=True, down="wrong", since=5.0)
    park.mirrors._save()
    again = Mirrors(tmp_path)._found["depot"]
    assert (again.places, again.mbps, again.wrong, again.down, again.since) == (("Club",), 300, True, "wrong", 5.0)
    assert again.standing == "wrong" == again.ill and one.row() == again.row()
    document = json.loads(park.mirrors.path.read_text())
    document["mirrors"][0] |= {"places": "Club", "mbps": True, "wrong": 1, "down": "later", "since": "x"}
    park.mirrors.path.write_text(json.dumps(document))
    odd = Mirrors(tmp_path)._found["depot"]
    assert (odd.places, odd.mbps, odd.wrong, odd.down, odd.since) == ((), 0, False, "", None)


# -- whether it works ------------------------------------------------------------------------------------------------


@pytest.fixture
def ready(pair: Pair) -> Pair:
    pair.home.take("Zoe")
    pair.accept()
    pair.full(pair.zoe)
    return pair


def _events(pair: Pair) -> list[tuple[str, str | None]]:
    kinds = ("mirror_down", "mirror_up")
    return [(e.kind, e.detail) for e in reversed(pair.home.runtime.history.events()) if e.kind in kinds]


def test_a_mirror_in_trouble_is_told_of_once_and_so_is_its_return(ready: Pair, desk: Desk) -> None:
    mirrors, runtime = ready.mirrors, ready.home.runtime
    one: Any = ready.mirror
    mirrors.tell()
    assert _events(ready) == [] and health.WARN not in [c.status for c in health.run(runtime) if "mirror" in c.name]
    ready.net.off.add("far")
    mirrors.probe(one)
    mirrors.tell()
    assert _events(ready) == [] and mirrors._wait(one) == SURE  # not at the first failure
    for _ in range(2):
        mirrors.probe(one)
    mirrors.tell()
    mirrors.tell()
    assert _events(ready) == [("mirror_down", WHY["unreached"])] and one.since is not None
    (check,) = [c for c in health.run(runtime) if c.name.startswith("mirror:")]
    assert (check.status, check.code) == (health.WARN, "unreached")
    item = attention._mirror(runtime, one.device, "warn", "unreached")
    assert item is not None and item.private and item.href == "/admin/mirrors" and one.name in desk.page("/admin/")
    (service,) = [s for s in status.services(runtime) if s.key.startswith("mirror:")]
    assert (service.state, service.name) == ("part", "Mirror")
    page = desk.page("/admin/status").split('id="troubles-title"', 1)[1].split("</section>", 1)[0]
    for said in (f"The mirror {one.name} cannot be reached", "Check that the machine of the mirror", "Mirror down"):
        assert said in page, said
    one.heard -= 3600
    mirrors.tell()  # another trouble of the same outage
    assert len(_events(ready)) == 1 and one.down == "silent"
    ready.net.off.clear()
    ready.turn()
    for _ in range(3):
        assert one.ill
        mirrors.probe(one)
    mirrors.tell()
    assert [kind for kind, _ in _events(ready)] == ["mirror_down", "mirror_up"]
    assert not one.ill and one.since is None and mirrors._wait(one) == LOOK


def test_a_mirror_somebody_paused_neither_fails_nor_comes_back(ready: Pair) -> None:
    ready.net.off.add("far")
    for _ in range(3):
        ready.mirrors.probe(ready.mirror)
    ready.mirrors.tell()
    ready.mirrors.set(ready.mirror.device, "paused")
    ready.mirrors.tell()
    runtime = ready.home.runtime
    assert [kind for kind, _ in _events(ready)] == ["mirror_down"] and not ready.mirror.down
    assert not [c for c in health.run(runtime) if c.name.startswith("mirror:")]
    assert [s.state for s in status.services(runtime) if s.key.startswith("mirror:")] == ["off"]


def _spoil(pair: Pair) -> None:
    path = pair.far.app.state.cache.path(sha(pair.zoe))
    path.write_bytes(bytes(len(pair.zoe)))


def test_a_mirror_that_gives_something_else_is_left_out_until_it_copied_all_again(ready: Pair, desk: Desk) -> None:
    mirrors = ready.mirrors
    one: Any = ready.mirror
    _spoil(ready)
    assert not mirrors.probe(one) and one.wrong
    mirrors.tell()
    assert _events(ready) == [("mirror_down", WHY["wrong"])] and "sources" not in ready.grant(ready.zoe)
    assert "left out" in desk.page() and "Look at the disk of its machine" in desk.page("/admin/status")
    mirrors.look()
    assert mirrors.all()[0].wrong  # it does not come back by itself
    assert desk.send(f"/mirrors/{one.device}/again").headers["location"].endswith("m=mirror_again")
    assert one.emptying and "It erases its copies" in desk.page()
    ready.turn()
    assert ready.mirroring.held(ready.origin) == [] and one.wrong
    ready.turn()  # it says it has none left: it is given the list again
    assert not one.emptying and not one.wrong and one.reached is None
    ready.turn()
    ready.full(ready.zoe)
    mirrors.tell()
    assert [kind for kind, _ in _events(ready)] == ["mirror_down", "mirror_up"] and "sources" in ready.grant(ready.zoe)
    assert one.known == mark([sha(ready.zoe)])


def test_a_file_that_is_damaged_here_is_no_fault_of_the_mirror(ready: Pair) -> None:
    (game,) = ready.home.games.glob("Zoe*")
    game.write_bytes(bytes(len(ready.zoe)))
    assert ready.mirrors.probe(ready.mirror) and not ready.mirror.wrong


def test_a_mirror_that_is_busy_is_there(ready: Pair, monkeypatch: pytest.MonkeyPatch) -> None:
    usual = ready.net.handle_request

    def busy(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, request=request) if "/blobs/" in request.url.path else usual(request)

    monkeypatch.setattr(ready.net, "handle_request", busy)
    for _ in range(4):
        assert ready.mirrors.probe(ready.mirror)
    assert not ready.mirror.wrong and not ready.mirror.misses


def test_a_mirror_says_its_rate_and_its_line(ready: Pair) -> None:
    far = ready.mirroring
    far._rate = time.monotonic(), far.sent(), 0.0  # looked at just now: what it sends is not counted again
    ready.turn()
    assert ready.mirror.rate == 0 and ready.mirror.capacity == far.line()
    far._rate = time.monotonic() - 10, far.sent() - 10 * MB, 0.0  # ten seconds ago, and 10 MB sent since
    ready.turn()
    assert ready.mirror.rate == pytest.approx(MB, rel=0.1)
    assert "mirrors_serving 1" in metrics.render(ready.home.runtime)


def test_every_reason_is_said_in_the_journal_and_has_a_code() -> None:
    assert set(MIRROR_CODES.values()) == set(WHY)
    for text in WHY.values():
        assert text in words._SAID and FR.get(text, text) != text


# -- the page and the API ----------------------------------------------------------------------------------------------


def test_its_line_and_its_networks_are_said_on_the_page(ready: Pair, desk: Desk) -> None:
    runtime, one = ready.home.runtime, ready.mirror
    assert "give that network a name first" in desk.page()
    runtime.config.networks.update({"198.51.100.0/24": "Club", "192.0.2.0/24": "Town"})
    path = f"/mirrors/{one.device}/plan"
    assert desk.send(path, mbps="nonsense").status_code == 400 and desk.send(path, mbps="9" * 9).status_code == 400
    assert desk.send("/mirrors/nobody/plan", mbps="5").status_code == 409
    done = desk.send(path, mbps="250", **{"place-0": "Club", "place-1": "Nowhere"})
    assert done.headers["location"].endswith("m=mirror_planned")
    assert (one.places, one.mbps) == (("Club",), 250)
    page = desk.page()
    assert 'value="250"' in page and "<strong>Club</strong>" in page and 'value="Club" checked' in page
    assert "sends 0 B/s of 31" in page or "Its line sends" in page
    assert desk.send(path, mbps="").status_code == 303 and one.places == () and one.mbps == 0
    assert "Mirror changed" in desk.page("/admin/activity")


def test_the_api_says_how_they_do_and_never_where_they_are(tmp_path: Path) -> None:
    app = _shelf(tmp_path)
    mirrors: Mirrors = app.state.mirrors
    mirrors.device = lambda _ident: SimpleNamespace(suspended=False)  # type: ignore[assignment,return-value]
    one: Any = Mirror("d_1", "Depot", "zoe", "on", "https://far.example.org/api/mirror")
    mirrors._found["d_1"] = one
    one.held, one.reached, one.heard, one.at = frozenset({DATA}), True, time.monotonic(), time.time()
    one.address, one.capacity, one.rate = "203.0.113.9", 125 * MB, 5
    web, see, run = _client(app), _bearer(app, "status.read"), _bearer(app, "mirrors.run")
    base = f"{BASE}/mirrors"
    said = web.get(base, headers=see)
    assert said.status_code == 200 and "far.example" not in said.text and "203.0" not in said.text
    (line,) = said.json()["items"]
    assert (line["id"], line["name"], line["state"], line["line"]) == ("d_1", "Depot", "on", 125 * MB)
    assert web.get(base, headers=run).status_code == 403 and web.get(f"{base}/nobody", headers=see).status_code == 404
    at = f"{base}/d_1"
    assert web.get(at, headers=see).json()["networks"] == [] and web.post(f"{at}/pause", headers=see).status_code == 403
    assert web.post(f"{at}/pause", headers=run).json()["state"] == "paused" and one.state == "paused"
    assert web.post(f"{at}/resume", headers=run).json()["state"] == "on"
    assert web.post(f"{at}/copy-again", headers=run).json()["state"] == "starting" and one.emptying
    one.moved = "https://elsewhere/api/mirror"
    assert web.get(at, headers=see).json()["state"] == "moved"
    assert web.post(f"{at}/resume", headers=run).json()["code"] == "not_accepted"  # a person looks at the address
    one.state, one.moved = "refused", ""
    assert web.post(f"{at}/resume", headers=run).status_code == 409 and one.state == "refused"
