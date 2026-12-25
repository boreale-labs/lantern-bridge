# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The linked bridges on the pages: one is invited, given some games, gives some back, and the link is cut."""

from __future__ import annotations

import html
import re
from pathlib import Path

import pytest
from httpx import Response

from lantern_bridge.admin import _FOLLOWED, bridges
from lantern_bridge.config import LanternSource
from lantern_bridge.shares import MOST, MOST_TITLES, Readers, Share
from neighbourhood import Bridge, Net, ended, net

__all__ = ["net"]

TIDE, FERN, COMET = "0100CCCC00000000", "0100DDDD00000000", "0100EEEE00000000"


class Desk:
    """An operator of a bridge, in front of these pages."""

    def __init__(self, bridge: Bridge) -> None:
        self.bridge, self.web = bridge, bridge.operator()

    def page(self, path: str = "/admin/bridges", status: int = 200) -> str:
        answer = self.web.get(path)
        assert answer.status_code == status, answer.headers
        return html.unescape(answer.text)

    def send(self, path: str, **fields: str) -> Response:
        csrf = re.search(r'name="csrf" value="([^"]+)"', self.page("/admin/sources"))
        assert csrf
        answer: Response = self.web.post(f"/admin{path}", data={"csrf": csrf[1], **fields})
        return answer

    def give(self, name: str, **fields: str) -> str:
        """Invites a bridge; the address of the page of the link."""
        answer = self.send("/bridges/give", name=name, whose="friend", **fields)
        assert answer.status_code == 303, answer.text
        return str(answer.headers["location"]).partition("?")[0]

    def invitation(self, path: str) -> str:
        found = re.search(r'data-copy-text="(https://[^"]+/pair\?[^"]+)"', self.page(path))
        assert found
        return found[1]


@pytest.fixture
def far(net: Net, tmp_path: Path) -> Desk:
    far = Bridge(net, tmp_path, "far")
    far.put("Calm Tide", TIDE)
    far.put("Quiet Fern", FERN)
    far.runtime.cycle()
    return Desk(far)


@pytest.fixture
def near(net: Net, tmp_path: Path) -> Desk:
    near = Bridge(net, tmp_path, "near")
    near.put("Paper Comet", COMET)
    near.runtime.cycle()
    return Desk(near)


def receive(desk: Desk, link: str, **fields: str) -> str:
    """Links a bridge with the invitation it made; the address of the page of the link, once it was let in."""
    sent = {"kind": "lantern", "back": "bridges", "where": link, "whose": "friend", **fields}
    answer = desk.send("/config/sources", **sent)
    assert answer.status_code == 303, answer.text
    page = str(answer.headers["location"]).partition("?")[0]
    source = page.rpartition("/")[2]
    attempt = desk.bridge.links.attempt(source)
    assert attempt is not None
    ended(attempt)
    desk.bridge.look()
    return page


def test_a_link_from_the_invitation_to_the_games(far: Desk, near: Desk) -> None:
    assert "This bridge stands alone" in far.page() and "/admin/bridges" in _FOLLOWED
    assert "Sharing" not in far.page("/admin/bridges/new")
    assert "To share a game is to give a copy of it" in far.page("/admin/bridges/new")
    page = far.give("Chez Zoé", age="12")
    assert page == "/admin/bridges/to/chez-zoe"
    user = far.bridge.accounts.user("chez-zoe")
    assert user.scopes == ("library",) and user.rating_cap.age == 12
    shown = far.page(page)
    assert "Nobody used the invitation yet." in shown and "0 of 2" in shown and "up to age 12" in shown
    theirs = receive(near, far.invitation(page))
    assert theirs == "/admin/bridges/from/far"
    assert near.bridge.names() == ["Paper Comet"]  # nothing was chosen yet
    # The games of a source, then some of them only: what the other one sees follows
    assert far.send("/bridges/to/chez-zoe/choice", what="everything", age="").status_code == 303
    near.bridge.look()
    assert near.bridge.names() == ["Calm Tide", "Paper Comet", "Quiet Fern"]
    assert far.bridge.accounts.user("chez-zoe").rating_cap is None
    far.send("/bridges/to/chez-zoe/choice", what="games")
    near.bridge.look()
    assert near.bridge.names() == ["Paper Comet"]
    found = far.page(f"{page}?game=tide")
    assert "Share Calm Tide" in found and "Quiet Fern" not in found
    answer = far.send("/bridges/to/chez-zoe/games", title=TIDE)
    assert answer.headers["location"].endswith("#games")
    near.bridge.look()
    assert near.bridge.names() == ["Calm Tide", "Paper Comet"]
    shown = far.page(page)
    assert "1 of 2" in shown and "Stop sharing Calm Tide" in shown and "Bridge near" in shown
    assert "Calm Tide" not in far.page(f"{page}?game=tide").partition("<hr>")[0].partition('id="games"')[2]
    far.send("/bridges/to/chez-zoe/games", title=TIDE, deed="drop")
    near.bridge.look()
    assert near.bridge.names() == ["Paper Comet"]
    assert "Share with another bridge changed" in far.page("/admin/activity")
    assert "Another bridge invited" in far.page("/admin/activity")


