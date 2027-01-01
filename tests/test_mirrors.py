# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A bridge that serves the files of another one as its mirror: accepted by a person, filled with what is hot, and
named to the consoles of the other."""

from __future__ import annotations

import base64
import json
import logging
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import httpx2
import pytest
from lantern import ed25519
from lantern.grants import make_grant
from lantern.http import Headers
from lantern.server import ServerRequest

from lantern_bridge import mirroring as other_end
from lantern_bridge.config import ConfigError, LanternSource, mirror_address, parse_text
from lantern_bridge.mirroring import BLOBS, FILE, Mirroring, Origin, Role, read_copies
from lantern_bridge.mirrors import SURE, Mirror, Mirrors, read_said
from neighbourhood import Bridge, Net, net, sha

__all__ = ["net"]
AT = "https://far"
ZOE, IVO, OLD = "0100000000010000", "0100000000020000", "0100000000030000"


def until(done: Callable[[], object], what: str = "") -> None:
    limit = time.monotonic() + 20
    while not done():
        assert time.monotonic() < limit, what or "it never came"
        time.sleep(0.02)


class Pair:
    """`home`, whose games are asked for, and `far`, its mirror."""

    def __init__(self, net: Net, folder: Path, monkeypatch: pytest.MonkeyPatch, **settings: Any) -> None:
        self.net = net
        self.home = Bridge(net, folder, "home", **settings)
        self.zoe = self.home.put("Zoe", ZOE)
        self.ivo = self.home.put("Ivo", IVO)
        self.home.look()
        self.far = Bridge(net, folder, "far", reads=("home",))
        self.far.join(self.home, "mirrors")
        source = next(s for s in self.far.runtime.config.sources if s.id == "home")
        assert isinstance(source, LanternSource)
        at = self.far.runtime.config.sources.index(source)
        self.far.runtime.config.sources[at] = replace(source, mirror=AT + "/")
        self.mirroring: Mirroring = self.far.app.state.mirroring
        self.mirroring.configure(self.far.runtime.roles())
        self.mirrors: Mirrors = self.home.app.state.mirrors
        self.far.app.state.cache.start()
        usual = httpx.Client

        def on_the_net(**how: Any) -> httpx.Client:
            return usual(transport=net, timeout=how.get("timeout"))

        monkeypatch.setattr("lantern_bridge.mirrors.httpx.Client", on_the_net)

    @property
    def origin(self) -> Origin:
        found = self.mirroring.origin("home")
        assert found is not None
        return found

    @property
    def mirror(self) -> Mirror:
        return self.mirrors.all()[0]

    def turn(self) -> float:
        return self.mirroring.turn(self.origin)

    def accept(self) -> None:
        self.turn()
        assert self.mirrors.set(self.mirror.device, "on") is not None
        self.turn()

    def full(self, *games: bytes) -> None:
        """Until the mirror holds these, and `home` knows it and reached it."""
        until(lambda: {c.sha256 for c in self.mirroring.held(self.origin)} >= {sha(g) for g in games})
        self.turn()
        assert self.mirrors.probe(self.mirror)

    def grant(self, data: bytes, **headers: str) -> dict[str, Any]:
        answer = self.home.client.get(
            f"/api/lantern/v1/grants/sha256/{sha(data)}", headers={"Authorization": "Bearer console-token", **headers}
        )
        assert answer.status_code == 200, answer.text
        found: dict[str, Any] = answer.json()
        return found

    def ask(self, data: bytes, grant: str | None, **how: Any) -> httpx2.Response:
        headers = {**({"Lantern-Grant": grant} if grant else {}), **how.pop("headers", {})}
        answer: httpx2.Response = self.far.client.request(
            how.pop("method", "GET"), BLOBS + sha(data), headers=headers, **how
        )
        return answer


def listen(pair: Pair) -> None:
    """The mirror asks what was withdrawn, as it does every minute when it runs."""
    holder = pair.mirroring.holdings.holder("home")
    assert holder is not None and holder.follow()


@pytest.fixture
def pair(net: Net, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Pair:
    return Pair(net, tmp_path, monkeypatch)


# -- the whole way ---------------------------------------------------------------------------------------------------


def test_what_is_hot_is_copied_and_the_consoles_are_sent_there(pair: Pair) -> None:
    assert pair.home.take("Zoe").content == pair.zoe  # asked for, so it is hot; Ivo is not
    pair.accept()
    assert set(pair.origin.copies) == {sha(pair.zoe)}
    pair.full(pair.zoe)
    said = pair.grant(pair.zoe)
    # the consoles of these tests come from no address: not from a private one, so the far mirror is for them
    assert [s["url"] for s in said["sources"]] == [f"{AT}/api/mirror/v1/blobs/sha256/{sha(pair.zoe)}"]
    assert said["sources"][0]["load"] == "low"
    got = pair.ask(pair.zoe, said["grant"])
    assert (got.status_code, got.content) == (200, pair.zoe)
    assert got.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert "vary" not in got.headers and got.headers["repr-digest"].startswith("sha-256=:")
    part = pair.ask(pair.zoe, said["grant"], headers={"Range": "bytes=1000-1999"})
    assert (part.status_code, part.content) == (206, pair.zoe[1000:2000])
    assert "sources" not in pair.grant(pair.ivo)  # nobody holds it: `home` gives it itself, as it always does
    assert pair.home.take("Zoe").content == pair.zoe


def test_nobody_is_sent_to_a_mirror_before_somebody_accepted_it(pair: Pair) -> None:
    pair.home.take("Zoe")
    assert pair.turn() < 60  # it asks again soon: somebody is about to look
    assert pair.mirror.state == "waiting" and pair.mirrors.waiting() == [pair.mirror]
    assert pair.origin.copies == {} and not pair.mirrors.any()
    hello = pair.home.client.get("/api/lantern/v1", headers={"Authorization": "Bearer console-token"}).json()
    assert not hello["features"].get("peers")  # nor is a grant given, that would open nothing
    pair.accept()
    hello = pair.home.client.get("/api/lantern/v1", headers={"Authorization": "Bearer console-token"}).json()
    assert hello["features"]["peers"]


# -- who may have a file -----------------------------------------------------------------------------------------------


def test_a_file_is_given_for_its_own_grant_and_nothing_else(pair: Pair) -> None:
    pair.home.take("Zoe")
    pair.home.take("Ivo")
    pair.accept()
    pair.full(pair.zoe, pair.ivo)
    good, seed, uid = pair.grant(pair.zoe)["grant"], pair.home.lantern.grant_seed, pair.home.lantern.uid
    late = make_grant(seed, uid, sha(pair.zoe), len(pair.zoe), int(time.time()) - 5)
    strange = make_grant(b"x" * 32, uid, sha(pair.zoe), len(pair.zoe), int(time.time()) + 60)
    elsewhere = make_grant(seed, "0" * 32, sha(pair.zoe), len(pair.zoe), int(time.time()) + 60)
    other = pair.grant(pair.ivo)["grant"]
    for wrong in (None, "", "nonsense", late, strange, elsewhere, other, good[:-4] + "AAAA"):
        refused = pair.ask(pair.zoe, wrong)
        assert refused.status_code == 403, wrong
        assert refused.json()["code"] == "forbidden" and "www-authenticate" not in refused.headers
    assert pair.ask(pair.zoe, good).status_code == 200
    unknown = b"a game nobody copied"
    grant = make_grant(seed, uid, sha(unknown), len(unknown), int(time.time()) + 60)
    assert pair.ask(unknown, grant).status_code == 404
    assert pair.ask(pair.zoe, good, method="POST").status_code == 405
    assert pair.far.client.get(BLOBS + "../../etc/passwd", headers={"Lantern-Grant": good}).status_code == 404


@pytest.mark.parametrize("claimed", ["1" * 32, None], ids=["its own name", "the name of the other"])
def test_a_server_gives_no_right_on_the_files_of_another(pair: Pair, claimed: str | None) -> None:
    """This machine may be the mirror of two servers, that are not the same person's."""
    pair.home.take("Zoe")
    pair.accept()
    pair.full(pair.zoe)
    seed, uid = b"y" * 32, claimed or pair.home.lantern.uid
    key = base64.b64encode(ed25519.public_key(seed)).decode()
    with pair.mirroring._lock:
        pair.mirroring._origins["other"] = Origin("other", uid=uid, key=key, state="on")
        pair.mirroring._learn()
    grant = make_grant(seed, uid, sha(pair.zoe), len(pair.zoe), int(time.time()) + 60)
    assert pair.ask(pair.zoe, grant).status_code in (403, 404)
    assert pair.ask(pair.zoe, pair.grant(pair.zoe)["grant"]).status_code == 200


