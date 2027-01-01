# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What a bridge gives to another one, and who sees what a friend's bridge gives: the choice holds on every way in."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from lantern.models import Rating, RatingCap, Title
from lantern.server.http import ProblemError
from lantern.server.library import Account
from lantern.uid import new_uid

from lantern_bridge.account.shelf import Asked
from lantern_bridge.config import Config, ConfigError, FolderSource, LanternSource, Source, load, save
from lantern_bridge.feeds.content import Contents
from lantern_bridge.shares import (
    EVERYTHING,
    FILE,
    GAMES,
    NOTHING,
    SILENCE,
    SOURCES,
    Readers,
    Share,
    Shares,
    Volume,
    named,
)
from lantern_bridge.sources.lantern import SILENT, read_neighbour
from lantern_bridge.sources.tinfoil import UpstreamError
from neighbourhood import Bridge, Net, net, sha

__all__ = ["net"]

TIDE, MOSS, LAMP = "0100CCCC00000000", "0100ABCD00010000", "0100ABCD00030000"
LINK = "neighbour"
WIDE = 48 << 20


def give(bridge: Bridge, what: str, account: str = LINK, **choice: Any) -> None:
    """Chooses what a bridge is given, as the page does."""
    if bridge.accounts.user(account) is None:
        bridge.accounts.create_user(account, ("library",))
    bridge.runtime.shares.keep(Share(account, account.title(), what, **choice))
    bridge.lantern.view_changed([account])


def let(bridge: Bridge, source: str, *accounts: str, everyone: bool = False) -> None:
    bridge.runtime.shares.show(source, Readers(everyone, frozenset(accounts)))
    bridge.lantern.view_changed()


def player(bridge: Bridge, name: str, cap: RatingCap | None = None) -> dict[str, str]:
    bridge.accounts.create_user(name, ("library",))
    if cap is not None:
        bridge.accounts.update_user(name, rating_cap=cap)
    bridge.accounts.add_token(f"{name}-token", name, "Handheld", ["library"])
    return {"Authorization": f"Bearer {name}-token"}


def ask(bridge: Bridge, path: str, who: dict[str, str]) -> httpx2.Response:
    answer: httpx2.Response = bridge.client.get(f"/api/lantern/v1{path}", headers=who)
    return answer


def seen(bridge: Bridge, who: dict[str, str]) -> list[str]:
    return sorted(a["name"] for a in ask(bridge, "/apps?platform=switch", who).json()["items"])


@pytest.fixture
def giver(net: Net, tmp_path: Path) -> Bridge:
    """A bridge with three games, which gives nothing yet."""
    far = Bridge(net, tmp_path, "far")
    far.put("Calm Tide", TIDE)
    far.put("Moss Town", MOSS)
    far.put("Moss Town", MOSS[:-3] + "800", 65536)
    far.put("Lamp Post", LAMP)
    far.runtime.cycle()
    return far


@pytest.fixture
def pair(net: Net, tmp_path: Path, giver: Bridge) -> tuple[Bridge, Bridge]:
    """`near` reads the friend's bridge `far`, which gives it everything; it has a game of its own."""
    near = Bridge(net, tmp_path, "near", friends=("far",))
    near.put("Paper Boat", "0100ABCD00070000")
    give(giver, EVERYTHING)
    near.join(giver)
    near.look()
    assert near.runtime.cache is not None
    near.runtime.cache.tend()
    return near, giver


# -- what is given ----------------------------------------------------------------------------------------


def test_a_link_is_given_nothing_until_somebody_chose(net: Net, tmp_path: Path, giver: Bridge) -> None:
    near = Bridge(net, tmp_path, "near", ("far",))
    give(giver, NOTHING)
    near.join(giver)
    near.look()
    assert near.names() == [] and near.error("far") is None
    give(giver, GAMES, titles=frozenset({MOSS}))
    near.look()
    assert near.names() == ["Moss Town", "Moss Town"]  # its update follows
    give(giver, SOURCES, sources=frozenset({"folder"}))
    near.look()
    assert len(near.names()) == 4
    give(giver, SOURCES, sources=frozenset({"elsewhere"}))
    near.look()
    assert near.names() == []


