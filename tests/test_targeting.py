# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Writing to consoles chosen by what they share: who may be chosen, who is written to, and how a person stops it."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from lantern.server.accounts import utc
from lantern.server.activity import StoredActivity, new_activity_id
from lantern.server.messages import StoredMessage

from lantern_bridge.admin import presets
from lantern_bridge.admin.permissions import may
from lantern_bridge.app import make_app
from lantern_bridge.conditions import dumps
from lantern_bridge.config import Config, ConfigError, Messages, TelemetryPlan, parse_telemetry, parse_text
from lantern_bridge.fleet import typed, with_condition
from lantern_bridge.news import NEWS
from lantern_bridge.targeting import address, read_aim, sendings, until
from test_account_pages import _bridge, _operator, _post, _signed
from test_admin import _csrf
from test_messages import API, _events
from test_telemetry import CONSOLE, GUARD, SHELF, _full, _offer, _send

WHERE = "/admin/messages/consoles"
ALL = ["view", "statistics", "messages"]
OLD = with_condition(None, {"field": "firmware", "operator": "lt", "value": "23.0.1"})
ASKED = {"filter": dumps(OLD)}


def _firmware(version: str) -> dict[str, Any]:
    return {"model": "switch", "version": version}


def _people(app: Any, **systems: str) -> dict[str, TestClient]:
    """Accounts, each with a console on a system that may be chosen."""
    out = {}
    for name, version in systems.items():
        if name != "lea":
            app.state.accounts.create_user(name, presets.PRESETS["full"])
        out[name] = _full(app, name, f"{name}'s console")
        assert _send(out[name], uses=ALL, system=_firmware(version)).status_code == 201
    return out


def _form(page: str, **fields: str) -> dict[str, str]:
    """The form that writes, as the page gives it."""
    hidden = {k: unescape(v) for k, v in re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', page)}
    return {**hidden, "body": "Update your system.", **fields}


def _drawn(boss: TestClient, asked: dict[str, str] = ASKED) -> str:
    return str(boss.get(WHERE, params={**asked, "step": "write"}).text)


def _got(console: TestClient) -> list[dict[str, Any]]:
    return list(console.get(f"{API}/messages").json()["items"])


def _records(app: Any) -> Any:
    return app.state.admin_pages.lantern.telemetry


# -- the setting ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("settings", "offered"),
    [
        ({}, True),
        ({"telemetry": TelemetryPlan(messages=False)}, False),
        ({"messages": Messages(enabled=False)}, False),
        ({"telemetry": TelemetryPlan(enabled=False)}, False),
    ],
)
def test_it_takes_the_messages_the_telemetry_and_its_own_setting(
    tmp_path: Path, settings: dict[str, Any], offered: bool
) -> None:
    app = _bridge(tmp_path, **settings)
    said = _offer(_full(app))[1]
    assert ("messages" in (said or {"uses": []})["uses"]) is offered
    boss = _operator(app)
    assert ("all on" not in boss.get(WHERE).text) is offered
    posted = boss.post(WHERE, data={"csrf": _csrf(boss.get("/admin/config").text), **ASKED, "body": "Hello"})
    assert posted.status_code == 409


def test_the_setting_is_kept_and_checked(tmp_path: Path) -> None:
    from test_admin_pages import _settings, _token

    assert parse_text("").telemetry.messages and not parse_telemetry({"messages": False}).messages
    with pytest.raises(ConfigError):
        parse_telemetry({"messages": "yes"})
    client, path = _settings(tmp_path)
    assert re.search(r'name="telemetry_messages" checked', client.get("/admin/config").text)
    form = {"csrf": _token(client), "name": "Shelf", "messages": "on", "telemetry": "on", "telemetry_system": "on"}
    client.post("/admin/config/settings", data={**form, "telemetry_days": "180"})
    assert not parse_text(path.read_text(encoding="utf-8")).telemetry.messages
    news = next(n for n in NEWS if n.id == "targeted_messages")
    assert news.on(parse_text("")) and not news.on(parse_text("[telemetry]\nmessages = false\n"))