def test_who_tries_without_a_grant_again_and_again_waits(pair: Pair) -> None:
    pair.home.take("Zoe")
    pair.accept()
    answers = [pair.ask(pair.zoe, "nonsense").status_code for _ in range(other_end.REFUSALS[0] + 1)]
    assert answers[-1] == 429 and set(answers[:-1]) == {403}


def test_a_mirror_sends_so_many_at_once_and_says_it_is_busy(pair: Pair, monkeypatch: pytest.MonkeyPatch) -> None:
    pair.home.take("Zoe")
    pair.accept()
    pair.full(pair.zoe)
    grant = pair.grant(pair.zoe)["grant"]
    monkeypatch.setattr(other_end, "SLOTS", 1)
    for _ in range(3):  # each frees its place: whole, a part, or nothing but the headers
        assert pair.ask(pair.zoe, grant).status_code == 200
        assert pair.ask(pair.zoe, grant, headers={"Range": "bytes=0-9"}).status_code == 206
        assert pair.ask(pair.zoe, grant, method="HEAD").status_code == 200
        assert pair.ask(pair.zoe, grant, headers={"Range": "bytes=99999999-"}).status_code == 416
    assert pair.mirroring.active == 0
    pair.mirroring.active = 1
    busy = pair.ask(pair.zoe, grant)
    assert busy.status_code == 429 and int(busy.headers["retry-after"]) > 0


