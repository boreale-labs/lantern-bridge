# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The rankings of the games: who is counted, what an app gets, what the administrators see and decide."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.server.accounts import utc
from lantern.server.activity import StoredActivity, new_activity_id
from lantern.server.telemetry import TelemetrySettings
from lantern.telemetry import week_of
from lantern.uid import new_uid

from lantern_bridge import rankings
from lantern_bridge.admin import presets
from lantern_bridge.admin.i18n import CATALOGS
from lantern_bridge.admin.permissions import may
from lantern_bridge.config import (
    RANKINGS,
    AccountPages,
    ConfigError,
    FolderSource,
    TelemetryPlan,
    load_or_create,
    parse_telemetry,
)
from lantern_bridge.telemetry import settings_of
from test_account_pages import _bridge, _operator, _post, _signed
from test_telemetry import _full, _offer, _send

GAMES = {f"0100ABCD000{n}0000": name for n, name in enumerate(("Amber", "Birch", "Cedar", "Dune"), start=1)}
AMBER, BIRCH, CEDAR, DUNE = GAMES
SECTIONS = "/api/lantern/v1/sections"
PAGE = "/admin/statistics/rankings"


def _shelf(tmp_path: Path, plan: TelemetryPlan, *people: str, read: bool = True, days: int = 30) -> Any:
    folder = tmp_path / "shelf"
    folder.mkdir(exist_ok=True)
    for title_id, name in GAMES.items():
        (folder / f"{name} [{title_id}][v0].nsp").write_bytes(name.encode() * 50)
    app = _bridge(
        tmp_path,
        telemetry=plan,
        sources=[FolderSource("shelf", folder)],
        account_pages=AccountPages(activity_days=days),
    )
    for name in people:
        app.state.accounts.create_user(name, presets.PRESETS["full"])
    if read:
        app.state.runtime.cycle(batch=50)
    return app


def _play(**minutes: int) -> dict[str, Any]:
    """The same minutes in each of the last eight weeks that are over; `then_…`: in the first four alone."""
    today = datetime.now(UTC).date()
    weeks = [week_of(today - timedelta(weeks=back)) for back in range(8, -1, -1)]
    names = {name.lower(): title_id for title_id, name in GAMES.items()}
    titles = []
    for name, n in minutes.items():
        late = name.startswith("now_")
        titles.append(
            {"title_id": names[name.removeprefix("now_")], "weeks": dict.fromkeys(weeks[4 if late else 0 : 8], n)}
        )
    return {"first_week": weeks[0], "last_week": weeks[-1], "partial": [weeks[-1]], "titles": titles}


def _apps(*title_ids: str) -> list[dict[str, Any]]:
    return [{"title_id": t, "app_id": t, "type": "base", "version_code": 0} for t in title_ids]


def _agree(app: Any, user: str, told: int, uses: tuple[str, ...] = ("rankings",), **sections: Any) -> TestClient:
    console = _full(app, user)
    sent = _send(console, uses=list(uses), rankings_accounts=told, **sections)
    assert sent.status_code in (200, 201, 204), sent.text
    return console


def _lists(console: TestClient, language: str = "en") -> dict[str, list[str]]:
    """What an app gets: the title ids of each list, by its name."""
    apps = {a["id"]: a["title_id"] for a in console.get("/api/lantern/v1/apps").json()["items"]}
    found = console.get(SECTIONS, headers={"accept-language": language}).json()["sections"]
    return {s["title"]: [apps[i] for i in s["apps"]] for s in found}


# -- the settings ---------------------------------------------------------------


def test_the_rankings_are_on_with_ten_accounts_until_told_otherwise() -> None:
    plan = parse_telemetry(None)
    assert (plan.rankings, plan.rankings_accounts, plan.rankings_kinds) == (True, 10, tuple(rankings.TITLES))
    assert parse_telemetry(plan.table()) == plan
    assert parse_telemetry({"rankings_accounts": 1, "rankings_without": [AMBER.lower(), AMBER]}).rankings_without == (
        AMBER,
    )


