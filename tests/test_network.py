# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The measurements of the downloads: where the time goes, what holds the consoles back, and what is kept of it."""

from __future__ import annotations

import asyncio
import os
import sqlite3
import stat
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.uid import new_uid

from lantern_bridge import network as module
from lantern_bridge.admin import words
from lantern_bridge.admin.presets import PRESETS
from lantern_bridge.app import make_app
from lantern_bridge.config import Config, ConfigError, FolderSource, Source, load, save
from lantern_bridge.game_cache import GameCache, Remote
from lantern_bridge.network import DAY, HOUR, MINUTE, Network, Span, Times, Usual, held, judge, learn, network_of
from test_admin import _admin, _client

MB = 1_000_000
LINE = 125 * MB  # 1 Gb/s


class Clock:
    """The time of the module: it goes on when told to."""

    def __init__(self) -> None:
        self.at = 1_800_000_000.0 // DAY * DAY  # midnight
        self.cpu = 0.0

    def time(self) -> float:
        return self.at

    monotonic = perf_counter = time

    def process_time(self) -> float:
        return self.cpu


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(module, "time", clock)
    return clock


@pytest.fixture
def network(tmp_path: Path, clock: Clock) -> Iterator[Network]:
    kept = Network(tmp_path)
    yield kept
    kept.close()


def _take(
    network: Network,
    clock: Clock,
    machine: str,
    sent: int,
    seconds: float,
    *,
    address: str = "192.168.1.20",
    disk: float = 0.0,
    shop: float = 0.0,
    source: str = "games",
) -> None:
    """One download that begins now; the clock ends where it began."""

    async def go() -> None:
        began = clock.at
        flow = network.flow(machine, address)
        flow.decided(source, sent, remote=bool(shop), waited=0.0, took=0.001)
        clock.at += disk + shop
        flow.got(disk + shop, disk=disk, shop=shop)
        flow.first()
        clock.at += seconds - disk - shop
        flow.gave(sent, seconds - disk - shop)
        flow.end()
        clock.at = began

    asyncio.run(go())


def _minutes(network: Network, clock: Clock, count: int, *rates: float, **how: Any) -> None:
    """Whole minutes in which each console takes its rate, in MB/s."""
    for _ in range(count):
        for n, rate in enumerate(rates):
            _take(network, clock, f"device:d_{n}", int(rate * 50 * MB), 50.0, **how)
        clock.at += MINUTE
        network.flush()


# -- the figures --------------------------------------------------------------------------------------


def test_times_keep_their_half_and_their_worst() -> None:
    times = Times()
    assert times.within(0.5) is None and Times.read(times.text()) == times
    for _ in range(90):
        times.note(0.010)
    for _ in range(10):
        times.note(1.0)
    half, worst = times.within(0.5), times.within(0.95)
    assert half is not None and 0.010 <= half <= 0.0142 and worst is not None and 1.0 <= worst <= 1.42
    twice = Times.read(times.text())
    twice.add(times)
    assert len(twice) == 200 and twice.within(0.5) == half
    times.note(1e9)
    assert max(times.counts) == module.STEPS - 1


def test_a_network_is_never_a_whole_address() -> None:
    assert network_of("192.168.1.20") == "192.168.1.0/24" == network_of("::ffff:192.168.1.99")
    assert network_of("2001:db8:1:2:3:4:5:6") == "2001:db8:1:2::/64" == network_of("2001:db8:1:2::9%eth0")
    assert network_of("testclient") == ""


# -- the verdict --------------------------------------------------------------------------------------


def _span(rate: float = 50, seconds: float = 60, **more: Any) -> Span:
    return Span(seconds=seconds, sent=int(rate * seconds * MB), **{"send": 100.0, "consoles": 5, **more})


def _slow_answers() -> Times:
    times = Times()
    times.note(0.4)
    return times


