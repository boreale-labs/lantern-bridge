# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the administrators write before it leaves: the drafts, the seconds to cancel, the time chosen, the templates."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from lantern_bridge import outbox
from lantern_bridge.admin import attention, i18n, outgoing
from lantern_bridge.admin.permissions import may
from lantern_bridge.composer import ComposeError
from lantern_bridge.delivery import NOBODY
from lantern_bridge.message_templates import BUILT_IN, PLACE, Templates
from lantern_bridge.outbox import FILE, GRACE, Item, Outbox, OutboxError, Postman
from test_account_pages import _bridge, _operator
from test_admin import _csrf
from test_composer import _first
from test_messages import _console
from test_targeting import ALL, ASKED, WHERE, _drawn, _firmware, _form, _got, _people
from test_telemetry import _send

NEW, OUTBOX, DRAFT = "/admin/messages/new", "/admin/messages/outbox", "/admin/messages/draft"
ID = "0123456789abcdef"
TEXT = {"body": "Hello", "to": "everyone"}


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


def _box(tmp_path: Path, clock: Clock | None = None) -> Outbox:
    return Outbox(tmp_path / FILE, clock or Clock())


# -- the file -----------------------------------------------------------------------------------


def test_a_draft_is_kept_with_its_image_and_nothing_the_page_alone_needs(tmp_path: Path) -> None:
    box = _box(tmp_path)
    fields = {**TEXT, "action1": "answer", "action1_answer2": "No", "csrf": "x", "try_on": "lea", "title": ""}
    assert box.save(ID, "boss", fields, b"image", 0) == 1
    (kept,) = box.drafts("boss")
    assert dict(kept.fields) == {**TEXT, "action1": "answer", "action1_answer2": "No"}
    assert box.image(ID) == b"image" and box.drafts("ann") == [] and box.waiting() == []
    if os.name == "posix":
        assert (tmp_path / FILE).stat().st_mode & 0o777 == 0o600
    box.close()
    assert _box(tmp_path).drafts("boss")[0].fields["body"] == "Hello"


def test_a_draft_open_in_two_windows_is_never_written_over_by_the_older_one(tmp_path: Path) -> None:
    box = _box(tmp_path)
    assert box.save(ID, "boss", TEXT, None, 0) == 1 and box.save(ID, "boss", TEXT, None, 1) == 2
    with pytest.raises(OutboxError, match="another window"):
        box.save(ID, "boss", {**TEXT, "body": "Older"}, None, 1)
    with pytest.raises(OutboxError, match="somebody else"):
        box.save(ID, "ann", TEXT, None, 2)
    box.erase(ID, "boss")
    with pytest.raises(OutboxError, match="sent or erased"):
        box.save(ID, "boss", TEXT, None, 2)
    with pytest.raises(OutboxError, match="out of date"):
        box.save("short", "boss", TEXT, None, 0)


def test_a_page_goes_over_its_own_saves_whose_answer_it_never_had(tmp_path: Path) -> None:
    box = _box(tmp_path)
    assert box.save(ID, "boss", TEXT, None, 0, ("one", 1)) == 1
    assert box.save(ID, "boss", {**TEXT, "body": "Last"}, None, 0, ("one", 3)) == 2  # it left with this one
    assert box.save(ID, "boss", {**TEXT, "body": "Last"}, None, 0, ("one", 3)) == 2
    with pytest.raises(OutboxError, match="another window"):
        box.save(ID, "boss", TEXT, None, 0, ("one", 2))  # on its way since before
    with pytest.raises(OutboxError, match="another window"):
        box.save(ID, "boss", TEXT, None, 0, ("two", 9))
    assert box.drafts("boss")[0].fields["body"] == "Last"
    assert box.save(ID, "boss", TEXT, None, 2, ("two", 1)) == 3
    with pytest.raises(OutboxError, match="another window"):
        box.save(ID, "boss", TEXT, None, 2, ("one", 4))
    box.leave(ID, box.now() + 60)
    box.stop(ID, "boss")
    with pytest.raises(OutboxError, match="another window"):
        box.save(ID, "boss", TEXT, None, 3, ("two", 2))  # what was sent from elsewhere is not this page's any more