@pytest.mark.parametrize("text", [None, "", "[telemetry]\nenabled = true\ndays = 200\n"], ids=["new", "none", "older"])
def test_without_a_setting_the_ten_of_the_bridge_are_used_not_the_number_of_the_sdk(
    tmp_path: Path, text: str | None
) -> None:
    """The SDK's own default is 5: a bridge just installed, or updated from before the rankings, must not fall on it."""
    path = tmp_path / "config.toml"
    if text is not None:
        path.write_text(f'uid = "{new_uid()}"\nname = "Test shelf"\n{text}')
    plan = load_or_create(path).telemetry
    people = [f"user{n}" for n in range(9)]
    app = _shelf(tmp_path, plan, *people)
    records = app.state.admin_pages.lantern.telemetry
    assert TelemetrySettings().rankings_accounts != 10 and records.settings.rankings_accounts == 10
    has: dict[str, Any] = {"apps": _apps(AMBER, BIRCH, CEDAR)}
    for name in people:
        _agree(app, name, 10, **has)
    lea = _full(app)
    assert lea.get("/.well-known/lantern").json()["limits"]["rankings_accounts"] == 10
    assert _lists(lea) == {}, "nine accounts are not enough"
    _send(lea, uses=["rankings"], rankings_accounts=10, **has)
    records.store.keep_rankings(None)  # as when the next week begins
    assert _lists(lea) == {"Most installed": [AMBER, BIRCH, CEDAR]}


@pytest.mark.parametrize(
    "raw",
    [
        {"rankings": "yes"},
        {"rankings_accounts": 0},
        {"rankings_accounts": 1001},
        {"rankings_accounts": True},
        {"rankings_kinds": []},
        {"rankings_kinds": ["most-wanted"]},
        {"rankings_without": ["Amber"]},
        {"rankings_without": AMBER},
    ],
)
def test_a_setting_out_of_bounds_is_refused(raw: dict[str, Any]) -> None:
    with pytest.raises(ConfigError):
        parse_telemetry(raw)


def test_the_use_is_offered_only_when_a_list_can_be_made() -> None:
    def uses(**plan: Any) -> tuple[str, ...]:
        return tuple(settings_of(TelemetryPlan(**plan), messages=True, activity_days=30).uses)

    assert "rankings" in uses()
    assert "rankings" not in uses(rankings=False) and "rankings" not in uses(enabled=False)
    assert "rankings" not in uses(sections=("system", "homebrew"))
    assert "rankings" not in uses(sections=("system", "apps"), rankings_kinds=("rising",))
    assert rankings.given(TelemetryPlan(sections=("apps",)), 0) == ("most-installed",)
    assert rankings.given(TelemetryPlan(sections=("apps",)), 30) == ("most-installed", "most-downloaded")
    assert rankings.given(TelemetryPlan(), 28) == ("most-played", "rising", "most-installed"), (
        "a Monday needs a day more"
    )
    alone = TelemetryPlan(rankings_kinds=("most-downloaded",), sections=("system",))
    assert rankings.given(alone, 90) == (), "the use wants the games or the play time (spec § 5.10)"


# -- what an app gets --------------------------------------------------------------


