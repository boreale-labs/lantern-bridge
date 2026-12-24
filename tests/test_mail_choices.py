# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The e-mails a person chooses to get: at once or in a summary, and the link that stops them. Nothing leaves this
machine: every message ends in `Box`, or in the mail server of the tests."""

from __future__ import annotations

import dataclasses
import io
import json
import re
import sqlite3
import time
import zipfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient

from lantern_bridge.admin import presets
from lantern_bridge.config import ConfigError, load, parse_mail
from lantern_bridge.logs import hide_feeds
from lantern_bridge.mail import NOTICES, person_of, ways
from lantern_bridge.mail.store import CHOSEN, FILE, MAX_CHOSEN, MAX_WAITING, NOTICE, WAITING, WEEK, Person, Store
from lantern_bridge.notices import APP, DIGEST, DIGESTS, MAIL, SUBJECTS, Digest, Notices, NoticeStore, Quiet, Reader
from mail_catcher import catching
from test_account_pages import HERE, _browser, _operator, _post, _signed
from test_mail import MIA, _letter, _resend, _smtp
from test_mail_pages import PLAN, _confirmed, _leave, _on
from test_notices import LATER, LEA, _boss, _person

PARIS = ZoneInfo("Europe/Paris")
STOP = f"{HERE}/account/unsubscribe/"
GAME = "0100ABCD00020000"


def _ready(tmp_path: Path) -> tuple[Any, Any, TestClient, Reader]:
    """Lea, signed in, with a confirmed address."""
    app, box = _on(tmp_path)
    app.state.runtime.cycle(batch=50)
    app.state.runtime.cycle(batch=50)
    lea = _signed(app)
    _confirmed(app, box, lea)
    return app, box, lea, _person(app)


def _choose(browser: TestClient, **fields: str) -> httpx.Response:
    """The form of the page, with e-mail as it is said: message="mail", games="digest"..."""
    said = {f"mail:{k}": v for k, v in fields.items() if k in ("message", "games", "request_answered")}
    reply: httpx.Response = _post(
        browser, "/account/notifications", **said, **{k: v for k, v in fields.items() if f"mail:{k}" not in said}
    )
    return reply


def _said(app: Any, box: Any, at: float = LATER) -> list[ways.Mail]:
    app.state.notices.turn(at)
    return _leave(app, box)


def _due(app: Any, who: Reader) -> float:
    return float(app.state.notices.store._read("SELECT due FROM digests WHERE name = ?", (who.name,))[0][0])


# -- the choice ----------------------------------------------------------------------------------------------------


def test_the_page_offers_e_mail_once_there_is_an_address_and_nothing_is_on(tmp_path: Path) -> None:
    app, box = _on(tmp_path)
    lea, who = _signed(app), _person(app)
    page = lea.get("/account/notifications").text
    assert "/account/security#mail" in page and 'name="mail:' not in page
    assert _choose(lea, message="mail").status_code == 303 and not any(app.state.notices.choices(who).values())
    _confirmed(app, box, lea)
    page = lea.get("/account/notifications").text
    assert set(re.findall(r'name="mail:(\w+)"', page)) == {"message", "request_answered", "games"}
    assert "lea@example.org" in page and "/account/security#mail" not in page
    assert not any(app.state.notices.choices(who).values())
    app.state.notices.tell("message", {}, to=who, key="1")
    assert not _said(app, box)


def test_without_e_mail_and_for_an_operator_the_page_says_nothing_of_it(tmp_path: Path) -> None:
    app, _ = _on(tmp_path, None)
    assert 'id="by-mail"' not in _signed(app).get("/account/notifications").text
    (tmp_path / "on").mkdir()
    app, _ = _on(tmp_path / "on")
    boss = _operator(app)
    assert 'id="by-mail"' not in boss.get("/admin/notifications").text
    with pytest.raises(ValueError):
        app.state.notices.set(_boss(app), "message", MAIL, True)
    with pytest.raises(ValueError):  # it always comes, and is no choice
        app.state.notices.set(_person(app), "security", MAIL, True)


def test_each_subject_goes_at_once_in_the_summary_or_nowhere(tmp_path: Path) -> None:
    app, _, lea, who = _ready(tmp_path)
    notices = app.state.notices
    done = _choose(lea, message="mail", games="digest", every="day", at="18:30", zone="Europe/Paris")
    assert done.headers["location"].endswith("m=notices_saved")
    assert {k for k, on in notices.choices(who).items() if on} == {("message", MAIL), ("games", DIGEST)}
    assert notices.store.digest(who) == Digest("day", 18 * 60 + 30) and notices.store.quiet(who).zone == "Europe/Paris"
    assert datetime.fromtimestamp(_due(app, who), PARIS).strftime("%H:%M") == "18:30"
    page = lea.get("/account/notifications").text
    assert 'value="18:30"' in page and 'value="Europe/Paris"' in page and page.count('value="digest" selected') == 1
    with zipfile.ZipFile(io.BytesIO(lea.get("/account/export").content)) as archive:
        kept = json.loads(archive.read("account.json"))["notifications"]
    assert (
        kept["summary"] == {"every": "day", "at": "18:30"} and {"subject": "games", "to": "digest"} in kept["choices"]
    )
    _choose(lea, message="digest", every="week", zone="UTC")
    assert {k for k, on in notices.choices(who).items() if on} == {("message", DIGEST)}
    _choose(lea, zone="UTC")
    assert not any(notices.choices(who).values()) and notices.store.digest(who) is None


@pytest.mark.parametrize("wrong", [{"at": "25:00"}, {"at": "noon"}, {"every": "month"}, {"zone": "Mars/Base"}])
def test_a_summary_that_makes_no_sense_is_refused(tmp_path: Path, wrong: dict[str, str]) -> None:
    app, _, lea, who = _ready(tmp_path)
    reply = _choose(lea, **{"games": "digest", "every": "day", "at": "08:00", "zone": "UTC", **wrong})
    assert reply.status_code == 400 and 'role="alert"' in reply.text
    assert not any(app.state.notices.choices(who).values())


# -- at once -------------------------------------------------------------------------------------------------------


def test_what_happens_leaves_in_one_message_that_names_the_games(tmp_path: Path) -> None:
    app, box, lea, who = _ready(tmp_path)
    _choose(lea, message="mail", games="mail", zone="UTC")
    notices = app.state.notices
    name = app.state.runtime.game_name(GAME)
    assert name
    notices.tell("games", {"games": GAME}, to=who, key="g")
    (one,) = _said(app, box)
    assert one.to == "lea@example.org" and one.subject == "A new game is in the library"
    assert name in one.text and name in one.html and f"{HERE}/account/notifications" in one.text
    assert one.stop.startswith(STOP) and one.stop in one.text and f'href="{one.stop}"' in one.html
    notices.tell("message", {}, to=who, key="m")
    notices.tell("games", {"games": GAME}, to=who, key="g2", count=3)
    (both,) = _said(app, box)
    assert both.subject == "What is new on Test shelf" and "You have a message." in both.text
    assert "3 new games are in the library." in both.text and both.stop == one.stop
    notices.tell("message", {}, to=who, key="m2")
    assert f"{HERE}/account/messages" in _said(app, box)[0].text


def test_a_game_the_age_limit_hides_is_not_named(tmp_path: Path) -> None:
    app, box, lea, who = _ready(tmp_path)
    _choose(lea, games="mail", zone="UTC")
    name = app.state.runtime.game_name(GAME)
    app.state.admin_pages.events.hides = lambda _user, _title: True
    app.state.notices.tell("games", {"games": GAME}, to=who, key="g")
    (one,) = _said(app, box)
    assert name not in one.text + one.html


def test_quiet_hours_hold_it(tmp_path: Path) -> None:
    app, box, lea, who = _ready(tmp_path)
    _choose(lea, message="mail", quiet="on", start="22:00", end="08:00", zone="Europe/Paris")
    app.state.notices.tell("message", {}, to=who, key="m")
    night = datetime(2099, 1, 2, 0, 30, tzinfo=PARIS).timestamp()
    assert not _said(app, box, night) and len(_said(app, box, night + 8 * 3600)) == 1


def test_an_account_gets_a_few_a_day_and_its_security_is_not_counted_with_them(tmp_path: Path) -> None:
    app, _, lea, who = _ready(tmp_path)
    _choose(lea, message="mail", zone="UTC")
    for n in range(NOTICES + 3):
        app.state.notices.tell("message", {}, to=who, key=str(n))
        app.state.notices.turn(LATER)
    user, mail = app.state.accounts.user("lea"), app.state.mail
    assert mail.store.made_since(person_of(user), 0, NOTICE) == NOTICES
    before = mail.store.made_since(person_of(user), 0)
    assert mail.tell_account(user, "password") and mail.store.made_since(person_of(user), 0) == before + 1


# -- the summary ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("digest", "now", "then"),
    [
        (Digest("day", 480), "2026-12-24T07:59", "2026-12-24T08:00"),
        (Digest("day", 480), "2026-12-24T08:00", "2026-12-25T08:00"),
        (Digest("week", 480), "2026-12-24T09:00", "2026-12-28T08:00"),
        (Digest("week", 480), "2026-12-28T08:00", "2027-01-04T08:00"),
        (Digest("week", 480), "2027-03-22T09:00", "2027-03-29T08:00"),  # the clocks change in between
        (Digest("day", 0), "2026-12-31T23:59", "2027-01-01T00:00"),
    ],
)
def test_when_a_summary_leaves(digest: Digest, now: str, then: str) -> None:
    def moment(text: str) -> float:
        return datetime.fromisoformat(text).replace(tzinfo=PARIS).timestamp()

    assert digest.after(moment(now), "Europe/Paris") == moment(then)


def test_a_summary_tells_once_what_was_not_seen(tmp_path: Path) -> None:
    app, box, lea, who = _ready(tmp_path)
    notices = app.state.notices
    _choose(lea, message="digest", games="digest", every="week", zone="UTC")
    notices.tell("message", {}, to=who, key="seen")
    lea.get("/account/notifications")  # read there: no longer news
    notices.tell("games", {"games": GAME}, to=who, key="g")
    due = _due(app, who)
    assert not _said(app, box, due - 1)
    (mail,) = _said(app, box, due)
    assert mail.subject == "Your summary of the week" and "A new game is in the library." in mail.text
    assert "You have a message" not in mail.text and app.state.runtime.game_name(GAME) in mail.text
    assert _due(app, who) == due + 7 * 86400
    assert not _said(app, box, due + 7 * 86400)  # nothing new, nothing leaves
    assert _due(app, who) == due + 14 * 86400


def test_a_new_hour_loses_nothing_that_waited(tmp_path: Path) -> None:
    app, box, lea, who = _ready(tmp_path)
    _choose(lea, message="digest", every="week", at="08:00", zone="UTC")
    app.state.notices.tell("message", {}, to=who, key="m")
    app.state.notices.store._read("SELECT 1")
    _choose(lea, message="digest", every="day", at="09:00", zone="UTC")
    (mail,) = _said(app, box, _due(app, who))
    assert mail.subject == "Your summary of the day" and "You have a message." in mail.text


def test_the_summaries_of_a_crowd_leave_in_several_goes(tmp_path: Path) -> None:
    told: list[str] = []

    class Channel:
        key, label = MAIL, "By e-mail"

        def offers(self, _subject: Any) -> bool:
            return True

        def ready(self, _who: Reader) -> bool:
            return True

        def write(self, who: Reader, _lines: Any, summary: str) -> None:
            assert summary == "week"
            told.append(who.name)

    notices = Notices(NoticeStore(tmp_path / "notices.sqlite3"))
    notices.register(Channel())
    crowd = [dataclasses.replace(LEA, name=f"p{n:04d}") for n in range(DIGESTS + 50)]
    notices.store._db.execute("PRAGMA synchronous = OFF")  # type: ignore[union-attr]
    for who in crowd:
        notices.set(who, "message", DIGEST, True)
        notices.store.set_digest(who, Digest(), time.time())
        notices.tell("message", {}, to=who, key="1")
    due = notices.store.next_due()
    assert due is not None
    monday = Digest().after(time.time(), "UTC")
    notices.turn(monday)
    assert len(told) == DIGESTS
    notices.turn(monday)
    notices.turn(monday)
    assert sorted(told) == [who.name for who in crowd]
    notices.close()


# -- stopping them -------------------------------------------------------------------------------------------------


def _stopping(tmp_path: Path) -> tuple[Any, Any, TestClient, Reader, str]:
    app, box, lea, who = _ready(tmp_path)
    _choose(lea, message="mail", games="digest", zone="UTC", **{"app:games": "on"})
    app.state.notices.tell("message", {}, to=who, key="m")
    (mail,) = _said(app, box, time.time() + 120)
    return app, box, lea, who, mail.stop.removeprefix(HERE)


def test_one_press_stops_them_all_with_no_session(tmp_path: Path) -> None:
    app, box, _, who, link = _stopping(tmp_path)
    notices, stranger = app.state.notices, _browser(app)
    looked = stranger.get(link)
    assert looked.status_code == 200 and "Stop them all" in looked.text
    assert notices.choices(who)[("message", MAIL)]  # a mail server that opens the link stops nothing
    notices.tell("message", {}, to=who, key="waits")
    notices.turn(LATER)
    # what a mailbox sends by itself (RFC 8058): no cookie, another origin
    said = stranger.post(
        link, data={"List-Unsubscribe": "One-Click"}, headers={"origin": "https://mail.example", "cookie": ""}
    )
    assert said.status_code == 200 and "These messages are stopped" in said.text
    assert {k for k, on in notices.choices(who).items() if on} == {("games", APP)}
    assert notices.store.digest(who) is None and not _leave(app, box)  # nor the one that was waiting
    assert stranger.post(link).status_code == 200  # twice is no error
    assert app.state.mail.tell_account(app.state.accounts.user("lea"), "password") and len(_leave(app, box)) == 1


def test_a_link_stops_nobody_else_and_dies_with_its_address(tmp_path: Path) -> None:
    app, box, _, who, link = _stopping(tmp_path)
    stranger = _browser(app)
    assert stranger.post(f"{link[:-4]}beef").status_code == 404
    assert app.state.notices.choices(who)[("message", MAIL)]
    app.state.notices.tell("message", {}, to=who, key="waits")
    app.state.notices.turn(LATER)
    mail = app.state.mail
    mail.store.tie(person_of(app.state.accounts.user("lea")), "new@example.org", "en", time.time())
    assert not _leave(app, box)  # what waited was for the other one
    assert stranger.post(link).status_code == 404 and stranger.get(link).status_code == 404
    assert app.state.notices.choices(who)[("message", MAIL)]


def test_nothing_chosen_leaves_for_an_address_that_was_erased(tmp_path: Path) -> None:
    app, box, _, who, _ = _stopping(tmp_path)
    app.state.notices.tell("message", {}, to=who, key="waits")
    app.state.notices.turn(LATER)
    app.state.mail.remove(app.state.accounts.user("lea"))
    assert [m.stop for m in _leave(app, box)] == [""]  # only the word that says so


def test_a_deleted_account_leaves_no_link(tmp_path: Path) -> None:
    app, _, _, _, link = _stopping(tmp_path)
    app.state.admin_pages.lantern.delete_account("lea")
    assert _browser(app).post(link).status_code == 404
    with sqlite3.connect(tmp_path / "state" / FILE) as db:
        assert db.execute("SELECT count(*) FROM stops").fetchone() == (0,)
    app.state.accounts.create_user("lea", presets.PRESETS["full"])
    assert _browser(app).post(link).status_code == 404


def test_the_link_is_in_no_log() -> None:
    assert hide_feeds("GET /account/unsubscribe/c0de HTTP/1.1") == "GET /account/unsubscribe/… HTTP/1.1"
    assert hide_feeds("/feeds/c0de.atom") == "/feeds/…"


def test_the_services_say_how_to_stop_only_where_it_makes_sense() -> None:
    stop = STOP + "c0de" * 60  # longer than a line, which the library would cut
    asked: list[dict[str, Any]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(json.loads(request.content)["headers"])
        return httpx.Response(200, json={"id": "x"})

    chosen = dataclasses.replace(_letter(NOTICE), stop=stop)
    with catching() as server:
        for mail in (chosen, _letter("signin")):
            assert ways.Smtp(_smtp(server.port), "Bridge", None).send(mail).what == ways.SENT
            assert _resend(answer).send(mail).what == ways.SENT
        assert f"List-Unsubscribe: <{stop}>\r\n".encode() in server.raw[0]
        first, second = server.messages
    for headers in (first, asked[0]):
        assert headers["List-Unsubscribe"] == f"<{stop}>"
        assert headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert "List-Unsubscribe" not in second and "List-Unsubscribe" not in asked[1]


# -- the queue and its share ---------------------------------------------------------------------------------------


def _fill(store: Store, kind: str, count: int) -> list[bool]:
    now = time.time()
    return [store.add(f"{kind}{n}", kind, MIA, "x", now=now, until=now + 60) for n in range(count)]


def test_a_link_never_waits_behind_what_people_chose(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("lantern_bridge.mail.store.MAX_CHOSEN", 3)
    monkeypatch.setattr("lantern_bridge.mail.store.MAX_WAITING", 2)
    store = Store(tmp_path / FILE)
    assert MAX_CHOSEN > MAX_WAITING
    assert _fill(store, WEEK, 4) == [True, True, True, False]
    assert _fill(store, "reset", 3) == [True, True, False]
    first = store.next()
    assert first is not None and first.kind == "reset"
    store.later(first, time.time() + 60, "network", counts=True)
    other = store.next()
    assert other is not None and other.kind == "reset"
    store.later(other, time.time() + 60, "network", counts=True)
    last, held = store.next(), store.next(chosen=False)
    assert last is not None and last.kind == WEEK and held is not None and held.kind == "reset"
    store.close()


def test_the_share_of_the_day_leaves_room_for_the_links(tmp_path: Path) -> None:
    app, box, lea, who = _ready(tmp_path)
    mail = app.state.mail
    mail.plan = dataclasses.replace(mail.plan, chosen_a_day=1)
    _choose(lea, message="mail", zone="UTC")
    for n in range(3):
        app.state.notices.tell("message", {}, to=who, key=str(n))
        app.state.notices.turn(LATER)
    assert mail.tell_account(app.state.accounts.user("lea"), "password")
    left = _leave(app, box)
    assert [bool(m.stop) for m in left] == [False, True] and mail.share_used and mail.store.chosen_waiting() == 2
    boss = _operator(app)
    assert "2 chosen messages wait" in boss.get("/admin/config/mail").text
    mail.plan = dataclasses.replace(mail.plan, chosen_a_day=0)
    assert len(_leave(app, box)) == 2


def test_the_share_is_a_setting(tmp_path: Path) -> None:
    assert parse_mail({}).chosen_a_day == 80 and PLAN.table()["chosen_a_day"] == 80
    for wrong in (-1, 10**6, "80"):
        with pytest.raises(ConfigError):
            parse_mail({"chosen_a_day": wrong})
    app, _ = _on(tmp_path)
    boss = _operator(app)
    fields = {"mail_enabled": "on", "mail_way": "resend", "mail_sender": PLAN.sender, "mail_site": PLAN.site}
    done = _post(boss, "/admin/config/mail", "/admin/config/mail", **fields, mail_chosen_a_day="500")
    assert done.status_code == 303, done.text
    assert load(tmp_path / "state" / "config.toml").mail.chosen_a_day == 500


def test_a_file_of_before_gets_what_is_new(tmp_path: Path) -> None:
    """A bridge that ran the first e-mails and notifications: what its files hold is still there."""
    old = Store(tmp_path / FILE)
    old.tie(MIA, "mia@example.org", "fr", 1.0)
    old.close()
    with sqlite3.connect(tmp_path / FILE) as db:
        db.executescript("DROP TABLE stops; DROP INDEX letters_person; DROP INDEX letters_last;")
    store = Store(tmp_path / FILE)
    code = store.stop_code(MIA)
    assert store.stops(code) == MIA and store.stop_code(MIA) == code and store.mailbox(MIA) is not None
    assert store.stop_code(Person("zoe", "2")) != code
    store.close()
    notices = NoticeStore(tmp_path / "notices.sqlite3")
    notices.set_quiet(LEA, Quiet(1320, 480, "Europe/Paris"))
    notices.close()
    with sqlite3.connect(tmp_path / "notices.sqlite3") as db:
        db.execute("DROP TABLE digests")
    notices = NoticeStore(tmp_path / "notices.sqlite3")
    notices.set_digest(LEA, Digest(), time.time())
    assert notices.digest(LEA) == Digest() and notices.quiet(LEA).on
    notices.close()


def test_the_kinds_people_choose_are_written_for_them() -> None:
    made: Callable[..., ways.Mail] = _letter
    assert all("because you chose it" in made(kind).text for kind in CHOSEN)
    names = {s.key for s in SUBJECTS if s.kind == "account"}
    assert {"message", "request_answered", "games"} < names and WAITING == "waiting"
