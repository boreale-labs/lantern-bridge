# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The e-mails that come back: what Resend tells, signed, what an SMTP server answers, and what then stops. Nothing
leaves this machine, and the calls of Resend are made and signed here."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any

import httpx
import httpx2
import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from lantern_bridge.admin import presets
from lantern_bridge.config import MailPlan
from lantern_bridge.mail import person_of, returns, ways
from lantern_bridge.mail.store import COMPLAINT, FAILED, NOTICE, REFUSED, SENT, Person, Store
from mail_catcher import catching
from test_account_pages import HERE, WORD, _browser, _operator, _post, _signed
from test_mail import MIA, _letter, _resend, _smtp
from test_mail_choices import _choose
from test_mail_pages import PLAN, _confirmed, _leave, _on

KEY = b"0123456789abcdef0123456789abcdef"
SECRET = "whsec_" + base64.b64encode(KEY).decode()
LEA = "lea@example.org"


def _told(app: Any) -> list[tuple[str, str, str, str]]:
    kinds = ("mail_stopped", "mail_resumed")
    return [(e.kind, e.subject, e.detail, e.actor) for e in app.state.runtime.history.events() if e.kind in kinds]


def _event(
    letter: str, kind: str = "email.bounced", to: str = LEA, bounce: tuple[str, str] = ("Permanent", "General")
) -> dict[str, Any]:
    data: dict[str, Any] = {"email_id": "56761188", "to": [to], "subject": "x", "tags": {ways.TAG: letter}}
    if kind == "email.bounced":
        data["bounce"] = {"type": bounce[0], "subType": bounce[1], "message": f"550 5.1.1 <{to}> unknown"}
    return {"type": kind, "created_at": "2026-12-24T20:00:00.000Z", "data": data}


def _signature(ident: str, at: str, body: bytes, key: bytes = KEY) -> str:
    return "v1," + base64.b64encode(hmac.digest(key, f"{ident}.{at}.".encode() + body, hashlib.sha256)).decode()


def _call(app: Any, event: object, ident: str = "msg_1", *, late: float = 0.0, **headers: str) -> int:
    """One call of Resend."""
    body = event if isinstance(event, bytes) else json.dumps(event).encode()
    at = str(int(time.time() - late))
    signed = {"svix-id": ident, "svix-timestamp": at, "svix-signature": _signature(ident, at, body)}
    head = signed | {k.replace("_", "-"): v for k, v in headers.items()}
    reply: httpx2.Response = _browser(app).post(returns.PATH, content=body, headers=head)
    assert not reply.content and "set-cookie" not in reply.headers
    return reply.status_code


def _listening(tmp_path: Path) -> tuple[Any, Any, TestClient]:
    """A bridge that hears Resend, and Lea signed in with a confirmed address."""
    app, box = _on(tmp_path)
    app.state.mail.keep_signing(SECRET)
    lea = _signed(app)
    _confirmed(app, box, lea)
    return app, box, lea


def _sent(app: Any, box: Any, kind: str = "signin", name: str = "lea") -> str:
    """The id of a message that left for an account."""
    user = app.state.accounts.user(name)
    done = app.state.mail.tell_chosen(user, NOTICE, [("New", "")], "/account") if kind == NOTICE else None
    assert done or app.state.mail.tell_account(user, kind)
    return str(_leave(app, box)[-1].id)


# -- the signature -----------------------------------------------------------------------------------------------


def test_the_signature_is_the_one_of_svix() -> None:
    # the example of https://docs.svix.com/receiving/verifying-payloads/how-manual
    key = returns.signing_key("whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw")
    body = b'{"test": 2432232314}'
    right = "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="
    assert key is not None
    ident, at = "msg_p5jXN8AQM9LWM0D4loKWxJek", "1614265330"
    assert returns.Seal(ident, at, right).signs(key, body)
    assert returns.Seal(ident, at, f"v1,AAAA {right}").signs(key, body)  # two, while the secret changes
    for wrong in (right.replace("v1,", "v2,"), right[3:], "v1,", "v1,é", ""):
        assert not returns.Seal(ident, at, wrong).signs(key, body)
    assert not returns.Seal(ident, at, right).signs(key, body + b" ")
    assert not returns.Seal(ident, "1614265331", right).signs(key, body)
    assert not returns.Seal("msg_2", at, right).signs(key, body)