def test_there_is_a_most_to_the_drafts_of_one_operator(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbox, "MOST", 2)
    box = _box(tmp_path)
    for n in range(2):
        box.save(f"{ID}{n}", "boss", TEXT, None, 0)
    with pytest.raises(OutboxError, match="too many drafts"):
        box.save(f"{ID}9", "boss", TEXT, None, 0)
    assert box.save(f"{ID}1", "boss", TEXT, None, 1) == 2 and box.save(f"{ID}9", "ann", TEXT, None, 0) == 1


def test_a_file_of_a_newer_version_is_left_alone(tmp_path: Path) -> None:
    with sqlite3.connect(tmp_path / FILE) as db:
        db.execute("CREATE TABLE later (x)")
        db.execute("PRAGMA user_version = 2")
    before = (tmp_path / FILE).read_bytes()
    box = _box(tmp_path)
    assert not box.usable and box.drafts("boss") == box.waiting() == box.missed() == [] and box.get(ID) is None
    with pytest.raises(OutboxError):
        box.save(ID, "boss", TEXT, None, 0)
    box.forget("lea")
    box.prune(1)
    assert (tmp_path / FILE).read_bytes() == before


def test_a_field_a_later_version_added_stays_until_the_draft_is_changed(tmp_path: Path) -> None:
    box = _box(tmp_path)
    box.save(ID, "boss", TEXT, None, 0)
    with sqlite3.connect(tmp_path / FILE) as db:
        db.execute("UPDATE outbox SET fields = ?", (json.dumps({**TEXT, "tomorrow": "x"}),))
    assert box.drafts("boss")[0].fields["body"] == "Hello"
    box.leave(ID, 1.0)
    box.stop(ID, "boss")
    assert box.drafts("boss")[0].fields["tomorrow"] == "x"


def test_what_is_old_goes_and_what_waits_stays(tmp_path: Path) -> None:
    clock = Clock()
    box = _box(tmp_path, clock)
    for n in range(3):
        box.save(f"{ID}{n}", "boss", TEXT, None, 0)
    box.leave(f"{ID}1", clock.now + 60 * 86400)
    box.leave(f"{ID}2", clock.now)
    box.miss(f"{ID}2", "why")
    clock.now += 31 * 86400
    box.prune(30)
    assert box.drafts("boss") == box.missed() == [] and [i.id for i in box.waiting()] == [f"{ID}1"]


def test_an_account_and_an_operator_take_what_was_theirs_along(tmp_path: Path) -> None:
    box = _box(tmp_path)
    box.save(f"{ID}1", "boss", {"body": "x", "to": "one", "user": "lea"}, None, 0)
    box.save(f"{ID}2", "ann", TEXT, None, 0)
    box.save(f"{ID}3", "ann", TEXT, None, 0)
    box.leave(f"{ID}3", 2e9)
    box.forget("lea")
    assert box.drafts("boss") == []
    box.forget_operator("ann")
    assert box.drafts("ann") == [] and len(box.waiting()) == 1, "what they sent still leaves"


# -- the postman -----------------------------------------------------------------------------------


class Round:
    """A postman with a clock of its own, and people who received what it delivers."""

    def __init__(self, tmp_path: Path) -> None:
        self.clock = Clock()
        self.box = _box(tmp_path, self.clock)
        self.sent: list[tuple[str, float]] = []
        self.got: set[str] = set()
        self.told: list[tuple[str, str]] = []
        self.wrong: Exception | None = None
        self.postman = Postman(self.box, self.deliver, lambda i: i.id in self.got, self.tell)

    def deliver(self, item: Item, since: float) -> str:
        if self.wrong is not None:
            raise self.wrong
        self.sent.append((item.id, since))
        self.got.add(item.id)
        return "to everyone"

    def tell(self, kind: str, _account: str, detail: str, _who: str) -> None:
        self.told.append((kind, detail))

    def plan(self, seconds: float) -> None:
        self.box.save(ID, "boss", TEXT, None)
        self.box.leave(ID, self.clock.now + seconds)

    def after(self, seconds: float) -> None:
        self.clock.now += seconds
        self.postman.send_due()