def test_who_sees_the_games_of_a_friend_is_chosen(far: Desk, near: Desk) -> None:
    page = far.give("Near")
    far.send("/bridges/to/near/choice", what="everything")
    theirs = receive(near, far.invitation(page))
    kept = near.bridge.runtime.shares
    assert "nobody yet" in near.page(theirs) and kept.readers("far") == Readers()
    for name in ("mia", "leo", "marie"):
        near.bridge.accounts.create_user(name, ["library"])
    near.send("/bridges/from/far/readers", who="everyone")
    assert "everybody here" in near.page(theirs) and kept.readers("far").everyone
    found = near.page(f"{theirs}?person=mi")
    assert "Add mia" not in found  # everybody is: there is nobody to add
    near.send("/bridges/from/far/readers", who="some")
    found = near.page(f"{theirs}?person=mi")
    assert "Add mia" in found and "Add leo" not in found
    near.send("/bridges/from/far/readers", deed="add", person="mia")
    assert kept.readers("far") == Readers(accounts=frozenset({"mia"}))
    assert "1 account of 3" in near.page(theirs) and "Remove mia" in near.page(theirs)
    assert near.send("/bridges/from/far/readers", deed="add", person="nobody").status_code == 400
    near.send("/bridges/from/far/readers", deed="drop", person="mia")
    assert kept.readers("far") == Readers()
    # Said to be mine, everybody sees them; and nothing of the choice stays behind
    near.send("/bridges/from/far/readers", who="everyone")
    assert near.send("/bridges/from/far/whose", whose="mine").status_code == 303
    assert not near.bridge.runtime.friends and "This bridge is yours" in near.page(theirs)
    near.send("/bridges/from/far/whose", whose="friend")
    assert near.bridge.runtime.friends == {"far"} and kept.readers("far") == Readers()


def test_both_ways_are_one_link_and_are_cut_together(far: Desk, near: Desk) -> None:
    page = far.give("Near")
    theirs = receive(near, far.invitation(page))
    assert "/admin/bridges/new?from=far" in near.page(theirs)
    assert "Share with Bridge far" in near.page("/admin/bridges/new?from=far")
    back = near.give("Far", source="far")
    assert back == "/admin/bridges/to/far"
    assert near.bridge.runtime.shares.of("far").source == "far"  # type: ignore[union-attr]
    assert near.page(back).count("What you receive") == 1 and "Receive in return" not in near.page(back)
    receive(far, near.invitation(back), account="near")
    assert far.bridge.runtime.shares.of("near").source == "near"  # type: ignore[union-attr]
    for desk in (far, near):
        assert len(bridges.linked(desk.bridge.runtime, desk.bridge.accounts)) == 1
    assert "Cut the link with Near?" in far.page(page)
    done = far.send("/bridges/to/near/cut")
    assert done.headers["location"] == "/admin/bridges?m=bridge_cut"
    assert far.bridge.accounts.user("near") is None and not far.bridge.runtime.shares.given()
    assert [s.id for s in far.bridge.runtime.config.sources] == ["folder"]
    assert "This bridge stands alone" in far.page() and "Link with another bridge cut" in far.page("/admin/activity")
    near.bridge.look()
    assert near.bridge.names() == ["Paper Comet"]
    assert "not connected" in near.page()


def test_two_links_with_the_same_bridge_are_put_together(far: Desk, near: Desk) -> None:
    theirs = receive(near, far.invitation(far.give("Near")))
    page = near.give("The same")
    assert "This bridge is also one of my sources" in near.page(page) and theirs
    assert near.send("/bridges/to/the-same/tie", source="folder").status_code == 400
    assert near.send("/bridges/to/the-same/tie", source="far").status_code == 303
    assert "What you receive" in near.page(page) and "also one of my sources" not in near.page(page)
    assert near.send("/bridges/to/the-same/tie", source="far").status_code == 400


def test_a_new_invitation_takes_the_place_of_the_old_one(far: Desk) -> None:
    page = far.give("Near")
    first = far.invitation(page)
    assert far.send("/bridges/to/near/invite").status_code == 303
    assert far.invitation(page) != first
    assert len(far.bridge.accounts.invitations()) == 1