def test_a_game_that_is_not_shared_is_nowhere(giver: Bridge) -> None:
    """Neither in a list, nor by its id, nor by what it is made of: as if the bridge did not have it."""
    give(giver, GAMES, titles=frozenset({MOSS}))
    giver.accounts.add_token("link-token", LINK, "Their bridge", ["library"])
    link = {"Authorization": "Bearer link-token"}
    assert set(seen(giver, link)) == {"Moss Town"}
    hidden = next(a for a in giver.runtime.projection.library.apps() if a.title_id == TIDE)
    shown = next(a for a in giver.runtime.projection.library.apps() if a.title_id == MOSS)
    assert giver.client.get(shown.file, headers=link).status_code == 200
    assert giver.client.get(hidden.file, headers=link).status_code == 404
    assert ask(giver, f"/titles/switch/{TIDE}", link).status_code == 404
    for path in ("/apps?platform=switch&q=calm", "/apps?platform=switch"):
        answer = ask(giver, path, link)
        assert answer.status_code == 200 and TIDE not in answer.text, path
        assert hidden.sha256 is not None and hidden.sha256 not in answer.text


def test_the_homebrew_and_the_rest_are_not_given(giver: Bridge) -> None:
    give(giver, EVERYTHING)
    giver.accounts.add_token("link-token", LINK, "Their bridge", ["library"])
    link = {"Authorization": "Bearer link-token"}
    answer = ask(giver, "/homebrew", link)
    assert answer.status_code == 404 or answer.json()["items"] == []
    for path in ("/messages", "/requests", "/telemetry", "/saves"):
        assert ask(giver, path, link).status_code in {403, 404}, path


def test_the_age_limit_of_a_link_holds(giver: Bridge, monkeypatch: pytest.MonkeyPatch) -> None:
    give(giver, EVERYTHING)
    giver.accounts.update_user(LINK, rating_cap=RatingCap(age=12, unrated="hide"))
    giver.accounts.add_token("link-token", LINK, "Their bridge", ["library"])
    assert seen(giver, {"Authorization": "Bearer link-token"}) == []
    limit = giver.accounts.limit(giver.accounts.user(LINK))
    assert limit.hides(TIDE) and limit.hides(MOSS)


def test_an_age_limit_does_not_open_what_is_not_shared(giver: Bridge) -> None:
    """What hides a game for its age is worked out apart from what hides it for who asks: neither undoes the other."""
    give(giver, GAMES, titles=frozenset({TIDE}))
    giver.accounts.update_user(LINK, rating_cap=RatingCap(age=18, unrated="show"))
    who = player(giver, "somebody")
    account = Account(name=LINK, scopes=frozenset({"library"}), rating_cap=RatingCap(age=18, unrated="show"))
    hidden = giver.lantern.hides(account)
    assert hidden("switch", MOSS) and hidden("switch", LAMP) and not hidden("switch", TIDE)
    assert len(seen(giver, who)) >= 3


def test_a_link_that_is_cut_is_over_at_once(net: Net, pair: tuple[Bridge, Bridge]) -> None:
    near, far = pair
    let(near, "far", everyone=True)
    assert near.take("Calm Tide", first=0).status_code == 206
    far.accounts.delete_user(LINK)
    assert far.runtime.shares.of(LINK) is None
    assert near.take("Lamp Post").status_code >= 500  # what was not kept cannot be had any more
    near.look()
    assert near.names() == ["Paper Boat"]


# -- a game goes through one bridge, never two --------------------------------------------------------------