@pytest.mark.parametrize(
    ("whole", "expected"),
    [
        (_span(rate=0.01), "quiet"),
        (_span(cpu=59.0, asked=_slow_answers()), "bridge"),
        (_span(cpu=59.0), "fine"),  # a busy core that lets nobody wait is no trouble
        (_span(shop=300.0), "shop"),
        (_span(disk=300.0), "disk"),
        (_span(disk=300.0, cpu=50.0), "fine"),  # the processor may be what makes the reading slow
        (_span(decide=80.0), "decide"),
        (_span(rate=110), "line"),
        (_span(rate=110, consoles=1), "fine"),  # one console that fast has nobody to share with
    ],
)
def test_what_is_tight_is_said_along_the_way_of_the_bytes(whole: Span, expected: str) -> None:
    assert judge(whole, {}, {}, LINE) == expected
    assert expected != "line" or judge(whole, {}, {}, 0) == "fine"  # nobody said what the line can do


def test_consoles_are_compared_with_their_own_usual_speed() -> None:
    def said(*parts: float) -> str:
        """Consoles usually at 10, 35, 30 and 40 MB/s, at this part of it."""
        usual = [10.0, 35.0, 30.0, 40.0][: len(parts)]
        spans = {
            f"c{n}": Span(busy=50.0, sent=int(u * p * 50 * MB))
            for n, (u, p) in enumerate(zip(usual, parts, strict=True))
        }
        return judge(_span(), spans, {f"c{n}": Usual(u * MB, 9, 0.0) for n, u in enumerate(usual)}, 0)

    assert said(1, 0.9, 1.1, 0.85) == "consoles"
    assert said(1, 1, 1, 0.3) == "console"
    assert said(0.5, 0.4, 0.5, 0.9) == "shared"
    assert said(0.4) == "fine"  # alone, it may be anything
    assert judge(_span(), {"new": Span(busy=50.0, sent=100 * MB)}, {}, 0) == "fine"


def test_a_usual_speed_is_quick_to_rise_and_slow_to_fall() -> None:
    usual = learn(None, 10.0, 1.0)
    assert usual == Usual(10.0, 1, 1.0)
    assert learn(usual, 30.0, 2.0).rate == 20.0 and learn(usual, 5.0, 2.0).rate == pytest.approx(9.9)


def test_a_verdict_is_said_once_it_held() -> None:
    def after(*states: str, sending: bool = True) -> tuple[str, float | None]:
        return held([(n * 60, s) for n, s in enumerate(states)], sending=sending)

    assert after() == ("measuring", None) and after(sending=False) == ("quiet", None)
    assert after("line", "line", "line") == ("measuring", None)
    assert after("fine", "line", "line", "line", "line") == ("line", 60.0)
    assert after("line", "line", "fine", "line", "line", "line") == ("line", 0.0)  # one minute off does not end it
    assert after("line", "line", "fine", "fine", "line", "line", "line", "line") == ("line", 240.0)
    assert after("line", "shop", "line", "disk", "line") == ("fine", None)
    assert after("line", "line", "line", "quiet", "quiet", sending=False) == ("quiet", None)


# -- measuring ----------------------------------------------------------------------------------------


def test_a_full_line_is_found_and_teaches_nothing_of_the_consoles(network: Network, clock: Clock) -> None:
    _minutes(network, clock, 5, 10, 30, 40)
    now = network.now()
    assert now.state == "consoles" and [round((c.usual or 0) / MB) for c in now.consoles] == [40, 30, 10]
    assert now.full_at is None
    network.line = 60 * MB
    _minutes(network, clock, 5, 8, 26, 34)
    now = network.now()
    assert now.state == "line" and now.since == clock.at - 5 * MINUTE and now.full_at == 2
    assert [round((c.usual or 0) / MB) for c in now.consoles] == [40, 30, 10]  # as before the line was full
    assert now.whole.consoles == 3 and {c.net for c in now.consoles} == {"192.168.1.0/24"}


def test_the_shop_that_is_waited_for_is_named(network: Network, clock: Clock) -> None:
    _minutes(network, clock, 4, 5, source="far", shop=40.0)
    now = network.now()
    assert now.state == "shop" and now.source == "far"
    assert now.whole.remote == now.whole.sent == 4 * 250 * MB
    assert now.consoles[0].usual is None  # it waited for the shop: nothing is known of the console


