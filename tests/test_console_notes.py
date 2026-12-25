# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The answer to a game request, said in the apps of the consoles: what is written, for whom, and who never sees it."""

from __future__ import annotations

import io
import json
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from lantern.messages import plain_rich
from lantern.server.accounts import utc
from lantern.server.message_parts import read_rich
from lantern.server.messages import StoredMessage
from lantern.server.title_requests import StoredRequest

from hidden import Hidden
from lantern_bridge.admin.i18n import LANGUAGES, counter, translator
from lantern_bridge.config import Messages
from lantern_bridge.console_notes import Answer, compose
from lantern_bridge.messages import NOTE, NOTES
from lantern_bridge.notices import APP, CONSOLE, Quiet, Reader
from test_account_pages import _bridge, _console, _operator, _pair, _post, _signed
from test_notices import LATER, _person, _told, _want

MOSS, GALE, TIDE = (f"0100ABCD000{n}0000" for n in (2, 3, 5))
RIGHTS = ("library", "messages", "requests")
V1 = "/api/lantern/v1"


def _ask(app: Any, token: str, title: str, lang: str = "") -> str:
    said = {"Accept-Language": lang} if lang else {}
    done = _console(app, token).post(
        f"{V1}/requests", json={"schema": 1, "platform": "switch", "title_id": title}, headers=said
    )
    assert done.status_code == 201, done.text
    return str(done.json()["id"])


def _read(app: Any, token: str) -> dict[str, Any]:
    return dict(_console(app, token).get(f"{V1}/messages").json())


def _answer(app: Any, *ids: str, status: str = "declined", reason: str | None = None) -> None:
    app.state.admin_pages.lantern.answer_requests(ids, status, reason)


def _leave(app: Any) -> None:
    app.state.notices.turn(LATER)


