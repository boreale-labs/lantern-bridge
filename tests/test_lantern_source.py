# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A bridge that reads another Lantern server: let in, reading what it may, and nothing that goes round."""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from lantern.models import RatingCap

from lantern_bridge import complete
from lantern_bridge.config import Config, ConfigError, LanternSource, load, save
from lantern_bridge.neighbours import FILE, REFUSED, Link, Links
from lantern_bridge.sealing import Sealer
from lantern_bridge.sources import lantern as reading
from lantern_bridge.sources.lantern import CHANNEL, VIA, LanternShop, Neighbour, read_neighbour
from lantern_bridge.sources.sheets import Sheet
from lantern_bridge.sources.tinfoil import Later, Unlinked, UpstreamError
from neighbourhood import Bridge, Net, ended, net, sha

__all__ = ["net"]

TIDE, MOSS, LAMP = "0100CCCC00000000", "0100ABCD00010000", "0100ABCD00030000"
Two = tuple[Bridge, Bridge]


@pytest.fixture
def two(net: Net, tmp_path: Path) -> Two:
    """The bridge `near`, which reads `far` and was let in there; `far` has a game."""
    far, near = Bridge(net, tmp_path, "far"), Bridge(net, tmp_path, "near", ("far",))
    far.put("Calm Tide", TIDE)
    far.runtime.cycle()
    near.join(far)
    near.look()
    assert near.runtime.cache is not None
    near.runtime.cache.tend()  # how much room there is
    return near, far


def _files(net: Net, host: str = "far") -> list[str]:
    return [p for p in net.paths(host) if "/files/" in p]


# -- being let in ---------------------------------------------------------------------------------------


def test_a_source_nobody_connected_gives_nothing_and_says_so(net: Net, tmp_path: Path) -> None:
    Bridge(net, tmp_path, "far").put("Calm Tide", TIDE)
    near = Bridge(net, tmp_path, "near", ("far",))
    near.look()
    assert near.names() == [] and near.error("far") == reading.NOT_LINKED
    assert net.asked == []  # nobody is asked anything without a token
    assert not [e for e in near.runtime.history.events() if e.kind == "source_down"]


def test_the_bridge_is_let_in_by_a_code_approved_over_there(net: Net, tmp_path: Path) -> None:
    far, near = Bridge(net, tmp_path, "far"), Bridge(net, tmp_path, "near", ("far",))
    far.put("Calm Tide", TIDE)
    far.runtime.cycle()
    far.accounts.create_user("neighbour", ("library",))
    shop = near.runtime.open_shop(near.runtime.config.sources[1])  # type: ignore[arg-type]
    assert isinstance(shop, LanternShop)
    attempt = near.links.begin("far", shop, "Bridge near")
    until = time.monotonic() + 10
    while attempt.state == "asking" and time.monotonic() < until:
        time.sleep(0.01)
    assert attempt.state == "waiting" and attempt.code
    asked = far.lantern.desk.by_code(attempt.code)
    assert (asked.device == "Bridge near" and asked.scopes == ("library",)) or list(asked.scopes) == ["library"]
    far.lantern.desk.approve(asked, "neighbour")
    ended(attempt)
    near.look()
    assert near.names() == ["Calm Tide"]


def test_a_code_that_is_refused_says_so_and_leaves_nothing(net: Net, tmp_path: Path) -> None:
    far, near = Bridge(net, tmp_path, "far"), Bridge(net, tmp_path, "near", ("far",))
    shop = near.runtime.open_shop(near.runtime.config.sources[1])  # type: ignore[arg-type]
    assert isinstance(shop, LanternShop)
    attempt = near.links.begin("far", shop, "Bridge near")
    while attempt.state == "asking":
        time.sleep(0.01)
    far.lantern.desk.refuse(far.lantern.desk.by_code(attempt.code))
    assert ended(attempt, "failed").error == REFUSED
    assert near.links.get("far") is None and not (near.folder / "state" / FILE).exists()