def test_a_console_is_busy_once_whatever_the_number_of_its_connections(network: Network, clock: Clock) -> None:
    async def go() -> None:
        flows = [network.flow("device:d_1", "192.168.1.20") for _ in range(4)]
        for flow in flows:
            flow.decided("games", 100 * MB, remote=False, waited=0.0, took=0.0)
        clock.at += 10
        for flow in flows:
            flow.gave(100 * MB, 10.0)
        assert network.downloading() == 1
        for flow in flows:
            flow.end()
            flow.end()  # twice is once

    asyncio.run(go())
    (console,) = network.now().consoles
    assert console.rate == 40 * MB and network.downloading() == 1 and network.total.cut == 0


def test_the_moments_between_two_pieces_are_the_way_out_s(network: Network, clock: Clock) -> None:
    """The system takes a piece at once, the console asks for the next one when it has it: the bridge only waited."""

    async def go() -> None:
        for _ in range(100):
            flow = network.flow("device:d_1", "192.168.1.20")
            clock.at += 0.004
            flow.decided("games", 2 * MB, remote=False, waited=0.0, took=0.004)
            flow.gave(2 * MB, 0.0)
            flow.end()
            clock.at += 0.196

    asyncio.run(go())
    now = network.now()
    assert now.state != "decide" and now.whole.share("decide") == pytest.approx(0.02, rel=0.05)
    assert now.whole.share("send") > 0.9
    assert now.consoles[0].rate == pytest.approx(10 * MB, rel=0.05)
    clock.at += 60
    assert network.downloading() == 0  # nothing was asked for since: it has stopped


def test_how_a_download_ends_badly(network: Network) -> None:
    async def go() -> None:
        network.flow("device:d_1", "192.168.1.20").end()  # not a file: nothing is counted
        cut = network.flow("device:d_1", "192.168.1.20")
        cut.decided("games", 100, remote=False, waited=0.0, took=0.0)
        cut.gave(10, 0.0)
        cut.end()
        for how in ("refused", "source", "server"):
            flow = network.flow("device:d_2", "192.168.1.20")
            flow.decided("games", 100, remote=False, waited=0.0, took=0.0)
            flow.failed(how)
            flow.end()

    asyncio.run(go())
    total = network.total
    assert (total.cut, total.refused, total.source, total.server, total.requests) == (1, 1, 1, 1, 4)


def test_a_crowd_of_networks_is_counted_together(
    network: Network, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "MOST", 3)
    for n in range(9):
        _take(network, clock, f"addr:192.0.{n}.1", MB, 1.0, address=f"192.0.{n}.1")
    kinds = [key for kind, key in network._minute.spans if kind == "net"]
    assert len(kinds) == 4 and "" in kinds and not network.now().consoles


# -- what is kept --------------------------------------------------------------------------------------


def test_minutes_become_hours_then_days_and_lose_the_consoles(network: Network, clock: Clock) -> None:
    begun = int(clock.at)
    _minutes(network, clock, 3, 10, 20)
    clock.at = begun + 30 * HOUR
    network.flush()
    hours = network.past(HOUR, begun)
    assert hours[begun, ""].sent == 3 * 1500 * MB and hours[begun, ""].states["consoles"] == 2
    assert hours[begun, ""].seconds >= 3 * MINUTE and len(hours[begun, ""].first) == 6
    assert network.past(DAY, begun)[begun, ""].sent == 3 * 1500 * MB
    assert network.past(DAY, begun, "source").keys() == {(begun, "games")}
    assert not network.past(HOUR, begun, "console") and len(network.past(MINUTE, begun, "console")) == 6
    clock.at += 2 * DAY
    network.flush()
    assert not network.past(MINUTE, begun, "console") and network.usual("device:d_1") is not None
    clock.at += 91 * DAY
    network.flush()
    assert (begun, "") not in network.past(HOUR, begun)
    assert network.past(DAY, begun)[begun, ""].sent and network.usual("device:d_1") is None


