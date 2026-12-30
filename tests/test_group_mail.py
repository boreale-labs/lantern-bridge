# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A message of the operators to many, by e-mail too: who gets it, how fast, and that nobody gets it twice. Nothing
leaves this machine: every message ends in `Box`, or in the mail server of the tests."""

from __future__ import annotations

import base64
import dataclasses
import logging
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lantern_bridge import admin, outbox
from lantern_bridge import mail as mails
from lantern_bridge.admin.i18n import CATALOGS
from lantern_bridge.group_mail import content_of
from lantern_bridge.mail import person_of, ways
from lantern_bridge.mail.store import COMPLAINT, FILE, MESSAGE, REFUSED, SENT, WAITING
from lantern_bridge.notices import DIGEST, MAIL, Digest, Quiet
from lantern_bridge.outbox import OutboxError
from mail_catcher import catching
from test_account_pages import HERE, _browser, _operator, _signed
from test_admin import _csrf
from test_composer import _png
from test_mail import _smtp
from test_mail_pages import Box, _leave, _on
from test_messages import _events, _until
from test_notices import LATER, _person
from test_outbox import _at, _pass, _typed
from test_sendings import _go_on, _later, _says, _words
from test_sendings import _pass as _cycle
from test_targeting import WHERE, _drawn, _form, _people

NEW, SENT_PAGE, STOP = "/admin/messages/new", "/admin/messages/sent", "/admin/messages/sent/mail/stop"
HELLO = {"title": "Good evening", "body": "The server **moves** tonight.", "mail": "1"}


def _crowd(app: Any, *names: str, choice: str = MAIL) -> None:
    """Accounts that chose to get the messages of the server by e-mail, each at an address it confirmed."""
    held = {u.name for u in app.state.accounts.users()}
    for name in names:
        if name not in held:
            app.state.accounts.create_user(name, ["library", "messages"])
        app.state.mail.store.tie(person_of(app.state.accounts.user(name)), f"{name}@example.org", "en", time.time())
        app.state.notices.set(_person(app, name), "message", choice, True)


def _plan(app: Any, **changes: Any) -> None:
    app.state.mail.plan = dataclasses.replace(app.state.mail.plan, **changes)


def _write(boss: TestClient, **fields: str) -> str:
    """Sends a message to everyone, and gives its id."""
    form = _typed(boss.get(NEW).text, **{**HELLO, **fields})
    done = boss.post(NEW, data=form)
    assert done.status_code == 303, _words(done.text)
    return form["client_id"]


def _far(app: Any, ident: str) -> tuple[int, int, int, int]:
    one = app.state.runtime.group_mail.progress([ident])[ident]
    return one.sent, one.waiting, one.failed, one.out


def _to(letters: list[ways.Mail]) -> list[str]:
    return [m.to.split("@")[0] for m in letters]


# -- who gets it ---------------------------------------------------------------------------------------------------


def test_it_goes_with_its_text_to_those_who_chose_so_and_to_no_other(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    _crowd(app, "lea", "tom", "ada")
    _crowd(app, "sam", choice=DIGEST)
    app.state.accounts.create_user("noa", ["library", "messages"])  # chose nothing
    _crowd(app, "eve", "max")
    for name, why in (("eve", REFUSED), ("max", COMPLAINT)):
        with app.state.mail.store._write() as db:
            who = person_of(app.state.accounts.user(name))
            app.state.mail.store._halt(db, (who.name, who.created), why, time.time() + 1, time.time() + 1)
    app.state.accounts.update_user("ada", state="frozen")

    page = _words(boss.get(NEW).text)
    assert "2 people of" in page and "All of it leaves today." in page
    assert "Told in their summary, without the text: 1." in page
    assert "their address takes no more mail: 2." in page
    assert not any(name in page.split("By e-mail too")[1].split("Counted now")[0] for name in ("tom", "eve", "sam"))

    ident = _write(boss)
    got = _leave(app, box)
    assert sorted(_to(got)) == ["lea", "tom"]
    one = got[0]
    assert one.subject == "Good evening" and "The server moves tonight." in " ".join(one.text.split())
    assert "<strong" in one.html and "https://" in one.stop and "/account/messages" in one.text
    assert _far(app, ident) == (2, 0, 0, 0)
    (event, *_) = _events(app, "message_sent")
    assert event[1] == "to everyone, by e-mail: 2"


def test_nobody_is_told_twice_and_the_summary_still_counts_it(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    _crowd(app, "lea")
    _crowd(app, "sam", choice=DIGEST)
    app.state.notices.store.set_digest(_person(app, "sam"), Digest("day", 0), time.time())
    _write(boss)
    _write(boss, title="Without", mail="")
    people = [_person(app, name) for name in ("lea", "sam")]  # both messages are told of beside the request
    _until(lambda: all(sum(x.count for x in app.state.notices.store.lines(who)) == 2 for who in people))
    app.state.notices.turn(LATER)
    got = _leave(app, box)
    told = sorted((m.to.split("@")[0], m.subject) for m in got)
    assert [t for t in told if t[1] == "Good evening"] == [("lea", "Good evening")]
    (word,) = [m for m in got if m.to.startswith("lea") and m.subject != "Good evening"]
    assert "tonight" not in word.text  # the other message, which has no e-mail of its own
    assert any(t[0] == "sam" for t in told) and all("moves" not in m.text for m in got if m.to.startswith("sam"))


def test_without_the_box_or_without_e_mail_nothing_changes(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    _crowd(app, "lea")
    _write(boss, mail="")
    form = _typed(boss.get(NEW).text, **HELLO, to="one", user="lea")  # one person: the box is not for them
    assert boss.post(NEW, data=form).status_code == 303
    assert _leave(app, box) == [] and app.state.mail.mailings.every() == {}
    (tmp_path / "off").mkdir()
    app, _ = _on(tmp_path / "off", None)
    boss = _operator(app)
    assert 'id="by-mail"' not in boss.get(NEW).text
    _write(boss)
    assert [e[1] for e in _events(app, "message_sent")] == ["to everyone"]


def test_a_quiet_message_cannot_go_by_e_mail(tmp_path: Path) -> None:
    app, _ = _on(tmp_path)
    boss = _operator(app)
    form = _typed(boss.get(NEW).text, **HELLO, level="quiet")
    refused = boss.post(NEW, data=form)
    assert refused.status_code == 400 and "choose another priority" in refused.text
    assert 'data-field="mail"' in boss.post("/admin/messages/preview", data=form).text
    assert 'data-field="mail"' not in boss.post("/admin/messages/preview", data=form | {"to": "one"}).text
    assert app.state.runtime.messages.every() == []


# -- how fast ------------------------------------------------------------------------------------------------------


def test_it_leaves_within_the_share_of_the_day_after_what_concerns_security(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    names = [f"p{n}" for n in range(7)]
    _crowd(app, *names)
    _plan(app, chosen_a_day=3)
    page = _words(boss.get(NEW).text)
    assert "7 people of" in page and "It takes 3 days: 3 today, then 3 a day at most." in page
    assert "It is over before everyone has the e-mail" in _words(
        boss.post("/admin/messages/preview", data=_typed(boss.get(NEW).text, **HELLO, days="1", mail_days="3")).text
    )
    ident = _write(boss)
    assert app.state.mail.tell_account(app.state.accounts.user("p5"), "password")
    first = _leave(app, box)
    assert _to(first)[0] == "p5" and first[0].subject != "Good evening"
    assert len(first) == 4 and _far(app, ident) == (3, 4, 0, 0)
    page = _words(boss.get(SENT_PAGE).text)
    assert "3 of 7 sent" in page and "Still to leave: 4" in page

    now = time.time
    seen = _to(first[1:])
    for day in (1, 2, 3):
        monkeypatch.setattr(time, "time", lambda day=day: now() + day * 86400)
        seen += _to(_leave(app, box))
    assert sorted(seen) == names and _far(app, ident) == (7, 0, 0, 0)
    assert app.state.mail.mailings.live() == [ident]
    app.state.runtime.group_mail.settle(set())
    assert app.state.mail.mailings.live() == []


def test_the_days_count_what_waits_already(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    _crowd(app, *(f"p{n}" for n in range(5)))
    _plan(app, chosen_a_day=2)
    group = app.state.runtime.group_mail
    assert dataclasses.astuple(group.spread(5)) == (2, 2, 3)
    first = _write(boss)
    assert dataclasses.astuple(group.spread(5)) == (2, 0, 5)  # five wait before them
    assert group.days(app.state.runtime.group_mail.progress([first])[first]) == 3
    _leave(app, box)
    assert dataclasses.astuple(group.spread(1)) == (2, 0, 3)
    _plan(app, chosen_a_day=0)
    assert dataclasses.astuple(group.spread(400)) == (0, 400, 1)


def test_a_thousand_accounts_take_no_time(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    boss, accounts, now = _operator(app), app.state.accounts, time.time()
    for n in range(1200):
        accounts.create_user(f"p{n:04}", ["library", "messages"])
    people = [person_of(u) for u in accounts.users()]
    with app.state.mail.store._write() as db:
        db.executemany(
            "INSERT INTO people VALUES (?, ?, ?, ?, ?)",
            [(p.name, p.created, f"{p.name}@example.org", "en", now) for p in people],
        )
    with app.state.notices.store._write() as db:
        db.executemany(
            "INSERT OR REPLACE INTO choices (kind, name, created, subject, channel) VALUES (?, ?, ?, ?, ?)",
            [("account", p.name, p.created, "message", MAIL) for p in people],
        )
    group, least = app.state.runtime.group_mail, 9.0
    for _ in range(3):
        start = time.perf_counter()
        found = group.audience()
        least = min(least, time.perf_counter() - start)
    assert found.count > 1200 and least < 0.5
    _plan(app, chosen_a_day=0)
    ident = _write(boss)
    start = time.process_time()  # the work of the bridge, not the disk of the machine
    for _ in range(40):
        app.state.mail.turn()
    assert len(box.got) >= 20 and time.process_time() - start < 10
    assert len(set(_to(box.got))) == len(box.got)
    waiting = app.state.mail.store._read("SELECT count(*) FROM letters WHERE state = ?", (WAITING,))[0][0]
    assert waiting <= 1, "a letter is made when it can leave"
    assert _far(app, ident)[0] == len(box.got)


# -- at each one's turn ----------------------------------------------------------------------------------------------


def test_a_choice_counts_when_the_turn_comes(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    _crowd(app, "ann", "bob", "cid", "dan", "eli")
    ident = _write(boss)
    app.state.notices.set(_person(app, "ann"), "message", MAIL, False)
    app.state.mail.store.untie(person_of(app.state.accounts.user("bob")))
    app.state.accounts.delete_user("cid")
    app.state.accounts.update_user("dan", state="frozen")
    assert _to([m for m in _leave(app, box) if m.subject == "Good evening"]) == ["eli"]
    sent, waiting, failed, out = _far(app, ident)
    assert (sent, waiting, failed) == (1, 0, 0) and out >= 2


def test_the_link_of_an_e_mail_stops_the_next_ones(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    _crowd(app, "lea")
    _write(boss)
    (one,) = _leave(app, box)
    assert _browser(app).post(one.stop.removeprefix(HERE)).status_code < 400
    _write(boss, title="Again")
    assert _leave(app, box) == []


def test_quiet_hours_are_waited_for(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    _crowd(app, "lea", "tom")
    now = datetime.now(UTC)
    minute = now.hour * 60 + now.minute
    app.state.notices.store.set_quiet(_person(app), Quiet((minute - 60) % 1440, (minute + 60) % 1440, "UTC"))
    ident = _write(boss)
    assert _to(_leave(app, box)) == ["tom"] and _far(app, ident) == (1, 1, 0, 0)
    then = time.time() + 2 * 3600
    monkeypatch.setattr(time, "time", lambda: then)
    assert _to(_leave(app, box)) == ["lea"]


def test_a_message_that_is_over_or_erased_is_not_sent_any_more(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    _crowd(app, "lea", "tom")
    ident = _write(boss)
    app.state.runtime.messages.tidy(-1)
    assert app.state.runtime.messages.every() == []
    assert _leave(app, box) == [] and _far(app, ident) == (0, 0, 0, 2)


# -- stopped, cut, sent again ----------------------------------------------------------------------------------------


def test_an_operator_stops_it_and_the_rest_never_leaves(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    _crowd(app, "ann", "bob", "cid", "dan")
    ident = _write(boss)
    while len(box.got) < 1:
        app.state.mail.turn()
    page = boss.get(SENT_PAGE).text
    assert "E-mails on their way" in page and "1 of 4 sent" in page and f'value="{ident}"' in page
    done = boss.post(STOP, data={"csrf": _csrf(page), "id": ident})
    assert done.headers["location"].endswith("m=mailing_stopped")
    assert _leave(app, box) == [] and _far(app, ident) == (1, 0, 0, 3)
    assert _events(app, "mailing_stopped") == [("", "by e-mail: 1 of 4", "boss")]
    page = _words(boss.get(SENT_PAGE).text)
    assert "On their way" not in page and "An administrator stopped these e-mails." in page and "Left out: 3" in page
    boss.post(STOP, data={"csrf": _csrf(boss.get(SENT_PAGE).text), "id": ident})
    assert len(_events(app, "mailing_stopped")) == 1  # twice says it once
    assert b"moves" not in (tmp_path / "state" / FILE).read_bytes()


def test_one_that_could_not_leave_is_taken_back_when_it_is_stopped(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    _crowd(app, "lea")
    ident = _write(boss)
    group = app.state.runtime.group_mail
    asked: list[Any] = []

    class Slow(Box):
        def send(self, mail: ways.Mail) -> ways.Answer:
            asked.append(group.stop(ident))  # while it is on its way
            return ways.Answer(ways.AGAIN, "later")

    app.state.mail._again()
    app.state.mail._make = lambda *_: Slow()
    while not asked:
        app.state.mail.turn()
    assert asked[0] is not None
    app.state.mail._again()
    app.state.mail._make = lambda *_: box
    assert _leave(app, box) == [] and _far(app, ident)[0] == 0 and _far(app, ident)[1] == 0


def test_a_cut_in_the_middle_sends_nothing_twice(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    names = ["ann", "bob", "cid", "dan"]
    _crowd(app, *names)
    ident = _write(boss)
    while len(box.got) < 2:
        app.state.mail.turn()
    before = _to(box.got)
    app.state.mail.close()
    again = mails.Mail(tmp_path / "state", pace=0.0, way=lambda *_: box)  # the bridge starts again
    again.configure(app.state.mail.plan, "Test shelf", app.state.accounts)
    again.still = app.state.runtime.group_mail.still
    for _ in range(12):
        again.turn()
    assert sorted(_to(box.got)) == names and _to(box.got)[:2] == before
    # the outbox may hand the same message over again: whoever has it, or had it coming, gets no other
    assert again.mailings.address(ident, [person_of(app.state.accounts.user(n)) for n in names], time.time()) == 0
    again.close()


def test_the_same_form_twice_is_one_sending(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    _crowd(app, "lea", "tom")
    form = _typed(boss.get(NEW).text, **HELLO)
    assert boss.post(NEW, data=form).status_code == boss.post(NEW, data=form).status_code == 303
    assert sorted(_to(_leave(app, box))) == ["lea", "tom"]
    boss.post(NEW, data=form)
    assert _leave(app, box) == []


def test_a_message_that_could_not_be_written_sends_no_e_mail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    _crowd(app, "lea")

    def fails(*_: Any, **__: Any) -> None:
        raise OutboxError("It cannot be written.")

    form = _typed(boss.get(NEW).text, **HELLO)
    monkeypatch.setattr(app.state.admin_pages.lantern, "write_message", fails)
    assert boss.post(NEW, data=form).status_code == 400
    assert app.state.mail.mailings.every() == {} and _leave(app, box) == []


def test_a_full_disk_lets_the_message_go_without_its_e_mails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    _crowd(app, "lea")

    def full(*_: Any, **__: Any) -> None:
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(app.state.mail.mailings, "open", full)
    with caplog.at_level(logging.ERROR, "lantern_bridge.mail"):
        _write(boss)
    assert len(app.state.runtime.messages.every()) == 1 and _leave(app, box) == []
    assert "cannot go by e-mail" in caplog.text and "moves" not in caplog.text


# -- planned, and to chosen consoles -----------------------------------------------------------------------------------


def test_one_planned_counts_those_of_the_day_it_leaves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbox, "HOLD", 10.0)
    app, box = _on(tmp_path)
    boss = _operator(app)
    _crowd(app, "lea")
    form = _typed(boss.get(NEW).text, **HELLO, leaves="later", at=_at(5), when="2030-01-01T00:00")
    assert boss.post(NEW, data=form).status_code == 303
    assert "By e-mail too" in boss.get(f"/admin/messages/outbox/{form['client_id']}").text
    assert _leave(app, box) == []
    _crowd(app, "tom")
    _pass(app, 5 * 3600 + 5)
    assert sorted(_to(_leave(app, box))) == ["lea", "tom"]


def test_chosen_consoles_then_those_that_come_later(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    people = _people(app, lea="22.1.0", tom="23.0.1", mia="23.0.1")
    boss = _operator(app)
    _crowd(app, "lea", "tom", "mia")
    assert "1 person of 1" in _words(_drawn(boss))
    done = _go_on(boss, mail="1")
    assert done.status_code == 303, _words(done.text)
    assert _to(_leave(app, box)) == ["lea"]
    app.state.runtime.group_mail.settle({s.id for s in app.state.runtime.messages.sendings.going_on()})
    assert len(app.state.mail.mailings.live()) == 1, "it may still reach others"
    _later(app)
    _says(people["tom"], "22.1.0")
    _cycle(app)
    assert _to(_leave(app, box)) == ["tom"]
    _cycle(app)
    assert _leave(app, box) == []
    page = boss.get(SENT_PAGE).text
    (one,) = app.state.runtime.messages.sendings.going_on()
    boss.post(f"{SENT_PAGE}/stop", data={"csrf": _csrf(page), "id": one.id})
    _cycle(app)
    assert app.state.mail.mailings.live() == []


def test_chosen_consoles_once(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    _people(app, lea="22.1.0", tom="23.0.1")
    boss = _operator(app)
    _crowd(app, "lea", "tom")
    assert boss.post(WHERE, data=_form(_drawn(boss), mail="1")).status_code == 303
    assert _to(_leave(app, box)) == ["lea"]
    assert _events(app, "message_sent")[0][1] == "to consoles chosen by telemetry, accounts: 1, by e-mail: 1"
    page = _words(boss.get("/admin/activity").text)
    assert "to the consoles you chose" in page and "by e-mail: 1" in page


# -- what the e-mail looks like --------------------------------------------------------------------------------------


def test_the_operator_sees_the_e_mail_before_it_goes(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    form = _typed(boss.get(NEW).text, **HELLO, image_data=base64.b64encode(_png()).decode(), author="<b>Boss</b>")
    shown = boss.post("/admin/messages/mail", data=form)
    assert shown.status_code == 200 and "Good evening" in shown.text and "tonight" in shown.text
    policy = shown.headers["content-security-policy"]
    assert "default-src 'none'" in policy and "sandbox" in policy and "script" not in policy
    assert "cid:" not in shown.text and "data:image/" in shown.text and "<b>Boss" not in shown.text
    assert _leave(app, box) == [] and app.state.mail.mailings.every() == {}
    stranger = _browser(app, "http://bridge.lan", "192.168.1.9").post("/admin/messages/mail", data=form)
    assert stranger.status_code in (303, 401, 403)


def test_a_message_becomes_an_e_mail(tmp_path: Path) -> None:
    said = content_of({"body": "One\n\nTwo", "author": "Boss"}, None)
    assert [b["runs"][0]["text"] for b in said["blocks"]] == ["One", "Two"]
    assert said["heading"] == "" and said["signed"] == "Boss" and said["picture"] == ""
    long = content_of({"rich": [{"kind": "heading", "runs": [{"text": "x" * 300}]}]}, b"image")
    assert len(long["heading"]) == 120 and base64.b64decode(long["picture"]) == b"image"


def test_it_reaches_a_real_mail_server_with_its_image(tmp_path: Path) -> None:
    app, _ = _on(tmp_path)
    boss = _operator(app)
    _crowd(app, "lea")
    _write(boss, body="A list\n\n- one\n- two", image_data=base64.b64encode(_png()).decode())
    mail = app.state.mail
    with catching() as server:
        mail._again()
        mail._make = mails._way
        mail.plan = _smtp(server.port)
        for _ in range(3):
            mail.turn()
        (one,) = server.messages
        text, page = one.get_body(("plain",)), one.get_body(("html",))
        assert text is not None and "- one" in text.get_content()
        assert page is not None and 'src="cid:picture"' in page.get_content()
        assert "<picture>" in {part["Content-ID"] for part in one.walk()}
        assert one["List-Unsubscribe"]


# -- what is kept ----------------------------------------------------------------------------------------------------


def test_the_file_never_holds_the_text_and_a_deleted_account_leaves_no_line(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    _crowd(app, "leo", "tom")
    _plan(app, chosen_a_day=1)
    _write(boss)
    store = app.state.mail.store
    assert b"moves tonight" not in (tmp_path / "state" / FILE).read_bytes()
    _leave(app, box)
    page = _signed(app, "tom")
    assert page.get("/account/export").status_code == 200
    app.state.accounts.delete_user("tom")
    app.state.mail.farewell(app.state.accounts.user("leo"))
    assert store._read("SELECT count(*) FROM mailing_to WHERE name = 'leo'")[0][0] == 0


def test_a_letter_of_a_message_counts_as_chosen(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    _crowd(app, "lea")
    _write(boss)
    _leave(app, box)
    rows = app.state.mail.store._read("SELECT kind, state FROM letters WHERE kind = ?", (MESSAGE,))
    assert rows == [(MESSAGE, SENT)] and app.state.mail.store.chosen_since(0) == 1
    assert "Message to several people" in boss.get("/admin/config/mail").text


def test_what_is_said_outside_the_templates_is_translated() -> None:
    for text in (
        admin._TOO_QUIET,
        "It is over before everyone has the e-mail",
        "Show it for longer: once it is over, nobody else gets the e-mail.",
        admin._DONE["mailing_stopped"],
        admin.words.EVENTS["mailing_stopped"],
        "by e-mail: {count}",
        "{n} of {total} sent",
    ):
        assert all(text in CATALOGS[lang] for lang in ("fr", "ja", "ru")), text
