# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What this server asks for (SPEC.md § 5.10): the setting, what the apps are told, the pairing pages that say where a
pairing stands, and the consoles that are held."""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.uid import new_uid

from lantern_bridge.admin import presets, settings
from lantern_bridge.config import Config, ConfigError, TelemetryPlan, load, parse_telemetry, parse_text, save
from lantern_bridge.pairing_state import Followed
from lantern_bridge.telemetry import settings_of
from test_account_pages import _bridge, _console, _operator, _pair, _post, _signed
from test_admin import _csrf
from test_telemetry import HOMEBREW, SYSTEM, _full, _kept, _send

PAIRING = "/api/lantern/v1/pairing"
REQUIRED = TelemetryPlan(required=("play", "view"), proposed=("statistics",))


class _Clock:
    """The desk's clock, moved by hand: a console may ask again at once, and a code ends when the test says."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _desk(app: Any) -> tuple[Any, _Clock]:
    desk, clock = app.state.admin_pages.lantern.desk, _Clock()
    desk.clock = clock
    return desk, clock


def _begin(console: TestClient, **more: Any) -> Any:
    return console.post(PAIRING, json={"schema": 1, "device": "Kitchen Switch", "scopes": ["library"], **more})


def _poll(console: TestClient, asked: dict[str, Any], clock: _Clock) -> Any:
    clock.now += 5
    return console.get(re.sub(r"^https?://[^/]+", "", asked["poll"]))


def _state(browser: TestClient, side: str, pairing_id: str) -> Any:
    return browser.get(f"/{side}/pair/state/{pairing_id}")


# -- the setting ----------------------------------------------------------------------------------------------


def test_nothing_is_asked_for_until_somebody_says_so() -> None:
    plan = parse_text("").telemetry
    assert (plan.required, plan.proposed, plan.held_from) == ((), (), None)
    assert not {"required", "proposed", "held_from"} & set(plan.table())
    said = settings_of(plan, messages=True, activity_days=30)
    assert (said.required, said.proposed, said.held_from) == ((), (), None)


def test_the_file_keeps_what_is_asked_for_in_the_texts_order(tmp_path: Path) -> None:
    plan = parse_telemetry(
        {"required": ["view", "play"], "proposed": ["history", "system"], "held_from": "2027-03-01T01:00:00+01:00"}
    )
    assert (plan.required, plan.proposed) == (("play", "view"), ("system", "history"))
    assert plan.held_from == "2027-03-01T00:00:00Z"
    path = tmp_path / "config.toml"
    save(path, Config(uid=new_uid(), name="Test shelf", telemetry=plan))
    assert load(path).telemetry == plan


@pytest.mark.parametrize(
    "raw",
    [
        {"required": "view"},
        {"required": ["address"]},
        {"proposed": ["view", 3]},
        {"required": ["view"], "proposed": ["view"]},
        {"required": ["play"]},  # no use: a console would share nothing a server reads
        {"required": ["downloads", "history"]},
        {"held_from": "tomorrow"},
        {"held_from": "2027-03-01T00:00:00"},  # no zone
        {"held_from": 5},
    ],
)
def test_what_does_not_stand_is_refused(raw: object) -> None:
    with pytest.raises(ConfigError):
        parse_telemetry(raw)


def test_what_the_server_stopped_offering_is_no_longer_asked_for() -> None:
    plan = TelemetryPlan(sections=("system",), required=("play", "view"), proposed=("history", "messages"))
    said = settings_of(plan, messages=False, activity_days=0)
    assert (said.required, said.proposed) == (("view",), ("history",))
    off = settings_of(TelemetryPlan(enabled=False, required=("view",)), messages=True, activity_days=30)
    assert (off.uses, off.required) == ((), ())


