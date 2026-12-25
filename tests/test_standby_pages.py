# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The page of the standby: the copies accepted, a place taken and given back, and what only the owner may do."""

from __future__ import annotations

import re
import time
from typing import Any

import pytest
from httpx import Response

from lantern_bridge import nearby, standby, standin
from lantern_bridge.admin import _FOLLOWED, attention, words
from lantern_bridge.admin import standby as page
from lantern_bridge.admin.permissions import confirmed, may
from lantern_bridge.config import LanternSource
from neighbourhood import net  # noqa: F401  (a fixture)
from test_age import KEY
from test_standby import Duo, duo, shut  # noqa: F401  (a fixture)

HERE = "/admin/standby"


class Desk:
    def __init__(self, bridge: Any) -> None:
        self.web = bridge.operator()

    def page(self, path: str = HERE) -> str:
        answer = self.web.get(path)
        assert answer.status_code == 200, answer.headers
        return str(answer.text)

    def send(self, path: str, **fields: str) -> Response:
        csrf = re.search(r'name="csrf" value="([^"]+)"', self.page(HERE))
        assert csrf
        answer: Response = self.web.post(HERE + path, data={"csrf": csrf[1], **fields})
        return answer


def _coming(of: standby.Standby) -> standby.Return | None:
    return of.coming


def test_a_bridge_is_accepted_then_its_place_is_taken_and_given_up(duo: Duo) -> None:  # noqa: F811
    attic = Desk(duo.attic)
    assert "Nobody yet" in attic.page()
    duo.turn(duo.standby)
    device = duo.deposit.device
    assert "asks to leave its copies here" in attic.page() and "asks to leave its copies here" in attic.page("/admin/")
    done = attic.send(f"/held/{device}/accept")
    assert done.headers["location"] == f"{HERE}?m=copies_on"
    assert attic.web.get(f"{HERE}/take/{device}").status_code == 404  # nothing to start from yet
    duo.turn(duo.standby)
    form = attic.page(f"{HERE}/take/{device}")
    assert "still answers" in form and 'name="insist"' in form
    duo.fall()
    assert "silent" in attic.page()
    assert 'name="insist"' not in attic.page(f"{HERE}/take/{device}")
    port = str(duo.standins.proposed())
    wrong = attic.send(f"/take/{device}", key="AGE-SECRET-KEY-1", port=port)
    assert wrong.status_code == 400 and standin.WRONG_KEY in wrong.text and "AGE-SECRET-KEY-1" not in wrong.text
    assert standin.NO_PORT in attic.send(f"/take/{device}", key=KEY, port="nine").text
    taken = attic.send(f"/take/{device}", key=KEY, port=port)
    assert taken.status_code == 303 and taken.headers["location"] == f"{HERE}?m=stood_in"
    now = attic.page()
    assert "gives the games in its place" in now and f":{port}" in now and KEY not in now
    assert attic.send(f"/held/{device}/refuse").status_code == 409  # not while it runs from them
    assert attic.send(f"/take/{device}", key=KEY, port=port).status_code == 404
    assert attic.send(f"/run/{device}/erase").status_code == 409
    assert attic.send(f"/run/{device}/stop").status_code == 303 and "was stopped" in attic.page()
    assert attic.send(f"/run/{device}/start").status_code == 303
    assert attic.send(f"/run/{device}/stop").status_code == 303
    assert attic.send(f"/run/{device}/erase").status_code == 303 and duo.standins.all() == []
    assert attic.send(f"/held/{device}/refuse").status_code == 303 and duo.deposits.left(duo.deposit) == []
    assert attic.send(f"/held/{device}/forget").status_code == 303 and duo.deposits.all() == []
    assert attic.send(f"/held/{device}/forget").status_code == 404
    assert attic.send(f"/held/{device}/nonsense").status_code == 409
    journal = attic.page("/admin/activity")
    assert "Started in the place of a bridge" in journal and "Stand-in erased" in journal