@pytest.fixture
def mail(tmp_path: Path) -> Round:
    return Round(tmp_path)


def test_it_leaves_at_its_time_and_once(mail: Round) -> None:
    mail.plan(60)
    mail.after(59)
    assert mail.sent == []
    mail.after(1)
    mail.after(100)
    assert [i for i, _ in mail.sent] == [ID] and mail.told == [("message_sent", "to everyone")]
    assert mail.box.get(ID) is None


def test_it_is_stopped_or_it_leaves_and_never_both(mail: Round) -> None:
    mail.plan(1)
    assert mail.box.stop(ID, "ann")
    mail.after(5)
    assert mail.sent == [] and mail.box.drafts("ann")[0].fields["body"] == "Hello", "whoever stops it has the draft"
    due = mail.clock.now
    mail.box.leave(ID, due)
    assert mail.box.claim(ID, due) and not mail.box.stop(ID, "ann"), "it is leaving"
    assert not mail.box.claim(ID, due) and not mail.box.leave(ID, due + 60)


def test_one_planned_again_while_the_postman_reads_is_not_taken_at_its_old_time(mail: Round) -> None:
    mail.plan(1)
    old = mail.box.waiting()[0].leaves
    assert old is not None
    mail.box.stop(ID, "boss")
    mail.box.leave(ID, old + 3600)
    assert not mail.box.claim(ID, old)


def test_a_bridge_that_was_off_sends_what_is_a_little_late_and_asks_about_the_rest(mail: Round) -> None:
    mail.plan(0)
    mail.after(GRACE - 1)
    assert len(mail.sent) == 1
    mail.plan(0)
    mail.after(GRACE + 1)
    assert len(mail.sent) == 1 and mail.box.missed()[0].missed == Postman.OFF
    assert mail.told[-1] == ("message_missed", Postman.OFF)
    mail.after(60)
    assert len(mail.told) == 2, "it is said once"


@pytest.mark.parametrize(("late", "again"), [(30.0, True), (GRACE + 10, False)])
def test_a_cut_while_it_leaves(mail: Round, late: float, again: bool) -> None:
    mail.plan(0)
    due = mail.clock.now
    mail.box.claim(ID, due)
    mail.got.add(ID)  # some of them received it, then the machine stopped
    mail.after(late)
    assert mail.sent == ([(ID, due)] if again else []), "the rest gets the same message, when it is not too late"
    assert mail.box.get(ID) is None and mail.box.missed() == []


@pytest.mark.parametrize(
    ("error", "why"), [(OutboxError("A reason."), "A reason."), (RuntimeError("boom"), Postman.FAILED)]
)
def test_what_cannot_leave_stays_and_says_why(mail: Round, error: Exception, why: str) -> None:
    mail.wrong = error
    mail.plan(0)
    mail.after(1)
    assert mail.box.missed()[0].missed == why and mail.told == [("message_missed", why)]
    mail.wrong = None
    mail.box.leave(ID, mail.clock.now)
    mail.after(1)
    assert len(mail.sent) == 1 and mail.box.missed() == []


def test_its_thread_wakes_for_what_was_just_sent(tmp_path: Path) -> None:
    box = Outbox(tmp_path / FILE)
    sent: list[str] = []

    def deliver(item: Item, _since: float) -> str:
        sent.append(item.id)
        return ""

    postman = Postman(box, deliver, lambda _: False, lambda *_: None)
    postman.start()
    box.save(ID, "boss", TEXT, None)
    box.leave(ID, time.time() + 0.2)
    limit = time.monotonic() + 5
    while not sent and time.monotonic() < limit:
        time.sleep(0.02)
    postman.stop()
    assert sent == [ID]


# -- the time a form asks for ---------------------------------------------------------------------------