def test_three_bridges_in_a_ring_do_not_pass_games_on(net: Net, tmp_path: Path) -> None:
    ring = {name: Bridge(net, tmp_path, name, friends=(reads,)) for name, reads in (("a", "b"), ("b", "c"), ("c", "a"))}
    ids = dict(zip(ring, (TIDE, MOSS, LAMP), strict=True))
    for name, bridge in ring.items():
        bridge.put(f"Game of {name}", ids[name])
        bridge.runtime.cycle()
        give(bridge, EVERYTHING)
    for bridge in ring.values():
        bridge.join(next(o for o in ring.values() if o.name == bridge.runtime.config.sources[1].id))
    for _ in range(3):
        for bridge in ring.values():
            bridge.look()
    assert ring["a"].names() == ["Game of a", "Game of b"]
    assert ring["b"].names() == ["Game of b", "Game of c"]
    assert ring["c"].names() == ["Game of a", "Game of c"]


# -- who sees what is received ----------------------------------------------------------------------------


def test_the_games_of_a_friend_are_seen_by_those_chosen(pair: tuple[Bridge, Bridge]) -> None:
    near, _ = pair
    lea, tom = player(near, "lea"), player(near, "tom")
    tide = next(a for a in near.runtime.projection.library.apps() if a.title_id == TIDE)
    assert seen(near, lea) == seen(near, tom) == ["Paper Boat"]
    assert near.client.get(tide.file, headers=lea).status_code == 404
    let(near, "far", "lea")
    assert "Calm Tide" in seen(near, lea) and seen(near, tom) == ["Paper Boat"]
    assert near.client.get(tide.file, headers=lea).status_code == 200
    assert near.client.get(tide.file, headers=tom).status_code == 404
    let(near, "far", everyone=True)
    assert seen(near, tom) == seen(near, lea)
    let(near, "far")
    assert seen(near, lea) == ["Paper Boat"]


def test_the_pages_of_the_accounts_say_the_same(pair: tuple[Bridge, Bridge]) -> None:
    near, _ = pair
    player(near, "lea")
    player(near, "tom")
    let(near, "far", "lea")
    space = near.app.state.admin_pages.space
    lea, tom = near.accounts.user("lea"), near.accounts.user("tom")
    assert TIDE in space.shelves.of(lea).titles and TIDE not in space.shelves.of(tom).titles
    assert space.shelves.browse(tom, Asked(q="calm"), {}, 1).total == 0
    assert not space.hides(lea, TIDE) and space.hides(tom, TIDE)
    assert TIDE not in space.shared(lea, "switch")  # a web site is told of no friend's game
    assert near.app.state.admin_pages.events.game(tom, TIDE) is None


def test_the_same_file_here_is_everybodys(net: Net, tmp_path: Path, giver: Bridge) -> None:
    near = Bridge(net, tmp_path, "near", friends=("far",))
    near.put("Calm Tide", TIDE)
    give(giver, EVERYTHING)
    near.join(giver)
    near.look()
    tom = player(near, "tom")
    assert seen(near, tom) == ["Calm Tide"]
    assert (
        near.runtime.projection.lent("a_" + sha((near.games / f"Calm Tide [{TIDE}][v0].nsp").read_bytes())[:12]) is None
    )


def test_the_words_of_a_friend_do_not_change_a_game_of_ours(net: Net, tmp_path: Path, giver: Bridge) -> None:
    """A friend's server could describe a game one has: with another age, or another name."""
    near = Bridge(net, tmp_path, "near", friends=("far",))
    near.put("Calm Tide", TIDE)
    give(giver, EVERYTHING)
    near.join(giver)
    near.look()
    lies = Title(platform="switch", title_id=TIDE, name="Not this", ratings=[Rating(system="PEGI", rating="3")])
    moss = Title(platform="switch", title_id=MOSS, name="Moss Town, says a friend")
    near.runtime.projection.sheets["far"] = {
        t.title_id: type("Said", (), {"title": t, "icon": None})() for t in (lies, moss)
    }
    assert [source for source, _ in near.runtime.projection._sheets_of(TIDE)] == []
    assert [source for source, _ in near.runtime.projection._sheets_of(MOSS)] == ["far"]