def test_a_console_reads_the_answer_in_the_language_it_asked_in(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    token = _pair(app, "lea", "Living room", RIGHTS)
    ident = _ask(app, token, GALE, "fr-FR, en;q=0.5")
    _answer(app, ident, reason="Only the games\nwe own.")
    assert _read(app, token)["items"] == []  # what repeats within a minute is one message
    _leave(app)
    page = _read(app, token)
    (one,) = page["items"]
    assert one["body"] == f"{GALE} : demande refusée\n\nOnly the games we own."
    assert (one["level"], one["language"], one["read"]) == ("quiet", "fr", False)
    assert (page["unread"], page["unread_quiet"]) == (1, 1)
    assert "subject" not in one and one["actions"] == [{"kind": "open_screen", "screen": "requests"}]
    assert "author" not in one and "display" not in one
    _leave(app)
    assert len(_read(app, token)["items"]) == 1


def test_a_game_that_came_opens_its_sheet(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    token, runtime = _pair(app, "lea", "Living room", RIGHTS), app.state.runtime
    _ask(app, token, MOSS)
    runtime.cycle(batch=50)
    runtime.cycle(batch=50)
    assert runtime.asks.requests("lea")[0].status == "done"
    _leave(app)
    (one,) = _read(app, token)["items"]
    assert one["body"] == "Moss Garden: added\n\nThe game you asked for is in the library."
    assert one["subject"]["title_id"] == MOSS
    assert one["actions"] == [{"kind": "open_title", "platform": "switch", "title_id": MOSS, "name": "Moss Garden"}]


def test_several_answers_are_one_message(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    token = _pair(app, "lea", "Living room", RIGHTS)
    ids = [_ask(app, token, title) for title in (GALE, TIDE)]
    _answer(app, ids[0], reason="No.")
    _answer(app, ids[1], status="done")
    _leave(app)
    (one,) = _read(app, token)["items"]
    head, _, items = one["body"].partition("\n\n")
    assert head == "2 game requests were answered."
    assert sorted(items.split("\n")) == [f"- {GALE}: request declined · No.", f"- {TIDE}: added"]
    assert "subject" not in one


def test_the_operators_see_it_nowhere(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    token, messages = _pair(app, "lea", "Living room", RIGHTS), app.state.runtime.messages
    admin = _pair(app, "lea", "Admin app", ("library", "messages"))
    told = list[StoredMessage]()
    messages.sent = told.append
    _answer(app, _ask(app, token, GALE), reason="Hidden words.")
    _leave(app)
    (one,) = _read(app, admin)["items"]
    lantern = app.state.admin_pages.lantern
    assert messages.every() == messages.every("lea") == messages.conversations() == lantern.every_message() == []
    assert messages.lines(days=90, limit=9) == [] and messages.count_lines(days=90) == 0
    assert messages.line(one["id"], days=90) is None
    boss = _operator(app)
    for path in ("/admin/messages", "/admin/messages/sent", "/admin/messages?user=lea"):
        assert "Hidden words." not in boss.get(path).text
    messages._pool.submit(lambda: None).result()
    assert told == []
    # the person may answer it as any other, and the operators read what they write
    sent = _console(app, token).post(
        f"{V1}/messages", json={"schema": 1, "client_id": "a" * 20, "body": "Too bad.", "reply_to": one["id"]}
    )
    assert sent.status_code == 201
    (talk,) = messages.conversations()
    assert (talk.count, talk.waiting) == (1, True)
    assert "Too bad." in boss.get("/admin/messages/with/lea").text


def test_a_note_leaves_a_waiting_conversation_as_it_is(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    token, messages = _pair(app, "lea", "Living room", RIGHTS), app.state.runtime.messages
    _console(app, token).post(f"{V1}/messages", json={"schema": 1, "client_id": "b" * 20, "body": "Hello?"})
    _answer(app, _ask(app, token, GALE))
    _leave(app)
    assert len(_read(app, token)["items"]) == 2
    assert [(c.count, c.waiting, c.last.body) for c in messages.conversations()] == [(1, True, "Hello?")]


def test_the_notes_never_push_a_conversation_out(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    messages = app.state.runtime.messages
    word = StoredMessage("m_1", "account", "lea", "lea", "c" * 20, utc(), "Hello")
    messages.add(word)
    note = replace(word, sender="server", by=NOTE, level="quiet")
    for n in range(NOTES + 5):
        messages.add(replace(note, id=f"n_{n}", client_id=f"{n:020}"))
        messages.trim("lea", 500)
    seen = [m.id for m in messages.view("lea")]
    assert seen == ["m_1", *(f"n_{n}" for n in range(5, NOTES + 5))] and len(messages.notes("lea")) == NOTES
    messages.hide("lea", "n_9")  # its person alone had it: it is gone
    assert not messages._select("id = 'n_9'")
    messages.hide("lea", "m_1")
    assert [m.id for m in messages.every("lea")] == ["m_1"]
    messages.forget("lea")
    assert messages.view("lea") == []


def test_the_first_request_turns_it_on_and_a_choice_holds(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    token, lea, store = _pair(app, "lea", "Living room", RIGHTS), _person(app), app.state.notices.store
    first = _ask(app, token, GALE)
    assert store.choices(lea) == {("request_answered", APP), ("request_answered", CONSOLE)}
    app.state.notices.set(lea, "request_answered", CONSOLE, False)
    app.state.notices.set(lea, "request_answered", APP, False)
    second = _ask(app, token, TIDE)
    assert store.choices(lea) == set()
    _answer(app, first, second)
    _leave(app)
    assert _read(app, token)["items"] == [] == _told(app, lea)


def test_what_was_chosen_before_is_not_added_to(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    token, lea = _pair(app, "lea", "Living room", RIGHTS), _person(app)
    _want(app, lea, "request_answered")
    _answer(app, _ask(app, token, GALE))
    _leave(app)
    assert _told(app, lea) == [("request_answered", 1)] and _read(app, token)["items"] == []


def test_nothing_is_written_when_no_console_would_read_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    token, lea = _pair(app, "lea", "Old console", ("library", "requests")), _person(app)
    first = _ask(app, token, GALE)
    page = _signed(app).get("/account/notifications").text
    assert 'name="console:request_answered" checked' in page and "None of your consoles reads" in page
    _answer(app, first)
    _leave(app)
    assert app.state.runtime.messages.view("lea") == [] and _told(app, lea) == [("request_answered", 1)]
    _pair(app, "lea", "Living room", RIGHTS)
    assert "None of your consoles reads" not in _signed(app).get("/account/notifications").text


@pytest.mark.parametrize("messages", [Messages(enabled=False), Messages(rich=False)])
def test_without_quiet_messages_it_is_not_offered(tmp_path: Path, messages: Messages) -> None:
    app = _bridge(tmp_path, messages=messages)
    token, lea = _pair(app, "lea", "Living room", RIGHTS), _person(app)
    _answer(app, _ask(app, token, GALE))
    _leave(app)
    assert app.state.notices.store.choices(lea) == {("request_answered", APP)}
    assert "console:request_answered" not in _signed(app).get("/account/notifications").text
    with pytest.raises(ValueError, match="does not go there"):
        app.state.notices.set(lea, "request_answered", CONSOLE, True)


def test_the_quiet_hours_hold_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    token, lea, notices = _pair(app, "lea", "Living room", RIGHTS), _person(app), app.state.notices
    first = _ask(app, token, GALE)
    noon = 1_800_014_400.0 - 1_800_014_400.0 % 86400 + 12 * 3600
    notices.store.set_quiet(lea, Quiet(11 * 60, 13 * 60, "UTC"))
    _answer(app, first)
    notices.turn(noon)
    assert _read(app, token)["items"] == []
    notices.turn(noon + 3601)
    assert len(_read(app, token)["items"]) == 1


def test_a_game_an_age_limit_hides_is_not_named(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    token, events = _pair(app, "lea", "Living room", RIGHTS), app.state.admin_pages.events
    first = _ask(app, token, GALE)
    events.limit = lambda _user: Hidden(True)
    _answer(app, first, reason="Too scary.")
    _leave(app)
    (one,) = _read(app, token)["items"]
    assert one["body"] == "A game request was answered." and "subject" not in one


def test_a_request_withdrawn_meanwhile_is_not_spoken_of(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    token = _pair(app, "lea", "Living room", RIGHTS)
    first = _ask(app, token, GALE)
    _answer(app, first)
    app.state.runtime.asks.remove("lea", first)
    _leave(app)
    assert _read(app, token)["items"] == []


def test_the_pages_of_the_account(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    token, lea, browser = _pair(app, "lea", "Living room", RIGHTS), _person(app), _signed(app)
    page = browser.get("/account/notifications").text
    assert page.count("console:request_answered") == 1 and "In the apps of my consoles" in page
    fields = {"start": "22:00", "end": "08:00", "zone": "UTC", "console:request_answered": "on"}
    assert _post(browser, "/account/notifications", **fields).status_code == 303
    store = app.state.notices.store
    assert store.choices(lea) == {("request_answered", CONSOLE)} and store.tongue(lea) == "en"
    done = _post(browser, "/account/game/ask", platform="switch", ids=GALE, id=GALE)
    assert done.status_code == 303
    _answer(app, app.state.runtime.asks.requests("lea")[0].id)
    _leave(app)
    assert len(_read(app, token)["items"]) == 1
    page = browser.get("/account/messages").text
    assert "Written by the server" in page and 'href="/account/requests"' in page and "keep it" not in page
    assert GALE + "</bdi></p>" not in page
    with zipfile.ZipFile(io.BytesIO(browser.get("/account/export").content)) as archive:
        assert json.loads(archive.read("account.json"))["notifications"]["request_language"] == "en"
    assert "console:" not in _operator(app).get("/admin/notifications").text


@pytest.mark.parametrize("lang", LANGUAGES)
@pytest.mark.parametrize("total", [1, 2, 40])
def test_a_message_is_one_the_server_takes(lang: str, total: int) -> None:
    long = "\N{SNOWMAN} name\n" * 60
    rows = [
        StoredRequest(f"r{n}", "lea", "switch", GALE, "declined" if n % 2 == 0 else "done", utc(), reason=long)
        for n in range(total)
    ]
    many = counter(lang)("A game request was answered.", "{count} game requests were answered.", total)
    for size in (512, 2048):
        said = compose([Answer(r, long, True) for r in rows], total, size, t=translator(lang), many=many, page=True)
        assert len(said["body"].encode()) <= size
        assert plain_rich(read_rich(said["rich"], 32, said["body"])) == said["body"]
        assert total < 40 or said["body"].endswith("\n- …")


def test_the_language_goes_with_the_account(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    token, lea, store = _pair(app, "lea", "Living room", RIGHTS), _person(app), app.state.notices.store
    _ask(app, token, GALE, "ja")
    assert store.tongue(lea) == "ja" and store.tongue(Reader("account", "lea", "another")) is None
    _ask(app, token, TIDE)  # it does not say: the one before holds
    assert store.tongue(lea) == "ja"
    store.forget(lea)
    assert store.tongue(lea) is None
