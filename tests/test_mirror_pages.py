# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The mirrors on the pages: accepted at the address that was shown, paused, refused, forgotten; and the other side, a
bridge that asks to be the mirror of one of its sources."""

from __future__ import annotations

import re

import pytest
from httpx import Response

from lantern_bridge.admin import _FOLLOWED, attention, mirrors
from lantern_bridge.config import NOT_A_MIRROR, LanternSource
from lantern_bridge.sources.lantern import NO_MIRRORS
from neighbourhood import net, sha
from test_mirrors import AT, Pair, listen, pair, until

__all__ = ["net", "pair"]


class Desk:
    def __init__(self, bridge: object) -> None:
        self.web = bridge.operator()  # type: ignore[attr-defined]

    def page(self, path: str = "/admin/mirrors") -> str:
        answer = self.web.get(path)
        assert answer.status_code == 200, answer.headers
        text: str = answer.text
        return text

    def send(self, path: str, **fields: str) -> Response:
        csrf = re.search(r'name="csrf" value="([^"]+)"', self.page("/admin/sources"))
        assert csrf
        answer: Response = self.web.post(f"/admin{path}", data={"csrf": csrf[1], **fields})
        return answer


@pytest.fixture
def desk(pair: Pair) -> Desk:
    return Desk(pair.home)


def test_a_mirror_is_accepted_at_the_address_the_page_shows(pair: Pair, desk: Desk) -> None:
    assert "No mirror yet" in desk.page() and "lantern-bridge mirror --bridge" in desk.page()
    pair.home.take("Zoe")
    pair.turn()
    device = pair.mirror.device
    assert "asks to be a mirror" in desk.page() and f"<code>{AT}</code>" in desk.page()
    assert "asks to be a mirror" in desk.page("/admin/")
    assert [i.href for i in attention._mirrors(pair.home.runtime)] == ["/admin/mirrors"]
    assert desk.send(f"/mirrors/{device}/accept").status_code == 409  # the form did not say which address
    assert desk.send(f"/mirrors/{device}/accept", url="https://other/api/mirror").status_code == 409
    assert pair.mirror.state == "waiting"
    done = desk.send(f"/mirrors/{device}/accept", url=pair.mirror.url)
    assert done.status_code == 303 and done.headers["location"] == "/admin/mirrors?m=mirror_on"
    assert mirrors.DONE["mirror_on"] in desk.page("/admin/mirrors?m=mirror_on")
    assert "getting ready" in desk.page()
    pair.turn()
    pair.full(pair.zoe)
    page = desk.page("/admin/mirrors?fragment=1")
    assert "serves the consoles" in page and "<html" not in page
    assert "Mirror accepted" in desk.page("/admin/activity")
    assert "/admin/mirrors" in _FOLLOWED  # the page follows by itself


def test_a_mirror_is_paused_resumed_refused_and_forgotten(pair: Pair, desk: Desk) -> None:
    pair.accept()
    device, url = pair.mirror.device, pair.mirror.url
    for deed, fields, state, said in (
        ("pause", {}, "paused", "paused"),
        ("resume", {"url": url}, "on", "getting ready"),
        ("refuse", {}, "refused", "refused"),
        ("accept", {"url": url}, "on", "getting ready"),
    ):
        assert desk.send(f"/mirrors/{device}/{deed}", **fields).status_code == 303
        assert pair.mirror.state == state and said in desk.page()
    assert desk.send(f"/mirrors/{device}/forget").status_code == 303
    assert "No mirror yet" in desk.page()
    assert desk.send(f"/mirrors/{device}/pause").status_code == 404
    assert desk.send(f"/mirrors/{device}/nonsense").status_code == 404
    pair.turn()
    assert pair.mirror.state == "waiting"  # it still asks


def test_what_goes_wrong_is_said(pair: Pair, desk: Desk) -> None:
    pair.home.take("Zoe")
    pair.accept()
    pair.full(pair.zoe)
    pair.net.off.add("far")
    for _ in range(3):
        pair.mirrors.probe(pair.mirror)
    assert "does not reach it at this address" in desk.page()
    pair.mirror.heard -= 3600
    assert "It has said nothing for a while" in desk.page()
    pair.mirror.trouble = "full"
    assert "Its disk is full" in desk.page()
    pair.mirror.moved = "https://elsewhere/api/mirror"
    page = desk.page()
    assert "has a new address" in page and "<code>https://elsewhere</code>" in page and f"<code>{AT}</code>" in page
    pair.mirrors.locked = "broken"
    assert "The list of the mirrors cannot be read" in desk.page()


def test_a_bridge_asks_from_the_card_of_a_source_to_be_its_mirror(pair: Pair) -> None:
    here = Desk(pair.far)
    page = here.page("/admin/sources")
    assert "Asks to be a mirror" in page and AT in page
    assert "This bridge is a mirror" in here.page()
    pair.home.take("Zoe")
    pair.accept()
    pair.full(pair.zoe)
    page = here.page("/admin/sources")
    assert "Serves its consoles as a mirror." in page and "1 of 1 copies are here" in page
    kept = here.page("/admin/library/kept")
    assert "A copy for the consoles of another bridge" in kept and "Zoe" in kept
    pair.origin.error = NO_MIRRORS
    assert "This server takes no mirror" in here.page("/admin/sources")
    wrong = here.send("/config/sources/home/mirror", mirror="http://bridge.example.org/")
    assert wrong.status_code == 400 and NOT_A_MIRROR in wrong.text
    assert here.send("/config/sources/nobody/mirror", mirror="https://a.example.org/").status_code == 400
    moved = here.send("/config/sources/home/mirror", mirror="https://bridge.example.org")
    assert moved.headers["location"] == "/admin/sources?m=mirror_of"
    (source,) = (s for s in pair.far.runtime.config.sources if isinstance(s, LanternSource))
    assert source.mirror == "https://bridge.example.org/"
    stopped = here.send("/config/sources/home/mirror", mirror="")
    assert stopped.headers["location"] == "/admin/sources?m=mirror_of_none"
    assert pair.mirroring.origins() == []
    until(lambda: not pair.far.app.state.cache.whole(sha(pair.zoe)))
    assert "Serve its files as a mirror" in here.page("/admin/sources")


def test_the_address_proposed_is_one_consoles_elsewhere_may_reach() -> None:
    assert mirrors.suggested("https://bridge.example.org") == "https://bridge.example.org/"
    assert mirrors.suggested("http://192.168.1.5:8080") == "" == mirrors.suggested(None) == mirrors.suggested("")


def test_the_page_is_an_admins() -> None:
    from lantern_bridge.admin.permissions import may

    assert may("admin", "GET", "/admin/mirrors") and not may("manager", "GET", "/admin/mirrors")
    assert not may("manager", "POST", "/admin/mirrors/x/accept")


def test_the_page_says_what_the_consoles_would_still_find_while_the_bridge_is_down(pair: Pair, desk: Desk) -> None:
    assert "card down" not in desk.page()  # no mirror: nothing to say of it
    assert "There is no mirror yet" in desk.page("/admin/config/offline")
    assert "unmirrored" not in desk.page("/admin/library")
    pair.home.take("Zoe")
    pair.accept()
    pair.full(pair.zoe)
    listen(pair)
    page = desk.page()
    assert "card down" in page and "good for 7 days" in page
    assert 'href="/admin/library?state=unmirrored">1 / 2</a>' in page
    assert "asked what was withdrawn <time" in page  # and not the escaped words of it
    left = desk.page("/admin/library?state=unmirrored")
    assert "Ivo" in left and "Zoe" not in left and "No console finds these games" in left
    pair.mirror.asked = float("-inf")  # a mirror of before, that never asks what was withdrawn
    assert "no mirror takes one yet" in desk.page() and "not taken" in desk.page()
    pair.home.runtime.config.offline.days = 0
    assert "The consoles get no pass" in desk.page() and "not taken" not in desk.page()


def test_the_settings_say_how_long_a_right_taken_back_may_last(pair: Pair, desk: Desk) -> None:
    pair.accept()
    page = desk.page("/admin/config/offline")
    assert "A pass cannot be called back" in page and "7 days at most" in page and "no mirror yet" not in page
    assert desk.send("/config/offline", pass_days="1").status_code == 303
    assert pair.home.runtime.config.offline.days == 1 and not pair.home.runtime.config.offline.peers
    assert "1 day at most" in desk.page("/admin/config/offline")
    assert desk.send("/config/offline", pass_days="31").status_code == 400
    assert pair.home.runtime.config.offline.days == 1
    pair.home.runtime.unusable["offline"] = "newer"
    assert "The file of the passes cannot be used" in desk.page("/admin/config/offline")
