# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What leaves by e-mail: the messages, the services that take them, the queue and what it keeps. Nothing leaves this
machine: the services are a mail server of the tests and an answer written here."""

from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import ssl
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from lantern_bridge import config as cfg
from lantern_bridge.admin.i18n import CATALOGS, LANGUAGES, translator
from lantern_bridge.config import ConfigError, MailPlan, parse_mail, parse_mailbox
from lantern_bridge.mail import Mail, domain, texts, ways
from lantern_bridge.mail.store import FAILED, FILE, SCHEMA, SENT, WAITING, Code, Person, Store
from mail_catcher import catching
from test_shop_certificates import Forge

SITE = "https://bridge.example.org"
MIA = Person("mia", "2026-01-01T00:00:00Z")
RESEND = MailPlan(enabled=True, sender="bridge@example.org", site=SITE)


def _smtp(port: int, **more: Any) -> MailPlan:
    said = {"way": "smtp", "host": "127.0.0.1", "port": port, "security": "none", **more}
    return MailPlan(enabled=True, sender="bridge@example.org", site=SITE, **said)


def _letter(kind: str = "signin", lang: str = "en", **more: Any) -> ways.Mail:
    facts = {"when": "2026-12-24 13:37 UTC", "browser": "Firefox, Windows", "days": "7"}
    how = {"server": "Le salon", "site": SITE, "account": "mia", "facts": facts, "code": "c0de", **more}
    return texts.write("ident", "mia@example.org", kind, lang=lang, tr=translator(lang), **how)


# -- the settings and the addresses ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "kept"),
    [
        (" Mia.R+bridge@Example.ORG ", "Mia.R+bridge@example.org"),
        ("mia@bücher.example", "mia@xn--bcher-kva.example"),
        ("mia", None),
        ("mia@localhost", None),
        ("mia@example.org\nBcc: zoe@example.org", None),
        ("Mia <mia@example.org>", None),
        ("a@b@example.org", None),
        (f"{'a' * 65}@example.org", None),
    ],
)
def test_an_address_is_one_the_bridge_can_write_to(typed: str, kept: str | None) -> None:
    assert parse_mailbox(typed) == kept


def test_the_settings_are_off_say_nothing_until_they_are_set_and_keep_what_they_do_not_know() -> None:
    assert parse_mail(None) == MailPlan() and not MailPlan().enabled
    plan = parse_mail({"enabled": True, "sender": "bridge@example.org", "site": SITE + "/", "later": 1})
    assert plan.site == SITE and plan.table()["later"] == 1
    for wrong in (
        {"enabled": True},
        {"enabled": True, "sender": "bridge@example.org", "site": "http://bridge.example.org"},
        {"enabled": True, "sender": "bridge@example.org", "site": SITE, "way": "smtp"},
        {"way": "pigeon"},
        {"way": "smtp", "host": "smtp.example.org", "user": "me", "security": "none"},
        {"name": "a\nb"},
        {"port": 0},
    ):
        with pytest.raises(ConfigError):
            parse_mail(wrong)


def test_no_address_goes_in_the_list_of_what_changed() -> None:
    before = cfg.Config(uid="u", name="n")
    after = cfg.Config(uid="u", name="n", mail=MailPlan(sender="bridge@example.org", user="somebody"))
    lines = " ".join(cfg.changes(before, after))
    assert "mail" in lines and "example.org" not in lines and "somebody" not in lines


# -- what a message says -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", texts.KINDS)
def test_a_message_says_everything_twice_and_asks_nothing_of_the_network(kind: str) -> None:
    mail = _letter(kind)
    what = texts.KINDS[kind]
    assert "{" not in mail.subject + mail.text and "\n" not in mail.subject
    assert mail.subject in mail.text and mail.subject in mail.html
    for part in ("src=", "href="):
        for found in mail.html.split(part)[1:]:
            target = found[1:].split('"')[0]
            assert target.startswith((f"{SITE}/", "cid:")), target  # no picture to count, no link that goes round
    if what.path:
        assert mail.text.count(SITE + what.path) == 1 and mail.html.count(f'href="{SITE}{what.path}') == 2
    assert 'alt=""' in mail.html and "prefers-color-scheme:dark" in mail.html
    assert set(mail.images) == {"day", "night"} and all(p.startswith(b"\x89PNG") for p in mail.images.values())


def test_a_message_speaks_every_language_and_a_name_cannot_write_in_it() -> None:
    subjects = {lang: _letter("reset", lang).subject for lang in LANGUAGES}
    assert len(set(subjects.values())) >= 11
    said = {t for kind in texts.KINDS.values() for t in (kind.subject, kind.line, kind.button, kind.after, kind.footer)}
    said |= {kind.label for kind in texts.KINDS.values()} | set(texts.FACTS.values()) | set(ways.WHY.values())
    assert not {t for t in said if t} - set(CATALOGS["fr"])
    mail = _letter("signin", server="<b>Evil</b> {code}", account='x"><img src=x>')
    assert "<b>Evil" not in mail.html and "<img src=x" not in mail.html and "{code}" in mail.text


# -- the services ------------------------------------------------------------------------------------------------


def _resend(answer: Callable[[httpx.Request], httpx.Response], plan: MailPlan = RESEND) -> ways.Resend:
    way = ways.Resend(plan, "Le salon", "re_key")
    way._client = httpx.Client(
        base_url="https://api.test", transport=httpx.MockTransport(answer), headers=way._client.headers
    )
    return way


def test_resend_gets_the_message_once_whatever_comes_back() -> None:
    asked: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(200, json={"id": "x"})

    assert _resend(answer).send(_letter()) == ways.Answer(ways.SENT)
    request, body = asked[0], json.loads(asked[0].content)
    assert request.url.path == "/emails" and request.headers["idempotency-key"] == "ident"
    assert request.headers["authorization"] == "Bearer re_key"
    assert body["from"] == "Le salon <bridge@example.org>" and body["to"] == ["mia@example.org"]
    assert body["headers"]["Auto-Submitted"] == "auto-generated"
    assert {a["content_id"] for a in body["attachments"]} == {"day", "night"}


@pytest.mark.parametrize(
    ("status", "said", "what", "why"),
    [
        (500, {}, ways.AGAIN, "service"),
        (429, {"name": "rate_limit_exceeded"}, ways.STOP, "rate"),
        (429, {"name": "daily_quota_exceeded"}, ways.STOP, "quota_day"),
        (429, {"name": "monthly_quota_exceeded"}, ways.STOP, "quota_month"),
        (401, {"name": "missing_api_key"}, ways.STOP, "key"),
        (400, {"name": "validation_error", "message": "API key is invalid"}, ways.STOP, "key"),
        (403, {"name": "validation_error", "message": "The example.org domain is not verified"}, ways.STOP, "sender"),
        (409, {"name": "concurrent_idempotent_requests"}, ways.AGAIN, "service"),
        (409, {"name": "invalid_idempotent_request"}, ways.UNSURE, "unsure"),
        (422, {"name": "validation_error", "message": "Invalid `to` field"}, ways.NEVER, "refused"),
        (422, {"name": "validation_error", "message": "Something else"}, ways.NEVER, "content"),
    ],
)
def test_what_resend_answers(status: int, said: dict[str, str], what: str, why: str) -> None:
    answer = _resend(lambda _: httpx.Response(status, json=said)).send(_letter())
    assert (answer.what, answer.why) == (what, why) and why in ways.WHY


def test_resend_that_does_not_answer() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no", request=request)

    assert _resend(down).send(_letter()) == ways.Answer(ways.AGAIN, "network")
    slow = _resend(lambda _: httpx.Response(429, headers={"retry-after": "7"}, json={})).send(_letter())
    assert slow.after == 7


def test_smtp_takes_a_whole_message() -> None:
    with catching() as catcher:
        way = ways.Smtp(_smtp(catcher.port, reply_to="help@example.org"), "Le salon", None)
        assert way.send(_letter()) == ways.Answer(ways.SENT)
    (message,) = catcher.messages
    assert message["From"] == "Le salon <bridge@example.org>" and message["Reply-To"] == "help@example.org"
    assert message["Message-ID"] == "<ident@example.org>" and message["Auto-Submitted"] == "auto-generated"
    plain, page = message.get_body(("plain",)), message.get_body(("html",))
    assert plain is not None and "Firefox, Windows" in plain.get_content()
    assert page is not None and 'src="cid:day"' in page.get_content()
    pictures = [p for p in message.walk() if p.get_content_type() == "image/png"]
    assert {p["Content-ID"] for p in pictures} == {"<day>", "<night>"}


@pytest.mark.parametrize(
    ("says", "what", "why"),
    [
        ({"MAIL": ["550 who"]}, ways.STOP, "sender"),
        ({"MAIL": ["451 later"]}, ways.AGAIN, "service"),
        ({"RCPT": ["550 nobody"]}, ways.NEVER, "refused"),
        ({"RCPT": ["450 busy"]}, ways.AGAIN, "service"),
        ({"RCPT": ["drop"]}, ways.AGAIN, "network"),
        ({"DATA": ["554 no"]}, ways.NEVER, "content"),
        ({"END": ["drop"]}, ways.UNSURE, "unsure"),
    ],
)
def test_what_an_smtp_server_answers(says: dict[str, list[str]], what: str, why: str) -> None:
    with catching(says=says) as catcher:
        answer = ways.Smtp(_smtp(catcher.port), "Le salon", None).send(_letter())
    assert (answer.what, answer.why) == (what, why)


def test_smtp_signs_in_and_never_in_clear() -> None:
    with catching(user="me", password="secret") as catcher:
        for password, what in (("secret", ways.SENT), ("other", ways.STOP)):
            assert ways.Smtp(_smtp(catcher.port, user="me"), "x", password).send(_letter()).what == what
        # a server that offers no encryption gets nothing
        answer = ways.Smtp(_smtp(catcher.port, security="starttls"), "x", None).send(_letter())
    assert (answer.what, answer.why) == (ways.STOP, "tls") and len(catcher.raw) == 1
    assert ways.Smtp(_smtp(catcher.port), "x", None).send(_letter()) == ways.Answer(ways.AGAIN, "network")


@pytest.mark.skipif(shutil.which("openssl") is None, reason="the certificate is made by openssl")
def test_smtp_encrypts_with_a_certificate_it_accepts(tmp_path: Path) -> None:
    pair = Forge(tmp_path).signed("mail")
    offered = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    offered.load_cert_chain(pair.cert, pair.key)
    with catching(tls=offered, user="me", password="secret") as catcher:
        plan = _smtp(catcher.port, security="starttls", user="me")
        assert ways.Smtp(plan, "x", "secret").send(_letter()).why == "tls" and not catcher.raw
        trusts = ssl.create_default_context(cafile=str(tmp_path / "authority.pem"))
        assert ways.Smtp(plan, "x", "secret", trusts).send(_letter()) == ways.Answer(ways.SENT)
    assert catcher.encrypted == [True]


# -- the queue ---------------------------------------------------------------------------------------------------


class _Way:
    """A service that answers what it is told."""

    def __init__(self, *answers: ways.Answer) -> None:
        self.answers, self.got = list(answers), []  # type: ignore[var-annotated]

    def send(self, mail: ways.Mail) -> ways.Answer:
        self.got.append(mail)
        return self.answers.pop(0) if self.answers else ways.Answer(ways.SENT)

    def close(self) -> None:
        pass


def _mail(tmp_path: Path, way: _Way, plan: MailPlan = RESEND, steps: tuple[float, ...] = (0.0, 0.0)) -> Mail:
    mail = Mail(tmp_path, steps=steps, pace=0.0, way=lambda *_: way)
    mail.keep_secret(plan, "re_key")
    mail.configure(plan, "Le salon", None)
    return mail


def _add(mail: Mail, kind: str = "signin", person: Person = MIA) -> bool:
    return mail._queue(kind, person, person.name, "mia@example.org", "fr", facts={"when": "now"})


def test_a_message_leaves_once_and_nothing_of_it_stays(tmp_path: Path) -> None:
    way = _Way()
    mail = _mail(tmp_path, way)
    assert _add(mail) and mail.store.next() is not None
    raw = (tmp_path / FILE).read_bytes()
    assert b"mia@example.org" not in raw and b"re_key" not in raw  # sealed as long as it waits
    assert os.name == "nt" or (tmp_path / FILE).stat().st_mode & 0o777 == 0o600  # Windows has no such modes
    mail.turn(), mail.turn()
    assert [m.to for m in way.got] == ["mia@example.org"] and way.got[0].subject == translator("en")(way.got[0].subject)
    (row,) = mail.store.recent(5)
    assert (row.state, row.kind, row.person, row.content) == (SENT, "signin", MIA, None)
    mail.close()


def test_it_tries_again_with_the_same_id_then_gives_up(tmp_path: Path) -> None:
    down = ways.Answer(ways.AGAIN, "network")
    way = _Way(down, down, down)
    mail = _mail(tmp_path, way)
    _add(mail)
    for _ in range(5):
        mail.turn()
    assert len(way.got) == 3 and len({m.id for m in way.got}) == 1
    (row,) = mail.store.recent(5)
    assert (row.state, row.why, row.content) == (FAILED, "tries", None) and mail.trouble == "network"
    _add(mail), mail.turn()
    assert mail.trouble == ""
    mail.close()


def test_it_waits_before_a_new_try(tmp_path: Path) -> None:
    way = _Way(ways.Answer(ways.AGAIN, "service", 90.0))
    mail = _mail(tmp_path, way, steps=(30.0,))
    _add(mail), mail.turn()
    row = mail.store.next()
    assert row is not None and 80 < row.next_at - time.time() <= 90 and mail.turn() > 1 and len(way.got) == 1
    mail.close()


def test_one_that_may_have_left_does_not_go_twice(tmp_path: Path) -> None:
    way = _Way(ways.Answer(ways.UNSURE, "unsure"))
    mail = _mail(tmp_path, way)
    _add(mail), mail.turn(), mail.turn()
    assert len(way.got) == 1 and mail.store.recent(1)[0].why == "unsure"
    mail.close()


def test_a_refused_key_stops_everything_until_the_settings_change(tmp_path: Path) -> None:
    way = _Way(ways.Answer(ways.STOP, "key", 1800.0))
    mail = _mail(tmp_path, way)
    _add(mail), _add(mail)
    mail.turn(), mail.turn()
    assert len(way.got) == 1 and mail.trouble == "key" and mail.store.counts() == {WAITING: 2}
    mail.keep_secret(RESEND, "re_other")
    assert mail.trouble == ""
    mail.turn(), mail.turn()
    assert mail.store.counts() == {SENT: 2} and mail.store.recent(1)[0].attempts == 1
    mail.close()


def test_one_that_waited_too_long_is_given_up_even_when_all_is_off(tmp_path: Path) -> None:
    mail = _mail(tmp_path, _Way())
    mail._queue("reset", MIA, "mia", "mia@example.org", "fr", code="c", life=-1.0)
    mail.configure(MailPlan(), "x", None)
    mail.turn()
    (row,) = mail.store.recent(1)
    assert (row.state, row.why, row.content) == (FAILED, "late", None)
    mail.close()


@pytest.mark.parametrize(("way", "state"), [("resend", WAITING), ("smtp", FAILED)])
def test_what_was_leaving_when_the_bridge_stopped(tmp_path: Path, way: str, state: str) -> None:
    mail = _mail(tmp_path, _Way())
    _add(mail)
    letter = mail.store.next()
    assert letter is not None and mail.store.leaving(letter, way, time.time())
    mail._resume()
    assert mail.store.recent(1)[0].state == state
    mail.close()


def test_the_password_of_a_server_is_not_given_to_another(tmp_path: Path) -> None:
    mail = _mail(tmp_path, _Way())
    first = _smtp(25, host="one.example.org", user="me")
    mail.keep_secret(first, "secret")
    assert mail.has_secret(first) and not mail.has_secret(_smtp(25, host="two.example.org", user="me"))
    assert not mail.has_secret(RESEND)  # only the one that serves is kept
    mail.configure(_smtp(25, host="two.example.org", user="me"), "x", None)
    assert mail.test("mia@example.org", "en").why == "secret"
    mail.close()


def test_without_its_key_nothing_is_read_nor_sent(tmp_path: Path) -> None:
    way = _Way()
    mail = _mail(tmp_path, way)
    _add(mail)
    mail.close()
    (tmp_path / "seal.key").unlink()
    mail = Mail(tmp_path, pace=0.0, way=lambda *_: way)
    mail.configure(RESEND, "x", None)
    mail.turn()
    assert not way.got and mail.trouble == "secret"
    mail.keep_secret(RESEND, "re_key")
    mail.turn()
    assert not way.got and mail.store.recent(1)[0].why == "sealed"
    mail.close()


def test_a_file_of_a_newer_bridge_is_left_alone(tmp_path: Path) -> None:
    with sqlite3.connect(tmp_path / FILE) as db:
        db.execute(f"PRAGMA user_version = {SCHEMA + 1}")
    before = (tmp_path / FILE).read_bytes()
    mail = Mail(tmp_path)
    mail.configure(RESEND, "x", None)
    assert not mail.on
    mail.start()
    assert mail._thread is None
    mail.close()
    assert (tmp_path / FILE).read_bytes() == before


def test_the_thread_sends_by_itself_and_no_log_names_anybody(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    with catching(says={"RCPT": ["450 mia@example.org is busy"]}) as catcher:
        mail = Mail(tmp_path, steps=(0.0,), pace=0.0)
        mail.configure(_smtp(catcher.port), "Le salon", None)
        mail.start()
        _add(mail)
        limit = time.monotonic() + 10
        while not catcher.raw and time.monotonic() < limit:
            time.sleep(0.01)
        mail.close()
    assert len(catcher.raw) == 1 and catcher.messages[0]["To"] == "mia@example.org"
    assert "goes again" in caplog.text and "example.org" not in caplog.text and "mia" not in caplog.text


# -- the store ---------------------------------------------------------------------------------------------------


def test_a_code_serves_once_for_its_kind_and_its_time(tmp_path: Path) -> None:
    store = Store(tmp_path / FILE)
    store.add_code("one", Code("reset", MIA, "mia@example.org", "fr", "s", 100.0))
    assert store.use_code("one", "check", 50.0) is None and store.code("one", "reset", 100.0) is None
    assert store.use_code("one", "reset", 50.0) is not None and store.use_code("one", "reset", 50.0) is None
    store.add_code("two", Code("reset", MIA, "mia@example.org", "fr", "s", 100.0))
    store.add_code("three", Code("reset", MIA, "mia@example.org", "fr", "s", 100.0))
    assert store.code("two", "reset", 50.0) is None and store.code("three", "reset", 50.0) is not None
    store.tie(MIA, "other@example.org", "fr", 1.0)
    assert store.code("three", "reset", 50.0) is None  # what was on its way to another address is over
    store.close()


def test_what_goes_with_an_account(tmp_path: Path) -> None:
    store = Store(tmp_path / FILE)
    store.tie(MIA, "Mia@example.org", "fr", 1.0)
    assert store.at("mia@EXAMPLE.org") == [MIA]
    assert (
        store.seen(MIA, "a", 1.0) is None and store.seen(MIA, "b", 2.0) is False and store.seen(MIA, "a", 3.0) is True
    )
    store.add("x", "signin", MIA, "sealed", now=1.0, until=9.0)
    assert store.add("y", "signin", MIA, "sealed", now=1.0, until=9.0, key="k")
    assert not store.add("z", "signin", MIA, "sealed", now=1.0, until=9.0, key="k")  # told once
    store.keep([MIA])
    assert store.mailbox(MIA) is not None
    store.keep([Person("mia", "2026-06-01T00:00:00Z")])  # another one of the same name
    assert store.mailbox(MIA) is None and not store.browsers(MIA) and not store.recent(9, MIA)
    store.close()
    assert b"example.org" not in (tmp_path / FILE).read_bytes()  # erased, not only unlinked


# -- the domain --------------------------------------------------------------------------------------------------


def test_the_domain_is_read_where_the_service_wants_it() -> None:
    zone = {
        "send.mail.example.org": ["v=spf1 include:amazonses.com ~all"],
        "resend._domainkey.mail.example.org": ["p=MIGf"],
        "_dmarc.example.org": ["v=DMARC1; p=none"],
        "example.org": ["something=else"],
    }
    asked: list[str] = []

    def lookup(name: str) -> list[str]:
        asked.append(name)
        return zone.get(name, [])

    states = {r.kind: r.state for r in domain.check("mail.example.org", "resend", lookup)}
    assert states == {"SPF": domain.GOOD, "DKIM": domain.GOOD, "DMARC": domain.WEAK}
    assert "_dmarc.org" not in asked
    states = {r.kind: r.state for r in domain.check("example.org", "smtp", lookup)}
    assert states == {"SPF": domain.MISSING, "DKIM": domain.UNKNOWN, "DMARC": domain.WEAK}
    assert {r.state for r in domain.check("example.org", "resend", lambda _: None)} == {domain.UNKNOWN}