@pytest.fixture
def paris(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    if not hasattr(time, "tzset"):
        pytest.skip("the zone of the process cannot be changed here")
    monkeypatch.setenv("TZ", "Europe/Paris")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


NOW = datetime(2027, 1, 10, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"at": "2027-03-01T17:00:00Z", "when": "2027-03-01T09:00"}, datetime(2027, 3, 1, 17, 0, tzinfo=UTC)),
        ({"when": "2027-01-15T19:00"}, datetime(2027, 1, 15, 18, 0, tzinfo=UTC)),  # without the script
        ({"when": "2027-07-15T19:00"}, datetime(2027, 7, 15, 17, 0, tzinfo=UTC)),  # in summer
        ({"when": "2027-10-31T02:30"}, datetime(2027, 10, 31, 0, 30, tzinfo=UTC)),  # twice that night: the first
    ],
)
def test_the_moment_of_a_form(paris: None, fields: dict[str, str], expected: datetime) -> None:
    assert outgoing.moment({"leaves": "later", **fields}, NOW) == expected.timestamp()
    assert outgoing.moment(fields, NOW) is None, "at once"


@pytest.mark.parametrize(
    ("fields", "said"),
    [
        ({}, "Choose a day and a time."),
        ({"when": "tomorrow"}, "Choose a day and a time."),
        ({"when": "2027-01-10T12:59"}, "still to come"),
        ({"at": "2028-02-01T00:00:00Z"}, "within a year"),
        ({"when": "2027-03-28T02:30"}, "jump over"),  # the server's clocks
        ({"when": "2027-03-14T02:30", "at": "gap"}, "jump over"),  # those of the browser
    ],
)
def test_a_moment_that_cannot_be(paris: None, fields: dict[str, str], said: str) -> None:
    with pytest.raises(ComposeError, match=said) as error:
        outgoing.moment({"leaves": "later", **fields}, NOW)
    assert error.value.field == "when"


# -- the pages --------------------------------------------------------------------------------------------


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbox, "HOLD", 10.0)


def _typed(page: str, **fields: str) -> dict[str, str]:
    """The form of the editor as the script sends it."""
    out = {"csrf": _csrf(page), "to": "everyone", "level": "info", "display": "brief"}
    for name in ("client_id", "revision"):
        found = re.search(rf'name="{name}" value="([^"]*)"', page)
        assert found is not None
        out[name] = found[1]
    return out | fields


def _pass(app: Any, seconds: float) -> None:
    """The bridge `seconds` later."""
    app.state.runtime.messages.outbox.now = lambda: time.time() + seconds
    app.state.runtime.postman.send_due()
    app.state.runtime.messages.outbox.now = time.time


