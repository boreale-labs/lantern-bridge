# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""E-mail in the pages: how it is set, and what an account does with its address. Every message ends in `Box`."""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lantern_bridge import health
from lantern_bridge.accounts import opened
from lantern_bridge.config import MailPlan, load
from lantern_bridge.mail import Mail, domain, ways
from lantern_bridge.mail.store import FILE
from test_account_pages import HERE, WORD, _bridge, _browser, _link, _operator, _post, _signed
from test_admin import _colleague, _csrf

PLAN = MailPlan(enabled=True, sender="bridge@example.org", site=HERE)
NEW = "a whole new password"
AGENT = {"user-agent": "Mozilla/5.0 (Windows NT 10.0; rv:140.0) Gecko/20100101 Firefox/140.0"}


class Box:
    """Stands for the service: keeps the messages, or answers what it is told."""

    def __init__(self) -> None:
        self.got: list[ways.Mail] = []
        self.answer = ways.Answer(ways.SENT)

    def send(self, mail: ways.Mail) -> ways.Answer:
        self.got.append(mail)
        return self.answer

    def close(self) -> None:
        pass


def _on(tmp_path: Path, plan: MailPlan | None = PLAN) -> tuple[Any, Box]:
    app = _bridge(tmp_path, **({"mail": plan} if plan is not None else {}))
    box, mail = Box(), app.state.mail
    mail._make, mail._pace = lambda *_: box, 0.0
    if plan is not None:
        mail.keep_secret(plan, "re_key")
    return app, box


def _leave(app: Any, box: Box) -> list[ways.Mail]:
    """What leaves now."""
    before = len(box.got)
    for _ in range(12):
        app.state.mail.turn()
    return box.got[before:]


def _code(mail: ways.Mail) -> str:
    found = re.search(r"#([0-9A-Za-z-]+)", mail.text)
    assert found, mail.text
    return found.group(1)


def _confirmed(app: Any, box: Box, browser: TestClient, to: str = "lea@example.org", current: str = WORD) -> None:
    asked = _post(browser, "/account/security/email", address=to, current=current)
    assert asked.headers["location"].endswith("m=address_asked"), asked.text
    sent = _leave(app, box)
    done = browser.post("/account/email", data={"code": _code(sent[-1])})
    assert done.headers["location"] == "/account/security?m=address_confirmed"


# -- without it --------------------------------------------------------------------------------------------------


def test_without_setup_nothing_changes(tmp_path: Path) -> None:
    app, box = _on(tmp_path, None)
    lea = _signed(app)
    assert "E-mail address" not in lea.get("/account/security").text
    assert "/account/forgot" not in _browser(app).get("/account/login").text
    assert _browser(app).get("/account/forgot").status_code == 404
    assert _post(lea, "/account/security/email", address="lea@example.org", current=WORD).status_code == 404
    assert "lb_account_known" not in lea.cookies
    boss = _operator(app)
    assert 'value="mail"' not in boss.get("/admin/accounts/lea/access").text
    assert "[mail]" not in app.state.runtime.config.to_toml() and "mail" not in {
        c.name for c in health.run(app.state.runtime)
    }
    assert not _leave(app, box)


# -- the address of an account -----------------------------------------------------------------------------------