def test_the_bars_add_up_whatever_was_added_up_already(network: Network, clock: Clock) -> None:
    begun = int(clock.at)
    for _ in range(27):
        _minutes(network, clock, 1, 10)
        clock.at += 59 * MINUTE
        network.flush()
    _minutes(network, clock, 2, 10)
    each = 500 * MB
    day, week = network.bars(900, 96), network.bars(DAY, 7)
    assert len(day) == 96 and sum(s.sent for _, s in day if s is not None) == 25 * each
    assert [s.sent if s is not None else None for _, s in week] == [None] * 5 + [24 * each, 5 * each]
    hours = network.bars(HOUR, 28)
    assert [s.sent for _, s in hours if s is not None] == [each] * 27 + [2 * each] and hours[0][0] == begun
    assert network.by_key("source", DAY, begun)["games"].sent == 29 * each


def test_a_restart_goes_on_in_the_same_minute(tmp_path: Path, clock: Clock) -> None:
    first = Network(tmp_path)
    _take(first, clock, "device:d_1", 40 * MB, 2.0)
    clock.at += 5
    first.close()
    second = Network(tmp_path)
    _take(second, clock, "device:d_1", 40 * MB, 2.0)
    clock.at += MINUTE
    second.flush()
    (span,) = second.past(MINUTE, 0).values()
    assert span.sent == 80 * MB and span.requests == 2
    second.close()
    if os.name != "nt":
        assert stat.S_IMODE((tmp_path / module.FILE).stat().st_mode) == 0o600


def test_a_file_of_a_newer_bridge_or_a_broken_one_is_left_alone(tmp_path: Path, clock: Clock) -> None:
    with sqlite3.connect(tmp_path / module.FILE) as db:
        db.execute("CREATE TABLE later (x)")
        db.execute("PRAGMA user_version = 9")
    db.close()
    before = (tmp_path / module.FILE).read_bytes()
    kept = Network(tmp_path)
    assert not kept.usable
    _minutes(kept, clock, 5, 10)
    assert kept.now().state == "consoles" and kept.past(MINUTE, 0) == {}  # measured all the same
    kept.close()
    assert (tmp_path / module.FILE).read_bytes() == before
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / module.FILE).write_bytes(b"not a database" * 100)
    assert not Network(tmp_path / "other").usable


def test_nothing_is_left_of_a_console_that_goes(network: Network, clock: Clock) -> None:
    _minutes(network, clock, 2, 10, 20)
    network.forget("d_0")
    assert network.usual("device:d_0") is None and [c.key for c in network.now().consoles] == ["device:d_1"]
    clock.at += MINUTE
    network.flush()
    assert {key for _, key in network.past(MINUTE, 0, "console")} == {"device:d_1"}


# -- the bridge --------------------------------------------------------------------------------------------


def _bridge(tmp_path: Path, *sources: Source, **more: Any) -> tuple[TestClient, dict[str, str], str]:
    """A bridge with a game, a console paired, and the address of the game's file."""
    config = Config(uid=new_uid(), name="Shelf", atlas=False, announce=False, sources=list(sources), **more)
    client = TestClient(make_app(config, tmp_path / "state", run=False), client=("192.168.1.20", 50000))
    state: Any = client.app.state  # type: ignore[attr-defined]
    while state.runtime.cycle(batch=5):
        pass
    state.accounts.create_user("noah", PRESETS["full"])
    token, _ = state.accounts.issue("noah", "Living room", PRESETS["full"])
    headers = {"Authorization": f"Bearer {token}"}
    items = client.get("/api/lantern/v1/apps", headers=headers).json()["items"]
    return client, headers, items[0]["file"]


def _folder(tmp_path: Path, size: int = 3 << 20) -> FolderSource:
    games = tmp_path / "games"
    games.mkdir()
    (games / "Aurora Quest [0100AAAA00000000][v0].nsp").write_bytes(os.urandom(size))
    return FolderSource("games", games)


