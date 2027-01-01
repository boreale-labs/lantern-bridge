# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What people are told of: their choices, the quiet hours, the grouping, the events and their pages."""

from __future__ import annotations

import io
import json
import sqlite3
import time
import zipfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx2
import pytest
from fastapi.testclient import TestClient
from lantern.models import RatingCap
from lantern.server.accounts import utc
from lantern.server.messages import StoredMessage
from lantern.server.title_requests import StoredRequest

from hidden import Hidden
from lantern_bridge import notice_pages
from lantern_bridge.admin import presets
from lantern_bridge.admin.i18n import FR
from lantern_bridge.notice_events import network
from lantern_bridge.notices import (
    _WAY_IN,
    _WORKS,
    ACCOUNT,
    APP,
    KEEP_DAYS,
    MAX_LINES,
    OPERATOR,
    SEVERAL,
    SUBJECTS,
    Notices,
    NoticeStore,
    Quiet,
    Reader,
)
from lantern_bridge.push import Push, b64e
from test_account_pages import _bridge, _browser, _operator, _pair, _post, _signed
from test_admin import _colleague, _csrf
from test_push import ENDPOINT
from test_push import _browser as _keys

LEA = Reader(ACCOUNT, "lea", "2026-12-01T00:00:00Z")
TOM = Reader(OPERATOR, "tom", "1.0")
LATER = 10**10  # past every wait


class _Channel:
    key, label = "push", "On my devices"

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, dict[str, str]]] = []

    def ready(self, who: Reader) -> bool:
        return True

    def send(self, who: Reader, subject: str, facts: Mapping[str, str], key: str) -> None:
        self.sent.append((who.name, subject, dict(facts)))


@pytest.fixture
def notices(tmp_path: Path) -> Notices:
    made = Notices(NoticeStore(tmp_path / "notices.sqlite3"))
    made.register(_Channel())
    return made


def _sent(notices: Notices) -> list[tuple[str, str, dict[str, str]]]:
    channel = notices.channels["push"]
    assert isinstance(channel, _Channel)
    return channel.sent


# -- the choices, the quiet hours, the grouping -----------------------------------------------------------------------


def test_nothing_is_told_before_it_is_chosen(notices: Notices) -> None:
    assert not any(notices.choices(LEA).values())
    notices.tell("message", {}, to=LEA, key="1")
    notices.tell("source_down", {"name": "games"}, key="1")
    notices.turn(LATER)
    assert notices.store.lines(LEA) == [] and _sent(notices) == []


def test_a_subject_goes_where_it_was_chosen_and_stays_in_the_list(notices: Notices) -> None:
    notices.set(LEA, "message", "push", True)
    notices.set(LEA, "games", APP, True)
    notices.tell("message", {}, to=LEA, key="m1")
    notices.tell("message", {}, to=LEA, key="m1")  # the same one is told once
    notices.tell("games", {"games": "0100ABCD00020000"}, to=LEA, key="g1")
    notices.turn(LATER)
    assert _sent(notices) == [("lea", "message", {"count": "1"})]
    assert {(x.subject, x.count) for x in notices.store.lines(LEA)} == {("message", 1), ("games", 1)}
    assert notices.store.unseen(LEA) == 2
    notices.turn(LATER)
    assert len(_sent(notices)) == 1  # and leaves once


def test_what_happens_again_soon_is_one_line_with_a_count(notices: Notices) -> None:
    notices.set(TOM, "requested", "push", True)
    for n, who in enumerate(("lea", "zoe", "lea")):
        notices.tell("requested", {"name": who}, key=str(n))
    notices.turn()
    assert _sent(notices) == []  # not yet: more may come
    notices.turn(LATER)
    assert _sent(notices) == [("tom", "requested", {"name": "lea\nzoe", "count": "3"})]