# -- what happens over there ------------------------------------------------------------------------------------------


def test_a_mirror_goes_on_while_the_bridge_is_down_and_after_a_restart(pair: Pair, tmp_path: Path) -> None:
    pair.home.take("Zoe")
    pair.accept()
    pair.full(pair.zoe)
    grant = pair.grant(pair.zoe)["grant"]
    pair.net.off.add("home")
    pair.turn()
    assert pair.origin.error and pair.origin.state == "on"
    assert pair.ask(pair.zoe, grant).content == pair.zoe
    again = Mirroring(tmp_path / "far" / "state", pair.far.app.state.cache)  # what is on the disk is enough
    shown = ServerRequest("GET", "/", headers=Headers({"Lantern-Grant": grant}))
    assert again.right(sha(pair.zoe), shown).given and not again.right(sha(pair.ivo), shown).given
    assert again.file(sha(pair.zoe)) is not None


def test_a_mirror_that_is_not_let_in_any_more_erases_what_it_had(pair: Pair) -> None:
    pair.home.take("Zoe")
    pair.accept()
    pair.full(pair.zoe)
    grant = pair.grant(pair.zoe)["grant"]
    pair.home.accounts.revoke(pair.mirror.device)
    pair.mirrors._devices.clear()  # the few seconds an answer of the accounts is trusted
    assert (
        "sources"
        not in pair.home.client.get(
            f"/api/lantern/v1/grants/sha256/{sha(pair.zoe)}", headers={"Authorization": "Bearer console-token"}
        ).json()
    )
    pair.turn()
    assert pair.origin.copies == {} and not pair.far.app.state.cache.whole(sha(pair.zoe))
    assert pair.ask(pair.zoe, grant).status_code == 403
    assert not pair.far.app.state.cache.path(sha(pair.zoe)).exists()
    assert pair.mirrors.all() == []