def test_an_app_gets_the_order_alone_in_its_language(tmp_path: Path) -> None:
    app = _shelf(tmp_path, TelemetryPlan(rankings_accounts=2), "tom", "mia")
    both: dict[str, Any] = {"apps": _apps(AMBER, BIRCH, CEDAR), "play": _play(amber=60, birch=60, cedar=20)}
    lea = _agree(app, "lea", 2, **both)
    _agree(app, "tom", 2, **both)
    _agree(app, "mia", 2, apps=_apps(CEDAR, DUNE), play=_play(cedar=20, now_dune=300))
    features, offer = _offer(lea)
    assert features and "rankings" in offer["uses"]
    assert lea.get("/.well-known/lantern").json()["limits"]["rankings_accounts"] == 2
    assert _lists(lea) == {"Most played": [CEDAR, AMBER, BIRCH], "Most installed": [CEDAR, AMBER, BIRCH]}
    assert set(_lists(lea, "fr")) == {CATALOGS["fr"]["Most played"], CATALOGS["fr"]["Most installed"]}
    for section in lea.get(SECTIONS).json()["sections"]:
        assert set(section) <= {"id", "title", "kind", "period", "calculated", "apps"}, "neither who nor how many"
    assert TestClient(app).get(SECTIONS).status_code == 401, "the accounts alone"


def test_who_did_not_agree_or_was_told_another_number_is_not_counted(tmp_path: Path) -> None:
    app = _shelf(tmp_path, TelemetryPlan(rankings_accounts=1), "tom", "mia")
    has: dict[str, Any] = {"apps": _apps(AMBER, BIRCH, CEDAR)}
    tom = _agree(app, "tom", 3, ("view", "statistics", "rankings"), **has)
    _send(_full(app, "mia"), uses=["view", "statistics"], **has)
    assert _lists(tom) == {}
    page = _operator(app).get(PAGE).text
    assert "Accounts that agree to be counted now: 0." in page and page.count("Not shown yet") == 3
    assert "A game needs 1 account to be in a list: anyone can guess who plays what." in page


def test_the_lists_wait_for_the_library_and_are_counted_by_the_bridge_itself(tmp_path: Path) -> None:
    app = _shelf(tmp_path, TelemetryPlan(rankings_accounts=1), read=False)
    lea = _agree(app, "lea", 1, apps=_apps(AMBER, BIRCH, CEDAR))
    lantern = app.state.admin_pages.lantern
    assert lea.get(SECTIONS).json()["sections"] == [] and lantern.telemetry.store.rankings() is None
    assert "The library is being read." in _operator(app).get(PAGE).text
    app.state.runtime.cycle(batch=50)
    app.state.runtime.cycle(batch=50)  # nobody asked for them
    assert lantern.telemetry.store.rankings() is not None
    assert _lists(lea) == {"Most installed": [AMBER, BIRCH, CEDAR]}


# -- the most downloaded games ---------------------------------------------------------


def _took(app: Any, user: str, *title_ids: str, weeks: float = 2) -> None:
    """These games downloaded by the console of an account, so many weeks before this one began."""
    (device,) = app.state.accounts.devices(user)
    at = utc(_monday() - timedelta(weeks=weeks))
    for title_id in title_ids:
        item = StoredActivity(
            new_activity_id(), user, "download", at, device.device, device.id, "switch", title_id, name=GAMES[title_id]
        )
        assert app.state.runtime.diary.add(item, at)


def _monday() -> datetime:
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return today - timedelta(days=today.weekday())


def _whole(app: Any, days: int) -> None:
    """As if the bridge had kept the activity for so many days."""
    since = utc(datetime.now(UTC) - timedelta(days=days))
    app.state.runtime.diary._db.execute("UPDATE whole SET since = ?", (since,))


BOTH = ("rankings", "downloads")


def test_the_most_downloaded_games_are_those_of_the_most_accounts(tmp_path: Path) -> None:
    app = _shelf(tmp_path, TelemetryPlan(rankings_accounts=1), "tom", days=60)
    _whole(app, 60)
    lea = _agree(app, "lea", 1, BOTH)
    _agree(app, "tom", 1, BOTH)
    _took(app, "lea", AMBER, weeks=3)
    _took(app, "lea", AMBER, BIRCH, CEDAR)  # one of them again, which counts once
    _took(app, "tom", CEDAR)
    _took(app, "tom", DUNE, weeks=6)  # before the period
    assert _lists(lea) == {"Most downloaded": [CEDAR, AMBER, BIRCH]}
    assert set(_lists(lea, "fr")) == {CATALOGS["fr"]["Most downloaded"]}
    (section,) = lea.get(SECTIONS).json()["sections"]
    assert section["kind"] == "most-downloaded"
    assert set(section) <= {"id", "title", "kind", "period", "calculated", "apps"}, "neither who nor how many"
    page = _operator(app).get(PAGE).text
    assert ">Cedar</a>" in page[page.index("Most downloaded</h2>") :] and "Not counted this week" not in page


