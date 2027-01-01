# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Another Lantern server from the pages: added, asked to let the bridge in, followed when it moves, and left."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from lantern_bridge import health
from lantern_bridge.admin import attention, neighbour
from lantern_bridge.admin.i18n import translator
from lantern_bridge.config import ConfigError, LanternSource
from lantern_bridge.sources.lantern import Neighbour
from neighbourhood import Bridge, Net, ended, net

__all__ = ["net"]

TIDE = "0100CCCC00000000"


class Desk:
    """An operator of a bridge, in front of its pages."""

    def __init__(self, bridge: Bridge) -> None:
        self.bridge, self.web = bridge, bridge.operator()

    def page(self, path: str = "/admin/sources") -> str:
        answer = self.web.get(path)
        assert answer.status_code == 200, answer.headers
        text: str = answer.text
        return text

    def send(self, path: str, **fields: str) -> Response:
        csrf = re.search(r'name="csrf" value="([^"]+)"', self.page())
        assert csrf
        answer: Response = self.web.post(f"/admin/config/sources{path}", data={"csrf": csrf[1], **fields})
        return answer


@pytest.fixture
def far(net: Net, tmp_path: Path) -> Bridge:
    far = Bridge(net, tmp_path, "far")
    far.put("Calm Tide", TIDE)
    far.runtime.cycle()
    return far


@pytest.fixture
def desk(net: Net, tmp_path: Path) -> Desk:
    return Desk(Bridge(net, tmp_path, "near"))


def _waiting(bridge: Bridge, source: str = "far") -> str:
    until = time.monotonic() + 10
    while time.monotonic() < until:
        attempt = bridge.links.attempt(source)
        if attempt is not None and attempt.state == "waiting":
            return attempt.code
        time.sleep(0.01)
    raise AssertionError(bridge.links.attempt(source))


def _joined(bridge: Bridge, source: str = "far") -> None:
    attempt = bridge.links.attempt(source)
    assert attempt is not None
    ended(attempt)


def test_the_page_shows_the_code_until_somebody_approves_it(far: Bridge, desk: Desk) -> None:
    assert "Another bridge, or a Lantern server" in desk.page()
    answer = desk.send("", kind="lantern", where="far")  # typed without https://
    assert answer.status_code == 303 and answer.headers["location"] == "/admin/sources?m=connecting"
    assert desk.bridge.runtime.config.sources[1] == LanternSource("far", "https://far/")
    code, page = _waiting(desk.bridge), desk.page()
    assert code in page and "waits on the other server" in page
    assert f'href="https://far/pair?code={code}"' in page
    far.accounts.create_user("neighbour", ["library"])
    far.lantern.desk.approve(far.lantern.desk.by_code(code), "neighbour")
    _joined(desk.bridge)
    desk.bridge.look()
    page = desk.page()
    assert "Connected to Bridge far." in page and "lantern-bridge" in page and code not in page
    assert desk.bridge.names() == ["Calm Tide"]


def test_an_invitation_lets_the_bridge_in_at_once(far: Bridge, desk: Desk) -> None:
    code = far.invite()
    link = f"https://far/pair?invitation={code}"
    assert desk.send("", kind="lantern", where=link).status_code == 303
    _joined(desk.bridge)
    desk.bridge.look()
    assert desk.bridge.names() == ["Calm Tide"]
    written = (desk.bridge.folder / "state" / "config.toml").read_text("utf-8")
    assert code not in written and "https://far/" in written


def test_a_wrong_invitation_is_said_and_adds_nothing(far: Bridge, desk: Desk) -> None:
    answer = desk.send("", kind="lantern", where="https://far/", invitation="nope")
    assert answer.status_code == 400 and neighbour.NOT_AN_INVITATION in answer.text
    assert len(desk.bridge.runtime.config.sources) == 1


def test_the_code_can_be_given_up_and_asked_again(far: Bridge, desk: Desk) -> None:
    desk.send("", kind="lantern", where="https://far/")
    _waiting(desk.bridge)
    attempt = desk.bridge.links.attempt("far")
    assert attempt is not None
    desk.send("/far/connect/stop")
    ended(attempt, "failed")
    assert "Ask to be let in" in desk.page()
    other = far.invite()
    refused = desk.send("/far/connect", invitation=f"https://elsewhere/pair?invitation={other}")
    assert refused.status_code == 400  # the invitation of another server
    assert desk.send("/far/connect", invitation=other).status_code == 303
    _joined(desk.bridge)
    assert desk.bridge.links.get("far") is not None


def test_a_server_that_is_tried_first_says_what_comes_next(far: Bridge, desk: Desk, net: Net) -> None:
    tried = desk.send("/probe", kind="lantern", where="https://far/")
    assert "The server answers. The bridge is not connected to it yet." in tried.text
    assert len(desk.bridge.runtime.config.sources) == 1 and not far.lantern.desk.waiting()
    net.off.add("far")
    assert "cannot be reached" in desk.send("/probe", kind="lantern", where="https://far/").text
    assert neighbour.NOT_HTTPS in desk.send("/probe", kind="lantern", where="http://far/").text