def test_a_mirror_that_is_refused_erases_what_it_had_and_one_that_is_paused_does_not(pair: Pair) -> None:
    pair.home.take("Zoe")
    pair.accept()
    pair.full(pair.zoe)
    grant, device = pair.grant(pair.zoe)["grant"], pair.mirror.device
    pair.mirrors.set(device, "paused")
    pair.turn()
    assert pair.ask(pair.zoe, grant).status_code == 200  # whoever has a grant goes on; nobody new is sent
    pair.mirrors.set(device, "refused")
    pair.turn()
    assert pair.origin.state == "refused" and pair.origin.copies == {}
    assert pair.ask(pair.zoe, grant).status_code == 403


def test_a_file_that_changed_at_the_source_leaves_the_mirror(pair: Pair) -> None:
    pair.home.take("Zoe")
    pair.accept()
    pair.full(pair.zoe)
    grant = pair.grant(pair.zoe)["grant"]
    (pair.home.games / f"Zoe [{ZOE}][v0].nsp").write_bytes(b"another file altogether" * 1000)
    pair.home.look()
    pair.turn()
    assert sha(pair.zoe) not in pair.origin.copies
    assert pair.ask(pair.zoe, grant).status_code == 404
    assert not pair.far.app.state.cache.path(sha(pair.zoe)).exists()


def test_a_bridge_that_just_started_takes_nothing_back(pair: Pair, monkeypatch: pytest.MonkeyPatch) -> None:
    pair.home.take("Zoe")
    pair.accept()
    pair.full(pair.zoe)
    grant, edition = pair.grant(pair.zoe)["grant"], pair.origin.edition
    pair.home.runtime.listed = False  # its library is still being read
    monkeypatch.setattr(pair.mirrors, "wanted", lambda *_: [])
    pair.origin.edition = "another"
    pair.turn()
    assert pair.origin.edition == "another" and pair.ask(pair.zoe, grant).status_code == 200
    monkeypatch.undo()
    pair.home.runtime.listed = True
    pair.turn()
    assert pair.origin.edition == edition


def test_a_mirror_that_moved_waits_again(pair: Pair) -> None:
    pair.home.take("Zoe")
    pair.accept()
    pair.full(pair.zoe)
    role = pair.origin.role
    assert role is not None
    pair.mirroring.configure([replace(role, url="https://elsewhere/")])
    pair.turn()
    assert pair.mirror.standing == "moved" and pair.mirrors.waiting() == [pair.mirror]
    assert "sources" not in pair.grant(pair.zoe)
    pair.mirrors.set(pair.mirror.device, "on")
    assert pair.mirror.url == "https://elsewhere/api/mirror" and pair.mirror.reached is None


def test_a_mirror_the_bridge_cannot_reach_or_hear_is_not_named(pair: Pair) -> None:
    pair.home.take("Zoe")
    pair.accept()
    pair.full(pair.zoe)
    pair.net.off.add("far")
    assert pair.mirrors.probe(pair.mirror) and pair.mirrors.probe(pair.mirror)  # one failure is no outage
    assert "sources" in pair.grant(pair.zoe) and pair.mirrors._wait(pair.mirror) == SURE
    assert not pair.mirrors.probe(pair.mirror)
    assert pair.mirror.standing == "unreached" and "sources" not in pair.grant(pair.zoe)
    pair.net.off.clear()
    assert not pair.mirrors.probe(pair.mirror) and not pair.mirrors.probe(pair.mirror)  # nor one success its end
    assert pair.mirrors.probe(pair.mirror) and "sources" in pair.grant(pair.zoe)
    pair.mirror.heard -= 3600
    assert pair.mirror.standing == "quiet" and "sources" not in pair.grant(pair.zoe)


