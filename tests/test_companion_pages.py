# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The pages of the accounts copied between two bridges: the switch on one side, the consent on the other."""

from __future__ import annotations

import re
import time
from dataclasses import replace
from pathlib import Path

import pytest
from httpx2 import Response

from lantern_bridge.admin import attention, words
from lantern_bridge.admin.permissions import confirmed, may
from lantern_bridge.companions import PLAIN, UNPINNED
from lantern_bridge.config import LanternSource
from lantern_bridge.copied import SILENT
from neighbourhood import Bridge, Net, net  # noqa: F401  (a fixture)
from test_companions import Pair

HERE, THERE = "/admin/bridges", "/admin/bridges/from/cabin"


class Desk:
    def __init__(self, bridge: Bridge) -> None:
        self.bridge, self.web = bridge, bridge.operator()

    def page(self, path: str = HERE, status: int = 200) -> str:
        answer = self.web.get(path)
        assert answer.status_code == status, (path, answer.status_code, answer.headers)
        return str(answer.text)

    def send(self, path: str, **fields: str) -> Response:
        csrf = re.search(r'name="csrf" value="([^"]+)"', self.page())
        assert csrf
        answer: Response = self.web.post(HERE + path, data={"csrf": csrf[1], **fields})
        return answer

    @property
    def items(self) -> list[str]:
        return [item.text for item in attention.bridge_items(self.bridge.app.state.runtime)]


@pytest.fixture
def pair(net: Net, tmp_path: Path) -> Pair:  # noqa: F811
    return Pair(net, tmp_path)


def _device(pair: Pair) -> str:
    return pair.copied.ids()[0]


def test_it_is_accepted_on_the_other_side(pair: Pair) -> None:
    pair.home.accounts.create_user("mia", ("library",))
    home, cabin = Desk(pair.home), Desk(pair.cabin)
    assert "main-bridge" not in cabin.page() and not cabin.items
    pair.turn()
    assert "Now accept on" in home.page(THERE) and "Now accept on" in home.page(THERE + "?fragment=state")
    asking = cabin.page()
    assert "Bridge home asks to copy its accounts here" in asking
    assert cabin.items == ["{name} asks to copy its accounts here"]
    assert "asks to copy its accounts here" in cabin.page("/admin/")
    done = cabin.send(f"/copied/{_device(pair)}/accept")
    assert done.headers["location"] == f"{HERE}?m=copied_accept"
    pair.turn()
    accepted = cabin.page()
    assert "Main bridge: Bridge home" in accepted and "asks to copy" not in accepted
    assert "1 account can go on with it." in home.page(THERE)
    assert not cabin.items and not home.items
    assert "accounts_accepted" in {event.kind for event in pair.cabin.runtime.history.events(100)}


def test_a_copied_account_says_where_it_is_changed(pair: Pair) -> None:
    pair.home.accounts.create_user("mia", ("library",))
    pair.accept()
    cabin = Desk(pair.cabin)
    page = cabin.page("/admin/accounts/mia/access")
    assert "From Bridge home" in page and 'id="state"' not in page and "/accounts/mia/delete" not in page
    csrf = re.search(r'name="csrf" value="([^"]+)"', page)
    assert csrf
    answer = cabin.web.post("/admin/accounts/mia/state", data={"csrf": csrf[1], "state": "frozen"})
    assert answer.status_code == 409 and "main bridge" in answer.text
    pair.home.accounts.delete_user("mia")
    pair.turn()
    listed = cabin.page()
    assert "Deleted on the main bridge" in listed and "/admin/accounts/mia/access#state" in listed
    assert "/accounts/mia/delete" in cabin.page("/admin/accounts/mia/access")  # it is ours to delete now