def test_a_download_is_measured_and_only_totals_go_to_the_metrics(tmp_path: Path) -> None:
    client, headers, file = _bridge(tmp_path, _folder(tmp_path), metrics=True, line_mbps=1000)
    network: Network = client.app.state.network  # type: ignore[attr-defined]
    whole = client.get(file, headers=headers)
    part = client.get(file, headers={**headers, "Range": "bytes=0-99"})
    assert len(whole.content) == 3 << 20 and part.status_code == 206 and part.content == whole.content[:100]
    assert client.head(file, headers=headers).status_code == 200
    assert client.get(file).status_code == 401
    total = network.total
    assert total.sent == (3 << 20) + 100 and total.requests == 2 and total.refused == 1 and total.cut == 0
    assert len(total.first) == 2 and total.decide > 0 and total.disk > 0 and total.remote == 0
    assert network.sources["games"].sent == total.sent and network.line == LINE
    text = client.get("/metrics").text
    assert f'lantern_bridge_source_sent_bytes_total{{source="games"}} {total.sent}\n' in text  # every digit
    assert 'lantern_bridge_download_errors_total{kind="refused"} 1' in text
    assert 'lantern_bridge_first_byte_seconds_bucket{le="+Inf"} 2' in text
    assert "lantern_bridge_line_bytes_per_second 125000000" in text
    assert "192.168" not in text and "Living room" not in text and "device:" not in text


def test_revoking_a_console_erases_its_measurements(tmp_path: Path) -> None:
    client, headers, file = _bridge(tmp_path, _folder(tmp_path))
    state: Any = client.app.state  # type: ignore[attr-defined]
    client.get(file, headers=headers)
    assert len(state.network.now().consoles) == 1
    state.accounts.delete_user("noah")
    assert not state.network.now().consoles


def test_a_question_is_asked_while_files_leave(tmp_path: Path) -> None:
    async def go() -> None:
        network = Network(tmp_path)
        network._ask()  # nobody downloads: nobody waits
        flow = network.flow("device:d_1", "192.168.1.20")
        network._ask()
        until = time.monotonic() + 5
        while not len(network.total.asked) and time.monotonic() < until:  # noqa: ASYNC110  (nothing to wait on)
            await asyncio.sleep(0.01)
        assert len(network.total.asked) == 1
        flow.end()
        network.close()

    asyncio.run(go())


def test_a_shop_is_timed_and_a_game_read_again_is_counted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from lantern_bridge.config import CachePlan
    from test_game_cache import GAME, PIECE, Far, _disk

    monkeypatch.setattr("lantern_bridge.game_cache.PIECE", PIECE)
    monkeypatch.setattr("lantern_bridge.game_cache.TAKES", PIECE)
    _disk(monkeypatch, 1 << 40, 1 << 39)
    network, cache = Network(tmp_path), GameCache(tmp_path)
    cache.meter = network.read
    cache.configure(CachePlan())

    def take(remote: Remote) -> float:
        async def go() -> float:
            sending = cache.send(remote, 0, remote.size, "device:d_1")
            async for _ in sending:
                pass
            sending.close()
            return sending.shop

        return asyncio.run(go())

    assert take(Far().remote) > 0
    assert network.sources["shop"].read == len(GAME) and network.total.again == 0 and network.total.reading > 0
    game = next(iter(cache._games.values()))
    cache._miss([game], time.time())  # as when it makes room for another
    cache._delete([cache._games.pop(game.sha256)])
    cache.close()
    cache = GameCache(tmp_path)  # it is still known after a restart
    cache.meter = network.read
    cache.configure(CachePlan())
    take(Far().remote)
    assert network.total.read == 2 * len(GAME) and network.total.again == len(GAME) == cache.standing().again
    cache.close()
    network.close()


