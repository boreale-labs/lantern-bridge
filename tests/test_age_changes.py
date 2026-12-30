# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A console that keeps its list learns, with the next changes it asks, what an age limit now shows and hides: an age
raised or lowered by a source, a limit set on the account or the device, many games at once. It never reads the whole
library again for it. The games are made up."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from lantern.models import RatingCap

from lantern_bridge.sources.sheets import Sheet
from test_unknown_ages import CHILD, FROST, MOSS, Bridge

V1 = "/api/lantern/v1"
SEVEN = (("PEGI", "7"),)
ADULT = (("PEGI", "18"),)


class Console:
    """What a console keeps between two syncs: the apps and the titles it was told of, and its two tokens."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        listed = client.get(f"{V1}/apps?platform=switch").json()["items"]
        self.apps = {a["id"]: a["title_id"] for a in listed}
        self.since = client.get(f"{V1}/changes?platform=switch").json()["since"]
        self.titled = client.get(f"{V1}/titles/changes?platform=switch").json()["since"]
        ids = ",".join(sorted(set(self.apps.values())))
        said = client.get(f"{V1}/titles?platform=switch&ids={ids}").json() if ids else {"titles": []}
        self.titles = {t["title_id"] for t in said["titles"]}

    def sync(self) -> tuple[list[str], list[str]]:
        """Asks what changed, and applies it; returns the titles of the apps added and removed."""
        said = self.client.get(f"{V1}/changes", params={"platform": "switch", "since": self.since})
        assert said.status_code == 200, "nothing is read again"
        doc = said.json()
        self.since = doc["since"]
        gone = [self.apps.pop(i) for i in doc["removed"] if i in self.apps]
        self.apps |= {a["id"]: a["title_id"] for a in doc["added"]}
        sheets = self.client.get(f"{V1}/titles/changes", params={"platform": "switch", "since": self.titled})
        assert sheets.status_code == 200
        doc_t = sheets.json()
        self.titled = doc_t["since"]
        self.titles -= {r["title_id"] for r in doc_t["removed"]}
        self.titles |= {t["title_id"] for t in doc_t["titles"]}
        return sorted(a["title_id"] for a in doc["added"]), sorted(gone)

    def holds(self) -> set[str]:
        assert set(self.apps.values()) == self.titles, "the apps and the sheets say the same"
        return self.titles


def _said(bridge: Bridge, ages: dict[str, tuple[tuple[str, str], ...]]) -> None:
    """The source says these ages from now on, and the library is made again."""
    projection = bridge.runtime.projection
    sheets = dict(projection.sheets["romm"])
    for title_id, ratings in ages.items():
        sheets[title_id] = replace(sheets.get(title_id) or Sheet(title_id), ratings=ratings)
    projection.told("romm", sheets)
    projection.refresh()


def _started(tmp_path: Path) -> tuple[Bridge, Console, Console]:
    bridge = Bridge(tmp_path)
    bridge.turn()
    return bridge, Console(bridge.consoles["kid"]), Console(bridge.consoles["grown"])


def test_an_age_a_source_raises_takes_the_game_away_and_a_lower_one_gives_it(tmp_path: Path) -> None:
    bridge, kid, grown = _started(tmp_path)
    assert kid.holds() == {MOSS}
    _said(bridge, {MOSS: ADULT})
    assert kid.sync() == ([], [MOSS]) and kid.holds() == set()
    assert grown.sync() == ([], []) and grown.holds() == {FROST, MOSS}, "no limit, nothing to learn"
    assert kid.sync() == ([], []), "said once"

    _said(bridge, {MOSS: SEVEN, FROST: SEVEN})
    assert kid.sync() == ([FROST, MOSS], []) and kid.holds() == {FROST, MOSS}


def test_a_game_that_goes_up_and_back_between_two_syncs_is_not_told(tmp_path: Path) -> None:
    bridge, kid, _ = _started(tmp_path)
    _said(bridge, {MOSS: ADULT})
    _said(bridge, {MOSS: ()})
    assert kid.sync() == ([], []) and kid.holds() == {MOSS}


def test_an_age_that_hides_it_from_nobody_is_not_told(tmp_path: Path) -> None:
    bridge, kid, _ = _started(tmp_path)
    _said(bridge, {MOSS: SEVEN})
    assert kid.sync() == ([], [])


def test_the_limit_of_the_account_that_changes(tmp_path: Path) -> None:
    bridge, kid, _ = _started(tmp_path)
    accounts = bridge.app.state.accounts
    accounts.update_user("kid", rating_cap=None)
    assert kid.sync() == ([FROST], []) and kid.holds() == {FROST, MOSS}
    accounts.update_user("kid", rating_cap=CHILD)
    assert kid.sync() == ([], [FROST]) and kid.holds() == {MOSS}
    accounts.update_user("kid", rating_cap=RatingCap(age=18, unrated="hide"))
    assert kid.sync() == ([FROST], [MOSS]) and kid.holds() == {FROST}


def test_the_limit_of_one_console(tmp_path: Path) -> None:
    bridge, _, grown = _started(tmp_path)
    accounts = bridge.app.state.accounts
    [device] = [d for d in accounts.consoles() if d.user == "grown"]
    accounts.update_device(device.id, rating_cap=CHILD)
    assert grown.sync() == ([], [FROST]) and grown.holds() == {MOSS}
    accounts.update_device(device.id, rating_cap=None)
    assert grown.sync() == ([FROST], [])


def test_a_limit_and_an_age_that_change_between_two_syncs(tmp_path: Path) -> None:
    bridge, kid, _ = _started(tmp_path)
    bridge.app.state.accounts.update_user("kid", rating_cap=None)
    _said(bridge, {MOSS: ADULT, FROST: SEVEN})
    assert kid.sync() == ([FROST], []) and kid.holds() == {FROST, MOSS}


def test_those_who_listen_are_told_and_only_those_with_a_limit(tmp_path: Path) -> None:
    bridge, kid, grown = _started(tmp_path)

    def heard(console: Console) -> list[Any]:
        said = console.client.get(f"{V1}/changes", params={"platform": "switch", "since": console.since, "wait": "0"})
        return [e["event"] for e in said.json().get("events", [])]

    _said(bridge, {MOSS: ADULT})
    assert "library" in heard(kid)
    for console in (kid, grown):
        console.sync()
    bridge.app.state.accounts.update_user("kid", rating_cap=None)
    assert "library" in heard(kid) and heard(grown) == []
