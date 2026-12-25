# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A message that goes on to the consoles that come later, and what became of the consoles a message was sent to."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from html import unescape
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.server.accounts import utc
from lantern.server.activity import StoredActivity, new_activity_id

from lantern_bridge.admin import presets
from lantern_bridge.app import make_app
from lantern_bridge.conditions import dumps, loads
from lantern_bridge.config import Config, Messages, TelemetryPlan
from lantern_bridge.effects import measurable, shares
from lantern_bridge.reminders import ALL_FIELDS
from lantern_bridge.sendings import FILE, MOST, Follower, Sending, Sendings, mark_of
from test_account_pages import _bridge, _operator, _post, _signed
from test_messages import API, _events
from test_reminders import _announce
from test_reminders import _rule as _about
from test_targeting import ALL, ASKED, OLD, WHERE, _drawn, _firmware, _form, _got, _people, _records
from test_telemetry import CONSOLE, SHELF, _full, _send

SENT = "/admin/messages/sent"
GAME = "0100ABCD00020000"


def _go_on(boss: TestClient, asked: dict[str, str] = ASKED, **fields: str) -> Any:
    return boss.post(WHERE, data=_form(_drawn(boss, asked), go_on="1", **{"follow": "30", **fields}))


def _follower(app: Any) -> Follower:
    return next(t for t in app.state.runtime.tidy if isinstance(t, Follower))


def _pass(app: Any) -> None:
    app.state.runtime.cycle(batch=1)


def _kept(app: Any) -> Sendings:
    return app.state.runtime.messages.sendings  # type: ignore[no-any-return]


def _later(app: Any, minutes: int = 5) -> None:
    """What the consoles send from now on is dated after the messages."""
    _records(app).now = lambda: datetime.now(UTC) + timedelta(minutes=minutes)