def test_a_game_of_unknown_age_stays_hidden_from_a_child(pair: tuple[Bridge, Bridge]) -> None:
    near, _ = pair
    let(near, "far", everyone=True)
    kid = player(near, "kid", RatingCap(age=12))  # which lets our own unrated games through
    assert seen(near, kid) == ["Paper Boat"]
    near.accounts.update_user("kid", rating_cap=None)
    assert "Calm Tide" in seen(near, kid)


def test_a_friends_game_is_told_nowhere_outside(pair: tuple[Bridge, Bridge]) -> None:
    near, far = pair
    let(near, "far", everyone=True)
    player(near, "lea")
    far.put("Night Owl", "0100ABCD00090000")
    near.put("Red Kite", "0100ABCD000B0000")
    told: list[Any] = []
    assert near.runtime.webhooks is not None
    near.runtime.webhooks.tell = lambda kind, *items, **how: told.append((kind, items))  # type: ignore
    near.runtime.webhooks.keep_all = True
    far.runtime.cycle()
    near.look()
    assert "Night Owl" in near.names() and "Red Kite" in near.names()
    entries = Contents(near.runtime, near.accounts).library(("base", "update", "dlc"), "en", None)
    assert any("Red Kite" in e.title for e in entries) and "Night Owl" not in str(entries)
    assert "0100ABCD000B0000" in str(told) and "0100ABCD00090000" not in str(told)


def test_the_first_reading_of_a_friend_is_no_news(pair: tuple[Bridge, Bridge]) -> None:
    near, far = pair
    assert TIDE not in near.runtime.came and near.runtime.history.arrival(TIDE, 0) is None
    far.put("Night Owl", "0100ABCD00090000")
    far.runtime.cycle()
    near.look()
    assert near.runtime.history.arrival("0100ABCD00090000", 0) is not None


def test_a_friend_that_is_off_is_no_trouble_of_ours(net: Net, pair: tuple[Bridge, Bridge]) -> None:
    near, _ = pair
    before = [s.key for s in near.runtime.services.look().services]
    net.off.add("far")
    for _ in range(4):
        near.look()
    assert near.runtime.stats.sources["far"].reachable is False
    after = near.runtime.services.look().services
    assert [s.key for s in after] == before and "source:far" not in before
    assert all(s.state in ("ok", "off") for s in after if s.key in ("downloads", "library"))
    assert "Calm Tide" in near.names()  # it may come back in an hour


def test_after_thirty_days_the_games_of_a_silent_friend_are_set_aside(
    net: Net, pair: tuple[Bridge, Bridge], monkeypatch: pytest.MonkeyPatch
) -> None:
    near, _ = pair
    let(near, "far", everyone=True)
    assert near.take("Calm Tide").status_code == 200
    held = near.runtime.cache
    assert held is not None and len(held.kept()) == 1
    net.off.add("far")
    near.look()
    assert "Calm Tide" in near.names()
    now = time.time()
    monkeypatch.setattr("lantern_bridge.shares.time.time", lambda: now + SILENCE + 60)
    near.look()
    assert near.names() == ["Paper Boat"] and near.error("far") == SILENT
    monkeypatch.setattr("lantern_bridge.shares.time.time", lambda: now + SILENCE + 2 * 86400)
    held.tend()
    assert held.kept() == []  # what was kept of them goes too, a day later
    net.off.clear()
    near.look()
    assert "Calm Tide" in near.names()


# -- the file ---------------------------------------------------------------------------------------------