def test_only_an_administrator_chooses() -> None:
    for method in ("GET", "POST"):
        assert may("admin", method, WHERE) and not may("manager", method, WHERE)


# -- who is chosen --------------------------------------------------------------------------


def test_the_downloads_choose_only_those_who_agreed_to_have_them_read(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="22.1.0", mia="22.1.0")
    game = "0100ABCD00020000"
    for name in ("lea", "tom"):  # mia did not agree
        _send(people[name], uses=[*ALL, "downloads"], system=_firmware("22.1.0"))
    diary = app.state.admin_pages.runtime.diary
    now = utc(datetime.now(UTC))
    for name in ("lea", "mia"):
        device = next(d.id for d in app.state.accounts.devices() if d.user == name)
        assert diary.add(
            StoredActivity(new_activity_id(), name, "download", now, "Switch", device, "switch", game), now
        )
    boss = _operator(app)
    asked = {"field": f"got-game:{game}", "op": "done", "version": "any", "when": "last", "value": "7"}
    moved = boss.get(WHERE, params=asked, follow_redirects=False)
    assert moved.status_code == 303, "the form of the statistics is read here too"
    chosen = {"filter": parse_qs(urlsplit(moved.headers["location"]).query)["filter"][0]}
    answer = boss.get(WHERE, params=chosen)
    assert "Consoles chosen: 1 · accounts: 1" in answer.text and "<strong>lea</strong>" in answer.text
    # tom did not, but the list began today: of a week ago nobody can say
    assert "2 did not say what is asked" in answer.text and "mia" not in answer.text
    sent = boss.post(WHERE, data=_form(_drawn(boss, chosen)))
    assert sent.status_code == 303 and "sent=1" in sent.headers["location"]
    assert [len(_got(people[name])) for name in ("lea", "tom", "mia")] == [1, 0, 0]


def test_only_a_console_that_agreed_and_said_it_is_chosen(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="23.0.1", mia="21.0.0", ugo="20.0.0")
    _send(people["mia"], uses=["view", "statistics"], system=_firmware("21.0.0"))  # agreed to the rest alone
    _send(people["ugo"], uses=ALL)  # does not say its system
    boss = _operator(app)
    page = boss.get(WHERE, params=ASKED).text
    assert "Consoles chosen: 1 · accounts: 1" in page and "<strong>lea</strong>" in page
    assert not any(f"<strong>{name}</strong>" in page for name in ("tom", "mia", "ugo"))
    assert "1 of 3 consoles" in page and "1 did not say what is asked" in page
    assert "did not agree to be chosen: 1." in page