def test_the_downloads_need_both_agreements(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _shelf(tmp_path, TelemetryPlan(rankings_accounts=1), "tom", "mia", days=60)
    _whole(app, 60)
    lea = _agree(app, "lea", 1, ("rankings",))
    _agree(app, "tom", 1, ("statistics", "downloads"))
    _agree(app, "mia", 1, BOTH)
    for user in ("lea", "tom", "mia"):
        _took(app, user, *((AMBER, BIRCH, CEDAR) if user == "mia" else GAMES))
    diary, asked = app.state.runtime.diary, []
    read = diary.activity

    def noted(user: str, since: str) -> list[StoredActivity]:
        asked.append(user)
        found: list[StoredActivity] = read(user, since)
        return found

    monkeypatch.setattr(diary, "activity", noted)
    assert _lists(lea) == {"Most downloaded": [AMBER, BIRCH, CEDAR]}
    assert asked == ["mia"], "the activity of the others is not even read"


@pytest.mark.parametrize(("kinds", "days"), [(("most-installed",), 60), (RANKINGS, 28), (RANKINGS, 0)])
def test_the_activity_is_not_read_for_a_list_that_is_not_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kinds: tuple[str, ...], days: int
) -> None:
    app = _shelf(tmp_path, TelemetryPlan(rankings_accounts=1, rankings_kinds=kinds), days=days)
    if days:
        _whole(app, 60)
    lea = _agree(app, "lea", 1, BOTH if days else ("rankings",), apps=_apps(AMBER, BIRCH, CEDAR))
    monkeypatch.setattr(app.state.runtime.diary, "activity", lambda *_: pytest.fail("read"))
    assert set(_lists(lea)) == {"Most installed"}
    page = _operator(app).get(PAGE).text
    assert "Most downloaded</h2>" not in page
    assert ("has to be kept for at least 29 days" in page) is (days < 29), "said only when the list was chosen"


def test_the_downloads_wait_for_a_monday_when_the_activity_holds_four_whole_weeks(tmp_path: Path) -> None:
    app = _shelf(tmp_path, TelemetryPlan(rankings_accounts=1))
    records = app.state.admin_pages.lantern.telemetry
    lea = _agree(app, "lea", 1, BOTH)
    _took(app, "lea", *GAMES)
    now = {"at": _monday() + timedelta(days=2, hours=1)}
    records.now = lambda: now["at"]

    def again() -> dict[str, list[str]]:
        records.store.keep_rankings(None)
        return _lists(lea)

    _whole(app, 40)
    assert again() == {}, "on a Wednesday, 30 days no longer hold the first day"
    page = _operator(app).get(PAGE).text
    assert "Not counted this week" in page[page.index("Most downloaded</h2>") :]
    now["at"] = _monday() + timedelta(hours=1)
    assert set(again()) == {"Most downloaded"}
    _whole(app, 10)
    assert again() == {}, "nobody knows what was downloaded before the activity was kept"