def test_several_subjects_that_leave_together_are_one_notification(notices: Notices) -> None:
    for key in ("requested", "message"):
        notices.set(TOM, key, "push", True)
        notices.tell(key, {"name": "lea"}, key="1", count=2)
    notices.turn(LATER)
    assert _sent(notices) == [("tom", SEVERAL, {"count": "4"})]


def test_quiet_hours_hold_what_is_not_urgent(notices: Notices) -> None:
    for key in ("source_down", "requested"):
        notices.set(TOM, key, "push", True)
        notices.tell(key, {}, key="1")
    midnight = datetime(2099, 1, 2, 0, 30, tzinfo=ZoneInfo("Europe/Paris")).timestamp()
    notices.store.set_quiet(TOM, Quiet(22 * 60, 8 * 60, "Europe/Paris"))
    notices.turn(midnight)
    assert [s for _, s, _ in _sent(notices)] == ["source_down"]
    notices.turn(midnight + 7 * 3600)  # 7:30
    assert len(_sent(notices)) == 1
    notices.turn(midnight + 7.6 * 3600)
    assert [s for _, s, _ in _sent(notices)] == ["source_down", "requested"]


def test_quiet_hours_may_hold_everything(notices: Notices) -> None:
    notices.set(TOM, "source_down", "push", True)
    notices.store.set_quiet(TOM, Quiet(0, 23 * 60 + 59, "UTC", urgent=False))
    notices.tell("source_down", {}, key="1")
    notices.turn(datetime(2099, 1, 2, 12, tzinfo=UTC).timestamp())
    assert _sent(notices) == []


@pytest.mark.parametrize(
    ("quiet", "at", "end"),
    [
        (Quiet(), "2026-12-24T03:00", None),
        (Quiet(1320, 480, "Europe/Paris"), "2026-12-24T21:59", None),
        (Quiet(1320, 480, "Europe/Paris"), "2026-12-24T22:00", "2026-12-25T08:00"),
        (Quiet(1320, 480, "Europe/Paris"), "2026-12-25T07:59", "2026-12-25T08:00"),
        (Quiet(1320, 480, "Europe/Paris"), "2026-12-25T08:00", None),
        (Quiet(780, 840, "Europe/Paris"), "2026-12-25T13:30", "2026-12-25T14:00"),
        (Quiet(1320, 480, "Europe/Paris"), "2027-03-27T23:00", "2027-03-28T08:00"),  # the clocks change that night
    ],
)
def test_when_quiet_hours_end(quiet: Quiet, at: str, end: str | None) -> None:
    def moment(text: str) -> float:
        return datetime.fromisoformat(text).replace(tzinfo=ZoneInfo("Europe/Paris")).timestamp()

    assert quiet.until(moment(at)) == (moment(end) if end is not None else None)


def test_the_first_device_brings_the_usual_choices_and_the_next_one_none(notices: Notices) -> None:
    notices.begin(LEA, "push")
    on = {s for (s, channel), chosen in notices.choices(LEA).items() if chosen and channel == "push"}
    assert on == {s.key for s in SUBJECTS if s.kind == ACCOUNT and s.first}
    for key in on - {"message"}:
        notices.set(LEA, key, "push", False)
    notices.begin(LEA, "push")
    assert sum(notices.choices(LEA).values()) == 1


def test_a_choice_that_does_not_exist_is_refused_but_can_be_taken_away(notices: Notices) -> None:
    for key, channel in (("message", "pigeon"), ("source_down", "push"), ("nothing", APP)):
        with pytest.raises(ValueError):
            notices.set(LEA, key, channel, True)
        notices.set(LEA, key, channel, False)


def test_a_right_taken_back_silences_what_waits(notices: Notices) -> None:
    notices.set(LEA, "message", "push", True)
    notices.tell("message", {}, to=LEA, key="1")
    notices.may = lambda _who, _key: False
    notices.turn(LATER)
    notices.tell("message", {}, to=LEA, key="2")
    assert _sent(notices) == [] and len(notices.store.lines(LEA)) == 1


