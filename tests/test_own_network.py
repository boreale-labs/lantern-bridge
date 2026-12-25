# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The network activity of an account, on its own page: what its consoles took, how fast, what held them back."""

from __future__ import annotations

import json
import sqlite3
import time
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from lantern.server.activity import StoredActivity

from lantern_bridge.account import diary as module
from lantern_bridge.account import own_network
from lantern_bridge.account.diary import DAY, HOUR, Diary
from lantern_bridge.admin import presets
from lantern_bridge.network import MINUTE, Network, Span, Took, yours
from test_account_pages import _bridge, _operator, _pair, _post, _signed
from test_network import MB, Clock, _minutes, clock, network  # noqa: F401  (fixtures)

FREE = Took(60 * MB, 10.0, "free")


def _hour(back: int = 0) -> int:
    return (int(time.time()) // HOUR - back) * HOUR


def test_what_held_one_console_back() -> None:
    def said(state: str, *, crowded: bool = False, sent: int = 400 * MB, shop: float = 0.0, held: float = 0.0) -> str:
        return yours(Span(sent=sent, busy=50.0, shop=shop, held=held), state, crowded=crowded)

    assert said("line", crowded=True, sent=1) == ""
    assert said("consoles") == "free" and said("line") == "others" and said("bridge") == "server"
    assert said("shared", crowded=True) == "place"
    assert said("shared") == "free"  # another place is full, not this one
    assert said("fine", shop=40.0) == "server"
    assert said("shop") == "free"  # the others wait for a shop, this one does not
    assert said("line", held=40.0) == "limit"


def test_each_minute_is_told_once_with_what_held_it_back(network: Network, clock: Clock) -> None:  # noqa: F811
    told: list[tuple[int, dict[str, Took]]] = []
    network.heard = lambda at, took: told.append((at, dict(took)))
    network.line = 30 * MB
    began = int(clock.at)
    _minutes(network, clock, 1, 8)
    _minutes(network, clock, 1, 12, 12, 12)
    network.flush()
    assert [at - began for at, _ in told] == [0, 60]
    assert told[0][1]["d_0"].held == "free" and told[0][1]["d_0"].sent == 400 * MB
    assert {one.held for one in told[1][1].values()} == {"others"} and len(told[1][1]) == 3


def test_a_listener_that_fails_does_not_stop_the_measurements(network: Network, clock: Clock) -> None:  # noqa: F811
    def broken(at: int, took: object) -> None:
        raise ValueError

    network.heard = broken
    _minutes(network, clock, 2, 8)
    assert len(network.past(MINUTE, 0)) >= 2


def test_the_minutes_add_up_by_hour_and_go_with_the_days(tmp_path: Path) -> None:
    kept = Diary(tmp_path / "diary.sqlite3", 30)
    for minute in range(3):
        kept.took(_hour(1) + minute * 60, [("lea", "d_1", "Switch", FREE), ("zoe", "d_2", "Hers", FREE)])
    kept.took(_hour(1) + 600, [("lea", "d_1", "Living room", Took(MB, 5.0, "others"))])
    kept.took(_hour(1) + 660, [("lea", "d_1", "Living room", Took(MB, 5.0, ""))])
    (hour,) = kept.hours("lea", "", 0)
    assert (hour.sent, hour.busy, hour.device) == (182 * MB, 40.0, "Living room")
    assert hour.held == {"free": 3, "others": 1}
    kept.took(_hour(31 * 24), [("lea", "d_1", "Switch", FREE)])
    kept.purge(module._at(time.time() - 30 * DAY))
    assert len(kept._db.execute("SELECT 1 FROM hours").fetchall()) == 2  # type: ignore[union-attr]
    kept.forget("lea")
    assert not kept.hours("lea", "", 0) and kept.hours("zoe", "", 0)
    kept.close()
    off = Diary(tmp_path / "diary.sqlite3", 0)  # nothing is kept any more: what was there goes at once
    assert off._db is not None and not off._db.execute("SELECT 1 FROM hours").fetchall()
    off.took(_hour(), [("lea", "d_1", "Switch", FREE)])
    assert not off._db.execute("SELECT 1 FROM hours").fetchall()
    off.close()


def test_a_file_from_before_keeps_its_lines(tmp_path: Path) -> None:
    path = tmp_path / "diary.sqlite3"
    kept = Diary(path, 30)
    kept.add(StoredActivity("a", "lea", "signed_in", module._at(time.time()), "Switch", "d_1"), "")
    kept.close()
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE hours")
        db.execute("DROP TABLE lasted")
    db.close()
    kept = Diary(path, 30)
    kept.took(_hour(), [("lea", "d_1", "Switch", FREE)])
    assert len(kept.lines("lea", "")) == 1 and len(kept.hours("lea", "", 0)) == 1
    kept.close()


def test_the_pieces_of_a_download_that_overlap_count_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kept = Diary(tmp_path / "diary.sqlite3", 30)
    kept.add(StoredActivity("a", "lea", "download", module._at(time.time()), "Switch", "d_1", "switch", "T1"), "")
    now = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    kept._flushed = now[0]
    for began, now[0] in ((1000.0, 1010.0), (1005.0, 1012.0), (1001.0, 1020.0), (1025.0, 1030.0), (1100.0, 1110.0)):
        kept.sent("lea", "d_1", "T1", "base", 20 * MB, began=began)
        kept.flush()
    (line,) = kept.lines("lea", "")
    assert kept.lasted("lea", "") == {"a": 40.0}
    assert line.seconds == 40.0 and line.rate == 2.5 * MB  # 30 s without a stop, then 10 s
    kept.close()


def test_the_periods_follow_the_days_kept() -> None:
    assert own_network.offered(30) == [("day", 1), ("week", 7), ("all", 30)]
    assert own_network.offered(7) == [("day", 1), ("week", 7)] and own_network.offered(1) == [("day", 1)]
    assert own_network.asked("all", 7) == "day" and own_network.asked("week", 30) == "week"


def test_the_page_shows_their_own_consoles_and_nobody_elses(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    accounts, runtime = app.state.accounts, app.state.runtime
    _pair(app, "lea", "Switch", presets.PRESETS["full"])
    _pair(app, "zoe", "Hers", ("library",))
    mine, other = accounts.devices("lea")[0], accounts.devices("zoe")[0]
    browser = _signed(app)
    assert "Your consoles downloaded nothing over this period." in browser.get("/account/activity").text
    # as the measurements tell it, at the end of each minute
    for minute in range(6):
        runtime.network.heard(_hour(1) + minute * 60, {mine.id: Took(300 * MB, 50.0, "others"), "gone": FREE})
        runtime.network.heard(_hour(30) + minute * 60, {other.id: FREE})
    page = browser.get("/account/activity").text
    assert "Mostly held back by others downloading at the same time" in page and 'class="tight"' in page
    assert "1.7\u00a0GiB downloaded, at 5.7\u00a0MiB/s." in page and "Hers" not in page
    assert "?period=week" in page and "?period=all" in page
    theirs = _signed(app, "zoe", "198.51.100.1")
    assert "Your consoles downloaded nothing" in theirs.get("/account/activity").text
    freely = theirs.get("/account/activity?period=week").text
    assert "Nothing on this server held your downloads back" in freely
    assert "What your console says of its speed" in freely  # the way to what the server cannot see
    assert _operator(app).get("/admin/activity/network").status_code == 200
    copy = zipfile.ZipFile(BytesIO(browser.get("/account/export").content))
    (hour,) = json.loads(copy.read("account.json"))["network_activity"]
    assert hour["device"] == "Switch" and hour["received"] == 1800 * MB and hour["minutes"] == {"others": 6}
    assert _post(browser, "/account/activity/erase").status_code == 303
    assert "Your consoles downloaded nothing" in browser.get("/account/activity").text


def test_nothing_of_a_deleted_account_is_left(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _pair(app, "lea", "Switch", presets.PRESETS["full"])
    device = app.state.accounts.devices("lea")[0]
    app.state.runtime.network.heard(_hour(), {device.id: FREE})
    app.state.accounts.delete_user("lea")
    assert not app.state.runtime.diary._db.execute("SELECT 1 FROM hours").fetchall()