def test_a_higher_number_later_in_the_week_keeps_the_downloads_only_if_the_activity_does(tmp_path: Path) -> None:
    for days, there in ((30, False), (60, True)):
        (tmp_path / str(days)).mkdir()
        app = _shelf(tmp_path / str(days), TelemetryPlan(rankings_accounts=1), "tom", days=days)
        records, now = app.state.admin_pages.lantern.telemetry, {"at": _monday() + timedelta(hours=1)}
        consoles = [_agree(app, user, 1, BOTH) for user in ("lea", "tom")]
        for user in ("lea", "tom"):
            _took(app, user, *GAMES)
        _whole(app, 80)  # the real clock, later in the week, may have erased the first day
        records.now = lambda now=now: now["at"]
        assert set(_lists(consoles[0])) == {"Most downloaded"}
        now["at"] += timedelta(days=3)
        records.settings = replace(records.settings, rankings_accounts=2)
        assert set(_lists(consoles[0])) == ({"Most downloaded"} if there else set()), days


def test_a_list_chosen_after_the_count_of_the_week_waits_for_the_next(tmp_path: Path) -> None:
    app = _shelf(tmp_path, TelemetryPlan(rankings_accounts=1, rankings_kinds=("most-installed",)), days=60)
    _whole(app, 60)
    lea = _agree(app, "lea", 1, BOTH, apps=_apps(*GAMES))
    _took(app, "lea", *GAMES)
    assert set(_lists(lea)) == {"Most installed"}
    boss = _operator(app)
    chosen = {"telemetry_ranking_rising": "", "telemetry_ranking_most-downloaded": "on"}
    assert _settings(boss, telemetry_rankings_accounts="1", **chosen).status_code == 303
    app.state.runtime.cycle(batch=50)
    assert _lists(lea) == {}, "one count a week at most (L-5.10-54)"
    assert "Not counted this week" in boss.get(PAGE).text
    app.state.admin_pages.lantern.telemetry.store.keep_rankings(None)  # as when the next week begins
    assert set(_lists(lea)) == {"Most downloaded"}


@pytest.mark.parametrize(
    ("whole", "day"),
    [
        ("2026-11-20T08:00:00Z", "2026-12-28"),  # long enough: the next Monday
        ("2026-11-30T00:00:00Z", "2026-12-28"),
        ("2026-11-30T09:00:00Z", "2027-01-04"),  # that Monday is not whole
        ("2026-12-23T09:00:00Z", "2027-01-25"),
        (None, "2026-12-28"),
    ],
)
def test_the_page_says_when_the_downloads_can_be_counted(whole: str | None, day: str) -> None:
    waits = rankings._waits(date(2026, 12, 28), whole)
    assert waits.isoformat() == day and waits.weekday() == 0
    if whole is not None:
        assert rankings.covers(whole, waits - timedelta(weeks=4))


def test_a_person_reads_that_their_downloads_count(tmp_path: Path) -> None:
    said = {
        "/account/telemetry": "they count in the list of the most downloaded games",
        "/account/activity": "your downloads also count in the list of the most downloaded games",
    }
    for days, there in ((30, True), (20, False)):
        (tmp_path / str(days)).mkdir()
        me = _signed(_shelf(tmp_path / str(days), TelemetryPlan(), days=days))
        for path, text in said.items():
            assert (text in me.get(path).text) is there, (path, days)


def test_the_age_limit_of_an_account_holds_for_its_lists(tmp_path: Path) -> None:
    app = _shelf(tmp_path, TelemetryPlan(rankings_accounts=1), "kid")
    lea = _agree(app, "lea", 1, apps=_apps(*GAMES))
    kid = _full(app, "kid")
    assert len(_lists(kid)["Most installed"]) == 4
    lantern = app.state.admin_pages.lantern
    hides = lantern.hides
    lantern.hides = lambda account: (
        (lambda platform, title_id: title_id in (AMBER, BIRCH)) if account.name == "kid" else hides(account)
    )
    assert _lists(kid) == {} and len(_lists(lea)["Most installed"]) == 4, "two games are not a list"


# -- what the administrators see and decide ------------------------------------------