def test_the_volume_of_a_month_is_set_and_said(far: Desk, near: Desk) -> None:
    page = far.give("Lou")
    receive(near, far.invitation(page))
    far.send("/bridges/to/lou/choice", what="everything", age="")
    shown = far.page(page)
    assert "How much it may take" in shown and "Say what your connection can send" in shown
    answer = far.send("/bridges/to/lou/volume", gib="2")
    assert answer.headers["location"].endswith("#volume")
    kept = far.bridge.runtime.shares
    kept.took("lou", 1 << 30)
    shown = far.page(page)
    assert "of 2\u202fGiB this month" in shown.replace("\xa0", "\u202f") and "took all it may" not in shown
    kept.took("lou", 1 << 30)
    assert "Lou took all it may this month" in far.page(f"{page}?fragment=state")
    assert "volume of the month used up" in far.page()
    near.bridge.look()
    near.bridge.shop("far").neighbour = near.bridge.shop("far")._ask_neighbour(near.bridge.shop("far").api())
    assert "gave you all it gives in a month" in near.page("/admin/bridges/from/far")
    assert "volume of the month used up" in near.page()
    for wrong in ("-1", "1.5", "x", "1000001", "²"):
        answer = far.send("/bridges/to/lou/volume", gib=wrong)
        assert answer.status_code == 400 and "whole number of GiB" in answer.text
    assert kept.given()[0].monthly_gib == 2
    far.send("/bridges/to/lou/volume", gib="")
    assert kept.given()[0].monthly_gib == 0 and "took all it may" not in far.page(page)
    assert "Volume of another bridge changed" in far.page("/admin/activity")


def test_what_is_wrong_is_said(far: Desk) -> None:
    def said(answer: Response, status: int, text: str) -> None:
        assert answer.status_code == status and text in html.unescape(answer.text)

    said(far.send("/bridges/give", name="  "), 400, bridges.NO_NAME)
    said(far.send("/bridges/give", name="Near", age="old"), 400, "An age is a number from 1 to 99.")
    assert not far.bridge.runtime.shares.given()
    said(far.send("/bridges/to/nobody/choice", what="everything"), 404, bridges.NO_LINK)
    said(far.send("/bridges/to/nobody/cut"), 404, bridges.NO_LINK)
    assert bridges.NO_LINK in far.page("/admin/bridges/to/nobody", 404)
    far.give("Near")
    said(far.send("/bridges/to/near/games", title="0100000000000000"), 400, "No such game.")
    said(far.send("/bridges/to/near/unknown"), 404, bridges.NO_LINK)
    said(far.send("/bridges/to/near/choice", what="everything", age="0"), 400, "An age is a number from 1 to 99.")
    assert far.bridge.runtime.shares.of("near").what == "nothing"  # type: ignore[union-attr]
    answer = far.send("/config/sources", kind="lantern", back="bridges", where="http://far.example.org")
    said(answer, 400, "A Lantern server is reached over https.")
    assert 'value="http://far.example.org"' in answer.text and "Have its games here" in answer.text
    kept = far.bridge.runtime.shares
    kept.keep(Share("near", "Near", "games", titles=frozenset(f"{n:016X}" for n in range(MOST_TITLES))))
    said(far.send("/bridges/to/near/games", title=TIDE), 400, bridges.TOO_MANY_GAMES)
    assert "not in the library now" in far.page("/admin/bridges/to/near?games=9999")
    for n in range(1, MOST):
        far.give(f"Near {n}")
    said(far.send("/bridges/give", name="One more"), 400, bridges.TOO_MANY)


def test_a_failed_account_leaves_no_share(far: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lantern_bridge.shares.named", lambda *_: "not a name!")
    assert far.send("/bridges/give", name="Near").status_code == 400
    assert not far.bridge.runtime.shares.given()


def test_the_name_of_a_bridge_is_only_text(far: Desk) -> None:
    page = far.give('<img src=x onerror="alert(1)">')
    for path in ("/admin/bridges", page):
        assert "<img src=x" not in far.web.get(path).text


def test_the_form_of_the_sources_says_whose_bridge_it_is(near: Desk) -> None:
    near.send("/config/sources", kind="lantern", where="https://far/", friend="on")
    source = near.bridge.runtime.config.sources[-1]
    assert isinstance(source, LanternSource) and source.friend


def test_only_an_administrator_opens_them(far: Desk) -> None:
    from lantern_bridge.admin.permissions import may

    for path in ("/admin/bridges", "/admin/bridges/new", "/admin/bridges/to/near"):
        assert may("admin", "GET", path) and not may("manager", "GET", path)
    assert not may("manager", "POST", "/admin/bridges/give")