def _words(page: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", page)).split())


def _says(client: TestClient, version: str, **more: Any) -> None:
    assert _send(client, uses=ALL, system=_firmware(version), **more).status_code < 300


# -- what the page says before anything is sent ------------------------------------------------------


def test_the_page_says_what_going_on_will_do(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _people(app, lea="22.1.0", tom="23.0.1", mia="23.0.1")
    boss = _operator(app)
    page = _words(_drawn(boss))
    assert "accounts that receive it at once: 1." in page and "do not match yet: 2." in page
    last = (datetime.now(UTC) + timedelta(days=90)).date().isoformat()
    assert f"90 days, until {last}" in page and "You can stop it at any time" in page
    assert _kept(app).every() == [], "nothing is kept of a form that is only read"


def test_to_send_once_stays_what_the_first_button_does(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="23.0.1")
    boss = _operator(app)
    assert boss.post(WHERE, data=_form(_drawn(boss), follow="30")).headers["location"].endswith("m=message_sent")
    (one,) = _kept(app).every()
    assert not one.goes_on and one.until is None and one.draft == {}
    _says(people["tom"], "22.1.0")
    _pass(app)
    assert _got(people["tom"]) == []


# -- who receives it later ----------------------------------------------------------------------------


def test_it_reaches_those_that_come_later_and_nobody_twice(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="23.0.1", mia="23.0.1")
    boss = _operator(app)
    assert _go_on(boss, title="An update", days="7").headers["location"] == f"{SENT}?m=goes_on"
    assert [len(_got(p)) for p in people.values()] == [1, 0, 0]
    _pass(app)
    assert [len(_got(p)) for p in people.values()] == [1, 0, 0]
    _says(people["tom"], "22.0.0")
    _pass(app)
    (got,) = _got(people["tom"])
    assert got["targeted"] and got["targets"] == [{"console": CONSOLE, "device": "tom's console"}]
    assert got["body"] == _got(people["lea"])[0]["body"] and got["expires"]
    for version in ("23.0.1", "22.0.0"):  # stops matching, then matches again
        for name in ("lea", "tom"):
            _says(people[name], version)
        _pass(app)
    assert [len(_got(p)) for p in people.values()] == [1, 1, 0]
    assert _events(app, "message_sent")[0][:2] == ("", "to consoles that came to be chosen, accounts: 1")
    page = boss.get(SENT).text
    assert "Accounts it reached so far: 2" in _words(page) and page.count("#whole") == 1
    listed = boss.get("/admin/messages").text
    assert "Still going on: 1" in listed
    assert "Nobody has written yet." in listed  # what goes to many is no conversation


def test_it_is_tried_on_ones_own_account_before_the_consoles(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="23.0.1")
    boss = _operator(app)
    tried = boss.post(WHERE, data=_form(_drawn(boss, ASKED), body="Hello", **{"try": "1"}, try_on="tom"))
    assert tried.status_code == 200 and "Sent to tom alone" in tried.text and 'name="mark"' in tried.text
    assert [len(_got(p)) for p in people.values()] == [0, 1]
    assert "targeted" not in _got(people["tom"])[0]


def test_it_stays_once_when_the_first_message_is_erased(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea = _people(app, lea="22.1.0")["lea"]
    _go_on(_operator(app))
    app.state.runtime.messages.purge("2999-01-01T00:00:00Z", utc())
    assert _got(lea) == []
    _says(lea, "22.0.0")
    _pass(app)
    assert _got(lea) == []


def test_only_who_agreed_to_be_chosen_ever_receives_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="23.0.1")
    _go_on(_operator(app))
    assert _send(people["tom"], uses=["view", "statistics"], system=_firmware("22.1.0")).status_code < 300
    app.state.accounts.create_user("guest", presets.PRESETS["guest"])  # who cannot read messages
    _pass(app)
    assert _got(people["tom"]) == []
    _says(people["tom"], "22.1.0")  # agrees now
    _pass(app)
    assert len(_got(people["tom"])) == 1


def test_who_stops_and_agrees_again_does_not_get_it_again(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea = _people(app, lea="22.1.0")["lea"]
    _go_on(_operator(app))
    browser, where = _signed(app), "/account/telemetry"
    _post(browser, f"{where}/stop", where, console=CONSOLE, homebrew=SHELF, section="messages")
    _pass(app)
    assert _send(lea, uses=ALL, consent="another-agreement-0001", system=_firmware("22.1.0")).status_code < 300
    _pass(app)
    assert len(_got(lea)) == 1


def test_who_has_the_same_text_already_is_left_alone(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="23.0.1", mia="23.0.1")
    boss = _operator(app)
    lantern = app.state.admin_pages.lantern
    _go_on(boss)
    body = _got(people["lea"])[0]["body"]
    lantern.write_message(body, user="tom")
    for name in ("tom", "mia"):
        _says(people[name], "22.1.0")
    _pass(app)
    assert len(_got(people["tom"])) == len(_got(people["mia"])) == 1


def test_it_can_start_before_anybody_matches(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea = _people(app, lea="23.0.1")["lea"]
    boss = _operator(app)
    assert "Write to those that come later" in boss.get(WHERE, params=ASKED).text
    page = _drawn(boss)
    assert "Send to the accounts chosen" not in page and "Send, and go on" in page
    assert boss.post(WHERE, data=_form(page)).status_code == 409, "there is nobody to send it to once"
    form = _form(page, go_on="1", follow="7")
    for _ in range(2):  # a double press
        assert boss.post(WHERE, data=form).headers["location"] == f"{SENT}?m=goes_on"
    assert len(_kept(app).going_on()) == 1
    assert boss.post(WHERE, data={**form, "body": "Another text"}).status_code == 400
    assert "Update your system." in boss.get(SENT).text
    _says(lea, "22.1.0")
    _pass(app)
    assert len(_got(lea)) == 1


def test_an_image_waits_for_whoever_comes_later(tmp_path: Path) -> None:
    import base64

    from test_composer import _png

    app = _bridge(tmp_path)
    lea = _people(app, lea="23.0.1")["lea"]
    _go_on(_operator(app), image_data=base64.b64encode(_png()).decode())
    app.state.runtime.messages.sweep_images("2999-01-01T00:00:00Z")  # nobody shows it: its store erases it
    _says(lea, "22.1.0")
    _pass(app)
    assert _got(lea)[0]["image"]["sha256"]


# -- how it ends ----------------------------------------------------------------------------------------


def test_it_stops_at_once_by_hand(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="23.0.1")
    boss = _operator(app)
    _go_on(boss)
    (one,) = _kept(app).going_on()
    done = _post(boss, f"{SENT}/stop", SENT, id=one.id)
    assert done.headers["location"] == f"{SENT}?m=sending_stopped"
    _says(people["tom"], "22.1.0")
    _pass(app)
    assert _got(people["tom"]) == [] and len(_got(people["lea"])) == 1, "what was sent stays"
    assert _events(app, "sending_ended") == [("", "stopped, accounts: 1", "boss")]
    (after,) = _kept(app).every()
    assert after.ended and after.draft == {} and _kept(app).image(one.id) is None
    assert "Still going on" not in boss.get(SENT).text
    assert _post(boss, f"{SENT}/stop", SENT, id="x").status_code == 303


def test_it_ends_on_its_day(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="23.0.1")
    _go_on(_operator(app), follow="7")
    _says(people["tom"], "22.1.0")
    _follower(app).now = lambda: datetime.now(UTC) + timedelta(days=7, minutes=1)
    _pass(app)
    assert _got(people["tom"]) == [] and _kept(app).going_on() == []
    assert _events(app, "sending_ended") == [("", "its day came, accounts: 1", "")]


@pytest.mark.parametrize(
    "settings",
    [
        {"messages": Messages(enabled=False)},
        {"telemetry": TelemetryPlan(enabled=False)},
        {"telemetry": TelemetryPlan(messages=False)},
    ],
)
def test_turned_off_it_ends_and_does_not_start_again(tmp_path: Path, settings: dict[str, Any]) -> None:
    app = _bridge(tmp_path)
    _people(app, lea="22.1.0")
    _go_on(_operator(app))
    uid = app.state.admin_pages.config.uid
    for config in (Config(uid=uid, atlas=False, **settings), Config(uid=uid, atlas=False)):
        after = make_app(config, tmp_path / "state", run=False)
        _pass(after)
        assert after.state.accounts.messages.sendings.going_on() == []


def test_a_message_the_server_no_longer_takes_ends_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="23.0.1")
    _go_on(_operator(app), title="An update")
    after = make_app(
        Config(uid=app.state.admin_pages.config.uid, atlas=False, messages=Messages(rich=False)),
        tmp_path / "state",
        run=False,
    )
    _says(people["tom"], "22.1.0")
    _pass(after)
    assert after.state.runtime.messages.sendings.going_on() == []
    assert "it can no longer be sent" in _events(after, "sending_ended")[0][1]


# -- what cannot go on -----------------------------------------------------------------------------------


def test_a_reminder_never_goes_on(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea = _people(app, lea="22.1.0")["lea"]
    assert lea.patch(f"{API}/account", json={"schema": 1, "views": True}).status_code == 200
    ident = _announce(app)
    boss = _operator(app)
    asked = _about((f"seen:{ident}", "no"))
    page = _drawn(boss, asked)
    assert "Send, and go on" not in page and "a reminder never goes on by itself" in page
    assert boss.post(WHERE, data=_form(page, go_on="1", follow="7")).status_code == 400
    assert _kept(app).every() == [] and len(_got(lea)) == 1
    boss.post(WHERE, data=_form(page))
    assert _kept(app).every() == [], "nor are its filters kept"


@pytest.mark.parametrize("fields", [{"follow": "91"}, {"follow": ""}, {"body": " "}, {"client_id": "short"}])
def test_what_is_not_right_starts_nothing(tmp_path: Path, fields: dict[str, str]) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0")
    refused = _go_on(_operator(app), ASKED, **fields)
    assert refused.status_code == 400 and 'role="alert"' in refused.text
    assert _kept(app).every() == [] and _got(people["lea"]) == []


def test_so_many_at_once_and_no_more(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _people(app, lea="22.1.0")
    boss, soon = _operator(app), utc(datetime.now(UTC) + timedelta(days=7))
    form = _form(_drawn(boss), go_on="1", follow="7")
    for n in range(MOST):
        _kept(app).keep(Sending(f"sending-{n:016}", utc(), OLD, 30, soon, draft={"body": f"Text {n}"}))
    assert boss.post(WHERE, data=form).status_code == 400
    assert "stop one first" in _drawn(boss) and "Send, and go on" not in _drawn(boss)


# -- what is kept, and until when -------------------------------------------------------------------------


def test_the_file_names_nobody(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _people(app, lea="22.1.0")
    _go_on(_operator(app))
    path = tmp_path / "state" / FILE
    assert os.name == "nt" or path.stat().st_mode & 0o777 == 0o600  # Windows has no such modes
    with sqlite3.connect(path) as db:
        rows = [*db.execute("SELECT * FROM sendings"), *db.execute("SELECT * FROM written")]
    assert "lea" not in repr(rows) and CONSOLE not in repr(rows)
    (one,) = _kept(app).going_on()
    assert _kept(app).marks(one.id) == {mark_of(one.id, "lea")}


def test_a_new_account_of_an_old_name_is_somebody_else(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _people(app, tom="22.1.0")
    _go_on(_operator(app))
    app.state.accounts.delete_user("tom")
    (one,) = _kept(app).going_on()
    assert _kept(app).marks(one.id) == set()
    again = _people(app, tom="22.1.0")["tom"]
    _pass(app)
    assert len(_got(again)) == 1


def test_it_is_erased_with_its_last_message(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _people(app, lea="22.1.0")
    boss = _operator(app)
    boss.post(WHERE, data=_form(_drawn(boss)))
    store, soon = app.state.runtime.messages, datetime.now(UTC) + timedelta(hours=2)
    marks = {m.client_id for m in store.every()}
    _kept(app).prune(marks, soon)
    assert len(_kept(app).every()) == 1
    _kept(app).prune(set(), datetime.now(UTC))
    assert len(_kept(app).every()) == 1, "its messages may still be on their way"
    _kept(app).prune(set(), soon)
    assert _kept(app).every() == []


def test_a_file_of_a_newer_version_is_left_alone(tmp_path: Path) -> None:
    path = tmp_path / FILE
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version = 2")
    kept = Sendings(path)
    assert not kept.usable and kept.every() == [] and not kept.end("x")
    kept.keep(Sending("x", utc(), OLD, 30))
    kept.wrote("x", ["m"])
    kept.forget("lea")
    kept.close()
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM sqlite_master").fetchone() == (0,)


# -- what became of the consoles ----------------------------------------------------------------------------


def test_the_effect_counts_only_what_a_console_said_since(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="22.1.0", mia="22.1.0")
    boss = _operator(app)
    boss.post(WHERE, data=_form(_drawn(boss)))
    page = _words(boss.get(SENT).text)
    assert "3 not known: no news since the message" in page
    assert not re.search(r"\d of \d no longer match", page), "nobody spoke yet: no figure"
    _later(app)
    _says(people["lea"], "23.0.1")
    _says(people["tom"], "22.1.0")
    page = _words(boss.get(SENT).text)
    assert "1 of 2 no longer match" in page
    for text in ("1 no longer match these filters", "1 still match", "1 not known", "not why", "Firmware < 23.0.1"):
        assert text in page, text


def test_who_stops_being_chosen_leaves_the_effect(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea = _people(app, lea="22.1.0")["lea"]
    boss = _operator(app)
    boss.post(WHERE, data=_form(_drawn(boss)))
    _later(app)
    _says(lea, "23.0.1")
    assert "1 of 1 no longer match" in _words(boss.get(SENT).text)
    browser, where = _signed(app), "/account/telemetry"
    _post(browser, f"{where}/stop", where, console=CONSOLE, homebrew=SHELF, section="messages")
    page = _words(boss.get(SENT).text)
    assert "1 of 1 no longer match" not in page and "Nobody can say" in page


def test_a_download_is_seen_without_waiting_for_the_console(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.accounts.create_user("tom", presets.PRESETS["full"])
    for name in ("lea", "tom"):
        assert _send(_full(app, name), uses=[*ALL, "downloads"], system=_firmware("22.1.0")).status_code == 201
    diary = app.state.admin_pages.runtime.diary
    diary._db.execute("UPDATE whole SET since = '2020-01-01T00:00:00Z'")
    app.state.accounts._db.execute("UPDATE devices SET created = '2020-01-01T00:00:00Z'")
    since = (datetime.now(UTC) - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    text = json.dumps(
        {
            "schema": 1,
            "match": "all",
            "conditions": [{"field": f"got-game:{GAME}", "operator": "not_done", "value": since}],
        }
    )
    boss = _operator(app)
    asked = {"filter": dumps(loads(text, ALL_FIELDS))}
    page = _drawn(boss, asked)
    assert "Consoles chosen: 2" in page
    boss.post(WHERE, data=_form(page))
    assert "0 of 2 no longer match" in _words(boss.get(SENT).text)
    device = next(d.id for d in app.state.accounts.devices() if d.user == "lea")
    now = utc()
    assert diary.add(StoredActivity(new_activity_id(), "lea", "download", now, "Switch", device, "switch", GAME), now)
    page = boss.get(SENT).text
    assert "1 of 2 no longer match" in _words(page) and '/messages/with/lea">lea</a>' in page
    # Beside filters about downloads, only who still has theirs read is named
    assert _send(_full(app, "lea"), uses=ALL, system=_firmware("22.1.0")).status_code < 300
    assert '/messages/with/lea">lea</a>' not in boss.get(SENT).text


@pytest.mark.parametrize(
    ("row", "said"),
    [
        ({"field": "firmware", "operator": "lt", "value": "23.0.1"}, True),
        ({"field": "late-games", "operator": "gt", "value": 0}, True),
        ({"field": "received", "operator": "within", "value": "7d"}, False),
        ({"field": f"got-game:{GAME}", "operator": "done", "value": "7d"}, False),
        ({"field": f"got-game:{GAME}", "operator": "not_done", "value": "7d"}, True),
        ({"field": f"got-game:{GAME}", "operator": "done", "value": "2026-12-01T00:00:00Z"}, True),
        ({"field": "seen:m_1", "operator": "eq", "value": "no"}, False),
    ],
)
def test_filters_that_time_alone_makes_false_have_no_effect(row: dict[str, Any], said: bool) -> None:
    rule = loads(json.dumps({"schema": 1, "match": "all", "conditions": [row]}), ALL_FIELDS)
    assert measurable(rule) is said and not measurable(None)
    assert ("downloads" in shares(rule)) is str(row["field"]).startswith("got-")


def test_a_message_that_goes_on_is_one_line(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="23.0.1")
    boss = _operator(app)
    _go_on(boss)
    _says(people["tom"], "22.1.0")
    _pass(app)
    store = app.state.runtime.messages
    with store._file.transaction() as db:  # as days pass between the two
        db.execute("UPDATE messages SET created = '2026-12-01T00:00:00Z' WHERE user = 'lea'")
    page = boss.get(SENT).text
    assert page.count("#whole") == 1
    assert '/messages/with/lea">lea</a>' in page and '/messages/with/tom">tom</a>' in page


def test_the_person_is_told_what_is_kept(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _people(app, lea="22.1.0")
    page = _words(_signed(app).get("/account/telemetry").text)
    assert "for up to 90 days" in page and "never your name" in page