def test_the_page_shows_the_lists_as_they_are_given(tmp_path: Path) -> None:
    app = _shelf(tmp_path, TelemetryPlan(rankings_accounts=1))
    _agree(app, "lea", 1, apps=_apps(AMBER, BIRCH, CEDAR), play=_play(amber=60, birch=60, now_dune=60, cedar=60))
    page = _operator(app).get(PAGE).text
    installed = page[page.index("Most installed</h2>") :]
    assert [installed.index(f">{name}</a>") for name in ("Amber", "Birch", "Cedar")] == sorted(
        installed.index(f">{name}</a>") for name in ("Amber", "Birch", "Cedar")
    )
    assert "Dune" in page[page.index("Most played</h2>") : page.index("Rising</h2>")]
    assert page.count("Not shown yet") == 1, "one game alone rose"
    assert ">lea<" not in page and "Accounts that agree to be counted now: 1." in page


def test_a_game_is_taken_out_and_put_back_by_an_administrator(tmp_path: Path) -> None:
    app = _shelf(tmp_path, TelemetryPlan(rankings_accounts=1))
    lea = _agree(app, "lea", 1, apps=_apps(*GAMES))
    boss = _operator(app)
    done = _post(boss, f"{PAGE}/remove", PAGE, game=BIRCH)
    assert done.headers["location"].endswith("/statistics/rankings?m=ranking_removed")
    page = boss.get(PAGE).text
    assert "The library is being read" not in page and page.count("Remove: Amber") == 1, "the lists stay meanwhile"
    app.state.runtime.cycle(batch=50)
    page = boss.get(f"{PAGE}?m=ranking_removed").text
    assert "no list shows this game any more" in page and "Put Birch back in the rankings" in page
    assert _lists(lea) == {"Most installed": [AMBER, CEDAR, DUNE]}
    assert _post(boss, f"{PAGE}/restore", PAGE, game=BIRCH).status_code == 303
    app.state.runtime.cycle(batch=50)
    assert _lists(lea) == {"Most installed": [AMBER, BIRCH, CEDAR, DUNE]}
    assert _post(boss, f"{PAGE}/remove", PAGE, game="Birch").status_code == 400
    assert _post(boss, f"{PAGE}/other", PAGE, game=BIRCH).status_code == 404
    assert may("manager", "GET", PAGE) and not may("observer", "GET", PAGE)
    assert not may("manager", "POST", f"{PAGE}/remove") and may("admin", "POST", f"{PAGE}/remove")


def _settings(boss: TestClient, **more: str) -> Any:
    fields = {"telemetry_rankings": "on", "telemetry_ranking_rising": "on"} | more
    return _post(boss, "/admin/config/rankings", "/admin/config/rankings", **{k: v for k, v in fields.items() if v})


def test_the_number_is_one_of_those_offered_or_ones_own(tmp_path: Path) -> None:
    app = _shelf(tmp_path, TelemetryPlan())
    boss = _operator(app)

    def plan() -> TelemetryPlan:
        found: TelemetryPlan = app.state.admin_pages.config.telemetry
        return found

    page = boss.get("/admin/config/rankings").text
    for risk in ("Anyone can guess who plays what", "One can sometimes guess", "The safest of these"):
        assert risk in page
    assert 'value="10" checked' in page
    assert _settings(boss, telemetry_rankings_accounts="3", telemetry_rankings_other="7").status_code == 303
    assert (plan().rankings_accounts, plan().rankings_kinds) == (3, ("rising",))
    assert _settings(boss, telemetry_rankings_accounts="other", telemetry_rankings_other="7").status_code == 303
    assert (
        plan().rankings_accounts == 7
        and 'value="other" id="rankings-other" checked' in boss.get("/admin/config/rankings").text
    )
    for wrong in ("", "0", "1001", "two", "-3", "²"):
        refused = _settings(boss, telemetry_rankings_accounts="other", telemetry_rankings_other=wrong)
        assert refused.status_code == 400 and "Write a whole number from 1 to 1000." in refused.text
    none = _settings(boss, telemetry_rankings_accounts="3", telemetry_ranking_rising="")
    assert none.status_code == 400 and "Choose at least one ranking" in none.text
    off = _settings(boss, telemetry_rankings_accounts="3", telemetry_rankings="", telemetry_ranking_rising="")
    assert off.status_code == 303 and (plan().rankings, plan().rankings_kinds) == (False, ("rising",))
    assert "The rankings are off" in boss.get(PAGE).text
    assert _settings(boss).status_code == 303 and plan().rankings_accounts == 3, "a form without it leaves it"