def test_an_address_serves_once_its_link_was_used(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    lea = _signed(app)
    assert _post(lea, "/account/security/email", address="nothing", current=WORD).status_code == 400
    assert _post(lea, "/account/security/email", address="lea@example.org", current="wrong").status_code == 400
    assert not _leave(app, box)
    asked = _post(lea, "/account/security/email", address="lea@example.org", current=WORD)
    assert asked.status_code == 303 and "lea@example.org" not in asked.headers["location"]
    (mail,) = _leave(app, box)
    assert mail.to == "lea@example.org" and f"{HERE}/account/email#" in mail.text
    assert app.state.mail.mailbox(app.state.accounts.user("lea")) is None
    # looking at the link does nothing; the press may come from another browser, which it does not sign in
    phone = _browser(app)
    assert "data-from-hash" in phone.get("/account/email").text
    assert phone.post("/account/email", data={"code": "0" * 40}).status_code == 400
    assert phone.post("/account/email", data={"code": _code(mail)}).headers["location"] == "/account/login?confirmed=1"
    assert phone.post("/account/email", data={"code": _code(mail)}).status_code == 400
    assert phone.get("/account").status_code == 303
    assert "lea@example.org" in lea.get("/account/security").text


def test_the_old_address_learns_that_it_no_longer_serves(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    lea = _signed(app)
    _confirmed(app, box, lea)
    _confirmed(app, box, lea, "new@example.org")
    (told,) = _leave(app, box)
    assert told.to == "lea@example.org" and "no longer" in told.subject
    assert _post(lea, "/account/security/email/remove", current="wrong").status_code == 400
    assert _post(lea, "/account/security/email/remove", current=WORD).status_code == 303
    (told,) = _leave(app, box)
    assert told.to == "new@example.org" and app.state.mail.mailbox(app.state.accounts.user("lea")) is None


def test_too_many_checks_are_refused(tmp_path: Path) -> None:
    app, _box = _on(tmp_path)
    lea, mail = _signed(app), app.state.mail
    user = app.state.accounts.user("lea")
    assert [mail.ask_check(user, "lea@example.org", "en") for _ in range(6)] == [True] * 5 + [False]
    refused = _post(lea, "/account/security/email", address="lea@example.org", current=WORD)
    assert refused.status_code == 429 and "in an hour" in refused.text


# -- a forgotten password ----------------------------------------------------------------------------------------


def test_a_forgotten_password_is_replaced_once_and_signs_nobody_in(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    lea = _signed(app)
    _confirmed(app, box, lea)
    out = _browser(app)
    assert "/account/forgot" in out.get("/account/login").text
    for said in ("lea", "LEA@example.org"):
        assert out.post("/account/forgot", data={"who": said}).headers["location"] == "/account/forgot?sent=1"
    first, second = _leave(app, box)
    assert first.to == second.to == "lea@example.org"
    fields = {"code": _code(first), "password": NEW, "again": NEW}
    assert out.post("/account/reset", data=fields).status_code == 400  # the second one replaced it
    fields["code"] = _code(second)
    assert out.post("/account/reset", data={**fields, "again": "x"}).status_code == 400
    assert out.post("/account/reset", data={**fields, "password": "short", "again": "short"}).status_code == 400
    done = out.post("/account/reset", data=fields)  # none of the slips used it up
    assert done.headers["location"] == "/account/login?changed=1" and "lb_signed=" not in str(done.headers)
    assert out.get("/account").status_code == 303 and lea.get("/account").status_code == 303  # everybody is out
    assert out.post("/account/reset", data=fields).status_code == 400
    assert out.post("/account/login", data={"name": "lea", "password": WORD}).status_code == 401
    assert out.post("/account/login", data={"name": "lea", "password": NEW}).status_code == 200
    assert "Your password was changed" in [m.subject for m in _leave(app, box)]


def test_the_answer_never_tells_whether_an_account_exists(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    _confirmed(app, box, _signed(app))
    app.state.accounts.create_user("tom", ("library",))
    answers = set()
    for said in ("lea", "tom", "nobody", "lea@example.org", "nobody@example.org"):
        out = _browser(app, host=f"203.0.113.{len(said)}")
        answer = out.post("/account/forgot", data={"who": said})
        answers.add((answer.status_code, answer.headers["location"], answer.text, len(answer.headers)))
    page = out.get("/account/forgot?sent=1").text
    assert len(answers) == 1 and "If this account has" in page and "nobody" not in page
    assert {m.to for m in _leave(app, box)} == {"lea@example.org"}


def test_who_has_no_password_here_gets_no_link(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    user = app.state.accounts.user("zoe")
    app.state.people.use_link(_link(app, "zoe"), sso=("https://id.example.org", "z", "Zoe"))
    app.state.mail.ask_check(user, "zoe@example.org", "en")
    app.state.mail.confirm(_code(_leave(app, box)[0]))
    app.state.mail.ask_reset("zoe")
    assert not _leave(app, box)


def test_a_link_to_a_new_password_dies_with_what_it_replaces(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    lea = _signed(app)
    _confirmed(app, box, lea)
    app.state.mail.ask_reset("lea")
    code = _code(_leave(app, box)[0])
    _post(lea, "/account/security/password", current=WORD, password=NEW, again=NEW)
    fields = {"code": code, "password": "yet another word", "again": "yet another word"}
    assert _browser(app).post("/account/reset", data=fields).status_code == 400
    app.state.mail.ask_reset("lea")
    letter = _leave(app, box)[-1]
    app.state.mail.store._db.execute("UPDATE codes SET expires = ?", (time.time() - 1,))
    assert _browser(app).post("/account/reset", data={**fields, "code": _code(letter)}).status_code == 400


def test_new_passwords_cannot_be_asked_for_without_end(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    _confirmed(app, box, _signed(app))
    out = _browser(app, host="203.0.113.77")
    codes = [out.post("/account/forgot", data={"who": "lea"}).status_code for _ in range(7)]
    assert codes[:5] == [303] * 5 and 429 in codes
    assert len(_leave(app, box)) == 3  # and an account gets no more than three an hour


def test_another_site_cannot_ask_for_one(tmp_path: Path) -> None:
    app, _box = _on(tmp_path)
    away = {"origin": "https://evil.example.org", "sec-fetch-site": "cross-site"}
    for path in ("/account/forgot", "/account/reset", "/account/email"):
        assert _browser(app).post(path, data={"who": "lea", "code": "x"}, headers=away).status_code == 403
        assert _browser(app, "http://bridge.example.org").get(path).status_code == 403  # nor in clear


# -- what an account is told -------------------------------------------------------------------------------------


def test_a_new_browser_is_told_once_and_a_known_one_never(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    lea = _signed(app)
    _confirmed(app, box, lea)
    word = {"name": "lea", "password": WORD}
    lea.cookies.delete("lb_signed")
    assert lea.post("/account/login", data=word).status_code == 200  # the first one after the address: remembered
    assert not _leave(app, box) and lea.cookies.get("lb_account_known")
    other = _browser(app, host="203.0.113.50")
    other.post("/account/login", data=word, headers=AGENT)
    (told,) = _leave(app, box)
    assert "New sign-in" in told.subject and "Firefox, Windows" in told.text and "203.0.113" not in told.text
    other.post("/account/login", data=word)
    lea.post("/account/login", data=word)
    assert not _leave(app, box)


def test_a_deleted_account_gets_a_last_word_and_leaves_nothing(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    lea = _signed(app)
    _confirmed(app, box, lea)
    app.state.accounts.delete_user("lea")
    (told,) = _leave(app, box)
    assert told.to == "lea@example.org" and "closed" in told.subject
    raw = (tmp_path / "state" / FILE).read_bytes()
    assert b"lea" not in raw and b"example.org" not in raw


def test_the_command_line_erases_the_address_too(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    _confirmed(app, box, _signed(app))
    path = tmp_path / "state" / "config.toml"
    path.write_text(app.state.runtime.config.to_toml())
    with opened(tmp_path / "state", path) as accounts:
        accounts.delete_user("lea")
    (told,) = _leave(app, box)
    assert "closed" in told.subject and not app.state.mail.store.at("lea@example.org")


def test_the_copy_of_an_account_has_its_address(tmp_path: Path) -> None:
    from lantern_bridge.account.export import Export

    app, box = _on(tmp_path)
    _confirmed(app, box, _signed(app))
    space = app.state.admin_pages.space
    export = Export(space.lantern, space.runtime, space.accounts, space.people, space.hides)
    held = export.document(app.state.accounts.user("lea"), [], [])["email"]
    assert held["address"] == "lea@example.org" and held["messages"][0]["kind"] == "check"
    assert "email" not in export.document(app.state.accounts.user("zoe"), [], [])


def test_no_address_in_the_logs_nor_the_journal(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    app, box = _on(tmp_path)
    lea = _signed(app)
    _confirmed(app, box, lea)
    box.answer = ways.Answer(ways.NEVER, "refused")
    app.state.mail.ask_reset("lea@example.org")
    _leave(app, box)
    app.state.accounts.delete_user("lea")
    assert "example.org" not in caplog.text.replace(HERE, "").replace("bridge.example.org", "")
    assert "@" not in json.dumps([(e.kind, e.subject, e.detail) for e in app.state.runtime.history.events()])


# -- what an operator sends --------------------------------------------------------------------------------------


def test_the_first_link_by_mail_confirms_the_address_and_is_not_shown(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    sent = _post(
        boss, "/admin/accounts/zoe/access", "/admin/accounts/zoe/access", do="mail", to="z@example.org", lang="fr"
    )
    assert sent.headers["location"].endswith("m=mailed")
    (mail,) = _leave(app, box)
    assert f"{HERE}/account/first#" in mail.text and mail.to == "z@example.org"
    zoe = _browser(app)
    fields = {"code": _code(mail), "password": WORD, "again": WORD}
    assert zoe.post("/account/first", data=fields).status_code == 200
    held = app.state.mail.mailbox(app.state.accounts.user("zoe"))
    assert (held.address, held.lang) == ("z@example.org", "fr")
    page = boss.get("/admin/accounts/zoe/access").text
    assert "e-mail address confirmed" in page and "z@example.org" not in page
    # without its pages, nobody could change it: it goes
    _post(boss, "/admin/accounts/zoe/access", "/admin/accounts/zoe/access", do="remove")
    assert app.state.mail.mailbox(app.state.accounts.user("zoe")) is None


def test_an_invitation_leaves_with_its_code_and_its_address_is_not_kept(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    user = app.state.accounts.user("zoe")
    made = app.state.accounts.create_invitation("zoe", user.scopes, "2099-01-01T00:00:00Z", 1)
    page = f"/admin/invitations/{made.id}"
    assert _post(boss, f"{page}/mail", page, to="nothing").status_code == 400
    assert _post(boss, f"{page}/mail", page, to="z@example.org", lang="en").status_code == 303
    (mail,) = _leave(app, box)
    assert made.code in mail.text and f"{HERE}/pair?invitation=" in mail.text and "Test shelf" in mail.subject
    assert not app.state.mail.store.at("z@example.org")


# -- the settings ------------------------------------------------------------------------------------------------

_FORM = {"mail_enabled": "on", "mail_way": "resend", "mail_sender": "bridge@example.org", "mail_site": HERE}


def test_the_key_is_sealed_and_never_shown_again(tmp_path: Path) -> None:
    app, _ = _on(tmp_path, None)
    boss = _operator(app)
    refused = _post(boss, "/admin/config/mail", "/admin/config/mail", **_FORM)
    assert refused.status_code == 400 and 'id="e-mail_key"' in refused.text
    wrong = _post(boss, "/admin/config/mail", "/admin/config/mail", **{**_FORM, "mail_key": "re_1", "mail_sender": "x"})
    assert wrong.status_code == 400 and "re_1" not in wrong.text and 'id="e-mail_sender"' in wrong.text
    saved = _post(boss, "/admin/config/mail", "/admin/config/mail", **_FORM, mail_key="re_secret")
    assert saved.status_code == 303, saved.text
    state = tmp_path / "state"
    page = boss.get("/admin/config/mail").text
    assert "re_secret" not in page and "Leave empty to keep the one there is" in page
    for file in state.iterdir():
        assert not file.is_file() or b"re_secret" not in file.read_bytes(), file.name
    kept = load(state / "config.toml").mail
    assert kept.enabled and kept.sender == "bridge@example.org"
    assert "re_secret" not in boss.get("/admin/config/export").text
    assert app.state.mail.on and app.state.mail.has_secret(kept)
    again = _post(boss, "/admin/config/mail", "/admin/config/mail", **_FORM, mail_name="The shelf")  # it serves on
    assert again.status_code == 303 and app.state.mail.has_secret(kept)
    assert _post(boss, "/admin/config/mail/forget", "/admin/config/mail").status_code == 303
    assert not app.state.mail.on and not app.state.mail.has_secret(kept)


@pytest.mark.parametrize(
    ("form", "field"),
    [
        ({"mail_site": "http://bridge.example.org"}, "mail_site"),
        ({"mail_sender": ""}, "mail_sender"),
        ({"mail_reply_to": "x"}, "mail_reply_to"),
        ({"mail_way": "smtp"}, "mail_host"),
        ({"mail_way": "smtp", "mail_host": "a b"}, "mail_host"),
        ({"mail_way": "smtp", "mail_host": "smtp.example.org", "mail_user": "me"}, "mail_password"),
        (
            {"mail_way": "smtp", "mail_host": "smtp.example.org", "mail_user": "me", "mail_security": "none"},
            "mail_security",
        ),
    ],
)
def test_what_is_wrong_is_said_beside_its_field(tmp_path: Path, form: dict[str, str], field: str) -> None:
    app, _ = _on(tmp_path, None)
    boss = _operator(app)
    answer = _post(boss, "/admin/config/mail", "/admin/config/mail", **{**_FORM, "mail_key": "re_1", **form})
    assert answer.status_code == 400 and f'id="e-{field}"' in answer.text


def test_the_test_message_and_what_the_service_says(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    boss = _operator(app)
    assert _post(boss, "/admin/config/mail/test", "/admin/config/mail", to="x").status_code == 400
    done = _post(boss, "/admin/config/mail/test", "/admin/config/mail", to="boss@example.org")
    assert done.headers["location"].endswith("m=mail_tested") and "Test shelf" in box.got[0].subject
    box.answer = ways.Answer(ways.STOP, "sender", 9.0)
    refused = _post(boss, "/admin/config/mail/test", "/admin/config/mail", to="boss@example.org")
    assert refused.status_code == 502 and "may not be verified" in refused.text
    page = boss.get("/admin/config/mail").text
    assert "Test message" in page and "boss@example.org" not in page


def test_messages_that_wait_are_a_warning(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    lea = _signed(app)
    _confirmed(app, box, lea)
    checks = {c.name: c.status for c in health.run(app.state.runtime)}
    assert checks["mail"] == health.OK
    box.answer = ways.Answer(ways.STOP, "key", 1800.0)
    app.state.mail.tell_account(app.state.accounts.user("lea"), "password")
    _leave(app, box)
    checks = {c.name: c.status for c in health.run(app.state.runtime)}
    assert checks["mail"] == health.WARN
    boss = _operator(app)
    assert "The e-mails do not leave" in boss.get("/admin/").text
    assert "refuses the key" in boss.get("/admin/config/mail").text


def test_the_domain_in_plain_words(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app, _ = _on(tmp_path)
    boss = _operator(app)
    monkeypatch.setattr(domain, "check", lambda name, way: [domain.Record("SPF", f"send.{name}", domain.MISSING)])
    page = _post(boss, "/admin/config/mail/domain", "/admin/config/mail")
    assert "send.example.org" in page.text and "missing" in page.text and "Resend shows" in page.text


def test_only_an_administrator_sets_it(tmp_path: Path) -> None:
    app, _ = _on(tmp_path)
    boss = _operator(app)
    _colleague(app, "helper", "manager", WORD)
    other = _browser(app, "http://bridge.lan", "192.168.1.10")
    assert other.post("/admin/login", data={"name": "helper", "password": WORD}).status_code == 303
    csrf = _csrf(other.get("/admin/accounts").text)
    for path in ("", "/test", "/domain", "/forget"):
        assert other.post(f"/admin/config/mail{path}", data={"csrf": csrf}).status_code == 403
    assert boss.get("/admin/config/mail").status_code == 200


def test_a_reload_keeps_what_waits(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    lea = _signed(app)
    _confirmed(app, box, lea)
    app.state.mail.tell_account(app.state.accounts.user("lea"), "password")
    boss, before = _operator(app), app.state.mail
    assert _post(boss, "/admin/config/mail", "/admin/config/mail", **_FORM, mail_name="Another").status_code == 303
    assert isinstance(app.state.mail, Mail) and app.state.mail is before
    assert [m.subject for m in _leave(app, box)] == ["Your password was changed"]