def test_a_bridge_does_not_read_itself(net: Net, tmp_path: Path) -> None:
    near = Bridge(net, tmp_path, "near", ("near",))
    shop = near.runtime.open_shop(near.runtime.config.sources[1])  # type: ignore[arg-type]
    assert isinstance(shop, LanternShop)
    attempt = near.links.begin("near", shop, "Bridge near", near.invite())
    assert ended(attempt, "failed").error == reading.ITSELF


def test_the_token_is_sealed_and_only_opens_for_its_source(two: Two) -> None:
    near, _ = two
    state = near.folder / "state"
    link = near.links.get("far")
    assert link is not None and link.key is not None
    written = (state / FILE).read_text("utf-8")
    assert link.token not in written and link.key not in written
    assert link.token not in repr(link) and link.key not in repr(link)
    document = json.loads(written)
    assert document["schema"] == 1 and document["links"][0]["uid"] == two[1].runtime.config.uid
    again = Links(state, Sealer(state)).get("far")
    assert again == link
    document["links"][0]["source"] = "elsewhere"
    (state / FILE).write_text(json.dumps(document), "utf-8")
    assert Links(state, Sealer(state)).get("elsewhere") is None


def test_the_file_of_the_links_keeps_what_it_does_not_know(tmp_path: Path) -> None:
    links = Links(tmp_path, Sealer(tmp_path))
    links.keep(Link("far", "https://far/", "uid", "Far", "token", None))
    document = json.loads((tmp_path / FILE).read_text("utf-8"))
    document["later"] = 1
    document["links"][0]["later"] = 2
    (tmp_path / FILE).write_text(json.dumps(document), "utf-8")
    links = Links(tmp_path, Sealer(tmp_path))
    assert links.get("far") is not None
    links.keep(Link("far", "https://far/", "uid", "Farther", "token", None))
    kept = json.loads((tmp_path / FILE).read_text("utf-8"))
    assert kept["later"] == 1 and kept["links"][0]["later"] == 2 and kept["links"][0]["name"] == "Farther"


@pytest.mark.parametrize("text", ['{"schema": 2, "links": []}', "not json", '{"links": []}'])
def test_a_file_of_links_that_cannot_be_read_is_never_written_over(tmp_path: Path, text: str) -> None:
    (tmp_path / FILE).write_text(text, "utf-8")
    links = Links(tmp_path, Sealer(tmp_path))
    assert links.locked and links.get("far") is None
    with pytest.raises(OSError):
        links.keep(Link("far", "https://far/", "uid", "Far", "token", None))
    assert (tmp_path / FILE).read_text("utf-8") == text