def test_a_lower_number_waits_for_the_people_and_a_higher_one_does_not(tmp_path: Path) -> None:
    app = _shelf(tmp_path, TelemetryPlan(rankings_accounts=2), "tom")
    lea = _agree(app, "lea", 2, apps=_apps(AMBER, BIRCH, CEDAR))
    _agree(app, "tom", 2, apps=_apps(AMBER, BIRCH, CEDAR))
    assert set(_lists(lea)) == {"Most installed"}
    boss = _operator(app)
    installed = {"telemetry_ranking_most-installed": "on"}
    _settings(boss, telemetry_rankings_accounts="1", **installed)
    app.state.runtime.cycle(batch=50)
    page = boss.get(PAGE).text
    assert "Accounts that agree to be counted now: 0." in page and "still counted with 2 accounts" in page
    _agree(app, "lea", 1, apps=_apps(AMBER, BIRCH, CEDAR))
    assert "Accounts that agree to be counted now: 1." in boss.get(PAGE).text
    _settings(boss, telemetry_rankings_accounts="5", **installed)
    app.state.runtime.cycle(batch=50)
    page = boss.get(PAGE).text
    assert "Accounts that agree to be counted now: 1." in page and "still counted" not in page
    assert _lists(lea) == {}, "a higher number holds at once"


def test_turned_off_the_lists_go_at_once(tmp_path: Path) -> None:
    app = _shelf(tmp_path, TelemetryPlan(rankings_accounts=1))
    lea = _agree(app, "lea", 1, ("view", "rankings"), apps=_apps(*GAMES))
    assert _lists(lea)
    _settings(_operator(app), telemetry_rankings_accounts="1", telemetry_rankings="")
    app.state.runtime.cycle(batch=50)
    assert lea.get(SECTIONS).json()["sections"] == [] and "rankings" not in _offer(lea)[1]["uses"]
    assert app.state.admin_pages.lantern.telemetry.store.rankings() is None


# -- the person's own page -----------------------------------------------------------


def test_a_person_stops_being_counted_from_their_page(tmp_path: Path) -> None:
    app = _shelf(tmp_path, TelemetryPlan(rankings_accounts=1))
    _agree(app, "lea", 1, ("view", "rankings"), apps=_apps(*GAMES))
    me = _signed(app)
    page = me.get("/account/telemetry").text
    assert "others may guess that it is you" in page and 'value="rankings"' in page
    records = app.state.admin_pages.lantern.telemetry
    (entry,) = records.entries("lea")
    done = _post(
        me,
        "/account/telemetry/stop",
        "/account/telemetry",
        console=entry.console,
        homebrew=entry.homebrew,
        section="rankings",
    )
    assert done.headers["location"].endswith("m=rankings_stopped")
    assert "leave the rankings at the next count" in me.get(done.headers["location"]).text
    (entry,) = records.entries("lea")
    assert entry.uses == ("view",) and "apps" in entry.sections and rankings.agreed(records) == 0


def test_the_next_count_is_on_the_next_monday(tmp_path: Path) -> None:
    app = _shelf(tmp_path, TelemetryPlan())
    records = app.state.admin_pages.lantern.telemetry
    for day, monday in ((date(2026, 12, 21), date(2026, 12, 28)), (date(2026, 12, 27), date(2026, 12, 28))):
        assert rankings.board(records, None, day).next == monday