def test_what_is_old_and_whoever_is_gone_is_erased(notices: Notices) -> None:
    notices.set(LEA, "message", APP, True)
    notices.set(TOM, "message", APP, True)
    old = time.time() - (KEEP_DAYS + 1) * 86400
    notices.store.add(LEA, "message", {}, "old", count=1, when=(old, old))
    notices.turn()
    for n in range(MAX_LINES + 5):
        notices.store.add(TOM, "message", {}, str(n), count=1, when=(time.time(), 0))
        notices.turn()
    notices.may = lambda who, _key: who == LEA
    notices.tidy()
    assert notices.store.lines(LEA) == [] and notices.store.everyone() == [LEA]


def test_a_file_of_a_newer_schema_is_left_alone(tmp_path: Path) -> None:
    path = tmp_path / "notices.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version = 2")
    before = path.read_bytes()
    made = Notices(NoticeStore(path))
    made.tell("message", {}, to=LEA, key="1")
    made.turn()
    made.tidy()
    assert not made.usable and not any(made.choices(LEA).values()) and path.read_bytes() == before


def test_the_thread_sends_and_ends(tmp_path: Path) -> None:
    made = Notices(NoticeStore(tmp_path / "notices.sqlite3"), gather=0.0, urgent=0.0)
    channel = _Channel()
    made.register(channel)
    made.set(LEA, "message", "push", True)
    made.start()
    made.tell("message", {}, to=LEA, key="1")
    end = time.monotonic() + 5
    while not channel.sent and time.monotonic() < end:
        time.sleep(0.01)
    made.close()
    assert channel.sent


def test_a_phone_keeps_its_network_and_a_home_is_one() -> None:
    assert network("192.168.1.9") == network("10.0.0.3") == network("::ffff:192.168.1.9") == "home"
    assert network("203.0.113.9") == network("203.0.113.200") or network("203.0.113.9") == "home"
    assert network("8.8.8.8") == network("8.8.4.4") != network("1.1.1.1")
    assert network("2a01:cb00::1") == network("2a01:cb00:ffff::9") and network("nobody") == ""


def test_every_text_of_a_notice_is_in_the_catalogs() -> None:
    texts = [t for s in SUBJECTS for t in (s.label, s.one, s.many)]
    texts += [*_WORKS.values()]
    texts += [_WAY_IN, *notice_pages.DONE.values(), *notice_pages._TRIALS.values(), Push.label, "On this page"]
    assert [t for t in texts if t not in FR] == []


# -- what happens on the bridge ----------------------------------------------------------------------------------------


def _person(app: Any, name: str = "lea") -> Reader:
    return Reader(ACCOUNT, name, app.state.accounts.user(name).created)


def _boss(app: Any) -> Reader:
    return Reader(OPERATOR, "boss", app.state.accounts.user("boss").created)


def _told(app: Any, who: Reader) -> list[tuple[str, int]]:
    return [(x.subject, x.count) for x in app.state.notices.store.lines(who)]


def _want(app: Any, who: Reader, *keys: str) -> None:
    for key in keys:
        app.state.notices.set(who, key, APP, True)