def test_the_copies_leave_from_the_page(duo: Duo) -> None:  # noqa: F811
    home = Desk(duo.home)
    duo.accept()
    assert "up to date" in home.page() and "keeps its copies" in home.page()
    place = next(iter(duo.standby.places.values()))
    place.error = standby.FULL
    assert page.WHY[standby.FULL] in home.page()
    assert [i.href for i in attention.standby_items(duo.home.runtime)] == [HERE]
    place.error, place.state = "", "refused"
    assert "refused" in home.page() and "do not leave for" in home.page("/admin/")
    assert home.send("/leave/attic", copies="most").status_code == 400
    assert home.send("/leave/nowhere", copies="whole").status_code == 400
    for chosen, kept in (("whole", "whole"), ("", None)):
        assert home.send("/leave/attic", copies=chosen).status_code == 303
        source = next(s for s in duo.home.runtime.config.sources if s.id == "attic")
        assert isinstance(source, LanternSource) and source.copies == kept
    duo.home.runtime.config.backup.key = None
    assert "There is no recovery key yet" in home.page()


def test_a_bridge_that_was_replaced_comes_back_from_its_page(duo: Duo, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    duo.accept()
    home, mine = Desk(duo.home), duo.standby
    known = {"source": "attic", "name": "attic", "address": "https://home.example.org", "number": 1}
    mine._shut(standby.SUPERSEDED, **known)
    assert home.web.get("/admin/library").headers["location"] == HERE  # nothing else opens
    closed = home.page()
    assert "Another machine took the place" in closed and "https://home.example.org" in closed
    assert home.send("/back", key="AGE-SECRET-KEY-1").status_code == 400
    assert home.send("/back", key=KEY).headers["location"] == f"{HERE}?m=coming_back"
    assert mine.coming is not None and "makes a last copy" in home.page() and "Give up" in home.page()
    assert "Use the latest copy" not in home.page()
    mine.coming.since = time.monotonic() - standby.PATIENCE - 1
    assert "Use the latest copy" in home.page()
    assert home.send("/back/latest").status_code == 303 and mine.coming.anyway
    assert home.send("/back/stop").status_code == 303 and _coming(mine) is None
    mine.failed = standby.WRONG_KEY
    assert standin.WRONG_KEY in home.page()
    assert home.send("/open").headers["location"] == f"{HERE}?m=opened" and mine.closed is None
    assert home.send("/open").headers["location"] == HERE
    mine._shut(standby.LEAVING, source="attic", heard=time.time())
    monkeypatch.setattr(nearby, "HOST", nearby.Host("attic", "", "", (), ()))
    leaving = home.page()
    assert "hands its place back" in leaving and "on the machine of attic" in leaving and "standby/back" not in leaving


def test_what_was_made_meanwhile_is_taken_one_by_one(duo: Duo, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    home, mine = Desk(duo.home), duo.standby
    day = "2026-12-20T18:20:00Z"
    names = ("ann", "bob", "cleo", "dan")
    mine._keep(strays=[{"kind": "account", "id": f"account:{n}", "name": n, "created": day} for n in names])
    assert "The account ann" in home.page() and "to take back or to leave" in home.page("/admin/")
    assert home.send("/strays", id="account:zed", deed="take").status_code == 404
    assert home.send("/strays", id="account:ann", deed="leave").status_code == 303
    assert "The account ann" not in home.page()
    assert home.send("/strays", id="account:bob", deed="take").status_code == 409  # its old store is not there
    monkeypatch.setattr(standby, "_take_person", lambda *_: None)
    assert home.send("/strays", id="account:bob", deed="take").headers["location"] == f"{HERE}?m=stray_back"
    assert home.send("/strays", deed="all").status_code == 303 and mine.strays == []


def test_the_owner_decides_and_an_admin_reads() -> None:
    assert HERE in _FOLLOWED
    assert may("admin", "GET", HERE) and not may("manager", "GET", HERE)
    for path in ("/back", "/open", "/strays", "/leave/a", "/take/d", "/run/d/stop", "/held/d/accept"):
        assert may("owner", "POST", HERE + path) and not may("admin", "POST", HERE + path)
    assert confirmed(HERE + "/open") and confirmed(HERE + "/held/d/accept") and not confirmed(HERE + "/held/d/refuse")


def test_every_event_and_reason_has_its_words() -> None:
    told = [k for _, _, kinds in words.KINDS for k in kinds] if hasattr(words, "KINDS") else list(words.EVENTS)
    for kind in {k for _, k, _ in (*page._DEEDS.values(), *page._RUNS.values())} | {"stood_in", "came_back"}:
        assert kind in words.EVENTS and kind in told
    codes = (standby.NO_KEY, standby.WRONG_KEY, standby.OTHER_BRIDGE, standby.GONE, standby.FULL, standby.DAMAGED)
    assert set(page.WHY) == set(codes)