def test_a_console_not_to_be_seen_is_chosen_but_not_named(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea = _full(app)
    _send(lea, uses=["messages"], system=_firmware("22.1.0"))
    boss = _operator(app)
    page = _drawn(boss)
    assert "Chosen but not named: 1." in page and "<strong>lea</strong>" not in page and "s console" not in page
    assert boss.post(WHERE, data=_form(page)).headers["location"] == f"{WHERE}?sent=1&of=1"
    assert _got(lea)[0]["targeted"] is True


def test_without_a_filter_nobody_is_chosen(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _people(app, lea="22.1.0")
    boss = _operator(app)
    page = _drawn(boss, {})
    assert "Consoles that can be chosen: 1." in page and "<textarea" not in page
    odd = boss.get(WHERE, params={"filter": "{"}).text
    assert "nobody is chosen" in odd and "Consoles chosen" not in odd
    token = _csrf(boss.get("/admin/config").text)
    assert boss.post(WHERE, data={"csrf": token, "body": "Hello", "mark": ""}).status_code == 409


def test_the_silent_and_those_who_cannot_read_are_left_out_and_counted(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="22.1.0", mia="22.1.0")
    records = _records(app)
    records.now = lambda: datetime.now(UTC) - timedelta(days=40)
    _send(people["tom"], uses=ALL, system=_firmware("22.1.0"))
    records.now = lambda: datetime.now(UTC)
    app.state.accounts.update_user("mia", scopes=[s for s in presets.PRESETS["full"] if s != "messages"])
    boss = _operator(app)
    page = boss.get(WHERE, params=ASKED).text
    assert "Consoles chosen: 1 · accounts: 1" in page
    assert "without news for 30 days: 1." in page and "cannot read messages: 1." in page
    assert "Consoles chosen: 2 · accounts: 2" in boss.get(WHERE, params={**ASKED, "age": "0"}).text


def test_the_filters_come_from_the_statistics_and_can_be_joined_by_or(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _people(app, lea="22.1.0", tom="23.0.1")
    boss = _operator(app)
    listed = boss.get("/admin/statistics/consoles", params=ASKED).text
    link = re.search(rf'href="({WHERE}[^"]*)"', listed)
    assert link is not None and unescape(link[1]) == address(OLD, date(2026, 12, 22))
    assert WHERE not in boss.get("/admin/statistics/consoles").text
    more = {"field": "firmware", "op": "eq", "value": "23.0.1", "join": "or"}
    added = boss.get(unescape(link[1]), params={**ASKED, **more})
    assert "Consoles chosen: 2 · accounts: 2" in boss.get(added.headers["location"]).text
    assert "cannot be read" in boss.get(WHERE, params={**ASKED, **more, "value": "x"}).text


def test_or_joins_the_last_condition_alone() -> None:
    one, two, three = (
        typed({"field": "firmware", "op": "lt", "value": "23.0.1"}),
        typed({"field": "model", "op": "eq", "value": "Switch"}),
        typed({"field": "received", "op": "within", "value": "7"}),
    )
    both = with_condition(with_condition(None, one), two)
    rule = with_condition(with_condition(both, three, either=True), three, either=True)
    first, group = rule.conditions
    assert first == both.conditions[0] and len(group.conditions) == 2  # type: ignore[union-attr]
    assert with_condition(None, one, either=True) == with_condition(None, one)


def test_an_address_gives_its_choice_back() -> None:
    today = date(2026, 12, 22)
    aim = read_aim({**ASKED, "age": "0"}, today)
    assert aim.rule == OLD and aim.age == 0 and not aim.odd and aim.asked() == {**ASKED, "age": 0}
    assert aim.asked(age=30) == ASKED and read_aim({"age": "12"}, today).odd


# -- what is sent ----------------------------------------------------------------------------


def test_each_account_gets_it_once_and_is_told_why(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="23.0.1", mia="21.0.0")
    boss = _operator(app)
    form = _form(_drawn(boss), title="An update", days="7")
    for _ in range(2):  # a double press
        assert boss.post(WHERE, data=form).headers["location"] == f"{WHERE}?sent=2&of=2"
    assert _got(people["tom"]) == []
    (got,) = _got(people["lea"])
    assert got["targeted"] and got["targets"] == [{"console": CONSOLE, "device": "lea's console"}]
    assert got["body"].startswith("An update") and "announcement" not in got
    assert _events(app, "message_sent")[0][:2] == ("", "to consoles chosen by telemetry, accounts: 2")
    assert "Accounts that received it: 2." in boss.get(f"{WHERE}?sent=2&of=2").text
    assert "meanwhile: 1." in boss.get(f"{WHERE}?sent=1&of=2").text
    talk = boss.get("/admin/messages/with/lea").text
    assert "Chosen by what it shares" in talk and "lea&#39;s console" in talk
    mine = _signed(app).get("/account/messages").text
    assert "because of what is shared" in mine and 'href="/account/telemetry"' in mine


def test_two_consoles_of_an_account_are_one_message(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea = _people(app, lea="22.1.0")["lea"]
    other = _full(app, name="Bedroom")
    second = "B" * len(CONSOLE)
    from test_telemetry import API as TELEMETRY
    from test_telemetry import _document

    sent = other.put(
        f"{TELEMETRY}/{second}/{SHELF}?platform=switch", json=_document(uses=ALL, system=_firmware("21.0.0"))
    )
    assert sent.status_code == 201
    boss = _operator(app)
    page = _drawn(boss)
    assert "Consoles chosen: 2 · accounts: 1" in page
    boss.post(WHERE, data=_form(page))
    (got,) = _got(lea)
    assert {t["device"] for t in got["targets"]} == {"lea's console", "Bedroom"}


def test_a_list_that_changed_is_shown_again_instead_of_sent(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="21.0.0")
    boss = _operator(app)
    form = _form(_drawn(boss))
    _send(people["tom"], uses=ALL, system=_firmware("23.0.1"))  # updated meanwhile
    again = boss.post(WHERE, data=form)
    assert again.status_code == 409 and "not the same any more" in again.text
    assert "Update your system." in again.text and form["client_id"] in again.text
    assert _got(people["lea"]) == _got(people["tom"]) == []
    assert boss.post(WHERE, data=_form(again.text)).headers["location"] == f"{WHERE}?sent=1&of=1"
    assert len(_got(people["lea"])) == 1 and _got(people["tom"]) == []


@pytest.mark.parametrize("fields", [{"body": " "}, {"days": "3"}, {"display": "poster"}])
def test_a_message_that_is_not_right_is_given_back_and_nobody_gets_it(tmp_path: Path, fields: dict[str, str]) -> None:
    app = _bridge(tmp_path)
    lea = _people(app, lea="22.1.0")["lea"]
    boss = _operator(app)
    refused = boss.post(WHERE, data=_form(_drawn(boss), **fields))
    assert refused.status_code == 400 and 'role="alert"' in refused.text and _got(lea) == []


def test_the_same_form_ends_at_the_same_time() -> None:
    now = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
    drawn = "2026-12-22T09:30:00Z"
    assert until("7", drawn, now) == until("7", drawn, now + timedelta(minutes=5)) == "2026-12-29T09:30:00Z"
    assert until("1", "2026-12-20T09:30:00Z", now) == until("1", "x", now) == "2026-12-23T10:00:00Z"
    assert until("", drawn, now) is None


# -- stopping it -----------------------------------------------------------------------------


@pytest.fixture
def told(tmp_path: Path) -> tuple[Any, TestClient, Callable[[], list[dict[str, Any]]]]:
    app = _bridge(tmp_path)
    lea = _people(app, lea="22.1.0")["lea"]
    boss = _operator(app)
    boss.post(WHERE, data=_form(_drawn(boss)))
    return app, lea, lambda: _got(lea)


def test_a_person_stops_being_chosen_and_the_rest_goes_on(told: Any) -> None:
    app, lea, got = told
    browser, where = _signed(app), "/account/telemetry"
    assert "Being chosen for messages" in browser.get(where).text
    done = _post(browser, f"{where}/stop", where, console=CONSOLE, homebrew=SHELF, section="messages")
    assert done.headers["location"] == f"{where}?m=telemetry_unchosen"
    (message,) = got()
    assert message["targeted"] and "targets" not in message
    assert "one of your consoles shared" in browser.get("/account/messages").text
    assert "Being chosen for messages" not in browser.get(where).text
    _send(lea, uses=ALL, system=_firmware("22.1.0"))  # the console has not heard yet
    assert _records(app).entries(use="messages") == [] and len(_records(app).entries(use="view")) == 1


def test_for_an_app_that_shares_for_that_alone_stopping_erases(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _send(_full(app), GUARD, uses=["messages"], system=_firmware("22.1.0"))
    browser, where = _signed(app), "/account/telemetry"
    assert "Being chosen for messages" not in browser.get(where).text  # it would be the same as all of it
    done = _post(browser, f"{where}/stop", where, console=CONSOLE, homebrew=GUARD, section="messages")
    assert done.headers["location"] == f"{where}?m=telemetry_stopped" and _records(app).entries() == []


@pytest.mark.parametrize(
    "settings",
    [
        {"messages": Messages(enabled=False)},
        {"telemetry": TelemetryPlan(enabled=False)},
        {"telemetry": TelemetryPlan(messages=False)},
    ],
)
def test_turned_off_the_messages_name_no_console_any_more(tmp_path: Path, told: Any, settings: dict[str, Any]) -> None:
    app, _, got = told
    assert got()[0]["targets"]
    uid = app.state.admin_pages.config.uid
    after = make_app(Config(uid=uid, name="Test shelf", atlas=False, **settings), tmp_path / "state", run=False)
    after.state.runtime.cycle(batch=1)
    assert list(after.state.accounts.messages.targets("lea").values()) == [[]]


# -- what was sent together --------------------------------------------------------------------


def test_the_messages_of_one_sending_are_found_together() -> None:
    start = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)

    def message(user: str, body: str, after: int) -> StoredMessage:
        ident = f"{user}-{body}-{after}"
        return StoredMessage(ident, "server", "", user, ident, utc(start + timedelta(seconds=after)), body)

    first = [message("lea", "A", 0), message("tom", "A", 1)]
    other, plain = message("lea", "B", 2), message("mia", "A", 2)
    later = [message("lea", "A", 300), message("tom", "A", 301)]
    all_ = [*first, other, plain, *later]
    assert sendings(all_, {m.id for m in all_} - {plain.id}) == [later, [other], first]
    news = replace(message("", "A", 1), user=None)
    assert sendings([first[0], news, first[1]], {m.id for m in first}) == [[news], first]


def test_a_sending_is_one_line_of_the_messages_sent(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people, boss = _people(app, lea="22.1.0", tom="22.1.0", mia="23.0.1"), _operator(app)
    assert people["lea"].patch(f"{API}/account", json={"schema": 1, "views": True}).json()["views"] is True
    app.state.admin_pages.lantern.write_message("A word to mia alone", user="mia")
    assert "Messages sent</a>" in (page := _drawn(boss))
    assert _post(boss, WHERE, WHERE, **_form(page)).status_code == 303
    seen = _got(people["lea"])[0]["id"]
    assert people["lea"].post(f"{API}/messages/read", json={"schema": 1, "seen": [seen]}).status_code == 204
    assert "Messages sent (1)" in boss.get("/admin/messages").text
    (of,) = re.findall(r"/admin/messages/sent\?of=([^#&]+)#whole", (sent := boss.get("/admin/messages/sent").text))
    assert "to consoles chosen" in sent and "1 of 1" in sent and "A word to mia" not in sent
    for name in ("lea", "tom"):
        assert f"<strong>{name}</strong>" in sent
    assert "<strong>mia</strong>" not in sent
    assert boss.get("/admin/messages/sent", params={"of": of}).status_code == 200


def test_who_did_not_agree_to_be_seen_is_counted_and_never_named(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    people, boss = _people(app, lea="22.1.0", tom="22.1.0"), _operator(app)
    assert _send(people["tom"], uses=["messages"], system=_firmware("22.1.0")).status_code < 300
    assert _post(boss, WHERE, WHERE, **_form(_drawn(boss))).status_code == 303
    sent = boss.get("/admin/messages/sent").text
    assert "<strong>lea</strong>" in sent and "<strong>tom</strong>" not in sent
    assert "Chosen but not named: 1." in sent
    assert "Chosen by what it shares" in boss.get("/admin/messages/with/lea").text
    assert "Chosen by what it shares" not in boss.get("/admin/messages/with/tom").text
