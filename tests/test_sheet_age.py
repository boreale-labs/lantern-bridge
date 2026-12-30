# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The age rating an administrator writes for a game decides who sees it, everywhere and at once, and leaves with one
gesture. A lower one than the sources' is asked for before it is kept. The games are made up."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lantern_bridge.sheet_edits import EditError, parse
from test_admin import _admin, _csrf
from test_unknown_ages import FROST, MOSS, Bridge

V1 = "/api/lantern/v1"


def _boss(bridge: Bridge) -> tuple[TestClient, str]:
    boss = _admin(TestClient(bridge.app, client=("127.0.0.1", 50000), follow_redirects=False))
    return boss, _csrf(boss.get(f"/admin/library/{FROST}/sheet").text)


def _sees(bridge: Bridge, title_id: str, file: str) -> bool:
    """Whether the child's console is given the game: its list, its sheet, the search and its file all say the same."""
    kid = bridge.consoles["kid"]
    listed = title_id in bridge.apps("kid")
    name = bridge.runtime.projection.title(title_id).name
    found = kid.get(f"{V1}/apps", params={"platform": "switch", "q": name.split()[0]}).json()["items"]
    said = {
        listed,
        kid.get(f"{V1}/titles/{title_id}?platform=switch").status_code == 200,
        title_id in [a["title_id"] for a in found],
        kid.get(file).status_code == 200,
    }
    assert len(said) == 1, "one way is closed and another open"
    return listed


def test_a_rating_is_one_of_a_board_that_is_known() -> None:
    assert parse("ratings", "PEGI:12") == "PEGI:12" and parse("ratings", " ESRB:E10+ ") == "ESRB:E10+"
    for wrong in ("PEGI", "PEGI:13", "HOME:3", "12"):
        with pytest.raises(EditError):
            parse("ratings", wrong)


def test_the_rating_written_here_decides_who_sees_the_game_at_once(tmp_path: Path) -> None:
    bridge = Bridge(tmp_path)
    bridge.turn()
    boss, token = _boss(bridge)
    files = {t: app["file"] for t, app in bridge.apps("grown").items()}
    assert not _sees(bridge, FROST, files[FROST]) and _sees(bridge, MOSS, files[MOSS])
    since = bridge.consoles["kid"].get(f"{V1}/changes?platform=switch").json()["since"]
    grown = bridge.consoles["grown"].get(f"{V1}/changes?platform=switch").json()["since"]

    page = f"/admin/library/{FROST}/sheet"
    asked = boss.post(page, data={"csrf": token, "name": "Frost Valley", "ratings": "PEGI:7"})
    assert asked.status_code == 200 and "Not saved yet" in asked.text and 'name="lower_ok"' in asked.text
    assert "Frost Valley" in asked.text, "what was typed is still there"
    assert bridge.runtime.sheet_edits.get(FROST) == {} and not _sees(bridge, FROST, files[FROST])

    assert boss.post(page, data={"csrf": token, "ratings": "PEGI:7", "lower_ok": "PEGI:3"}).status_code == 200
    assert bridge.runtime.sheet_edits.get(FROST) == {}, "a yes given for another rating is no yes"

    assert boss.post(page, data={"csrf": token, "ratings": "PEGI:7", "lower_ok": "PEGI:7"}).status_code == 303
    assert _sees(bridge, FROST, files[FROST]), "before any pass"
    assert [(r.system, r.rating) for r in bridge.runtime.projection.title(FROST).ratings] == [("PEGI", "7")]
    assert bridge.runtime.projection.provenance[FROST]["ratings"] == "custom"
    again = bridge.consoles["kid"].get(f"{V1}/changes", params={"platform": "switch", "since": since})
    assert again.status_code == 200, "nothing is read again"
    assert [a["title_id"] for a in again.json()["added"]] == [FROST] and again.json()["removed"] == []
    other = bridge.consoles["grown"].get(f"{V1}/changes", params={"platform": "switch", "since": grown})
    assert other.json()["added"] == other.json()["removed"] == [], "one with no limit has nothing to learn"
    event = bridge.runtime.history.events()[0]
    assert event.kind == "sheet_edited" and event.actor == "boss" and "ratings" in event.detail

    # saved again with the rest of the page: nothing more to say yes to
    assert boss.post(page, data={"csrf": token, "ratings": "PEGI:7", "name": "Frost"}).status_code == 303
    bridge.turn()
    assert _sees(bridge, FROST, files[FROST]), "reading the sources again changes nothing"

    # a higher one needs no yes, and closes every way at once
    since = bridge.consoles["kid"].get(f"{V1}/changes?platform=switch").json()["since"]
    saved = boss.post(f"/admin/library/{MOSS}/sheet", data={"csrf": token, "ratings": "ESRB:M"})
    assert saved.status_code == 303 and not _sees(bridge, MOSS, files[MOSS])
    told = bridge.consoles["kid"].get(f"{V1}/changes", params={"platform": "switch", "since": since})
    moss = bridge.apps("grown")[MOSS]["id"]
    assert told.json()["removed"] == [moss] and told.json()["added"] == []

    assert boss.post(page, data={"csrf": token, "ratings": "PEGI:7", "revert": "ratings"}).status_code == 303
    assert not _sees(bridge, FROST, files[FROST]), "back to the sources' 18"
    boss.post(f"/admin/library/{MOSS}/sheet", data={"csrf": token, "revert": "*"})
    assert _sees(bridge, MOSS, files[MOSS])


def test_a_game_no_source_could_rate_yet_goes_back_to_hidden(tmp_path: Path) -> None:
    bridge = Bridge(tmp_path, out=True)
    bridge.turn()
    boss, token = _boss(bridge)
    file = bridge.apps("grown")[MOSS]["file"]
    page = f"/admin/library/{MOSS}/sheet"
    assert not _sees(bridge, MOSS, file)
    assert boss.post(page, data={"csrf": token, "ratings": "PEGI:3"}).status_code == 303
    assert _sees(bridge, MOSS, file), "the administrator said its age"
    assert boss.post(page, data={"csrf": token, "ratings": ""}).status_code == 303
    assert not _sees(bridge, MOSS, file), "nobody says its age any more, before any pass too"
    bridge.turn()
    assert not _sees(bridge, MOSS, file)


def test_the_rating_written_here_holds_through_a_restart(tmp_path: Path) -> None:
    bridge = Bridge(tmp_path)
    bridge.turn()
    boss, token = _boss(bridge)
    boss.post(f"/admin/library/{MOSS}/sheet", data={"csrf": token, "ratings": "PEGI:16"})
    again = Bridge(tmp_path, out=True)
    again.turn()
    assert MOSS not in again.apps("kid") and MOSS in again.apps("grown")