@pytest.mark.parametrize("secret", ["", "whsec_", "re_key", "whsec_é", "whsec_AAAA", "whsec_" + "A" * 400, SECRET[6:]])
def test_what_is_not_a_signing_secret(secret: str) -> None:
    assert returns.signing_key(secret) is None and returns.signing_key(f" {SECRET}\n") == KEY


# -- the door ----------------------------------------------------------------------------------------------------


def test_nobody_answers_until_a_secret_is_kept(tmp_path: Path) -> None:
    app, _ = _on(tmp_path)
    assert _call(app, _event("x")) == 404
    app.state.mail.keep_signing(SECRET)
    assert _call(app, _event("x")) == 204
    assert _browser(app).get(returns.PATH).status_code == 405
    app.state.mail.keep_secret(PLAN, "re_other")  # another key of the same service: it still calls the same way
    assert _call(app, _event("x"), "msg_2") == 204
    app.state.mail.configure(MailPlan(), "x", app.state.accounts)
    assert _call(app, _event("x"), "msg_3") == 404
    app.state.mail.configure(_smtp(25), "x", app.state.accounts)
    assert _call(app, _event("x"), "msg_4") == 404
    app.state.mail.keep_secret(_smtp(25, user="me"), "word")
    app.state.mail.configure(PLAN, "x", app.state.accounts)
    assert not app.state.mail.listens and _call(app, _event("x"), "msg_5") == 404


def test_a_call_that_is_not_resends_changes_nothing(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    app, box, _ = _listening(tmp_path)
    event, lea = _event(_sent(app, box)), app.state.accounts.user("lea")
    with caplog.at_level(logging.DEBUG):
        for _ in range(5):
            assert _call(app, event, svix_signature="v1," + "A" * 43 + "=") == 400
        assert _call(app, event, svix_signature="") == 400
        assert _call(app, event, svix_id="msg.1") == 400
        assert _call(app, event, svix_timestamp="soon") == 400
        assert _call(app, event, late=returns.TOLERANCE + 5) == 400
        assert _call(app, event, late=-returns.TOLERANCE - 5) == 400
        assert _call(app, b"x" * (returns.MOST + 1)) == 413
    assert app.state.mail.mailbox(lea).stopped == "" and not _told(app)
    assert app.state.mail.store.last_heard() is None  # a flood leaves nothing on the disk
    said = [r for r in caplog.records if r.name == "lantern_bridge.mail" and r.levelno >= logging.WARNING]
    assert len(said) == 1 and "signature" in said[0].getMessage()  # nor much in the logs
    assert _call(app, event) == 204  # and Resend's own still gets in
    assert app.state.mail.mailbox(lea).stopped == REFUSED


def test_a_long_or_slow_body_is_dropped_without_reading_it_all(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, _ = _on(tmp_path)
    app.state.mail.keep_signing(SECRET)
    door = app.state.mail.door
    head = {"svix-id": "msg_1", "svix-timestamp": str(int(time.time())), "svix-signature": "v1,x"}
    read = 0

    async def go(chunks: int, wait: float = 0.0, held: asyncio.Event | None = None) -> int:
        """A call that does not say its length, whose body comes slowly or once `held` lets it."""

        async def receive() -> dict[str, Any]:
            nonlocal read
            await asyncio.sleep(wait)
            if held is not None:
                await held.wait()
            read += 1
            return {"type": "http.request", "body": b"x" * 1024, "more_body": read < chunks}

        headers = [(k.encode(), v.encode()) for k, v in head.items()]
        scope = {"type": "http", "method": "POST", "path": returns.PATH, "headers": headers, "query_string": b""}
        return int((await door.take(Request(scope, receive))).status_code)

    assert asyncio.run(go(10_000)) == 413 and read <= returns.MOST // 1024 + 1
    monkeypatch.setattr(returns, "SOON", 0.05)
    read = 0
    assert asyncio.run(go(10_000, wait=0.02)) == 408
    monkeypatch.setattr(returns, "SOON", 10.0)
    monkeypatch.setattr(returns, "AT_ONCE", 4)
    read = 0

    async def many() -> list[int]:
        """Those that got in are still being read when the last one comes, however slow the machine is."""
        turned_away, answers = asyncio.Event(), []

        async def one() -> None:
            answers.append(await go(1, held=turned_away))
            if answers.count(503) == 16:
                turned_away.set()

        await asyncio.gather(*(one() for _ in range(20)))
        return answers

    answers = asyncio.run(many())
    assert answers.count(503) == 16 and answers.count(400) == 4 and door._reading == 0


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"\xff\xfe",
        b"[]",
        b"[" * 60_000,
        b'"x"',
        b'{"type": "email.bounced"}',
        b'{"type": ["x"], "data": {"to": ["a@example.org"]}}',
        b'{"type": "email.bounced", "data": {"to": [], "tags": {"lantern_bridge": "x"}}}',
        b'{"type": "email.bounced", "data": {"to": [3], "tags": {"lantern_bridge": "x"}}}',
        b'{"type": "email.bounced", "data": {"to": ["a@example.org"], "tags": {"lantern_bridge": {}}}}',
        b'{"type": "email.bounced", "data": {"to": ["a@example.org"], "tags": [3, {"name": "x"}]}}',
        json.dumps(_event("x", "email.opened")).encode(),
        json.dumps({**_event("x"), "data": {"to": [LEA], "bounce": {"type": "Permanent"}}}).encode(),  # not ours
    ],
)
def test_a_signed_call_that_says_nothing_to_us_is_thanked_for(tmp_path: Path, body: bytes) -> None:
    assert returns.read(body) is None
    app, _ = _on(tmp_path)
    app.state.mail.keep_signing(SECRET)
    assert _call(app, body) == 204