def test_the_file_keeps_what_it_does_not_know(tmp_path: Path) -> None:
    shares = Shares(tmp_path)
    shares.keep(Share("leo", "Leo's", GAMES, titles=frozenset({TIDE})))
    shares.show("far", Readers(accounts=frozenset({"lea"})))
    document = json.loads((tmp_path / FILE).read_text("utf-8"))
    assert document["schema"] == 1
    document |= {"later": 1}
    document["given"][0]["until"] = 5
    (tmp_path / FILE).write_text(json.dumps(document), "utf-8")
    again = Shares(tmp_path)
    assert again.of("leo") == shares.of("leo") and again.readers("far").accounts == {"lea"}
    again.forget("lea")
    kept = json.loads((tmp_path / FILE).read_text("utf-8"))
    assert kept["later"] == 1 and kept["given"][0]["until"] == 5 and kept["received"][0]["accounts"] == []


@pytest.mark.parametrize("text", ["{", "[]", '{"schema": 2, "given": [], "received": []}', '{"schema": true}'])
def test_a_file_that_cannot_be_read_shows_nothing_and_stays(net: Net, tmp_path: Path, giver: Bridge, text: str) -> None:
    near = Bridge(net, tmp_path, "near", friends=("far",))
    near.put("Paper Boat", "0100ABCD00070000")
    give(giver, EVERYTHING)
    near.join(giver)
    near.look()
    lea = player(near, "lea")
    near.accounts.create_user("tom", ("library", "messages"))
    near.accounts.add_token("tom-token", "tom", "Handheld", ["library"])
    let(near, "far", everyone=True)
    path = near.folder / "state" / FILE
    path.write_text(text, "utf-8")
    near.runtime.shares.__init__(near.folder / "state")  # type: ignore[misc]
    assert near.runtime.shares.locked
    assert seen(near, lea) == []  # it could be a bridge's
    assert seen(near, {"Authorization": "Bearer tom-token"}) == ["Paper Boat"]
    with pytest.raises(OSError, match="left as it is"):
        let(near, "far", everyone=True)
    assert path.read_text("utf-8") == text


def test_what_is_gone_is_forgotten(tmp_path: Path) -> None:
    shares = Shares(tmp_path)
    shares.keep(Share("leo", "Leo's"))
    shares.show("far", Readers(accounts=frozenset({"lea", "tom"})))
    shares.show("old", Readers(everyone=True))
    shares.settle(["lea"], ["far"])
    assert shares.given() == [] and shares.readers("far").accounts == {"lea"} and not shares.readers("old").everyone


def test_the_name_of_an_account_is_made_of_what_was_typed() -> None:
    assert named("Le Bridge de Léo", ()) == "le-bridge-de-leo"
    assert named("Le Bridge de Léo", ("le-bridge-de-leo", "Le-Bridge-De-Leo-2")) == "le-bridge-de-leo-3"
    assert named("東京", ()) == "bridge"


def test_the_settings_say_whose_bridge_it_is(tmp_path: Path) -> None:
    sources: list[Source] = [FolderSource("f", tmp_path), LanternSource("far", "https://far/", friend=True)]
    config = Config(uid=new_uid(), sources=sources)
    save(tmp_path / "config.toml", config)
    found = load(tmp_path / "config.toml").sources[1]
    assert isinstance(found, LanternSource) and found.friend
    text = (tmp_path / "config.toml").read_text("utf-8")
    for wrong in ('friend = "yes"', 'friend = true\ncopies = "light"'):
        (tmp_path / "config.toml").write_text(text.replace("friend = true", wrong), "utf-8")
        with pytest.raises(ConfigError):
            load(tmp_path / "config.toml")


# -- a large one ------------------------------------------------------------------------------------------


def test_a_thousand_consoles_are_answered_from_what_is_in_memory(pair: tuple[Bridge, Bridge]) -> None:
    near, _ = pair
    let(near, "far", "lea")
    player(near, "lea")
    user, app = near.accounts.user("lea"), next(iter(near.runtime.projection.library.apps()))
    view = near.accounts.sights.of("lea", None)
    assert view is None  # nothing is hidden from her: the whole list is hers, at no cost
    let(near, "far")
    began = time.perf_counter()
    for _ in range(1000):
        limit = near.accounts.limit(user)
        for _ in range(100):
            limit.sight.app(app)
    assert time.perf_counter() - began < 5
    space = near.app.state.admin_pages.space
    assert space.shelves.of(user) is space.shelves.of(near.accounts.user("lea"))