def test_new_versions_of_homebrew_make_one_notice_that_names_them(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _operator(app)
    _want(app, _boss(app), "homebrew_version")
    history = app.state.runtime.history
    history.event("homebrew_version", "com.github.someone.tool", "1.1.0")
    history.event("homebrew_version", "com.github.someone.other", "2.0")
    assert _told(app, _boss(app)) == [("homebrew_version", 2)]
    (line,) = app.state.notices.store.lines(_boss(app))
    assert set(line.facts["name"].split("\n")) == {"com.github.someone.tool 1.1.0", "com.github.someone.other 2.0"}


def test_the_operators_are_told_of_what_their_role_may_see(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _operator(app)
    notices, history = app.state.notices, app.state.runtime.history
    _colleague(app, "eve", "observer", "a long enough word")
    eve = Reader(OPERATOR, "eve", app.state.accounts.user("eve").created)
    assert {s.key for s in notices.subjects(eve)} < {s.key for s in notices.subjects(_boss(app))}
    assert "message" not in {s.key for s in notices.subjects(eve)}
    for who in (eve, _boss(app)):
        _want(app, who, "message", "converted")
    history.event("message", "lea", "Kitchen Switch")
    history.event("scan", "games", "+1 ~0 -0")
    history.event("converted", "0100ABCD00020000", "a reason that stays home")
    assert _told(app, _boss(app)) == [("converted", 1), ("message", 1)]
    assert _told(app, eve) == []  # neither page is an observer's
    assert "stays home" not in str(notices.store.lines(_boss(app)))
    app.state.people.give(app.state.accounts.user("eve"), ())
    app.state.admin_pages.events.tidy()
    assert notices.store.everyone() == [_boss(app)]


def test_a_device_that_waits_to_pair_is_told_without_its_code(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _operator(app)
    _want(app, _boss(app), "pairing")
    entry = app.state.admin_pages.lantern.desk.start("Kitchen Switch", ("library",), None)
    (line,) = app.state.notices.store.lines(_boss(app))
    assert line.facts == {"name": "Kitchen Switch"} and entry.code not in str(line)


def test_an_operator_a_provider_vouches_for_is_not_the_one_of_that_name(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _operator(app)
    app.state.admin.login("boss", "observer", "192.168.1.9", "Mozilla Firefox", source="oidc")
    other = Reader(OPERATOR, "boss", "oidc")
    may = app.state.notices.may
    assert may(other, None) and not may(other, "message") and may(_boss(app), "message")
    assert not may(Reader(OPERATOR, "nobody", "oidc"), None)


def test_a_new_browser_is_told_and_a_known_one_is_not(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea = _person(app)
    _want(app, lea, "security")
    events, store = app.state.admin_pages.events, app.state.notices.store
    for agent, where, told in (
        ("Mozilla/5.0 (Windows NT 10.0) Firefox/145.0", "home", 0),  # the first one is no news
        ("Mozilla/5.0 (Windows NT 10.0) Firefox/146.0", "home", 0),  # a new version of it neither
        ("Mozilla/5.0 (Linux; Android 16) Chrome/143.0", "home", 1),
        ("Mozilla/5.0 (Windows NT 10.0) Firefox/146.0", "8.8.0.0/16", 2),
    ):
        events.notices.signed_in(lea, agent, where)
        assert sum(x.count for x in store.lines(lea)) == told
    _pair(app, "lea", "Kitchen Switch", ("library",))
    assert store.lines(lea)[0].facts["name"] == "Kitchen Switch"


def test_a_message_of_the_operators_is_told_to_who_sees_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.accounts.create_user("tom", presets.PRESETS["full"])
    lea, tom, zoe = (_person(app, n) for n in ("lea", "tom", "zoe"))
    for who in (lea, tom, zoe):
        _want(app, who, "message")
    messages = app.state.runtime.messages

    def write(ident: str, user: str | None, level: str | None = None) -> None:
        messages.add(
            StoredMessage(ident, "server", "boss", user, ident, utc(), "Secret words", level=level),
            to=() if user is not None else ("lea", "tom"),
        )

    write("m1", "lea")
    write("m2", None)
    write("m3", "lea", "quiet")
    messages._pool.submit(lambda: None).result()
    end = time.monotonic() + 5
    while sum(n for _, n in _told(app, lea)) < 2 and time.monotonic() < end:
        time.sleep(0.01)
    assert _told(app, lea) == [("message", 2)] and _told(app, tom) == [("message", 1)]
    assert _told(app, zoe) == []  # a guest has no messages
    assert "Secret" not in str(app.state.notices.store.lines(lea))


def test_the_answer_to_a_request_is_told_to_who_asked(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea = _person(app)
    _want(app, lea, "request_answered")
    app.state.runtime.asks.add(StoredRequest("r1", "lea", "switch", "0100DDDD00010000", "open", utc(), name="Gale"))
    app.state.admin_pages.lantern.answer_request("r1", "declined", "No.")
    assert _told(app, lea) == [("request_answered", 1)]


def test_things_told_together_are_one_write_that_a_full_disk_takes_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _bridge(tmp_path)
    app.state.accounts.create_user("tom", presets.PRESETS["full"])
    notices, lea, tom, zoe = app.state.notices, *(_person(app, n) for n in ("lea", "tom", "zoe"))
    for who in (lea, zoe):  # Tom did not choose it, and a guest may not ask for games
        _want(app, who, "request_answered")
    things = [(who, {"games": "0100ABCD00020000"}, f"{who.name}:{n}", 1) for who in (lea, tom, zoe) for n in range(2)]
    whole, calls = NoticeStore.add, list[int]()

    def fails(*args: Any, **how: Any) -> bool:
        calls.append(1)
        if len(calls) == 2:
            raise sqlite3.OperationalError("database or disk is full")
        return whole(*args, **how)

    monkeypatch.setattr(NoticeStore, "add", fails)
    notices.tell_each("request_answered", things)
    assert _told(app, lea) == []
    notices.tell_each("request_answered", things)
    notices.tell_each("request_answered", things)  # the same things are told once
    assert (_told(app, lea), _told(app, tom), _told(app, zoe)) == ([("request_answered", 2)], [], [])


def test_new_games_are_told_together_but_not_the_library_as_it_was_found(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    runtime, lea = app.state.runtime, _person(app)
    _want(app, lea, "games")
    runtime.cycle(batch=50)
    runtime.cycle(batch=50)
    assert _told(app, lea) == []
    for name, title in (("Gale Riders", "0100ABCD00030000"), ("Moss Maze", "0100ABCD00040000")):
        (tmp_path / "games" / f"{name} [{title}][v0].nsp").write_bytes(name.encode() * 50)
    (tmp_path / "games" / "Moss Garden [0100ABCD00020800][v65536].nsp").write_bytes(b"update" * 50)
    runtime.cycle(batch=50)
    runtime.cycle(batch=50)
    assert _told(app, lea) == [("games", 2)]  # the update of a game that was there is not a new game
    browser = _signed(app)
    page = browser.get("/account/notifications").text
    assert "2 new games are in the library." in page and "Gale Riders" in page and "Moss Maze" in page


def test_an_age_limit_holds_for_new_games(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.accounts.update_user("lea", rating_cap=RatingCap(age=3))
    lea = _person(app)
    _want(app, lea, "games")
    app.state.runtime.cycle(batch=50)
    app.state.runtime.came = {"0100ABCD00020000": True}
    events = app.state.admin_pages.events
    events.limit = lambda user: Hidden(user.rating_cap is not None)
    events.games()
    assert _told(app, lea) == [] and app.state.runtime.came == {}


# -- the pages -------------------------------------------------------------------------------------------------------


def _device(browser: TestClient, base: str = "/account", endpoint: str = ENDPOINT, **more: str) -> httpx2.Response:
    _, public, auth = _keys()
    form = {"csrf": _csrf(browser.get(f"{base}/notifications").text), "endpoint": endpoint}
    reply: httpx2.Response = browser.post(
        f"{base}/notifications/devices", data={**form, "p256dh": b64e(public), "auth": b64e(auth), **more}
    )
    return reply


def test_a_person_turns_them_on_chooses_renames_and_removes(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser, lea = _signed(app), _person(app)
    first = browser.get("/account/notifications")
    assert (
        first.status_code == 200
        and "data-push-on" in first.text
        and "checked" not in first.text.split("Quiet hours")[0]
    )
    assert browser.get("/account/notifications/key").json() == {"key": app.state.push.public_key()}
    made = _device(browser)
    assert made.status_code == 200 and made.json()["new"]
    (device,) = app.state.push.store.of(lea)
    assert device.id == made.json()["id"] and device.origin == "https://bridge.example.org"
    assert app.state.notices.choices(lea)[("message", "push")]  # the usual choices came with it
    page = browser.get("/account/notifications").text
    assert device.id in page and "googleapis" not in page
    done = _post(
        browser,
        "/account/notifications",
        **{"app:games": "on", "quiet": "on", "start": "22:30", "end": "07:15", "zone": "Europe/Paris"},
    )
    assert done.status_code == 303
    assert [k for k, on in app.state.notices.choices(lea).items() if on] == [("games", APP)]
    assert app.state.notices.store.quiet(lea) == Quiet(1350, 435, "Europe/Paris", urgent=False)
    where = f"/account/notifications/devices/{device.id}"
    assert _post(browser, f"{where}/rename", name="  My   phone ").status_code == 303
    assert "My phone" in browser.get("/account/notifications").text
    assert _post(browser, f"{where}/rename", name=" ").status_code == 400
    assert _post(browser, f"{where}/remove").status_code == 303
    assert app.state.push.store.of(lea) == []
    assert _post(browser, f"{where}/remove").status_code == 404


@pytest.mark.parametrize("wrong", [{"start": "25:00"}, {"end": "22:00"}, {"zone": "Mars/Base"}, {"zone": "../etc"}])
def test_quiet_hours_that_make_no_sense_are_refused(tmp_path: Path, wrong: dict[str, str]) -> None:
    app = _bridge(tmp_path)
    browser = _signed(app)
    fields = {"quiet": "on", "start": "22:00", "end": "08:00", "zone": "UTC", "app:games": "on", **wrong}
    reply = _post(browser, "/account/notifications", **fields)
    assert reply.status_code == 400 and 'role="alert"' in reply.text
    assert not any(app.state.notices.choices(_person(app)).values())


def test_the_test_button_says_how_it_went_and_is_limited(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser = _signed(app)
    ident = _device(browser).json()["id"]
    answers = iter([None, "busy", None, None, None, None])
    app.state.push.test = lambda device, text, page: next(answers)
    where = f"/account/notifications/devices/{ident}/test"
    assert _post(browser, where).headers["location"].endswith("m=test_sent")
    assert "does not answer" in _post(browser, where).text
    assert [_post(browser, where).status_code for _ in range(5)] == [303, 303, 303, 303, 429]


def test_a_browser_that_comes_back_is_renewed_only_if_it_is_known(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser = _signed(app)
    assert _device(browser, renew="1").status_code == 404
    first = _device(browser).json()
    assert _device(browser, renew="1").json() == {"id": first["id"], "new": False}
    zoe = _signed(app, "zoe")
    assert _device(zoe, renew="1").status_code == 404  # another person of the same browser takes nothing over
    assert _device(browser, endpoint="https://127.0.0.1/x").status_code == 400


def test_nobody_touches_the_notifications_of_another(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    ident = _device(_signed(app)).json()["id"]
    zoe = _signed(app, "zoe")
    for deed in ("rename", "remove", "test"):
        reply = _post(zoe, f"/account/notifications/devices/{ident}/{deed}", name="x")
        assert reply.status_code == 404
    assert len(app.state.push.store.of(_person(app))) == 1
    out = _browser(app)
    assert out.get("/account/notifications").headers["location"] == "/account/login"
    assert out.get("/account/notifications/key").status_code == 403
    assert out.post("/account/notifications/devices", data={"endpoint": ENDPOINT}).status_code == 403
    assert _signed(app).post("/account/notifications", data={"csrf": "x"}).status_code == 403


def test_the_list_is_marked_as_seen_then_emptied(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser, lea = _signed(app), _person(app)
    _want(app, lea, "message")
    app.state.notices.tell("message", {}, to=lea, key="1")
    assert '<span class="dot info">1</span>' in browser.get("/account").text
    assert "You have a message." in browser.get("/account/notifications").text
    assert '<span class="dot info">1</span>' not in browser.get("/account").text
    assert _post(browser, "/account/notifications/clear").status_code == 303
    assert _told(app, lea) == []


def test_an_observer_has_a_page_too_and_an_operator_a_link(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    page = boss.get("/admin/notifications").text
    assert "A source stops answering" in page and 'href="/admin/notifications"' in boss.get("/admin/").text
    _colleague(app, "eve", "observer", "a long enough word")
    eve = _browser(app, "http://bridge.lan", "192.168.1.9")
    assert eve.post("/admin/login", data={"name": "eve", "password": "a long enough word"}).status_code == 303
    assert eve.get("/admin/notifications").status_code == 200
    assert _device(eve, "/admin").json()["new"]
    assert len(app.state.push.store.everyone()) == 1


def test_a_page_offers_them_once_there_is_something_to_wait_for(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser = _signed(app)
    assert "Choose how" not in browser.get("/account/requests").text
    app.state.runtime.asks.add(StoredRequest("r1", "lea", "switch", "0100DDDD00010000", "open", utc(), name="Gale"))
    assert "Choose how" in browser.get("/account/requests").text
    _want(app, _person(app), "request_answered")
    assert "Choose how" not in browser.get("/account/requests").text


def test_the_accounts_pages_can_be_put_on_a_home_screen(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser = _browser(app)
    shown = browser.get("/account/manifest.webmanifest")
    manifest = json.loads(shown.text)
    assert shown.headers["content-type"].startswith("application/manifest+json")
    assert manifest["name"] == "Test shelf" and manifest["start_url"] == "/account"
    assert manifest["display"] == "standalone"
    assert all(browser.get(icon["src"]).status_code == 200 for icon in manifest["icons"])
    assert 'href="/account/manifest.webmanifest"' in browser.get("/account/login").text
    worker = browser.get("/account/sw.js")
    assert worker.headers["content-type"].startswith("text/javascript") and "caches." not in worker.text


def test_a_deleted_account_leaves_nothing_and_a_copy_says_all(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser, lea = _signed(app), _person(app)
    _device(browser)
    _want(app, lea, "games")
    app.state.notices.store.set_quiet(lea, Quiet(1320, 480, "Europe/Paris"))
    app.state.notices.tell("message", {}, to=lea, key="1")
    with zipfile.ZipFile(io.BytesIO(browser.get("/account/export").content)) as archive:
        kept = json.loads(archive.read("account.json"))["notifications"]
    assert {"subject": "games", "to": "app"} in kept["choices"]
    assert kept["quiet_hours"] == {"from": "22:00", "to": "08:00", "zone": "Europe/Paris", "urgent": True}
    assert [d["name"] for d in kept["devices"]] and "googleapis" not in json.dumps(kept)
    assert [x["subject"] for x in kept["told"]] == ["message"]
    app.state.admin_pages.lantern.delete_account("lea")
    assert app.state.notices.store.everyone() == [] and app.state.push.store.everyone() == []


def test_the_subscriptions_of_before_are_dropped(tmp_path: Path) -> None:
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "push.json").write_text('{"schema": 1}')
    _bridge(tmp_path)
    assert not (tmp_path / "state" / "push.json").exists()


def test_a_reload_keeps_the_choices_and_what_waits(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea, before = _person(app), app.state.notices
    _want(app, lea, "message")
    new = app._build(app.state.runtime.config, app)
    assert new.state.notices is before and new.state.push is app.state.push
    new.state.notices.tell("message", {}, to=lea, key="1")
    assert _told(new, lea) == [("message", 1)]