def test_what_the_events_mean() -> None:
    def meant(*bounce: str) -> tuple[str, str]:
        found = returns.read(json.dumps(_event("x", bounce=(bounce[0], bounce[1]))).encode())
        assert found is not None and found.to == LEA and LEA not in repr(found)
        return found.why, found.stops

    assert meant("Permanent", "General") == meant("Permanent", "NoEmail") == ("back", REFUSED)
    assert meant("Permanent", "Suppressed") == ("suppressed", REFUSED)
    assert meant("Permanent", "MessageRejected") == ("later", "")  # the message, not the address
    assert meant("Transient", "MailboxFull") == meant("Undetermined", "Undetermined") == ("later", "")
    listed = _event("x", "email.complained", f"Lea <{LEA}>")
    listed["data"]["tags"] = [{"name": ways.TAG, "value": "x"}]
    assert returns.read(json.dumps(listed).encode()) == returns.Return("x", LEA, "complaint", COMPLAINT)


def test_resend_gets_the_mark_its_events_give_back() -> None:
    got: list[dict[str, Any]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        got.append(json.loads(request.content))
        return httpx.Response(200, json={"id": "1"})

    assert _resend(answer).send(_letter()).what == ways.SENT
    assert got[0]["tags"] == [{"name": ways.TAG, "value": "ident"}]


# -- what then stops ---------------------------------------------------------------------------------------------


def test_an_address_that_refuses_gets_nothing_but_the_link_that_confirms_it_again(tmp_path: Path) -> None:
    app, box, lea = _listening(tmp_path)
    mail, user = app.state.mail, app.state.accounts.user("lea")
    letter = _sent(app, box)
    mail.tell_account(user, "password")  # waits
    assert _call(app, _event(letter)) == 204
    assert not _leave(app, box)
    assert mail.store.recent(1)[0].id == letter and mail.store.recent(1)[0].why == "back"
    assert _told(app) == [("mail_stopped", "lea", "its address takes no mail", "")]
    assert not mail.tell_account(user, "signin") and not mail.tell_chosen(user, NOTICE, [("New", "")], "/account")
    mail.ask_reset("lea"), mail.ask_reset(LEA)
    assert not _leave(app, box)
    # its person sees it, and proves that it works again
    page = lea.get("/account/security").text
    assert "refused a message" in page and LEA in page
    _choose(lea, message="mail")
    page = lea.get("/account/notifications").text
    assert "this address refused a message" in page and 'value="mail" selected' in page
    _confirmed(app, box, lea)
    assert "refused a message" not in lea.get("/account/security").text
    assert mail.tell_account(user, "signin") and len(_leave(app, box)) == 1
    # what is still said of an older message no longer counts
    assert _call(app, _event(letter), "msg_2") == 204 and mail.mailbox(user).stopped == ""


def test_a_complaint_stops_what_was_chosen_and_never_what_concerns_security(tmp_path: Path) -> None:
    app, box, lea = _listening(tmp_path)
    mail, user = app.state.mail, app.state.accounts.user("lea")
    letter = _sent(app, box, NOTICE)
    mail.tell_chosen(user, NOTICE, [("New", "")], "/account")  # waits
    assert _call(app, _event(letter, "email.complained")) == 204
    assert not _leave(app, box) and not mail.tell_chosen(user, NOTICE, [("New", "")], "/account")
    assert mail.tell_account(user, "signin") and len(_leave(app, box)) == 1
    mail.ask_reset("lea")
    assert len(_leave(app, box)) == 1
    assert "reported as spam" in lea.get("/account/security").text
    assert "reported as spam" in lea.get("/account/notifications").text
    (found,) = [x for x in mail.store.recent(9) if x.id == letter]
    assert (found.state, found.why) == (SENT, "complaint")  # it did arrive
    assert mail.document(user)["stopped"] == COMPLAINT
    # it then refuses: that is stronger, and a complaint does not weaken it
    assert _call(app, _event(letter), "msg_2") == 204 and mail.mailbox(user).stopped == REFUSED
    assert _call(app, _event(letter, "email.complained"), "msg_3") == 204 and mail.mailbox(user).stopped == REFUSED


def test_a_full_mailbox_stops_nothing(tmp_path: Path) -> None:
    app, box, _ = _listening(tmp_path)
    letter = _sent(app, box)
    assert _call(app, _event(letter, bounce=("Transient", "MailboxFull"))) == 204
    assert app.state.mail.store.recent(1)[0].why == "later" and not _told(app)
    assert app.state.mail.mailbox(app.state.accounts.user("lea")).stopped == ""


def test_an_event_is_heard_once_and_a_replay_does_not_undo_the_operator(tmp_path: Path) -> None:
    app, box, _ = _listening(tmp_path)
    mail, user, boss = app.state.mail, app.state.accounts.user("lea"), _operator(app)
    event = _event(_sent(app, box))
    assert [_call(app, event), _call(app, event)] == [204, 204] and len(_told(app)) == 1
    page = boss.get("/admin/accounts/lea/access").text
    assert "Write there again" in page and LEA not in page
    assert (
        _post(boss, "/admin/accounts/lea/mail", "/admin/accounts/lea/access")
        .headers["location"]
        .endswith("m=mail_resumed")
    )
    assert _told(app)[0] == ("mail_resumed", "lea", "", "boss") and mail.mailbox(user).stopped == ""
    # the same call again, and Resend's own new try of it
    assert _call(app, event) == 204 and mail.mailbox(user).stopped == ""
    # an older message is told of late, under another number
    assert _call(app, event, "msg_2") == 204 and mail.mailbox(user).stopped == ""
    # a new one stops it again
    assert _call(app, _event(_sent(app, box)), "msg_3") == 204 and mail.mailbox(user).stopped == REFUSED
    assert _post(boss, "/admin/accounts/nobody/mail", "/admin/accounts/lea/access").status_code == 404


def test_only_the_address_that_was_refused_is_stopped(tmp_path: Path) -> None:
    app, box, lea = _listening(tmp_path)
    mail, accounts = app.state.mail, app.state.accounts
    tom, ida = (accounts.create_user(name, presets.PRESETS["full"]) for name in ("tom", "ida"))
    mail.store.tie(person_of(tom), LEA.upper(), "en", time.time())  # they share a mailbox
    mail.store.tie(person_of(ida), "ida@example.org", "en", time.time())
    letter = _sent(app, box)
    # she changed it meanwhile: the new one is not the one that refused
    _confirmed(app, box, lea, "lea@example.net")
    assert _call(app, _event(letter)) == 204
    assert [mail.mailbox(accounts.user(n)).stopped for n in ("lea", "tom", "ida")] == ["", REFUSED, ""]


def test_a_link_that_did_not_arrive_is_told_to_who_asked_for_it(tmp_path: Path) -> None:
    app, box, lea = _listening(tmp_path)
    _post(lea, "/account/security/email", address="lae@example.org", current=WORD)
    (check,) = _leave(app, box)
    assert "could not be delivered" not in lea.get("/account/security").text
    assert _call(app, _event(check.id, to="lae@example.org")) == 204
    assert "could not be delivered" in lea.get("/account/security").text
    assert app.state.mail.mailbox(app.state.accounts.user("lea")).stopped == ""  # the one she has still serves
    _confirmed(app, box, lea, "lea@example.net")
    assert "could not be delivered" not in lea.get("/account/security").text


def test_an_event_that_comes_before_the_answer_wins(tmp_path: Path) -> None:
    app, box, _ = _listening(tmp_path)
    mail, taken = app.state.mail, []

    class Quick:
        def __init__(self, answer: ways.Answer) -> None:
            self.answer = answer

        def send(self, letter: ways.Mail) -> ways.Answer:
            taken.append(letter.id)
            _call(app, _event(letter.id, bounce=("Transient", "General")), f"msg_{letter.id}")
            return self.answer

        def close(self) -> None:
            pass

    for answer in (ways.Answer(ways.SENT), ways.Answer(ways.AGAIN, "network")):
        mail._way = Quick(answer)
        mail.tell_account(app.state.accounts.user("lea"), "signin")
        _leave(app, box)
        last = mail.store.recent(1)[0]
        assert (last.id, last.state, last.why) == (taken[-1], FAILED, "later")
    assert len(taken) == 2  # it did leave: it does not leave again


def test_a_full_disk_asks_resend_to_call_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, box, _ = _listening(tmp_path)
    event, store = _event(_sent(app, box)), app.state.mail.store

    def full(*_: Any, **__: Any) -> None:
        raise sqlite3.OperationalError("database or disk is full")

    with monkeypatch.context() as broken:
        broken.setattr(store, "returned", full)
        assert _call(app, event) == 503
    assert _call(app, event) == 204 and app.state.mail.mailbox(app.state.accounts.user("lea")).stopped == REFUSED


def test_no_log_nor_journal_holds_the_address(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    app, box, _ = _listening(tmp_path)
    with caplog.at_level(logging.DEBUG):
        _call(app, _event(_sent(app, box)))
    assert "came back" in caplog.text and LEA not in caplog.text and SECRET not in caplog.text
    assert LEA not in repr(app.state.runtime.history.events())
    boss = _operator(app)
    for path in ("/admin/activity?kind=accounts", "/admin/accounts?kind=mail", "/admin/config/mail"):
        page = boss.get(path).text
        assert LEA not in page and SECRET not in page and "lea" in page, path


# -- an SMTP server says it at once ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("says", "gone"),
    [
        ({"RCPT": ["550 5.1.1 no such user"]}, True),
        ({"RCPT": ["550 nobody"]}, True),
        ({"RCPT": ["550 5.2.1 closed"]}, True),
        ({"RCPT": ["553 5.1.3 not an address"]}, True),
        ({"RCPT": ["550 5.0.0 user unknown"]}, True),
        ({"RCPT": ["550 5.7.1 you may not send"]}, False),  # the bridge, not the address
        ({"RCPT": ["550 5.1.8 bad sender"]}, False),
        ({"RCPT": ["550 relay not permitted"]}, False),
        ({"RCPT": ["554 5.7.1 relay access denied"]}, False),
        ({"RCPT": ["552 5.2.2 mailbox full"]}, False),
        ({"RCPT": ["554 no"]}, False),
        ({"RCPT": ["450 4.1.1 later"]}, False),
    ],
)
def test_which_refusals_are_about_the_address(says: dict[str, list[str]], gone: bool) -> None:
    with catching(says=says) as catcher:
        assert ways.Smtp(_smtp(catcher.port), "x", None).send(_letter()).gone is gone


def test_an_address_an_smtp_server_refuses_is_stopped(tmp_path: Path) -> None:
    app, _ = _on(tmp_path)
    mail, user = app.state.mail, app.state.accounts.create_user("mia", presets.PRESETS["full"])
    mail.store.tie(person_of(user), "mia@example.org", "en", time.time())
    with catching(says={"RCPT": ["550 5.7.1 no", "550 5.1.1 nobody"]}) as catcher:
        mail.configure(_smtp(catcher.port), "x", app.state.accounts)
        mail._make = ways.Smtp
        assert mail.tell_account(user, "signin")
        mail.turn()
        assert mail.mailbox(user).stopped == ""
        assert mail.tell_account(user, "signin")
        mail.turn()
    assert mail.mailbox(user).stopped == REFUSED and not mail.tell_account(user, "signin")
    assert [e[:2] for e in _told(app)] == [("mail_stopped", "mia")]


# -- the operator's pages ----------------------------------------------------------------------------------------


def test_the_signing_secret_is_kept_sealed_and_the_page_says_what_to_do(tmp_path: Path) -> None:
    app, _, _ = _listening(tmp_path)
    boss = _operator(app)
    form = {"mail_enabled": "on", "mail_way": "resend", "mail_sender": "bridge@example.org", "mail_site": HERE}
    bad = _post(boss, "/admin/config/mail", "/admin/config/mail", **form, mail_events="re_wrong")
    assert bad.status_code == 400 and "This is not a signing secret" in bad.text and "re_wrong" not in bad.text
    app.state.mail.keep_secret(PLAN, None)
    assert not app.state.mail.listens
    done = _post(boss, "/admin/config/mail", "/admin/config/mail", **form, mail_key="re_key", mail_events=SECRET)
    assert done.status_code == 303, done.text
    page = boss.get("/admin/config/mail").text
    assert f"{HERE}{returns.PATH}" in page and all(name in page for name in returns.EVENTS)
    assert SECRET not in page and "Resend has not called yet" in page
    raw = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
    assert SECRET.encode() not in raw and KEY not in raw
    assert _call(app, _event("x")) == 204
    assert "Last call from Resend" in boss.get("/admin/config/mail").text
    assert _call(app, _event("x"), svix_signature="v1,x") == 400
    assert "A call was refused" in boss.get("/admin/config/mail").text
    app.state.mail.keep_signing(SECRET)
    assert "A call was refused" not in boss.get("/admin/config/mail").text


def test_the_operator_finds_the_accounts_that_stopped(tmp_path: Path) -> None:
    app, box, _ = _listening(tmp_path)
    boss = _operator(app)
    assert "kind=mail" not in boss.get("/admin/accounts").text + boss.get("/admin/config/mail").text
    _call(app, _event(_sent(app, box)))
    page = boss.get("/admin/config/mail").text
    assert "1 account gets no more e-mails" in page and "/admin/accounts?kind=mail" in page and "came back" in page
    found = boss.get("/admin/accounts?kind=mail").text
    assert "E-mails stopped" in found and "/admin/accounts/lea" in found and "1 of" in found


def test_what_is_kept_goes_with_the_account_and_with_the_address(tmp_path: Path) -> None:
    app, box, lea = _listening(tmp_path)
    store = app.state.mail.store

    def kept() -> int:
        return int(store._read("SELECT count(*) FROM stopped")[0][0])

    _call(app, _event(_sent(app, box)))
    assert kept() == 1
    _post(lea, "/account/security/email/remove", current=WORD)
    assert kept() == 0 and not _leave(app, box)  # nothing is written to an address that refuses
    _confirmed(app, box, lea)
    _call(app, _event(_sent(app, box)), "msg_2")
    app.state.admin_pages.lantern.delete_account("lea")
    assert kept() == 0 and not _leave(app, box)  # nor its last word


def test_the_numbers_of_the_events_are_forgotten_but_the_last(tmp_path: Path) -> None:
    store, now = Store(tmp_path / "mail.sqlite3"), time.time()
    for n in range(5):
        store.returned(f"msg_{n}", "x", LEA, why="back", stops=REFUSED, now=now - 10 * 86400 + n)
    store.prune(now)
    assert store._read("SELECT id FROM heard") == [("msg_4",)]
    store.close()


def test_a_bridge_of_before_keeps_its_file(tmp_path: Path) -> None:
    store = Store(tmp_path / "mail.sqlite3")
    store.tie(MIA, "mia@example.org", "en", 1.0)
    with store._write() as db:
        db.execute("DROP TABLE stopped")
        db.execute("DROP TABLE heard")
    store.close()
    store = Store(tmp_path / "mail.sqlite3")
    box = store.mailbox(MIA)
    assert box is not None and (box.address, box.stopped) == ("mia@example.org", "")
    store.close()


def test_two_thousand_accounts_do_not_slow_it(tmp_path: Path) -> None:
    store, now = Store(tmp_path / "mail.sqlite3"), time.time()
    people = [Person(f"p{n:04d}", "2026-01-01T00:00:00Z") for n in range(2000)]
    with store._write() as db:
        rows = [(p.name, p.created, f"{p.name}@example.org") for p in people]
        db.executemany("INSERT INTO people VALUES (?, ?, ?, 'en', 1.0)", rows)
        db.executemany(
            "INSERT INTO letters (id, kind, name, created, state, made, next_at, until) "
            "VALUES (?, 'signin', ?, ?, ?, 2, 2, 2)",
            [(p.name, p.name, p.created, SENT) for p in people],
        )
    began = time.process_time()  # its own work: a slow disk may take 70 ms to flush each
    for n, p in enumerate(people[:200]):
        found = store.returned(f"msg_{n}", p.name, f"{p.name}@example.org", why="back", stops=REFUSED, now=now)
        assert found == [p]
    assert time.process_time() - began < 5
    assert len(store.stopped()) == 200
    store.close()
