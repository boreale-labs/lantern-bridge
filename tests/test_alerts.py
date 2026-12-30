# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The operators are told what goes wrong: once when it begins, once when it is over, and never in a flood.

No message leaves this machine: the devices are a list, and the e-mails end in `Box`."""

from __future__ import annotations

import dataclasses
import itertools
import re
import sqlite3
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.models import RatingCap
from lantern.server.accounts import User

from hidden import Hidden
from lantern_bridge.admin import watching
from lantern_bridge.admin.i18n import counter
from lantern_bridge.alerts import ALERTS, CALM, HOLD, Alerts, subject_of
from lantern_bridge.mail import ALERTS as A_DAY
from lantern_bridge.mail import ALERTS_KEPT, CHECKS, Mail, ways
from lantern_bridge.mail.store import ALERT, NOTICE, SENT
from lantern_bridge.notice_mail import person_of_operator
from lantern_bridge.notices import (
    APP,
    BEGAN,
    DIGEST,
    MAIL,
    OPERATOR,
    OVER,
    PAST,
    SEVERAL,
    Digest,
    Notices,
    NoticeStore,
    Reader,
    words,
)
from lantern_bridge.problems import AGAIN, FILE, SETTLED, Seen, Watch
from test_account_pages import _bridge, _browser, _operator, _pair, _post, _signed
from test_admin import PASSWORD, _colleague
from test_mail_pages import PLAN, Box, _code, _confirmed, _leave, _on
from test_notices import LATER, _boss, _Channel, _person, _sent
from test_problems import ASKED, NAS

TOM = Reader(OPERATOR, "tom", "1.0")
SLOW = Seen(NAS.key, "wait", "The source {name} is slow or unstable", NAS.page, "nas")
DISK = Seen("disk", "bad", "The disk is nearly full", "/admin/status")
FAILED = Seen("backup", "bad", "The scheduled backup failed", "/admin/backup")
OTHER = Seen("source:usb", "bad", NAS.text, NAS.page, "usb")
STUCK = Seen("mail", "bad", "The e-mails do not leave", "/admin/config/mail")
T = 1_800_000_000.0
MINUTE = 60.0


class Bench:
    """The problems, the notices and what ties them, on a clock of its own: a look each minute."""

    def __init__(self, path: Path) -> None:
        self.watch = Watch(path / FILE)
        self.notices = Notices(NoticeStore(path / "notices.sqlite3"))
        self.notices.register(_Channel())
        self.alerts = Alerts(self.watch, self.notices, lambda _who, _problem: True)
        self.now = T

    def pass_by(self, seconds: float, *found: Seen, every: float = MINUTE, send: bool = True) -> None:
        end = self.now + seconds
        while self.now < end:
            self.look(*found, send=send)
            self.now += every

    def look(self, *found: Seen, send: bool = True) -> None:
        self.watch.look(list(found), set(), self.now)
        self.alerts.turn(self.now)
        if send:
            self.notices.turn(LATER)

    @property
    def told(self) -> list[tuple[str, str]]:
        """What reached the devices: the subject, and whether it began or is over."""
        return [
            (subject, "+".join(k for k in (BEGAN, OVER, PAST) if k in facts))
            for _, subject, facts in _sent(self.notices)
        ]


@pytest.fixture
def bench(tmp_path: Path) -> Bench:
    made = Bench(tmp_path)
    for subject in ALERTS:
        made.notices.set(TOM, subject, "push", True)
    return made


# -- when ------------------------------------------------------------------------------------------------------------


def test_one_notice_when_it_begins_and_one_when_it_is_over(bench: Bench) -> None:
    bench.pass_by(HOLD - MINUTE, NAS)
    assert bench.told == []  # it may only blink
    bench.pass_by(5 * 3600, NAS)
    assert bench.told == [("source_down", "began")]
    bench.pass_by(SETTLED, OTHER)  # the other one has a clock of its own
    bench.pass_by(3600)
    assert bench.told == [("source_down", "began"), ("source_down", "over")]
    (over, began) = bench.notices.store.lines(TOM)
    assert over.facts["over"] == began.facts["began"]


def test_a_source_that_blinks_tells_nobody_anything(bench: Bench) -> None:
    for _ in range(20):
        bench.pass_by(5 * MINUTE, NAS)
        bench.pass_by(2 * 3600)
    assert bench.told == [] and bench.notices.store.lines(TOM) == [] and bench.watch.alerts() == {}


@pytest.mark.parametrize(("seen", "subject"), [(DISK, "disk_full"), (FAILED, "backup_failed")])
def test_what_does_not_blink_is_told_at_once(bench: Bench, seen: Seen, subject: str) -> None:
    bench.look(seen)
    assert bench.told == [(subject, "began")]


@pytest.mark.parametrize("on", [15, 40, 90, 400])
@pytest.mark.parametrize("off", [2, 7, 45, 90, 400])
def test_one_that_comes_and_goes_for_days_is_a_few_notices_a_day(bench: Bench, on: int, off: int) -> None:
    days, clock = 4, 0
    while clock < days * 1440:
        bench.pass_by(on * MINUTE, NAS, every=5 * MINUTE)
        bench.pass_by(off * MINUTE, every=5 * MINUTE)
        clock += on + off
    assert 1 <= len(bench.told) <= 2 * len(CALM) * days
    kinds = [k for _, k in bench.told]
    assert all(a != b for a, b in itertools.pairwise(kinds))  # never the same thing twice


def test_one_that_comes_back_before_its_end_was_told_is_not_told_again(bench: Bench) -> None:
    bench.pass_by(3600, NAS)
    bench.pass_by(2 * AGAIN)  # told to be over: the next end waits an hour
    bench.pass_by(3600, NAS)
    before = len(bench.told)
    bench.pass_by(30 * MINUTE)
    bench.pass_by(3600, NAS)
    assert before == 3 and len(bench.told) == 3
    bench.pass_by(CALM[1] + 10 * MINUTE)
    assert [k for _, k in bench.told] == ["began", "over", "began", "over"]


def test_a_problem_over_before_its_notice_left_sends_none_and_stays_in_the_list(bench: Bench) -> None:
    bench.pass_by(HOLD + MINUTE, NAS, send=False)  # as in quiet hours: written down, and held
    bench.pass_by(SETTLED + 2 * MINUTE, send=False)
    bench.notices.turn(LATER)
    assert bench.told == []
    (line,) = bench.notices.store.lines(TOM)
    assert set(line.facts) == {PAST}
    assert words(TOM, line.subject, line.facts, counter("en")).body == "A source does not answer."
    (told,) = bench.alerts.said(TOM, line.facts, lambda text, **more: text.format(**more))
    assert told.text == "Over: The source nas does not answer" and told.ended is not None


def test_one_that_comes_back_before_its_end_left_is_as_if_it_never_went(bench: Bench) -> None:
    bench.pass_by(3600, NAS)
    bench.pass_by(SETTLED + 2 * MINUTE, send=False)  # its end is written down, and held
    bench.pass_by(HOLD + 2 * MINUTE, NAS, send=False)
    bench.notices.turn(LATER)
    assert bench.told == [("source_down", "began")]


def test_one_that_gets_worse_is_told_again_and_its_end_once(bench: Bench) -> None:
    bench.pass_by(3600, SLOW)
    assert bench.told == [("trouble", "began")]
    bench.pass_by(3600, NAS)
    bench.pass_by(3600, SLOW)  # better, and not over
    bench.pass_by(3600, NAS)
    assert bench.told == [("trouble", "began"), ("source_down", "began")]
    bench.pass_by(3600)
    assert len(bench.told) == 3 and bench.told[-1][1] == "over"


def test_two_problems_at_once_are_one_notice(bench: Bench) -> None:
    bench.pass_by(HOLD + MINUTE, NAS, OTHER, send=False)
    bench.notices.turn(LATER)
    ((_, subject, facts),) = _sent(bench.notices)
    assert words(TOM, subject, facts, counter("en")).body == "2 sources do not answer."


def test_what_is_urgent_never_hides_in_a_notice_that_says_there_is_something_new(bench: Bench) -> None:
    bench.pass_by(HOLD + MINUTE, DISK, NAS, SLOW, Seen("tokens", "wait", "x", "/admin"), send=False)
    bench.notices.set(TOM, "requested", "push", True)
    bench.notices.tell("requested", {}, key="1")
    bench.notices.turn(LATER)
    subjects = [subject for _, subject, _ in _sent(bench.notices)]
    assert "disk_full" in subjects and subjects.count(SEVERAL) <= 1


def test_the_bridge_may_restart_at_any_time(bench: Bench, tmp_path: Path) -> None:
    bench.pass_by(3600, NAS)
    bench.watch.close()
    bench.watch = Watch(tmp_path / FILE)
    bench.alerts = Alerts(bench.watch, bench.notices, lambda _who, _problem: True)
    bench.pass_by(3600, NAS)
    assert bench.told == [("source_down", "began")]
    bench.pass_by(3600)
    assert bench.told == [("source_down", "began"), ("source_down", "over")]


def test_what_has_a_subject_of_its_own_is_not_told_twice(bench: Bench) -> None:
    bench.pass_by(3600, ASKED, Seen("update", "info", "Version {name} of the bridge is out", "/admin", "9.9.9"))
    assert bench.told == []


def test_a_backup_that_has_not_run_yet_did_not_fail() -> None:
    assert subject_of(FAILED) == "backup_failed"
    assert subject_of(Seen("backup", "wait", "The scheduled backup has not run yet", "/admin/backup")) == "trouble"


def test_a_file_that_cannot_be_used_stops_nothing_else(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> Any:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(bench.watch, "going", broken)
    bench.alerts.turn(T)
    monkeypatch.undo()
    bench.watch.close()
    bench.alerts.turn(T)
    assert bench.told == [] and bench.alerts.going(TOM, str) == []


# -- who, where and with which words -----------------------------------------------------------------------------------


def _find(app: Any, monkeypatch: pytest.MonkeyPatch, *found: Seen, minutes: int = 0) -> None:
    """These are the problems from now on, `minutes` of them gone by."""
    monkeypatch.setattr(watching, "now", lambda *_: (list(found), set()))
    start = time.time()
    for n in range(minutes + 1):
        app.state.runtime.problems.look(list(found), set(), start + n * 60)
        app.state.admin_pages.events.alerts.turn(start + n * 60)


def _mailed(tmp_path: Path, **plan: Any) -> tuple[Any, Box, TestClient]:
    """The operator boss, with a confirmed address, whose summary leaves in half a day: never within an `_out`."""
    app, box = _on(tmp_path, PLAN if not plan else _plan(**plan))
    boss = _operator(app)
    _confirm(app, box, boss)
    now = time.time()
    app.state.notices.store.set_digest(_boss(app), Digest("day", (int(now // 60) + 720) % 1440), now)
    return app, box, boss


def _plan(**plan: Any) -> Any:
    return dataclasses.replace(PLAN, **plan)


def _typed(mail: ways.Mail) -> str:
    found = re.search(r"\b(\d{4} \d{4})\b", mail.text)
    assert found, mail.text
    return found.group(1)


def _confirm(app: Any, box: Box, boss: TestClient, to: str = "boss@example.org") -> ways.Mail:
    asked = _post(boss, "/admin/me/email", "/admin/me", address=to, current=PASSWORD)
    assert asked.headers["location"] == "/admin/me?m=code_sent#mail", asked.text
    (sent,) = _leave(app, box)
    done = _post(boss, "/admin/me/email/code", "/admin/me", code=_typed(sent))
    assert done.headers["location"] == "/admin/notifications?m=address_on#by-mail", done.text
    return sent


def _out(app: Any, box: Box) -> list[ways.Mail]:
    app.state.notices.turn(time.time() + 3600)
    return _leave(app, box)


def test_only_who_may_open_its_page_knows_of_a_private_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _bridge(tmp_path)
    _operator(app)
    _colleague(app, "eve", "observer", "a long enough word")
    eve = Reader(OPERATOR, "eve", app.state.accounts.user("eve").created)
    for who in (_boss(app), eve):
        app.state.notices.set(who, "trouble", APP, True)
    tokens = Seen("tokens", "wait", "API tokens end soon", "/admin/config/api", count=1, private=True)
    _find(app, monkeypatch, tokens, minutes=11)
    store = app.state.notices.store
    assert [x.subject for x in store.lines(_boss(app))] == ["trouble"] and store.lines(eve) == []


def test_the_list_of_the_page_says_what_and_since_when(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    app.state.notices.set(_boss(app), "source_down", APP, True)
    _find(app, monkeypatch, NAS, minutes=11)
    page = boss.get("/admin/notifications").text
    assert "The source nas does not answer" in page


def test_an_operator_confirms_an_address_with_a_code_and_no_link(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    assert 'id="mail"' in boss.get("/admin/me").text
    assert not app.state.admin_pages.events.letters.ready(_boss(app))
    sent = _confirm(app, box, boss)
    assert sent.to == "boss@example.org" and _typed(sent) in sent.text
    assert "http" not in sent.text  # nothing to press: whoever reads the mailbox opens nothing
    choices = {k for k, on in app.state.notices.choices(_boss(app)).items() if on}
    assert ("backup_failed", MAIL) in choices and ("trouble", DIGEST) in choices
    page = boss.get("/admin/notifications").text
    assert 'id="by-mail"' in page and "boss@example.org" in boss.get("/admin/me").text
    assert _post(boss, "/admin/me/email/code", "/admin/me", code=_typed(sent)).status_code == 400  # it served


def test_a_code_is_for_one_operator_and_few_tries(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    _colleague(app, "eve", "admin", PASSWORD)
    eve = _browser(app, "http://bridge.lan", "192.168.1.10")
    eve.post("/admin/login", data={"name": "eve", "password": PASSWORD})
    _post(boss, "/admin/me/email", "/admin/me", address="boss@example.org", current=PASSWORD)
    code = _typed(_leave(app, box)[0])
    assert _post(eve, "/admin/me/email/code", "/admin/me", code=code).status_code == 400
    wrong = f"{(int(code.replace(' ', '')) + 1) % 10**8:08d}"
    tries = [_post(boss, "/admin/me/email/code", "/admin/me", code=wrong).status_code for _ in range(6)]
    assert tries == [400] * 5 + [429]
    assert _post(boss, "/admin/me/email/code", "/admin/me", code=code).status_code == 429
    mail: Mail = app.state.mail
    assert mail.store.operators() and mail.mailbox(person_of_operator(_boss(app))) is None
    asked = [_post(boss, "/admin/me/email", "/admin/me", address="boss@example.org", current=PASSWORD) for _ in "12345"]
    assert [a.status_code for a in asked] == [303] * (CHECKS - 1) + [429]


@pytest.mark.parametrize("address", ["", "boss", "boss@example.org\r\nBcc: x@example.org"])
def test_what_is_no_address_gets_nothing(tmp_path: Path, address: str) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    done = _post(boss, "/admin/me/email", "/admin/me", address=address, current=PASSWORD)
    assert done.status_code == 400 and _leave(app, box) == []


def test_a_mailbox_never_gives_the_password_of_who_holds_a_role(tmp_path: Path) -> None:
    app, box, _ = _mailed(tmp_path)
    mail: Mail = app.state.mail
    assert mail.mailbox(app.state.accounts.user("boss")) is None  # the address of the alerts is not the account's
    for said in ("boss", "boss@example.org"):
        mail._reset(said)
    assert _leave(app, box) == []
    lea = _signed(app)
    _confirmed(app, box, lea)
    mail._reset("lea")
    (asked,) = _leave(app, box)
    assert mail.reset_opens(_code(asked)) is not None
    app.state.people.give(app.state.accounts.user("lea"), ("observer",))
    assert mail.reset_opens(_code(asked)) is None and mail.use_reset(_code(asked)) is None  # asked before the role
    mail._reset("lea")
    mail._reset("lea@example.org")
    assert _leave(app, box) == []
    assert mail.mailbox(person_of_operator(_boss(app))) is not None


def test_an_e_mail_says_what_since_when_and_names_nobody(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, box, _ = _mailed(tmp_path)
    _find(app, monkeypatch, NAS, DISK, minutes=11)
    (mail,) = _out(app, box)
    assert "The source nas does not answer" in mail.text and "The disk is nearly full" in mail.text
    assert "Since " in mail.text and "needs attention" in mail.subject
    for kept in ("lea", "zoe", str(tmp_path), "203.0.113", "192.168."):
        assert kept not in mail.text and kept not in mail.html
    _find(app, monkeypatch, DISK, minutes=11)
    app.state.admin_pages.events.alerts.turn(time.time() + 3600)
    (over,) = _out(app, box)
    assert "Over: The source nas does not answer" in over.text and "disk" not in over.text


def test_the_rest_waits_for_the_summary_which_says_all_that_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, box, _ = _mailed(tmp_path)
    # In half a day, whatever the hour is: just before its usual one, it would leave with the e-mail
    then = datetime.now(UTC) + timedelta(hours=12)
    app.state.notices.store.set_digest(_boss(app), Digest("day", then.hour * 60 + then.minute), time.time())
    restart = Seen("restart", "wait", "The settings file changed but was not applied", "/admin/config")
    _find(app, monkeypatch, DISK, restart, minutes=11)
    (now,) = _out(app, box)
    assert "The disk is nearly full" in now.text and "settings file" not in now.text
    app.state.notices.turn(time.time() + 2 * 86400)
    (summary,) = _leave(app, box)
    assert "settings file" in summary.text and "The disk is nearly full" in summary.text


def test_the_link_stops_the_e_mails_even_without_the_pages_of_accounts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, box, boss = _mailed(tmp_path)
    _find(app, monkeypatch, DISK)
    (mail,) = _out(app, box)
    found = re.search(r"/account/unsubscribe/[\w-]+", mail.text)
    assert found
    app.state.runtime.config.account_pages = _off(app)
    page = _browser(app).get(found.group())
    assert page.status_code == 200 and "boss" in page.text
    assert _browser(app).post(found.group()).status_code == 200
    assert not any(on for (_, where), on in app.state.notices.choices(_boss(app)).items() if where in (MAIL, DIGEST))
    assert _browser(app).get("/account/login").status_code == 404
    assert "boss@example.org" in boss.get("/admin/me").text  # the address stays, for whoever wants them back


def _off(app: Any) -> Any:
    return dataclasses.replace(app.state.runtime.config.account_pages, enabled=False)


def test_an_address_is_erased_by_its_operator_and_with_them(tmp_path: Path) -> None:
    app, box, boss = _mailed(tmp_path)
    mail: Mail = app.state.mail
    done = _post(boss, "/admin/me/email/remove", "/admin/me")
    assert done.headers["location"] == "/admin/me?m=email_removed"
    assert mail.mailbox(person_of_operator(_boss(app))) is None and len(_leave(app, box)) == 1  # it is told there
    _colleague(app, "eve", "admin", PASSWORD)
    eve = Reader(OPERATOR, "eve", app.state.accounts.user("eve").created)
    mail.store.tie(person_of_operator(eve), "eve@example.org", "en", time.time())
    app.state.people.give(app.state.accounts.user("eve"), ())  # she no longer runs the bridge
    events = app.state.admin_pages.events
    events._swept = 0.0
    events.tidy()
    assert person_of_operator(eve) not in mail.store.operators()


# -- the share of the day, and when it is the e-mail that fails --------------------------------------------------------


def _fill(app: Any, count: int) -> None:
    """That many messages people chose left today."""
    mail: Mail = app.state.mail
    with mail.store._write() as db:
        for _ in range(count):
            db.execute(
                "INSERT INTO letters (id, kind, name, created, state, made, next_at, until, last_at, way) "
                "VALUES (hex(randomblob(8)),?,?,?,?,?,0,0,?,'smtp')",
                (NOTICE, "zoe", "x", SENT, time.time(), time.time()),
            )


def test_a_part_of_the_day_is_kept_for_what_goes_wrong(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, _ = _on(tmp_path, _plan(chosen_a_day=40))
    mail: Mail = app.state.mail
    assert mail.share == 40  # nobody to keep it for
    (tmp_path / "with").mkdir()
    app, box, _ = _mailed(tmp_path / "with", chosen_a_day=40)
    mail = app.state.mail
    assert mail.share == 40 - ALERTS_KEPT
    _fill(app, mail.share)
    assert mail.share_used and not mail.alerts_wait
    _find(app, monkeypatch, DISK)
    assert len(_out(app, box)) == 1
    _fill(app, ALERTS_KEPT)
    assert mail.alerts_wait  # the whole day is used: nothing goes past what the service allows


def test_a_day_of_alerts_has_an_end(tmp_path: Path) -> None:
    app, box, _ = _mailed(tmp_path)
    who = person_of_operator(_boss(app))
    done = [app.state.mail.tell_chosen(who, ALERT, [(str(n), "")], "/admin") for n in range(A_DAY + 5)]
    assert done == [True] * A_DAY + [False] * 5 and len(_leave(app, box)) <= A_DAY


def _refuse(app: Any, box: Box) -> None:
    app.state.mail.trouble = "refused"


def _spend(app: Any, box: Box) -> None:
    _fill(app, app.state.mail.plan.chosen_a_day)


@pytest.mark.parametrize("breaks", [_refuse, _spend])
def test_when_e_mail_is_what_fails_the_devices_say_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, breaks: Callable[[Any, Box], None]
) -> None:
    app, box, _ = _mailed(tmp_path, chosen_a_day=40)
    channel = _Channel()
    app.state.notices.register(channel)
    _find(app, monkeypatch, DISK)
    app.state.notices.turn(time.time() + 3600)
    assert channel.sent == []  # chosen by e-mail, which works
    breaks(app, box)
    _find(app, monkeypatch, DISK, NAS, minutes=11)
    app.state.notices.turn(time.time() + 3600)
    assert [subject for _, subject, _ in channel.sent] == ["source_down"]


def test_an_e_mail_never_says_that_the_e_mails_do_not_leave(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, box, _ = _mailed(tmp_path)
    app.state.notices.set(_boss(app), "trouble", MAIL, True)
    _find(app, monkeypatch, STUCK, minutes=11)
    assert _out(app, box) == []
    assert [x.subject for x in app.state.notices.store.lines(_boss(app))] == ["trouble"]  # the page says it


@pytest.mark.parametrize("lang", ["en", "fr", "ja", "pt-BR"])
def test_an_alert_is_written_in_the_language_of_the_address(tmp_path: Path, lang: str) -> None:
    app, box, _ = _mailed(tmp_path)
    who = person_of_operator(_boss(app))
    app.state.mail.store.tie(who, "boss@example.org", lang, time.time())
    assert app.state.mail.tell_chosen(who, ALERT, [("x", "y"), ("z", "")], "/admin")
    (mail,) = _leave(app, box)
    assert ("needs attention" in mail.subject) == (lang == "en") and "Test shelf" in mail.subject


# -- the age limit -----------------------------------------------------------------------------------------------------


def test_the_strictest_age_limit_of_a_person_holds_for_their_notifications(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    who, accounts = _person(app), app.state.accounts
    app.state.notices.set(who, "games", APP, True)
    _pair(app, "lea", "Kids Switch", ("library",))
    device = next(d for d in accounts.devices("lea"))
    events = app.state.admin_pages.events
    asked: list[RatingCap | None] = []

    def limit(user: User) -> Hidden:
        asked.append(cap := accounts.strictest_cap(user))
        return Hidden(cap is not None)

    events.limit = limit
    app.state.runtime.cycle(batch=50)
    app.state.runtime.came = {"0100ABCD00020000": True}
    events.games()
    assert asked == [None] and len(app.state.notices.store.lines(who)) == 1
    accounts.update_device(device.id, rating_cap=RatingCap(age=7))
    app.state.runtime.came = {"0100ABCD00020000": True}
    events.games()
    assert asked[-1] == RatingCap(age=7) and len(app.state.notices.store.lines(who)) == 1
    assert events.game(accounts.user("lea"), "0100ABCD00020000") is None