def _at(hours: float) -> str:
    return (datetime.now(UTC) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _kinds(app: Any) -> list[str]:
    return [e.kind for e in app.state.runtime.history.events(limit=20) if e.kind.startswith("message_")]


def test_a_message_can_be_stopped_for_a_few_seconds(tmp_path: Path, held: None) -> None:
    app = _bridge(tmp_path)
    boss, console = _operator(app), _console(app)
    form = _typed(boss.get(NEW).text, title="Good evening", body="Hello")
    for _ in range(2):  # a double press
        assert boss.post(NEW, data=form).headers["location"] == "/admin/messages/sent"
    assert len(app.state.runtime.messages.outbox.waiting()) == 1
    page = boss.get("/admin/messages/sent").text
    assert 'data-leaving="' in page and "Good evening" in page and "Cancel the sending" in page
    assert 0 < int(re.findall(r'data-for="(\d+)"', page)[0]) <= outbox.HOLD * 1000
    assert app.state.runtime.messages.every() == [] and _kinds(app) == []
    other = {**form, "body": "Something else"}
    assert "stop it before you change it" in boss.post(NEW, data=other).text

    stopped = boss.post(f"{OUTBOX}/stop", data={"csrf": form["csrf"], "id": form["client_id"]})
    draft = boss.get(stopped.headers["location"]).text
    assert "Nobody received it" in draft and 'value="Good evening"' in draft and "data-leaving" not in draft
    _pass(app, 60)
    assert app.state.runtime.messages.every() == []

    again = _typed(draft, title="Good evening", body="Hello")
    assert again["client_id"] == form["client_id"]
    boss.post(NEW, data=again)
    _pass(app, 11)
    assert _first(console)["body"].startswith("Good evening") and _kinds(app) == ["message_sent"]
    late = boss.post(f"{OUTBOX}/stop", data={"csrf": form["csrf"], "id": form["client_id"]})
    assert "Too late" in boss.get(late.headers["location"]).text
    boss.post(NEW, data=again)  # the way back of the browser, then a press
    _pass(app, 30)
    assert len({m.id for m in app.state.runtime.messages.every()}) == 1
    refused = boss.post(DRAFT, data={**again, "revision": "0"})  # what was typed last comes after it left
    assert refused.status_code == 409 and app.state.runtime.messages.outbox.drafts("boss") == []


def test_a_message_planned_leaves_to_who_has_an_account_then(tmp_path: Path, held: None) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    form = _typed(boss.get(NEW).text, body="Tonight", leaves="later", at=_at(5), when="2030-01-01T00:00", days="1")
    assert boss.post(NEW, data=form).headers["location"] == f"{OUTBOX}?m=scheduled"
    page = boss.get(OUTBOX).text
    assert "Tonight" in page and "planned" in page and "data-leaving" not in boss.get(NEW).text
    assert _kinds(app) == ["message_scheduled"]
    read = boss.get(f"{OUTBOX}/{form['client_id']}").text
    assert "Tonight" in read and "Stop it and change it" in read
    app.state.accounts.create_user("ada", ["library", "messages"])  # an account made meanwhile
    _pass(app, 5 * 3600 + 5)
    every = app.state.runtime.messages.every()
    assert "ada" in {m.user for m in every} or any(app.state.runtime.messages.view("ada"))
    left = datetime.fromisoformat(every[0].expires.replace("Z", "+00:00")) if every[0].expires else None
    assert left is not None and abs(left - datetime.now(UTC) - timedelta(hours=29)) < timedelta(minutes=1)


def test_a_planned_message_is_stopped_or_sent_at_once_by_any_administrator(tmp_path: Path, held: None) -> None:
    app = _bridge(tmp_path)
    boss, _ = _operator(app), _console(app)
    form = _typed(boss.get(NEW).text, body="Later", leaves="later", at=_at(5), to="one", user="lea")
    boss.post(NEW, data=form)
    ident = {"csrf": form["csrf"], "id": form["client_id"]}
    boss.post(f"{OUTBOX}/stop", data=ident)
    assert _kinds(app)[0] == "message_stopped"
    boss.post(NEW, data=form)
    assert boss.post(f"{OUTBOX}/send", data=ident).headers["location"] == OUTBOX
    assert "data-leaving" in boss.get(OUTBOX).text, "with the same seconds to cancel it"
    _pass(app, 11)
    assert app.state.runtime.messages.find("server", "", form["client_id"]) is not None


def test_the_person_it_was_for_is_gone(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, _ = _operator(app), _console(app)
    form = _typed(boss.get(NEW).text, body="Later", leaves="later", at=_at(5), to="one", user="lea")
    boss.post(NEW, data=form)
    app.state.admin_pages.lantern.delete_account("lea")
    assert app.state.runtime.messages.outbox.waiting() == []


def test_what_did_not_leave_is_said_where_one_looks(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    form = _typed(boss.get(NEW).text, body="Tonight at nine", leaves="later", at=_at(1))
    boss.post(NEW, data=form)
    _pass(app, 3600 + GRACE + 60)
    assert app.state.runtime.messages.every() == [] and _kinds(app)[0] == "message_missed"
    page = boss.get(OUTBOX).text
    assert "did not leave" in page and "The bridge was off when it was to leave." in page and "Send now" in page
    assert app.state.admin_pages.badges()["messages-outbox"] == {"n": 1, "level": "wait"}
    texts = [i.text for i in attention.collect(app.state.runtime, [], False)]
    assert "A message did not leave at its time" in texts
    assert "This message did not leave." in boss.get(f"{OUTBOX}/{form['client_id']}").text
    boss.post(f"{OUTBOX}/erase", data={"csrf": form["csrf"], "id": form["client_id"]})
    assert "messages-outbox" not in app.state.admin_pages.badges()


def test_a_draft_is_kept_as_one_types_and_goes_on_later(tmp_path: Path) -> None:
    from base64 import b64encode

    from test_composer import _png

    app = _bridge(tmp_path)
    boss, _ = _operator(app), _console(app)
    form = _typed(boss.get(NEW).text, title="Party", body="**Come**", days="7", to="one", user="lea")
    saved = boss.post(DRAFT, data={**form, "image_data": b64encode(_png(64, 64)).decode()})
    assert saved.json()["revision"] == 1 and len(saved.json()["image"]) == 64
    assert boss.post(DRAFT, data=form).status_code == 409, "the page does not know its revision"
    page = boss.get(f"{NEW}?draft={form['client_id']}").text
    assert 'value="Party"' in page and "<strong>Come</strong>" in page and saved.json()["image"] in page
    assert "Your other drafts for lea" in boss.get("/admin/messages/with/lea").text
    assert "Party" in boss.get(OUTBOX).text
    empty = _typed(page)
    assert boss.post(DRAFT, data=empty).json() == {"revision": 0, "image": ""}
    gone = boss.get(f"{NEW}?draft={form['client_id']}", follow_redirects=False)
    assert gone.headers["location"] == f"{OUTBOX}?m=draft_gone"


def test_a_draft_is_its_operators_alone(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    app.state.runtime.messages.outbox.save(ID, "ann", {**TEXT, "body": "Private words"}, None)
    assert "Private words" not in boss.get(OUTBOX).text
    assert boss.get(f"{NEW}?draft={ID}", follow_redirects=False).headers["location"].endswith("draft_gone")
    csrf = _csrf(boss.get(NEW).text)
    boss.post(f"{OUTBOX}/erase", data={"csrf": csrf, "id": ID})
    boss.post(f"{OUTBOX}/stop", data={"csrf": csrf, "id": ID})
    assert len(app.state.runtime.messages.outbox.drafts("ann")) == 1


def test_a_short_answer_goes_on_in_its_conversation(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, _ = _operator(app), _console(app)
    where = "/admin/messages/with/lea"
    page = boss.get(where).text
    form = {**_typed(page, body="I am looking"), "to": "one", "user": "lea"}
    boss.post(DRAFT, data=form)
    page = boss.get(where).text
    assert "I am looking" in page and form["client_id"] in page
    boss.post(where, data=form)
    page = boss.get(where).text
    assert app.state.runtime.messages.outbox.drafts("boss") == [] and form["client_id"] not in page


def test_without_the_script_a_button_keeps_the_draft(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    kept = boss.post(NEW, data=_typed(boss.get(NEW).text, body="Hello", keep="1"))
    page = boss.get(kept.headers["location"]).text
    assert "Draft kept." in page and ">Hello</textarea>" in page
    assert boss.post(NEW, data=_typed(boss.get(NEW).text, keep="1")).status_code == 400


def test_the_form_says_what_is_wrong_with_the_time(tmp_path: Path) -> None:
    boss = _operator(_bridge(tmp_path))
    form = _typed(boss.get(NEW).text, body="Hello", leaves="later")
    refused = boss.post(NEW, data=form)
    assert refused.status_code == 400 and "Choose a day and a time." in refused.text and ">Hello</text" in refused.text
    seen = boss.post("/admin/messages/preview", data={**form, "at": "gap", "when": "x"}).text
    assert 'data-field="when"' in seen and "jump over" in seen and "Ready to send" not in seen


def test_nothing_waits_when_the_file_cannot_be_used(tmp_path: Path, held: None) -> None:
    app = _bridge(tmp_path)
    boss, console = _operator(app), _console(app)
    app.state.runtime.messages.outbox.close()
    page = boss.get(NEW).text
    assert "When it leaves" not in page
    assert boss.post(NEW, data=_typed(page, body="Hello")).headers["location"].endswith("m=message_sent")
    assert _first(console)["body"] == "Hello" and "cannot be used" in boss.get(OUTBOX).text


# -- to consoles chosen ---------------------------------------------------------------------------------------


def test_the_filters_choose_again_when_it_leaves(tmp_path: Path, held: None) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="23.0.1")
    boss = _operator(app)
    form = _form(_drawn(boss), leaves="later", at=_at(5))
    assert boss.post(WHERE, data=form).headers["location"] == f"{OUTBOX}?m=scheduled"
    _send(people["lea"], uses=ALL, system=_firmware("23.0.1"))
    _send(people["tom"], uses=ALL, system=_firmware("21.0.0"))
    _pass(app, 5 * 3600 + 5)
    assert [len(_got(people[name])) for name in ("lea", "tom")] == [0, 1]


def test_sent_at_once_it_reaches_those_the_page_showed_and_nobody_else(tmp_path: Path, held: None) -> None:
    app = _bridge(tmp_path)
    people = _people(app, lea="22.1.0", tom="23.0.1")
    boss = _operator(app)
    boss.post(WHERE, data=_form(_drawn(boss)))
    _send(people["tom"], uses=ALL, system=_firmware("21.0.0"))
    _pass(app, 11)
    assert [len(_got(people[name])) for name in ("lea", "tom")] == [1, 0]


def test_nobody_matches_any_more(tmp_path: Path, held: None) -> None:
    app = _bridge(tmp_path)
    lea = _people(app, lea="22.1.0")["lea"]
    boss = _operator(app)
    boss.post(WHERE, data=_form(_drawn(boss), leaves="later", at=_at(5)))
    _send(lea, uses=ALL, system=_firmware("23.0.1"))
    _pass(app, 5 * 3600 + 5)
    assert app.state.runtime.messages.outbox.missed()[0].missed == NOBODY and _got(lea) == []


def test_changing_the_filters_keeps_what_is_written(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    _people(app, lea="22.1.0")
    boss = _operator(app)
    form = _form(_drawn(boss), title="Not to be lost")
    assert boss.post(DRAFT, data=form).json()["revision"] == 1
    moved = boss.get(f"{NEW}?draft={form['client_id']}", follow_redirects=False).headers["location"]
    assert moved.startswith(WHERE) and "step=write" in moved and "Not to be lost" in boss.get(moved).text
    choosing = boss.get(WHERE, params={**ASKED, "draft": form["client_id"]}).text
    assert choosing.count(f"draft={form['client_id']}") >= 2


# -- the templates ----------------------------------------------------------------------------------------------


def _same(text: str, **_: object) -> str:
    return text


def test_the_templates_of_the_bridge_are_changed_removed_and_brought_back(tmp_path: Path) -> None:
    held = Templates(tmp_path / "t.json")
    assert [t.key for t in held.every(_same)] == list(BUILT_IN) and not held.changed
    assert held.keep("update", {"body": "Mine", "to": "one", "user": "lea", "image": "x", "csrf": "x"}, _same) is None
    first = held.every(_same)[0]
    assert (first.key, dict(first.fields), first.built_in) == ("update", {"body": "Mine"}, False)
    held.keep("Zebra", {"body": "z"}, _same)
    held.remove("welcome")
    again = Templates(tmp_path / "t.json")
    assert [t.name for t in again.every(_same)][-1] == "Zebra" and again.get("welcome", _same) is None and again.changed
    again.restore()
    assert [t.key for t in again.every(_same)][:4] == list(BUILT_IN) and again.every(_same)[0].built_in
    assert [t.name for t in again.every(_same)][-1] == "Zebra", "those that were added stay"
    assert again.keep("  ", {}, _same) == "Give the template a name."


@pytest.mark.parametrize("text", ['{"schema": 2, "templates": []}', "{", '{"templates": []}', "[]"])
def test_a_file_of_templates_that_cannot_be_read_is_not_written_over(tmp_path: Path, text: str) -> None:
    path = tmp_path / "t.json"
    path.write_text(text)
    held = Templates(path)
    assert [t.key for t in held.every(_same)] == list(BUILT_IN)
    assert held.keep("Mine", {"body": "x"}, _same) is not None and path.read_text() == text


def test_what_a_later_version_added_to_the_templates_is_kept(tmp_path: Path) -> None:
    path = tmp_path / "t.json"
    row = {"key": "abc", "name": "Mine", "fields": {"body": "x"}, "color": "red"}
    path.write_text(json.dumps({"schema": 1, "templates": [row, {"key": 3}], "order": ["abc"]}))
    held = Templates(path)
    held.keep("mine", {"body": "y"}, _same)
    kept = json.loads(path.read_text())
    assert kept["order"] == ["abc"] and kept["templates"] == [{**row, "name": "mine", "fields": {"body": "y"}}]


def test_a_message_starts_from_a_template_and_becomes_one(tmp_path: Path) -> None:
    boss = _operator(_bridge(tmp_path))
    page = boss.get(NEW).text
    assert "template=update" in page
    page = boss.get(f"{NEW}?template=update").text
    assert "An update is available" in page and "Still to fill in: [Name of the game]" in page
    assert "template=outage" not in page, "it is not blank any more"
    kept = boss.post(NEW, data=_typed(page, body="Fresh", as_template="1", template_name="Friday"))
    assert kept.status_code == 200 and "Kept as a template: Friday" in kept.text and ">Fresh</text" in kept.text
    assert "Friday" in boss.get(NEW).text and "Friday" in boss.get(OUTBOX).text
    unnamed = boss.post(NEW, data=_typed(page, body="Fresh", as_template="1"))
    assert unnamed.status_code == 400 and "Give the template a name." in unnamed.text
    csrf = _csrf(boss.get(OUTBOX).text)
    boss.post("/admin/messages/templates", data={"csrf": csrf, "remove": "update"})
    assert "template=update" not in boss.get(NEW).text and "Put the first templates back" in boss.get(OUTBOX).text
    boss.post("/admin/messages/templates", data={"csrf": csrf, "restore": "1"})
    assert "template=update" in boss.get(NEW).text


def test_a_trial_keeps_the_draft_and_its_id(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, console = _operator(app), _console(app)
    form = _typed(boss.get(NEW).text, body="Hello", **{"try": "1", "try_on": "lea"})
    tried = boss.post(NEW, data=form)
    assert "Sent to lea alone" in tried.text and form["client_id"] in tried.text and _first(console)["body"] == "Hello"
    sent = boss.post(NEW, data=_typed(tried.text, body="Hello"))
    assert sent.status_code == 303 and len(app.state.runtime.messages.view("lea")) == 2


@pytest.mark.parametrize("path", [OUTBOX, f"{OUTBOX}/{ID}", DRAFT, f"{OUTBOX}/send", "/admin/messages/leaving"])
def test_only_those_who_may_read_the_messages_see_what_waits(path: str) -> None:
    for method in ("GET", "POST"):
        assert may("admin", method, path) and not may("manager", method, path) and not may("observer", method, path)


@pytest.mark.parametrize("lang", [lang for lang in i18n.CATALOGS if lang not in i18n._BASE])
def test_the_templates_that_come_with_the_bridge_speak_every_language(lang: str) -> None:
    for name, texts, _ in BUILT_IN.values():
        assert [t for t in (name, *texts.values()) if t not in i18n.CATALOGS[lang]] == []
        for text in texts.values():  # a place to fill in stays one
            assert len(PLACE.findall(i18n.CATALOGS[lang][text])) == len(PLACE.findall(text))


def test_the_postman_goes_on_after_what_nobody_foresaw(tmp_path: Path) -> None:
    held, seen = Outbox(tmp_path / "outbox.sqlite3"), threading.Event()
    held.save("a" * 16, "boss", {"to": "everyone", "body": "Hello"}, None)
    calls = []

    def deliver(one: Item, since: float) -> str:
        calls.append(one.id)
        seen.set()
        return ""

    def tell(kind: str, account: str, detail: str, actor: str) -> None:
        if len(calls) == 1:
            raise KeyError(kind)

    postman = Postman(held, deliver, lambda one: False, tell)
    postman.start()
    try:
        held.leave("a" * 16, held.now())
        assert seen.wait(5)
        seen.clear()
        held.save("b" * 16, "boss", {"to": "everyone", "body": "Again"}, None)
        held.leave("b" * 16, held.now())
        assert seen.wait(5) and calls == ["a" * 16, "b" * 16]
    finally:
        postman.stop()