def test_the_line_is_a_setting(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    save(path, Config(uid=new_uid()))
    assert "line_mbps" not in path.read_text(encoding="utf-8") and load(path).line_mbps == 0
    save(path, Config(uid=new_uid(), line_mbps=300))
    assert load(path).line_mbps == 300
    for bad in ("-1", "true", "1.5", "2000000"):
        path.write_text(f'schema = 1\nuid = "{new_uid()}"\nline_mbps = {bad}\n', encoding="utf-8")
        with pytest.raises(ConfigError, match="line_mbps"):
            load(path)


# -- the page ------------------------------------------------------------------------------------------


def _pages(tmp_path: Path) -> tuple[TestClient, Any]:
    """The administration pages of a bridge a console of noah's downloads from."""
    client = _admin(_client(tmp_path))
    state: Any = client.app.state  # type: ignore[attr-defined]
    state.accounts.create_user("noah", PRESETS["full"])
    state.accounts.issue("noah", "Living room", PRESETS["full"])
    return client, state


def _held_back(state: Any, what: str, shop: str = "") -> None:
    """The last minutes, and the last day, when `what` held the consoles back."""
    network: Network = state.network
    (device,) = state.accounts.devices()
    at = int(time.time() // MINUTE) * MINUTE
    network._usual[f"device:{device.id}"] = Usual(8 * MB, 9, at)
    for back in range(6, 0, -1):
        whole = Span(seconds=60, sent=600 * MB, consoles=4, send=50, shop=9, states={what: 1}, remote=300 * MB)
        whole.first.note(0.2)
        whole.asked.note(0.3)
        whole.read, whole.again = 100 * MB, 50 * MB
        minute = module.Minute(at - back * MINUTE, 0.0, 0.0, state=what)
        console = Span(seconds=60, sent=240 * MB, busy=60)
        minute.spans = {module.ALL: whole, ("console", f"device:{device.id}"): console}
        if shop:
            minute.spans["source", shop] = Span(shop=99)
        network._recent.append(minute)
        network._write((module._PUT, [(MINUTE, minute.at, *key, *span.row()) for key, span in minute.spans.items()]))


def test_the_page_of_a_bridge_nobody_downloads_from(tmp_path: Path) -> None:
    client, _ = _pages(tmp_path)
    page = client.get("/admin/activity/network").text
    assert "Nothing is being downloaded" in page and "Nothing was sent over this period." in page
    assert "No paired console downloaded anything" in page and "Held back here" not in page
    assert 'href="/admin/config/speed#f-line_mbps"' in page  # the one thing to say for the rest to be known
    assert 'id="f-line_mbps"' in client.get("/admin/config/speed").text
    assert _client(tmp_path / "other").get("/admin/activity/network").status_code == 303


@pytest.mark.parametrize(
    ("what", "said"),
    [
        ("line", "Your connection is full"),
        ("shop", "attic gives its games slowly"),
        ("disk", "The disk is too slow"),
        ("bridge", "The bridge has too much to do"),
        ("decide", "The bridge takes long to answer"),
        ("shared", "The consoles share a network that is full"),
    ],
)
def test_the_page_says_what_holds_the_downloads_back(tmp_path: Path, what: str, said: str) -> None:
    client, state = _pages(tmp_path)
    state.network.line = 16 * MB
    _held_back(state, what, "attic" if what == "shop" else "")
    page = client.get("/admin/activity/network?fragment=1").text
    assert said in page and page.count("Held back here") == 1 and "<html" not in page
    assert "At their usual speed, 2 consoles fill your connection." in page
    assert "Living room" in page and "7.6\u00a0MiB/s" in page and "1.3\u00a0GiB" in page
    assert 'class="tight"' in page and "read again at the shops" in page


@pytest.mark.parametrize("what", ["consoles", "console", "fine"])
def test_nothing_is_blamed_on_the_bridge_when_it_is_not_in_the_way(tmp_path: Path, what: str) -> None:
    client, state = _pages(tmp_path)
    _held_back(state, what)
    page = client.get("/admin/activity/network").text
    assert "Held back here" not in page and "Nothing held it back for long." in page


def test_the_past_can_be_read_by_week_and_quarter_and_the_consoles_searched(tmp_path: Path) -> None:
    client, state = _pages(tmp_path)
    _held_back(state, "line")
    for period, bars in (("", 96), ("week", 168), ("quarter", 90), ("nonsense", 96)):
        page = client.get(f"/admin/activity/network?period={period}").text
        assert page.count("data-dated") == bars, period
    assert "Living room" in client.get("/admin/activity/network?period=week&q=noah").text
    assert "Nothing matches" in client.get("/admin/activity/network?q=nobody").text
    state.accounts.delete_user("noah")
    assert "Living room" not in client.get("/admin/activity/network").text


def test_a_share_and_a_short_wait_in_words() -> None:
    assert [words.part(n) for n in (0, 0.001, 0.5, 1)] == ["0%", "<1%", "50%", "100%"]
    assert words.milliseconds(0.12, "fr") == "120\u00a0ms" and words.milliseconds(1.44, "fr") == "1,4\u00a0s"