def test_the_same_name_is_joined_by_somebody(pair: Pair) -> None:
    pair.home.accounts.create_user("mia", ("library",))
    pair.home.accounts.create_user("leo", ("library",))
    pair.cabin.accounts.create_user("mia", ("library", "saves"))
    pair.cabin.accounts.create_user("Leo", ("library",))
    pair.accept()
    home, cabin = Desk(pair.home), Desk(pair.cabin)
    assert "2 accounts have the name of another one there" in home.page(THERE)
    page = cabin.page()
    assert page.count("Same person</button>") == 1 and "it stays apart" in page
    assert cabin.send(f"/copied/{_device(pair)}/same", account="leo").status_code == 404
    assert cabin.send(f"/copied/{_device(pair)}/same", account="mia").headers["location"].endswith("copied_same")
    pair.turn()
    assert pair.cabin.accounts.user("mia").scopes == ("library",)


def test_refused_then_asked_again(pair: Pair) -> None:
    home, cabin = Desk(pair.home), Desk(pair.cabin)
    pair.turn()
    device = _device(pair)
    assert cabin.send(f"/copied/{device}/refuse").headers["location"].endswith("copied_refuse")
    pair.turn()
    assert "refused the accounts" in home.page(THERE) and home.items
    assert "are not copied here" in cabin.page()
    assert cabin.send(f"/copied/{device}/forget").headers["location"].endswith("copied_forget")
    pair.turn()
    assert "asks to copy its accounts here" in cabin.page()
    cabin.send(f"/copied/{device}/accept")
    assert cabin.send(f"/copied/{device}/refuse").headers["location"].endswith("copied_stop")
    assert cabin.send(f"/copied/{device}/nothing").status_code == 404
    assert cabin.send("/copied/nobody/accept").status_code == 404


def test_the_switch_is_a_setting(pair: Pair) -> None:
    home = Desk(pair.home)

    def on() -> bool:
        found = next(s for s in pair.home.app.state.runtime.config.sources if s.id == "cabin")
        assert isinstance(found, LanternSource)
        return found.companion

    page = home.page(THERE)
    assert "When this bridge is down" in page and 'name="on" value="no"' in page
    assert home.send("/from/cabin/companion", on="no").headers["location"].endswith("m=bridge_home_off#going-on")
    assert not on() and 'name="on" value="yes"' in home.page(THERE)
    assert home.send("/from/cabin/companion", on="yes").headers["location"].endswith("m=bridge_home#going-on")
    assert on()
    home.send("/from/cabin/whose", whose="friend")
    assert not on() and "When this bridge is down" not in home.page(THERE)
    assert home.send("/from/cabin/companion", on="yes").status_code == 400


def test_what_stops_it_is_said(pair: Pair) -> None:
    pair.accept()
    home, cabin, place = Desk(pair.home), Desk(pair.cabin), pair.companions.places["cabin"]
    for change, said in (
        ({"error": "it is off"}, "tried again every minute"),
        ({"state": "itself"}, "only one of the two"),
        ({"state": "superseded"}, "this one is the old one"),
        ({"state": ""}, "about to be copied"),
        ({"urls": (), "unnamed": PLAIN}, "https address"),
        ({"urls": (), "unnamed": UNPINNED}, "cannot check its certificate"),
    ):
        pair.companions.places["cabin"] = replace(place, **change)
        assert said in home.page(THERE), said
        assert bool(home.items) == (change != {"state": ""}), said
    main = pair.copied.main
    assert main is not None
    main.heard = pair.copied._born = time.monotonic() - 2 * SILENT
    assert "It is silent" in cabin.page() and cabin.items == ["{name} is silent"]


def test_its_device_is_no_console(pair: Pair) -> None:
    pair.accept()
    cabin = Desk(pair.cabin)
    page = cabin.page(f"/admin/devices/{_device(pair)}")
    assert "main bridge" in cabin.page("/admin/devices") and 'href="/admin/bridges"' in page


def test_who_may_do_it() -> None:
    at = f"{HERE}/copied/abc/accept"
    assert confirmed(at) and may("admin", "POST", at) and not may("manager", "POST", at)
    kinds = {kind for _, _, family in words.FAMILIES for kind in family}
    assert {"companion_invited", "accounts_accepted", "accounts_refused", "accounts_stopped"} <= kinds