def test_the_source_that_leaves_the_settings_takes_its_copies_with_it(pair: Pair) -> None:
    pair.home.take("Zoe")
    pair.accept()
    pair.full(pair.zoe)
    pair.mirroring.configure([])
    assert pair.mirroring.origins() == [] and not pair.far.app.state.cache.whole(sha(pair.zoe))


# -- between bridges --------------------------------------------------------------------------------------------------


def test_a_game_of_a_third_server_is_copied_from_the_disk_of_the_bridge_or_not_at_all(
    net: Net, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    third = Bridge(net, tmp_path, "third")
    mia = third.put("Mia", OLD)
    third.look()
    home = Bridge(net, tmp_path, "home", reads=("third",))
    home.join(third)
    home.look()
    assert home.names() == ["Mia"]
    file = next(a.file for a in home.runtime.projection.library.apps())
    device = home.accounts.create_user("mirrors", ["library"]) and home.accounts.add_token(
        "mirror-token", "mirrors", "A mirror", ["library"]
    )
    sent = {"Authorization": "Bearer mirror-token", "Lantern-Bridge-Via": "x", "Lantern-Bridge-Copy": "1"}
    assert home.client.get(file, headers=sent).status_code == 404  # not a mirror
    mirrors: Mirrors = home.app.state.mirrors
    mirrors._found[device.id] = Mirror(device.id, state="on", url="https://far/api/mirror")
    assert home.client.get(file, headers=sent).status_code == 404  # not here: `third` is not read for a mirror
    assert net.paths("third").count(file) == 0
    hidden = lambda _platform, _title: False  # noqa: E731
    home.app.state.cache.asked(sha(mia), "somebody")
    assert mirrors.wanted((), 1 << 40, hidden) == []
    home.app.state.cache.start()
    assert home.take("Mia").content == mia
    until(lambda: home.app.state.cache.whole(sha(mia)))
    assert [row["sha256"] for row in mirrors.wanted((), 1 << 40, hidden)] == [sha(mia)]
    assert home.client.get(file, headers=sent).content == mia
    del sent["Lantern-Bridge-Copy"]
    assert home.client.get(file, headers=sent).status_code == 404  # the rule for any other bridge is what it was


def test_two_bridges_that_mirror_each_other_copy_each_game_once(pair: Pair) -> None:
    pair.home.take("Zoe")
    pair.accept()
    pair.full(pair.zoe)
    pair.far.look()  # `far` lists the games of `home` too, Zoe among them, which is on its disk
    linked = pair.far.runtime.projection.passed_on()
    assert linked and pair.far.runtime.projection.passes_on(
        next(a.file.rpartition("/")[2] for a in pair.far.runtime.projection.library.apps() if a.name == "Zoe")
    )
    mine: Mirrors = pair.far.app.state.mirrors  # and what it would give a mirror of its own is what is whole there
    assert {r["sha256"] for r in mine.wanted((), 1 << 40, lambda _p, _t: False)} <= {sha(pair.zoe)}


def test_the_copies_give_way_to_the_games_of_the_bridge_itself(pair: Pair) -> None:
    pair.home.take("Zoe")
    pair.accept()
    order = next(iter(pair.mirroring.orders()))
    assert 0 < order.worth < 0.01 and order.always
    pair.full(pair.zoe)
    assert [(r.why, r.name) for r in pair.far.runtime.keeper.rows()] == [("mirror", "Zoe")]


def test_what_the_mirror_has_in_a_folder_of_its_own_is_given_from_there(pair: Pair) -> None:
    (pair.far.games / f"Zoe [{ZOE}][v0].nsp").write_bytes(pair.zoe)
    pair.far.look()
    pair.home.take("Zoe")
    pair.accept()
    assert pair.mirroring.orders() == []
    pair.full(pair.zoe)
    assert pair.ask(pair.zoe, pair.grant(pair.zoe)["grant"]).content == pair.zoe


def test_an_age_limit_keeps_a_game_from_the_list_of_a_mirror(pair: Pair) -> None:
    pair.home.take("Zoe")
    assert pair.mirrors.wanted((), 1 << 40, lambda _p, title: title == ZOE) == []


def test_a_mirror_gets_what_fits_the_most_wanted_first(pair: Pair) -> None:
    pair.home.take("Zoe")
    cache = pair.home.app.state.cache
    for n in range(5):
        cache.asked(sha(pair.ivo), f"console {n}")
    hidden = lambda _platform, _title: False  # noqa: E731
    assert [r["name"] for r in pair.mirrors.wanted((), 1 << 40, hidden)] == ["Ivo", "Zoe"]
    assert [r["name"] for r in pair.mirrors.wanted((), len(pair.ivo) + 10, hidden)] == ["Ivo"]


# -- where a console is sent -------------------------------------------------------------------------------------------


def _mirror(name: str, address: str, data: bytes, load: str = "low") -> Mirror:
    one = Mirror(name, name, state="on", url=f"https://{name}/api/mirror", address=address, load=load)
    one.held, one.reached, one.heard = frozenset({sha(data)}), True, time.monotonic()
    return one


def test_a_console_is_sent_next_door_first_and_never_far_from_its_own_network(pair: Pair) -> None:
    from lantern.server.library import Account
    from lantern.server.sources import SourceQuery

    mirrors, data = pair.mirrors, pair.zoe
    mirrors.device = lambda ident: pair.home.accounts.devices()[0] if ident else None
    mirrors._found = {
        m.device: m
        for m in (
            _mirror("club", "198.51.100.4", data),
            _mirror("busy", "203.0.113.9", data, "high"),
            _mirror("other", "203.0.113.10", data),
            _mirror("home", "192.168.1.9", data),
        )
    }

    def named(address: str) -> list[str]:
        asked = SourceQuery(sha(data), len(data), "switch", address, Account())
        return [s.url.split("/")[2] for s in mirrors.sources(asked)]

    assert named("198.51.100.77") in (["club", "home", "other", "busy"], ["club", "other", "home", "busy"])
    assert named("192.168.1.20") == ["home"]  # next to it; the others are far for whoever is at home
    assert named("10.0.0.3") == []  # no mirror there: the bridge itself is the nearest
    mirrors._found["club"].load = "high"
    assert named("203.0.113.77")[-2:] in (["busy", "club"], ["club", "busy"])  # they can take no more
    orders = {tuple(named(f"192.0.2.{n}")[:2]) for n in range(40)}
    assert len(orders) == 2  # as busy, they share the consoles
    mirrors._found["club"].load, mirrors._found["home"].address = "low", "198.51.100.5"
    first = set()
    for n in range(40):  # and so do they those of one place, which all come from one address
        asked = SourceQuery(sha(data), len(data), "switch", "198.51.100.77", Account(device=f"device {n}"))
        first.add(mirrors.sources(asked)[0].url.split("/")[2])
    assert first == {"club", "home"}


# -- the files and the documents ---------------------------------------------------------------------------------------


def test_the_files_of_a_newer_version_are_left_as_they_are(tmp_path: Path, pair: Pair) -> None:
    for name, key, made in ((FILE, "origins", Mirroring), ("mirrors.json", "mirrors", Mirrors)):
        path = tmp_path / name
        text = json.dumps({"schema": 9, key: [], "later": True})
        path.write_text(text)
        found = made(tmp_path, pair.far.app.state.cache) if made is Mirroring else made(tmp_path)  # type: ignore[call-arg]
        assert found.locked
        path.write_text("nonsense")
        assert (made(tmp_path, pair.far.app.state.cache) if made is Mirroring else made(tmp_path)).locked  # type: ignore[call-arg]


def test_what_a_file_holds_that_is_not_known_is_kept(pair: Pair, tmp_path: Path) -> None:
    pair.accept()
    for path, key in (
        (tmp_path / "home" / "state" / "mirrors.json", "mirrors"),
        (tmp_path / "far" / "state" / FILE, "origins"),
    ):
        document = json.loads(path.read_text())
        document["later"] = 1
        document[key][0]["later"] = 2
        path.write_text(json.dumps(document))
    device = pair.mirror.device
    mirrors = Mirrors(tmp_path / "home" / "state")
    mirrors.device = pair.mirrors.device
    assert mirrors.set(device, "paused") is not None
    document = json.loads(mirrors.path.read_text())
    assert (document["later"], document["mirrors"][0]["later"]) == (1, 2)
    again = Mirroring(tmp_path / "far" / "state", pair.far.app.state.cache)
    again._save()
    document = json.loads(again.path.read_text())
    assert (document["later"], document["origins"][0]["later"]) == (1, 2)


@pytest.mark.parametrize(
    "wrong",
    [
        None,
        [],
        {"schema": 2, "url": AT},
        {"schema": 1},
        {"schema": 1, "url": "http://example.org"},
        {"schema": 1, "url": "https://user:pass@example.org"},
        {"schema": 1, "url": "https://example.org/?a=b"},
    ],
)
def test_what_no_mirror_says_is_not_read(wrong: object) -> None:
    assert read_said(wrong) is None


def test_a_list_keeps_what_is_a_file_only() -> None:
    good = {"sha256": "a" * 64, "size": 5, "file": "/x", "worth": 1}
    bad = [{**good, "sha256": "A"}, {**good, "size": 0}, {**good, "size": True}, {**good, "file": ""}, 7]
    assert list(read_copies([good, *bad])) == ["a" * 64]


def test_the_address_of_a_mirror_in_the_settings() -> None:
    assert mirror_address("https://far.example.org") == "https://far.example.org/"
    assert mirror_address(" http://192.168.1.9:8080/m/ ") == "http://192.168.1.9:8080/m/"
    for wrong in ("", "far.example.org", "http://example.org/", "https://a:b@example.org", "https://example.org/#x", 3):
        with pytest.raises(ConfigError):
            mirror_address(wrong)
    text = 'schema = 1\n[[sources]]\nid = "a"\nkind = "lantern"\nurl = "https://a.example.org/"\nmirror = "{}"\n'
    config = parse_text(text.format("https://b.example.org"))
    assert config.sources[0] == LanternSource("a", "https://a.example.org/", mirror="https://b.example.org/")
    assert parse_text(config.to_toml()).sources == config.sources
    with pytest.raises(ConfigError, match="mirror"):
        parse_text(text.format("http://b.example.org"))


def test_roles_follow_the_settings(pair: Pair) -> None:
    assert [(r.source, r.url) for r in pair.far.runtime.roles()] == [("home", AT + "/")]
    assert isinstance(pair.far.runtime.roles()[0], Role) and pair.home.runtime.roles() == []


def test_nothing_is_logged_of_who_takes_what_from_a_mirror() -> None:
    from lantern_bridge.logs import LogRing, install

    install(LogRing())
    access = logging.getLogger("uvicorn.access")
    kept: list[logging.LogRecord] = []
    handler = logging.Handler()
    handler.emit = kept.append  # type: ignore[assignment,method-assign]
    access.addHandler(handler)
    try:
        for path in (BLOBS + "a" * 64, "/healthz"):
            access.warning('%s - "%s %s HTTP/%s" %d', "192.0.2.7:1", "GET", path, "1.1", 200)
    finally:
        access.removeHandler(handler)
    assert [r.args[2] for r in kept if r.args] == ["/healthz"]  # type: ignore[index]