def test_the_settings_hold_the_address_and_nothing_else(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    save(path, Config(uid="0c9c2a8e-5d3a-4c7e-8b0a-6f1d2e3c4b5a", sources=[LanternSource("far", "https://far/")]))
    assert load(path).sources == [LanternSource("far", "https://far/")]
    text = path.read_text("utf-8")
    path.write_text(text.replace("https://far/", "http://far.test/"), "utf-8")
    with pytest.raises(ConfigError, match="https"):
        load(path)
    path.write_text(text.replace('url = "https://far/"', 'url = "https://far/", token_env = "T"'), "utf-8")
    with pytest.raises(ConfigError, match="code"):
        load(path)


# -- the library ----------------------------------------------------------------------------------------


def test_the_games_are_listed_without_being_read(two: Two, net: Net) -> None:
    near, far = two
    assert near.names() == ["Calm Tide"] and near.error("far") is None
    assert _files(net) == []
    mine, theirs = near.runtime.projection.library.apps()[0], far.runtime.projection.library.apps()[0]
    assert (mine.sha256, mine.app_id, mine.size) == (theirs.sha256, theirs.app_id, theirs.size)


def test_a_console_downloads_through_the_cache(two: Two, net: Net) -> None:
    near, _ = two
    data = (two[1].games / f"Calm Tide [{TIDE}][v0].nsp").read_bytes()
    assert near.take("Calm Tide").content == data
    assert near.take("Calm Tide", first=1000).content == data[1000:]
    asked = [r for r in net.asked if "/files/" in r.url.path]
    assert asked and all(r.headers[VIA] == near.runtime.config.uid and "signature" in r.headers for r in asked)


def test_only_what_changed_is_asked(two: Two, net: Net) -> None:
    near, far = two
    far.put("Dune Moss", MOSS)
    far.runtime.cycle()
    net.asked.clear()
    near.look()
    assert near.names() == ["Calm Tide", "Dune Moss"]
    assert not [p for p in net.paths() if p.endswith("/v1/apps")]
    (far.games / f"Calm Tide [{TIDE}][v0].nsp").unlink()
    far.runtime.cycle()
    near.look()
    assert near.names() == ["Dune Moss"]
    net.asked.clear()
    near.look()
    assert CHANNEL not in net.paths()  # nothing changed: the other bridge is asked no more than that


@pytest.mark.parametrize("status", [400, 410])
def test_a_mark_the_server_does_not_know_any_more_is_asked_again(two: Two, net: Net, status: int) -> None:
    """A bridge that started again, or whose place another one took, never gave the mark: it says so with a 400."""
    near, far = two
    far.put("Dune Moss", MOSS)
    far.runtime.cycle()
    code = {400: "bad_request", 410: "gone"}[status]
    net.instead = lambda request: (
        httpx.Response(status, json={"schema": 1, "status": status, "code": code}, request=request)
        if "since=" in str(request.url)
        else None
    )
    near.look()
    assert near.error("far") is None and near.names() == ["Calm Tide", "Dune Moss"]


def test_the_sheet_of_the_other_bridge_only_fills_what_is_missing(two: Two) -> None:
    near, far = two
    far.runtime.projection.sheets["folder"] = {
        TIDE: Sheet(TIDE, name="Calm Tide Deluxe", summary="Sail home.", publisher="Quiet Pier", players=(1, 4))
    }
    far.runtime.cycle()
    near.look()
    sheet = near.runtime.projection.title(TIDE)
    assert sheet is not None and (sheet.summary, sheet.publisher) == ("Sail home.", "Quiet Pier")
    near.runtime.projection.sheets["folder"] = {TIDE: Sheet(TIDE, summary="Ours.")}
    near.runtime.cycle()
    sheet = near.runtime.projection.title(TIDE)
    assert sheet is not None and (sheet.summary, sheet.publisher) == ("Ours.", "Quiet Pier")


def test_a_library_survives_a_restart_without_the_other_bridge(two: Two, net: Net, tmp_path: Path) -> None:
    near, _ = two
    near.runtime.stop()
    net.off.add("far")
    again = Bridge.__new__(Bridge)
    again.__dict__.update(near.__dict__)
    from lantern_bridge.app import make_app

    again.app = make_app(near.runtime.config, near.folder / "state", run=False)
    again.runtime.cycle()
    assert again.names() == ["Calm Tide"]
    assert again.links.get("far") is not None


def test_a_file_asked_to_be_checked_again_is_read_whole(two: Two, net: Net) -> None:
    near, _ = two
    row = near.runtime.index.rows("far")[0]
    near.runtime.rehash([("far", row.path)])
    near.look()
    assert near.runtime.index.pending(10, ("far",))
    assert near.runtime.hash_remote("far") and _files(net)
    near.runtime.cycle()
    assert near.names() == ["Calm Tide"]


# -- its rights -----------------------------------------------------------------------------------------


def test_an_access_that_is_taken_back_empties_the_library_at_once(two: Two) -> None:
    near, far = two
    for device in far.accounts.devices():
        far.accounts.revoke(device.id)
    near.look()
    assert near.names() == [] and near.error("far") == reading.NO_LONGER
    assert [e for e in near.runtime.history.events() if e.kind == "source_down"]


def test_a_suspended_account_gives_nothing_until_it_is_back(two: Two) -> None:
    near, far = two
    far.accounts.update_user("neighbour", state="frozen")
    near.look()
    assert near.names() == [] and near.error("far") == reading.FROZEN
    far.accounts.update_user("neighbour", state="active")
    near.look()
    assert near.names() == ["Calm Tide"]


def test_what_an_age_limit_hides_over_there_never_comes(two: Two) -> None:
    near, far = two
    far.put("Night Lamp", LAMP)
    far.runtime.projection.sheets["folder"] = {
        LAMP: Sheet(LAMP, ratings=(("PEGI", "18"),)),
        TIDE: Sheet(TIDE, ratings=(("PEGI", "3"),)),
    }
    far.runtime.cycle()
    near.look()
    assert near.names() == ["Calm Tide", "Night Lamp"]
    far.accounts.update_user("neighbour", rating_cap=RatingCap(age=12))
    near.look()
    assert near.names() == ["Calm Tide"]
    far.runtime.projection.sheets["folder"][TIDE] = Sheet(TIDE, ratings=(("PEGI", "16"),))
    far.runtime.cycle()
    near.look()
    assert near.names() == []


def test_a_refusal_that_is_not_lanterns_own_ends_nothing(two: Two, net: Net) -> None:
    near, _ = two
    net.instead = lambda request: httpx.Response(401, text="<h1>Sign in to the proxy</h1>", request=request)
    near.look()
    assert near.names() == ["Calm Tide"] and near.error("far") == "the server answered 401"


def test_a_bridge_open_to_everybody_takes_no_game_of_another(net: Net, tmp_path: Path) -> None:
    far, near = Bridge(net, tmp_path, "far"), Bridge(net, tmp_path, "near", ("far",), public=True)
    far.put("Calm Tide", TIDE)
    far.runtime.cycle()
    near.join(far)
    near.look()
    assert near.names() == [] and near.error("far") == reading.OPEN_TO_ALL


def test_the_token_never_goes_to_another_address(two: Two, net: Net) -> None:
    near, _ = two
    link = near.links.get("far")
    shop = LanternShop("https://elsewhere/", source="far", link=lambda: link)
    net.asked.clear()
    with pytest.raises(Unlinked, match="address"):
        list(shop.scan())
    assert net.asked == []


def test_another_server_at_the_address_is_not_read(two: Two, net: Net, tmp_path: Path) -> None:
    near, _ = two
    other = Bridge(net, tmp_path, "other")
    other.accounts.create_user("x", ["library"])
    link = near.links.get("far")
    assert link is not None
    other.accounts.add_token(link.token, "x", "Handheld", ["library"])
    net.hosts["far"] = other.client
    near.look()
    assert near.names() == [] and near.error("far") == reading.OTHER_SERVER


# -- when it does not answer ----------------------------------------------------------------------------


def test_an_outage_leaves_the_games_and_what_is_kept_here(two: Two, net: Net) -> None:
    near, far = two
    far.put("Dune Moss", MOSS)
    far.runtime.cycle()
    near.look()
    data = near.take("Calm Tide").content
    net.off.add("far")
    near.look()
    assert near.names() == ["Calm Tide", "Dune Moss"]
    assert near.take("Calm Tide").content == data
    assert near.take("Dune Moss").status_code == 502
    net.off.clear()
    near.look()
    assert near.error("far") is None and near.take("Dune Moss").status_code == 200


@pytest.mark.parametrize("status", [429, 503])
def test_a_server_that_asks_for_time_gets_it(two: Two, net: Net, status: int) -> None:
    near, _ = two
    problem = {"title": "Later", "status": status, "code": "slow_down" if status == 429 else "unavailable"}
    net.instead = lambda request: httpx.Response(
        status, json=problem, headers={"Retry-After": "120", "Content-Type": "application/problem+json"}
    )
    answer = near.take("Calm Tide")
    assert answer.status_code == 503 and 100 < int(answer.headers["Retry-After"]) <= 120
    net.asked.clear()
    near.take("Calm Tide")
    near.look()
    assert net.asked == []  # not asked before its time
    assert near.names() == ["Calm Tide"] and 100 < near.runtime.shop_delay("far") <= 120


def test_a_maintenance_over_there_is_no_outage(two: Two, net: Net) -> None:
    near, far = two
    far.put("Dune Moss", MOSS)
    far.runtime.cycle()
    near.look()
    data = near.take("Calm Tide").content
    far.app.state.maintenance.plan(lasts=3600)
    answer = near.take("Dune Moss")
    assert answer.status_code == 503 and int(answer.headers["Retry-After"]) > 0  # to wait, not to fail
    assert near.take("Calm Tide").content == data
    near.look()
    assert near.names() == ["Calm Tide", "Dune Moss"] and near.runtime.shop_delay("far") > 0
    assert not [e for e in near.runtime.history.events() if e.kind == "source_down"]
    far.app.state.maintenance.stop()
    near.shop("far")._until = 0.0
    near.look()
    assert near.error("far") is None and near.take("Dune Moss").status_code == 200


def test_the_complete_copy_holds_the_links() -> None:
    assert FILE in complete.DOCUMENTS


def test_a_change_over_there_is_told(two: Two, monkeypatch: pytest.MonkeyPatch) -> None:
    near, far = two
    monkeypatch.setattr(reading, "WAIT", 1)
    told, stop = threading.Event(), threading.Event()
    watching = threading.Thread(target=near.shop("far").watch, args=(told.set, stop), daemon=True)
    watching.start()
    far.put("Dune Moss", MOSS)
    far.runtime.cycle()
    assert told.wait(15)
    stop.set()
    watching.join(2)  # it does not wait for the question that is still at the server
    assert not watching.is_alive()


# -- a game goes through one bridge ---------------------------------------------------------------------


def _all_read(*bridges: Bridge, times: int = 3) -> None:
    for _ in range(times):
        for bridge in bridges:
            bridge.look()


def test_two_bridges_that_read_each_other_do_not_send_a_game_round(net: Net, tmp_path: Path) -> None:
    left, right = Bridge(net, tmp_path, "left", ("right",)), Bridge(net, tmp_path, "right", ("left",))
    left.put("Calm Tide", TIDE)
    right.put("Dune Moss", MOSS)
    _all_read(left, right, times=1)
    left.join(right)
    right.join(left)
    _all_read(left, right)
    assert left.names() == right.names() == ["Calm Tide", "Dune Moss"]
    assert left.shop("right").passed_on == 1
    (left.games / f"Calm Tide [{TIDE}][v0].nsp").unlink()
    _all_read(left, right)
    assert left.names() == right.names() == ["Dune Moss"]  # none of them keeps it alive for the other


def test_three_bridges_in_a_ring_give_only_their_own_games(net: Net, tmp_path: Path) -> None:
    one = Bridge(net, tmp_path, "one", ("three",))
    two, three = Bridge(net, tmp_path, "two", ("one",)), Bridge(net, tmp_path, "three", ("two",))
    ring = (one, two, three)
    one.put("Calm Tide", TIDE)
    _all_read(*ring, times=1)
    one.join(three)
    two.join(one)
    three.join(two)
    _all_read(*ring)
    assert (one.names(), two.names(), three.names()) == (["Calm Tide"], ["Calm Tide"], [])
    assert three.shop("two").passed_on == 1


def test_a_bridge_that_does_not_look_is_stopped_at_the_file(net: Net, tmp_path: Path) -> None:
    one, two = Bridge(net, tmp_path, "one"), Bridge(net, tmp_path, "two", ("one",))
    one.put("Calm Tide", TIDE)
    one.runtime.cycle()
    two.join(one)
    two.look()
    assert two.take("Calm Tide").status_code == 200  # a console has it
    assert two.take("Calm Tide", headers={VIA: "another"}).status_code == 404


def test_the_channel_is_for_those_who_see_the_library(two: Two) -> None:
    near, _ = two
    assert near.client.get(CHANNEL).status_code == 401
    near.accounts.create_user("saver", ["saves"])
    near.accounts.add_token("saver-token", "saver", "Handheld", ["saves"])
    assert near.client.get(CHANNEL, headers={"Authorization": "Bearer saver-token"}).status_code == 403
    near.take("Calm Tide")
    said = near.client.get(CHANNEL, headers={"Authorization": "Bearer console-token"}).json()
    assert said["schema"] == 1 and said["address"] is None and len(said["linked"]) == 1
    near.runtime.projection.sheets["far"] = {TIDE: Sheet(TIDE, ratings=(("PEGI", "18"),))}
    near.runtime.projection.refresh()
    near.accounts.update_user("console", rating_cap=RatingCap(age=7))
    assert near.client.get(CHANNEL, headers={"Authorization": "Bearer console-token"}).json()["linked"] == []


@pytest.mark.parametrize("document", [None, [], {}, {"schema": 2, "linked": ["a"]}, {"schema": True}, {"schema": "1"}])
def test_a_channel_that_says_nothing_usable_is_as_if_it_was_not_there(document: Any) -> None:
    assert read_neighbour(document) == Neighbour()


def test_what_the_channel_says_is_checked() -> None:
    found = read_neighbour(
        {"schema": 1, "version": "0.4.0", "address": "http://far/", "linked": ["a_1", 3, "../x"], "new": {}}
    )
    assert found == Neighbour(bridge=True, version="lantern-bridge 0.4.0", linked=frozenset({"a_1"}))
    assert read_neighbour({"schema": 1, "address": "https://far.test/"}).address == "https://far.test/"


# -- a server that means harm ---------------------------------------------------------------------------


def _forged(net: Net, change: Any) -> None:
    """Rewrites the lists of apps the server gives."""

    def instead(request: httpx.Request) -> httpx.Response | None:
        if not re.search(r"/v1/(apps|changes)$", request.url.path):
            return None
        net.instead = lambda _request: None
        answer = net.handle_request(request)
        net.instead = instead
        document = json.loads(answer.read())
        for app in document.get("items", document.get("added", [])):
            change(app)
        return httpx.Response(200, json=document, request=request)

    net.instead = instead


def _again(near: Bridge) -> None:
    near.shop("far")._forget()
    near.look()


def test_a_file_that_is_not_the_one_announced_is_never_kept(two: Two, net: Net) -> None:
    near, far = two
    (path,) = far.games.iterdir()
    good = path.read_bytes()
    net.instead = lambda request: (
        httpx.Response(
            206,
            stream=httpx.ByteStream(b"x" * len(good)),
            headers={"Content-Range": f"bytes 0-{len(good) - 1}/{len(good)}"},
        )
        if "/files/" in request.url.path
        else None
    )
    near.take("Calm Tide")
    near.runtime.cache.prove()  # type: ignore[union-attr]
    near.runtime.cycle()
    assert near.names() == []  # it is read whole before it comes back
    assert not near.runtime.hash_remote("far")
    net.instead = lambda _request: None
    near.runtime._remote_failed.clear()
    assert near.runtime.hash_remote("far")
    near.runtime.cycle()
    assert near.take("Calm Tide").content == good and sha(good)


def _large(two: Two) -> bytes:
    """A game of three pieces on the other server, listed here."""
    near, far = two
    good = b"".join(bytes([n]) * (1 << 20) for n in range(9))
    (far.games / f"Wide Bay [{MOSS}][v0].nsp").write_bytes(good)
    far.runtime.cycle()
    _again(near)
    return good


def test_a_damaged_piece_is_known_by_what_the_server_says_of_it(two: Two, net: Net) -> None:
    near, _ = two
    good = _large(two)
    spoiled: list[str] = []

    def spoil(request: httpx.Request) -> httpx.Response | None:
        asked = request.headers.get("range", "")
        if "/files/" not in request.url.path or not asked.startswith("bytes=4194304-") or spoiled:
            return None
        spoiled.append(asked)
        first, last = (int(x) for x in asked.removeprefix("bytes=").split("-"))
        return httpx.Response(
            206,
            stream=httpx.ByteStream(b"x" * (last - first + 1)),
            headers={"Content-Range": f"bytes {first}-{last}/{len(good)}"},
        )

    net.instead = spoil
    assert near.take("Wide Bay").content == good and spoiled
    assert len([p for p in net.paths("far") if "/chunks/" in p]) == 1


def test_a_server_that_cannot_say_its_pieces_is_read_all_the_same(two: Two, net: Net) -> None:
    near, _ = two
    good = _large(two)
    net.instead = lambda request: httpx.Response(500) if "/chunks/" in request.url.path else None
    assert near.take("Wide Bay").content == good


@pytest.mark.parametrize(
    "change",
    [
        {"file": "https://elsewhere.test/a.nsp"},
        {"sha256": "../../etc/passwd"},
        {"app_id": "../x"},
        {"size": 1 << 50},
        {"type": "dlc"},
        {"format": "exe"},
        {"platform": "ps2"},
    ],
)
def test_an_entry_that_makes_no_sense_is_left_out(two: Two, net: Net, change: dict[str, Any]) -> None:
    near, _ = two
    _forged(net, lambda app: app.update(change))
    _again(near)
    assert near.names() == []


def test_a_name_cannot_pass_for_another_game(two: Two, net: Net) -> None:
    near, _ = two
    _forged(net, lambda app: app.update({"name": f"../a#b [{MOSS}][v9]\n/x"}))
    _again(near)
    (app,) = near.runtime.projection.library.apps()
    assert app.app_id == TIDE and app.version_code == 0


def test_a_list_that_never_ends_is_left(two: Two, net: Net, monkeypatch: pytest.MonkeyPatch) -> None:
    near, _ = two
    monkeypatch.setattr(reading, "MAX_PAGES", 5)
    count = iter(range(1000))
    net.instead = lambda request: (
        httpx.Response(200, json={"schema": 1, "items": [], "next": f"c{next(count)}"})
        if request.url.path.endswith("/v1/apps")
        else None
    )
    _again(near)
    assert near.names() == ["Calm Tide"] and near.error("far") == "the server's list has no end"


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, text="<html>"),
        httpx.Response(200, content=b"[" * 100_000, headers={"Content-Type": "application/json"}),
        httpx.Response(302, headers={"Location": "https://elsewhere.test/"}),
        httpx.Response(500),
    ],
)
def test_an_answer_that_is_not_lanterns_leaves_the_library_as_it_was(
    two: Two, net: Net, answer: httpx.Response
) -> None:
    near, _ = two
    body = answer.content
    net.instead = lambda _request: httpx.Response(
        answer.status_code, headers=answer.headers, stream=httpx.ByteStream(body)
    )
    near.look()
    assert near.names() == ["Calm Tide"] and near.error("far")
    assert "elsewhere.test" not in {r.url.host for r in net.asked}


def test_an_unknown_file_waits_for_the_list(two: Two) -> None:
    near, _ = two
    shop = near.runtime.open_shop(near.runtime.config.sources[1])  # type: ignore[arg-type]
    path = near.runtime.index.rows("far")[0].path
    with pytest.raises(Later):
        next(iter(shop.stream(path)))
    list(shop.scan())
    assert b"".join(shop.stream(path, 10, 20)) == b"".join(shop.stream(path))[10:30]
    with pytest.raises(UpstreamError):
        next(iter(shop.stream("0" * 64 + "#Nothing.nsp")))