# -- how much a bridge takes in a month --------------------------------------------------------------------


def test_what_a_bridge_takes_is_counted_and_limited(net: Net, tmp_path: Path, giver: Bridge) -> None:
    near = Bridge(net, tmp_path, "near", ("far",))
    give(giver, EVERYTHING)
    near.join(giver, LINK)
    near.look()
    kept, size = giver.runtime.shares, 1_500_000
    assert near.take("Calm Tide").status_code == 200
    assert kept.volume(LINK) == Volume(month=size)
    assert kept.spent(LINK) is None
    kept.keep(replace(kept.given()[0], monthly_gib=1))
    kept.took(LINK, 1 << 30)
    until = kept.spent(LINK)
    assert until is not None and 0 < until - time.time() <= 31 * 86400 + 3600
    # Its files are refused, and nothing else is: it is said here for what it is, and the console asks again
    answer = near.take("Moss Town")
    assert answer.status_code == 503 and 0 < int(answer.headers["Retry-After"]) <= 3600
    shop = near.shop("far")
    assert shop.spent_until == pytest.approx(until, abs=1)
    before = len(net.asked)
    assert near.take("Moss Town").status_code == 503 and len(net.asked) == before
    near.look()
    assert near.error("far") is None and "Moss Town" in near.names()
    assert near.take("Calm Tide").status_code == 200  # kept here
    # More is allowed over there: it goes on at its next look
    kept.keep(replace(kept.given()[0], monthly_gib=0))
    near.look()
    assert shop.spent_until is None and near.take("Moss Town").status_code == 200


def taken_whole(bridge: Bridge, name: str, who: dict[str, str], on_piece: Callable[[], object] = lambda: None) -> int:
    """How much of a game leaves for who asks for all of it in one request; `on_piece`: called at each that does."""
    app = next(a for a in bridge.runtime.projection.library.apps() if a.name == name)
    scope = {
        "type": "http", "http_version": "1.1", "method": "GET", "scheme": "https", "path": app.file,
        "raw_path": app.file.encode(), "query_string": b"", "root_path": "", "client": ("192.0.2.9", 5000),
        "server": (bridge.name, 443), "headers": [(b"host", bridge.name.encode()), *(
            (k.lower().encode(), v.encode()) for k, v in who.items())],
    }  # fmt: skip
    left = 0

    async def receive() -> dict[str, Any]:
        await asyncio.sleep(60)
        return {"type": "http.disconnect"}

    async def send(message: Any) -> None:
        nonlocal left
        if size := len(message.get("body", b"")):
            left += size
            on_piece()

    async def ask_it() -> None:
        with contextlib.suppress(UpstreamError, ExceptionGroup):  # the answer stops short
            await bridge.app(scope, receive, send)

    asyncio.run(ask_it())
    return left


@pytest.fixture
def wide(giver: Bridge) -> dict[str, str]:
    """A link to a bridge that gives a game of 48 MiB; what the other one shows."""
    (giver.games / "Wide Bay [0100ABCD000D0000][v0].nsp").write_bytes(b"w" * WIDE)
    giver.runtime.cycle()
    give(giver, EVERYTHING)
    giver.accounts.add_token("link-token", LINK, "Their bridge", ["library"])
    return {"Authorization": "Bearer link-token"}


def test_a_download_that_goes_on_ends_when_the_link_is_cut(giver: Bridge, wide: dict[str, str]) -> None:
    assert taken_whole(giver, "Wide Bay", wide) == WIDE
    cut: list[int] = []

    def on_piece() -> None:
        if not cut:
            cut.append(1)
            giver.accounts.delete_user(LINK)

    assert taken_whole(giver, "Wide Bay", wide, on_piece) < WIDE // 4