def test_an_access_that_is_over_can_be_asked_for_again(far: Bridge, desk: Desk) -> None:
    desk.send("", kind="lantern", where="https://far/", invitation=far.invite())
    _joined(desk.bridge)
    desk.bridge.look()
    assert "Files" in desk.send("/far/test").text or desk.send("/far/test").status_code == 200
    for device in far.accounts.devices():
        far.accounts.revoke(device.id)
    desk.bridge.look()
    page = desk.page()
    assert "does not let the bridge in any more" in page and "Ask to be let in" in page
    (check,) = [c for c in health.run(desk.bridge.runtime) if c.name == "source:far"]
    assert (check.status, check.code) == (health.FAIL, "access")
    items = [item for _, item in attention.checks(desk.bridge.runtime)]
    assert "The server {name} does not let the bridge in" in [i.text for i in items]
    assert "This server does not let the bridge in any more." in desk.page("/admin/")
    assert desk.send("/far/test").status_code == 200


def test_a_server_nobody_connected_is_no_failure(far: Bridge, desk: Desk) -> None:
    desk.send("", kind="lantern", where="https://far/")
    _waiting(desk.bridge)
    desk.bridge.look()
    (check,) = [c for c in health.run(desk.bridge.runtime) if c.name == "source:far"]
    assert (check.status, check.code) == (health.WARN, "access")


def test_a_source_that_is_removed_gives_its_access_back(far: Bridge, desk: Desk) -> None:
    desk.send("", kind="lantern", where="https://far/", invitation=far.invite())
    _joined(desk.bridge)
    assert len(far.accounts.devices()) == 1
    assert desk.send("/far/remove").status_code == 303
    until = time.monotonic() + 10
    while far.accounts.devices() and time.monotonic() < until:
        time.sleep(0.02)
    assert not far.accounts.devices() and desk.bridge.links.get("far") is None
    assert json.loads((desk.bridge.folder / "state" / "links.json").read_text("utf-8"))["links"] == []


def test_a_server_that_moved_is_followed_when_somebody_says_so(
    far: Bridge, desk: Desk, net: Net, tmp_path: Path
) -> None:
    desk.send("", kind="lantern", where="https://far/", invitation=far.invite())
    _joined(desk.bridge)
    desk.bridge.look()
    desk.bridge.shop("far").neighbour = Neighbour(True, address="https://new/")
    assert "This server says its address is now:" in desk.page()
    # another server at that address, or nobody: nothing changes
    Bridge(net, tmp_path, "new")
    assert neighbour.NOT_THERE in desk.send("/far/address", to="https://new/").text
    assert neighbour.NOT_THERE in desk.send("/far/address", to="https://elsewhere/").text
    assert not [r for r in net.asked if r.url.host in ("new", "elsewhere") and "authorization" in r.headers]
    net.hosts["new"] = TestClient(far.app, base_url="https://new")
    assert desk.send("/far/address", to="https://new/").status_code == 303
    assert desk.bridge.runtime.config.sources[1].location == "https://new/"
    net.off.add("far")
    desk.bridge.look()
    assert desk.bridge.names() == ["Calm Tide"] and desk.bridge.error("far") is None


def test_the_diagnostic_tells_nothing_of_the_access(far: Bridge, desk: Desk) -> None:
    desk.send("", kind="lantern", where="https://far/", invitation=far.invite())
    _joined(desk.bridge)
    link = desk.bridge.links.get("far")
    assert link is not None and link.key is not None
    said = json.dumps(desk.bridge.app.state.admin_pages.diagnostic())
    assert '"connected": true' in said and link.token not in said and link.key not in said
    assert link.token not in desk.page() and link.token not in desk.page("/admin/logs")


def test_the_form_is_read_whatever_was_pasted() -> None:
    code = "ABCD-EFGH-JKLM-NPQR"
    link = f"https://far.example.org/pair?invitation={code}&spki={'ab' * 32}"
    read = neighbour.read_form({"where": link})
    assert (read["where"], read["invitation"], read["pin_spki"]) == ("https://far.example.org/", code, "ab" * 32)
    read = neighbour.read_form({"where": "far.example.org", "invitation": code})
    assert (read["where"], read["invitation"], read["pin_spki"]) == ("https://far.example.org/", code, "")
    with pytest.raises(ConfigError):
        neighbour.read_form({"where": "http://far.example.org/pair?invitation=x"})


def test_what_the_bridge_says_of_a_server_is_translated() -> None:
    from lantern_bridge.admin import words
    from lantern_bridge.neighbours import SAID as OF_A_TRY
    from lantern_bridge.neighbours import STOPPED
    from lantern_bridge.sources.lantern import SAID

    french = translator("fr")
    for error in (*SAID, *OF_A_TRY):
        assert words.settled(error)
        if error != STOPPED:
            assert french(words.sentence(error)) != words.sentence(error)