def test_the_page_sets_each_choice_and_the_day(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    page = boss.get("/admin/config/asks")
    assert (
        page.status_code == 200 and page.text.count('value="optional" checked') == 12
    )  # five sections, six uses, the apps' backups
    assert 'value="required" checked' not in page.text and 'value="proposed" checked' not in page.text
    assert "An app that is older than this choice can no longer pair" in page.text
    form = {"ask_play": "required", "ask_view": "required", "ask_history": "proposed"}
    saved = _post(boss, "/admin/config/asks", "/admin/config/asks", telemetry_held_from="2027-03-01", **form)
    assert saved.status_code == 303, saved.text
    plan = app.state.admin_pages.config.telemetry
    assert (plan.required, plan.proposed, plan.held_from) == (("play", "view"), ("history",), "2027-03-01T00:00:00Z")
    again = boss.get("/admin/config/asks").text
    assert again.count('value="required" checked') == 2 and 'value="2027-03-01"' in again
    assert "2 choices required" in boss.get("/admin/config").text
    # back to nothing: the day goes with what it was for
    assert _post(boss, "/admin/config/asks", "/admin/config/asks", telemetry_held_from="2027-03-01").status_code == 303
    assert app.state.admin_pages.config.telemetry == TelemetryPlan()


def test_the_page_refuses_what_no_console_could_meet(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    alone = _post(boss, "/admin/config/asks", "/admin/config/asks", ask_play="required")
    assert alone.status_code == 400 and "Also require one of these" in alone.text
    assert 'name="ask_play" value="required" checked' in alone.text  # what was chosen is given back
    day = _post(boss, "/admin/config/asks", "/admin/config/asks", ask_view="required", telemetry_held_from="soon")
    assert day.status_code == 400 and "Write a day" in day.text
    odd = _post(boss, "/admin/config/asks", "/admin/config/asks", ask_view="always")
    assert odd.status_code == 400
    assert app.state.admin_pages.config.telemetry == TelemetryPlan()


def test_the_settings_say_how_they_stand() -> None:
    def said(plan: TelemetryPlan) -> str:
        config = Config(uid=new_uid(), name="x", telemetry=plan)
        states = settings.states(
            config,
            sessions=1,
            failed=False,
            t=lambda text, **v: text.format(**v),
            n=lambda one, many, count, **v: (one if count == 1 else many).format(count=count, **v),
        )
        return states["asks"][0]

    assert said(TelemetryPlan()) == "Everything is optional"
    assert said(TelemetryPlan(proposed=("view",))) == "1 choice proposed"
    assert said(REQUIRED) == "2 choices required"
    off = Config(uid=new_uid(), name="x", telemetry=TelemetryPlan(enabled=False))
    assert "telemetry_asks" in settings.needless(off, far=True)


# -- what the apps are told -------------------------------------------------------------------------------------


def test_the_handshake_says_it_to_everyone_and_a_pairing_without_it_is_refused(tmp_path: Path) -> None:
    app = _bridge(tmp_path, telemetry=REQUIRED)
    stranger = TestClient(app, base_url="https://testserver", client=("203.0.113.50", 1))
    asks = stranger.get("/.well-known/lantern").json()["asks"]["telemetry"]
    assert (asks["required"], asks["proposed"]) == (["play", "view"], ["statistics"])
    refused = _begin(stranger)
    assert refused.status_code == 403 and refused.json()["code"] == "agreement_required"
    assert refused.json()["asks"]["telemetry"]["required"] == ["play", "view"]
    assert _begin(stranger, agreed=["play", "view"]).status_code == 200
    (tmp_path / "plain").mkdir()
    plain = TestClient(_bridge(tmp_path / "plain"), base_url="https://testserver", client=("203.0.113.50", 1))
    assert "asks" not in plain.get("/.well-known/lantern").json() and _begin(plain).status_code == 200


# -- where a pairing stands ---------------------------------------------------------------------------------------


def test_the_console_learns_that_its_code_was_typed_then_the_page_follows_it_to_its_end(tmp_path: Path) -> None:
    app = _bridge(tmp_path, telemetry=REQUIRED)
    boss, (_, clock) = _operator(app), _desk(app)
    console = TestClient(app, base_url="https://testserver", client=("203.0.113.50", 1))
    asked = _begin(console, agreed=["play", "view"]).json()
    waiting = _poll(console, asked, clock)
    assert waiting.status_code == 202 and waiting.json()["state"] == "waiting"
    listed = boss.get("/admin/pairings").text
    assert "data-code-left=" in listed and ">waiting<" in listed
    assert _poll(console, asked, clock).json()["state"] == "waiting"  # the list alone says nothing to the console
    page = boss.get("/admin/pair", params={"code": asked["code"]})
    assert page.status_code == 200 and 'data-state="seen"' in page.text and "pairing.js" in page.text
    assert (
        "Its user agreed to share what this server requires:" in page.text
        and "Play time, See each console" in page.text
    )
    seen = _poll(console, asked, clock)
    assert seen.json()["state"] == "seen" and 0 < seen.json()["expires"] < 600
    action = re.search(r'action="(/admin/pairings/(pr_[^"]+))"', page.text)
    assert action
    said = _state(boss, "admin", action.group(2))
    assert said.json()["state"] == "seen" and said.headers["cache-control"] == "no-store"
    done = boss.post(
        action.group(1),
        data={"csrf": _csrf(page.text), "user": "lea", "preset": "full", "back": "pair", "decision": "approve"},
    )
    assert done.headers["location"] == f"/admin/pair?m=paired&after={action.group(2)}"
    after = boss.get(done.headers["location"])
    assert 'data-state="approved"' in after.text and "Kitchen Switch" in after.text
    assert "/admin/pairings/pr_" not in after.text  # nothing is left to decide
    assert _state(boss, "admin", action.group(2)).json()["state"] == "approved"
    assert _poll(console, asked, clock).status_code == 200  # the console takes its token
    assert _state(boss, "admin", action.group(2)).json() == {"state": "taken", "left": 0}
    assert 'data-state="taken"' in boss.get(done.headers["location"]).text


def test_a_refusal_and_an_expiry_are_said_as_what_they_are(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, (desk, clock) = _operator(app), _desk(app)
    refused, expired = desk.start("First", ("library",), None), desk.start("Second", ("library",), None)
    page = boss.get("/admin/pairings").text
    done = boss.post(f"/admin/pairings/{refused.id}", data={"csrf": _csrf(page), "decision": "refuse"})
    assert done.headers["location"] == f"/admin/pairings?m=refused&after={refused.id}"
    assert 'data-state="refused"' in boss.get(done.headers["location"]).text
    assert _state(boss, "admin", refused.id).json() == {"state": "refused", "left": 0}
    assert 'data-state="seen"' in boss.get("/admin/pair", params={"code": expired.code}).text
    clock.now += 601
    assert _state(boss, "admin", expired.id).json() == {"state": "expired", "left": 0}
    assert _state(boss, "admin", refused.id).json()["state"] == "refused"  # still, once the desk forgot it
    assert _state(boss, "admin", "pr_unknown").status_code == 404
    boss.cookies.clear()
    assert _state(boss, "admin", refused.id).status_code in (303, 401)


def test_the_first_steps_keep_their_own_way_back(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, (desk, _) = _operator(app), _desk(app)
    entry = desk.start("Switch", ("library",), None)
    fields = {"csrf": _csrf(boss.get("/admin/pairings").text), "user": "lea", "preset": "full", "back": "start"}
    done = boss.post(f"/admin/pairings/{entry.id}", data={**fields, "decision": "approve"})
    assert done.headers["location"] == "/admin/start?m=paired"


def test_an_account_follows_its_own_pairing_and_no_other(tmp_path: Path) -> None:
    app = _bridge(tmp_path, telemetry=REQUIRED)
    lea, zoe, (desk, clock) = _signed(app), _signed(app, "zoe"), _desk(app)
    console = TestClient(app, base_url="https://testserver", client=("203.0.113.50", 1))
    asked = _begin(console, agreed=["play", "view"]).json()
    page = lea.get("/account/pair", params={"code": asked["code"]})
    assert 'data-state="seen"' in page.text and "/account/static/pairing.js" in page.text
    assert "You agreed on the device to share what this server requires:" in page.text
    assert _poll(console, asked, clock).json()["state"] == "seen"
    (entry,) = desk.waiting()
    assert _state(lea, "account", entry.id).json()["state"] == "seen"
    assert _state(zoe, "account", entry.id).status_code == 404
    done = lea.post(
        "/account/pair",
        data={"csrf": _csrf(page.text), "code": asked["code"], "decision": "approve", "scope.library": "on"},
    )
    assert done.headers["location"] == f"/account/pair?m=paired&after={entry.id}"
    assert 'data-state="approved"' in lea.get(done.headers["location"]).text
    assert "data-pairing" not in zoe.get(done.headers["location"]).text
    assert _poll(console, asked, clock).status_code == 200
    assert _state(lea, "account", entry.id).json()["state"] == "taken"


def test_what_is_followed_is_forgotten_after_a_codes_life() -> None:
    class Desk:
        expires, clock = 600, _Clock()

        def peek(self, poll: str) -> None:
            return None

    desk: Any = Desk()
    followed = Followed()
    entry: Any = type(
        "Entry",
        (),
        {"id": "pr_1", "poll": "p_1", "device": "Switch", "agreed": (), "agreed_services": (), "until": 1600.0},
    )()
    assert followed.look(desk, entry).state == "ended"  # gone before its time, and nobody said how
    assert followed.stand(desk, "pr_1") is not None and followed.stand(desk, "pr_1", "lea") is None
    desk.clock.now += 1300
    other: Any = type(
        "Entry",
        (),
        {"id": "pr_2", "poll": "p_2", "device": "Switch", "agreed": (), "agreed_services": (), "until": 2900.0},
    )()
    followed.look(desk, other)
    assert followed.stand(desk, "pr_1") is None


# -- the consoles that are held -------------------------------------------------------------------------------------


def test_a_console_that_no_longer_shares_what_is_required_is_said_to_be_held(tmp_path: Path) -> None:
    app = _bridge(tmp_path, telemetry=REQUIRED)
    boss = _operator(app)
    token = _pair(app, "lea", "Old Switch", presets.PRESETS["full"])
    (device,) = app.state.accounts.devices("lea")
    lantern = app.state.admin_pages.lantern
    assert lantern.held_devices() == []  # it has a day to send what it agreed to
    records = lantern.telemetry
    real = records.now
    records.now = lambda: real() + timedelta(days=2)
    assert [d.id for d in lantern.held_devices()] == [device.id]
    listed = boss.get("/admin/devices")
    assert ">held<" in listed.text and "kind=held" in listed.text
    assert "Old Switch" in boss.get("/admin/devices", params={"kind": "held"}).text
    sheet = boss.get(f"/admin/devices/{device.id}").text
    assert "It no longer shares what this server requires" in sheet and "/admin/config/asks" in sheet
    assert "1 is held" in boss.get("/admin/config/asks").text
    console = _console(app, token)
    refused = console.get("/api/lantern/v1/titles")
    assert refused.status_code == 403 and refused.json()["code"] == "agreement_required"
    assert console.get("/api/lantern/v1/account").status_code == 200  # to see, agree again, erase or leave


def test_no_console_is_held_where_nothing_is_required(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    _pair(app, "lea", "Switch", presets.PRESETS["full"])
    listed = boss.get("/admin/devices").text
    assert ">held<" not in listed and "kind=held" not in listed


# -- refused ------------------------------------------------------------------------------------------------------


def _lines(app: Any, **said: str) -> dict[str, str]:
    """A whole form of the page as it stands, with some lines changed."""
    sections, uses = settings.ask_rows(app.state.admin_pages.config)
    return {f"ask_{row.choice}": said.get(row.choice, row.now) for row in (*sections, *uses)}


def _save_asks(boss: TestClient, app: Any, **said: str) -> Any:
    return _post(boss, "/admin/config/asks", "/admin/config/asks", **_lines(app, **said))


def test_a_refused_choice_is_neither_asked_for_nor_offered_and_can_be_taken_back(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    saved = _save_asks(boss, app, homebrew="refused", view="refused", history="refused")
    assert saved.status_code == 303, saved.text
    plan = app.state.admin_pages.config.telemetry
    assert "homebrew" not in plan.sections and plan.refused == ("view",) and not plan.history
    said = TestClient(app, base_url="https://testserver", client=("203.0.113.50", 1)).get("/.well-known/lantern").json()
    told = app.state.admin_pages.lantern.telemetry.settings
    assert "homebrew" not in told.sections and not {"view", "history"} & set(told.uses)
    assert "asks" not in said
    assert boss.get("/admin/config/asks").text.count('value="refused" checked') == 3
    # a partial form does not bring a refusal back by itself
    assert _post(boss, "/admin/config/asks", "/admin/config/asks", ask_play="proposed").status_code == 303
    assert app.state.admin_pages.config.telemetry.refused == ("view",)
    assert _save_asks(boss, app, homebrew="optional", view="optional", history="optional", play="optional").status_code
    assert app.state.admin_pages.config.telemetry == TelemetryPlan()


@pytest.mark.parametrize(
    ("said", "why"),
    [
        (dict.fromkeys(("system", "apps", "homebrew", "play", "transfers"), "refused"), "Keep at least one"),
        (dict.fromkeys(("view", "statistics", "messages", "rankings"), "refused"), "Keep one of these"),
        ({"apps": "refused", "play": "refused"}, "Rankings read Games or Play time"),
    ],
)
def test_what_would_leave_nothing_is_not_refused(tmp_path: Path, said: dict[str, str], why: str) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    answer = _save_asks(boss, app, **said)
    assert answer.status_code == 400 and why in answer.text
    assert app.state.admin_pages.config.telemetry == TelemetryPlan()


def test_the_file_refuses_only_what_has_no_switch_of_its_own() -> None:
    assert parse_telemetry({"refused": ["downloads", "view"]}).refused == ("view", "downloads")
    with pytest.raises(ConfigError):
        parse_telemetry({"refused": ["messages"]})
    none = TelemetryPlan(messages=False, rankings=False, refused=("view", "statistics"))
    assert settings_of(none, messages=True, activity_days=30).uses == ()


def test_refusing_erases_what_was_received_only_once_confirmed_and_takes_no_more(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    console = _full(app)
    assert _send(console, system=SYSTEM, homebrew=HOMEBREW).status_code in (200, 201)
    page = boss.get("/admin/config/asks").text
    assert 'name="erase_refused"' in page and "1 console has sent something." in page
    unconfirmed = _save_asks(boss, app, homebrew="refused")
    assert unconfirmed.status_code == 400 and "tick the box to confirm" in unconfirmed.text
    assert "homebrew" in app.state.admin_pages.config.telemetry.sections
    assert "homebrew" in _kept(console)[0][1]
    confirmed = _post(
        boss, "/admin/config/asks", "/admin/config/asks", erase_refused="on", **_lines(app, homebrew="refused")
    )
    assert confirmed.status_code == 303, confirmed.text
    assert _kept(console)[0][1] == ["system"]
    # an app that sends it all the same: the rest is taken, this is not kept
    assert _send(console, system=SYSTEM, homebrew=HOMEBREW).status_code in (200, 201)
    assert _kept(console)[0][1] == ["system"]


def test_a_refusal_that_erases_nothing_needs_no_confirmation(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    assert 'name="erase_refused"' not in boss.get("/admin/config/asks").text
    assert _save_asks(boss, app, system="refused").status_code == 303