def test_a_download_that_goes_on_ends_with_the_month(giver: Bridge, wide: dict[str, str]) -> None:
    kept = giver.runtime.shares
    kept.keep(replace(kept.given()[0], monthly_gib=1))
    kept.took(LINK, (1 << 30) - (4 << 20))
    left = taken_whole(giver, "Wide Bay", wide)
    assert 4 << 20 <= left < WIDE // 2 and kept.spent(LINK) is not None
    assert taken_whole(giver, "Wide Bay", wide) < 4096  # the refusal
    # a console here is no link: nothing ends it
    assert taken_whole(giver, "Wide Bay", player(giver, "lea")) == WIDE


def test_a_console_is_not_counted_nor_a_copy_for_a_mirror(giver: Bridge) -> None:
    give(giver, EVERYTHING)
    assert giver.take("Calm Tide").status_code == 200
    assert giver.runtime.shares.volume(LINK) == Volume()
    giver.runtime.shares.took("console", 5)
    giver.runtime.shares.note_volumes(now_too=True)
    assert giver.runtime.shares.volume("console") == Volume()


def test_a_bridge_gets_no_grant(giver: Bridge) -> None:
    """A mirror would give it the files, and count nothing."""
    give(giver, EVERYTHING)
    with pytest.raises(ProblemError) as refused:
        giver.lantern.h_grant(None, Account(name=LINK), ["0" * 64])
    assert refused.value.status == 404


def test_a_month_ends_and_what_was_counted_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    now = [datetime(2026, 12, 31, 23, 50).timestamp()]
    monkeypatch.setattr(time, "time", lambda: now[0])
    kept = Shares(tmp_path)
    kept.keep(Share(LINK, "Near", EVERYTHING, monthly_gib=2))
    kept.took(LINK, 1 << 30)
    kept.note_volumes()
    kept.took(LINK, 1 << 30)
    assert kept.volume(LINK) == Volume(2 << 30, 0, 2 << 30)
    assert kept.spent(LINK) == datetime(2027, 1, 1).timestamp()
    assert json.loads((tmp_path / "shares.json").read_text())["given"][0]["took"] == {"2026-12": 1 << 30}
    kept.close()
    kept = Shares(tmp_path)
    assert kept.volume(LINK).month == 2 << 30 and kept.given()[0].monthly_gib == 2
    now[0] += 900
    assert kept.volume(LINK) == Volume(0, 2 << 30, 2 << 30) and kept.spent(LINK) is None
    kept.took(LINK, 7)
    now[0] = datetime(2027, 2, 3).timestamp()
    kept.took(LINK, 9)
    kept.note_volumes(now_too=True)
    assert json.loads((tmp_path / "shares.json").read_text())["given"][0]["took"] == {"2027-02": 9, "2027-01": 7}
    kept.forget(LINK)
    assert kept.volume(LINK) == Volume()


def test_what_is_counted_waits_for_a_disk_that_does_not_take_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = Shares(tmp_path)
    kept.keep(Share(LINK, "Near", EVERYTHING))
    kept.took(LINK, 11)
    with monkeypatch.context() as broken:
        broken.setattr(os, "open", lambda *_: (_ for _ in ()).throw(OSError("full")))
        kept.note_volumes(now_too=True)
    assert kept.volume(LINK).month == 11
    kept.note_volumes(now_too=True)
    assert kept.volume(LINK).month == 11 and not kept._taken


@pytest.mark.parametrize("told", ["2020-01-01T00:00:00Z", "2999-01-01T00:00:00Z", "soon", 5, None])
def test_a_time_another_bridge_tells_is_not_believed_blindly(told: object) -> None:
    assert read_neighbour({"schema": 1, "spent_until": told}).spent_until is None
