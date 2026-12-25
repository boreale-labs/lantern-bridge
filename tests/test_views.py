# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Which messages were seen: said only by who agreed, erased when they stop, and never guessed for anybody else."""

from __future__ import annotations

import html
import json
import re
import zipfile
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from lantern_bridge import messages as store_module
from lantern_bridge import views
from lantern_bridge.admin import presets
from lantern_bridge.admin.permissions import may
from lantern_bridge.config import ConfigError, Messages, parse_messages, parse_text
from lantern_bridge.messages import HANDLED, BridgeMessages
from test_account_pages import _bridge, _operator, _post, _signed
from test_messages import API, _bridge_again, _console, _events, _until

OLD, NOW = "2020-01-01T00:00:00Z", "2020-01-02T00:00:00Z"


def _agree(console: TestClient, on: bool = True) -> Any:
    return console.patch(f"{API}/account", json={"schema": 1, "views": on})


def _saw(console: TestClient, *ids: str) -> Any:
    return console.post(f"{API}/messages/read", json={"schema": 1, "seen": [*ids]})


def _people(app: Any, *names: str) -> list[TestClient]:
    for name in names:
        if app.state.accounts.user(name) is None:
            app.state.accounts.create_user(name, presets.PRESETS["full"])
    return [_console(app, name) for name in names]


def _states(app: Any, message: Any) -> dict[str, str]:
    users = {u.name: u for u in app.state.accounts.users()}
    return {r.user: r.state for r in views.follow(app.state.runtime.messages, message, users).readers}


def _write(app: Any, text: str = "Hello", **more: Any) -> Any:
    more = more or {"everyone": True}
    return app.state.admin_pages.lantern.write_message(text, **more)


def _text(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


# -- what is said, and what is not ----------------------------------------------------------------


def test_only_who_agreed_before_it_was_sent_is_said_not_to_have_seen_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea, tom, ada, max_ = _people(app, "lea", "tom", "ada", "max")
    for console in (lea, tom):
        assert _agree(console).json()["views"] is True
    sent = _write(app)
    store = app.state.runtime.messages
    # ada agreed after it was sent: whether she saw it before is never said, so it is not known
    store.share_views("ada", True)
    store._handled["views"]["ada"] = "2999-01-01T00:00:00Z"
    assert _saw(lea, sent.id).status_code == 204
    assert _saw(max_, sent.id).status_code == 204  # taken, and nothing kept
    assert _states(app, sent) == {"ada": "later", "lea": "seen", "max": "unshared", "tom": "not_yet"}  # no zoe: a guest

    page = _operator(app).get("/admin/messages/sent").text
    assert (
        "1 of 2" in page and "1 saw it" in _text(page) and "1 not yet" in _text(page) and "2 not known" in _text(page)
    )
    for name, said in (("ada", "agreed after"), ("max", "Does not share"), ("tom", "Not seen yet"), ("lea", "20")):
        assert re.search(rf"/messages/with/{name}[^>]*>{name}</a></td><td>[^/]*{said}", page), name
    assert _saw(ada, sent.id).status_code == 204
    assert _states(app, sent)["ada"] == "seen"  # its first time on her screen came after


def test_reading_alone_is_never_told(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    (lea,) = _people(app, "lea")
    _agree(lea)
    sent = _write(app)
    assert lea.post(f"{API}/messages/read", json={"schema": 1, "up_to": sent.id}).status_code == 204
    assert _states(app, sent)["lea"] == "not_yet"


def test_to_stop_erases_and_to_start_again_starts_from_nothing(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    (lea,) = _people(app, "lea")
    _agree(lea)
    sent = _write(app)
    _saw(lea, sent.id)
    assert _agree(lea, False).json()["views"] is False
    assert _states(app, sent)["lea"] == "unshared"
    assert "lea" not in json.loads((tmp_path / "state" / HANDLED).read_text())["views"]
    _agree(lea)
    assert app.state.runtime.messages.recipients(sent.id)[0].seen is None


def test_the_time_of_an_agreement_is_the_first_and_a_lost_one_is_not_known(tmp_path: Path) -> None:
    store = BridgeMessages(tmp_path)
    store.share_views("lea", True)
    store._handled["views"]["lea"] = OLD  # type: ignore[index]
    store.share_views("lea", True)
    assert store.shares_since("lea") == OLD
    store.close()
    (tmp_path / HANDLED).write_text('{"schema": 1, "views": [], "note": "kept"}')
    again = BridgeMessages(tmp_path)
    assert again.shares_views("lea") and again.shares_since("lea") is None
    again.share_views("tom", True)
    assert json.loads((tmp_path / HANDLED).read_text())["note"] == "kept"
    again.forget("tom")
    assert json.loads((tmp_path / HANDLED).read_text())["views"] == {}
    again.close()


@pytest.mark.parametrize("off", [Messages(views=False), Messages(enabled=False)])
def test_off_every_view_and_every_agreement_is_erased(tmp_path: Path, off: Messages) -> None:
    app = _bridge(tmp_path)
    (lea,) = _people(app, "lea")
    _agree(lea)
    sent = _write(app)
    _saw(lea, sent.id)
    app.state.accounts.close()
    app = _bridge_again(tmp_path, off)
    limits = _console(app).get("/.well-known/lantern").json()["limits"]
    assert "message_views" not in limits
    assert _agree(_console(app)).status_code in (403, 404, 405)
    kept = app.state.accounts.messages
    assert not kept.shares_views("lea") and kept.shares_since("lea") is None
    app.state.accounts.close()
    app = _bridge_again(tmp_path, Messages())
    found = app.state.runtime.messages.recipients(sent.id)[0]
    assert (found.views, found.seen) == (False, None)


def test_off_the_pages_say_so_and_still_count_the_answers(tmp_path: Path) -> None:
    app = _bridge(tmp_path, messages=Messages(views=False))
    ask = {"kind": "answer", "choices": [{"id": "c1", "label": "Yes"}, {"id": "c2", "label": "No"}]}
    _write(app, "Friday?", everyone=True, actions=[ask])
    boss = _operator(app)
    page = boss.get("/admin/messages/sent").text
    assert "The views are off" in page and "of 1 answered" in page and "Not seen yet" not in page
    assert "Does not share" not in page and "share which messages" not in boss.get("/admin/messages/with/lea").text
    assert "The views are off" in boss.get("/admin/statistics/messages").text
    assert "Say which messages I saw" not in _signed(app).get("/account/messages").text
    assert _post(_signed(app), "/account/messages/views", "/account/messages", share="1").status_code == 403


def test_the_setting_is_on_by_default_and_the_page_changes_it(tmp_path: Path) -> None:
    from test_admin_pages import _settings, _token

    assert parse_text("").messages.views and not parse_messages({"views": False}).views
    with pytest.raises(ConfigError):
        parse_messages({"views": 1})
    client, path = _settings(tmp_path)
    assert re.search(r'name="messages_views" checked', client.get("/admin/config/messages").text)
    client.post("/admin/config/messages", data={"csrf": _token(client), "name": "Shelf", "messages": "on"})
    found = parse_text(path.read_text(encoding="utf-8")).messages
    assert found.enabled and not found.views


# -- the person's own page ---------------------------------------------------------------------------


def test_a_person_agrees_on_their_page_and_stops_there(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    before = _write(app, "Before")
    lea = _signed(app)
    page = lea.get("/account/messages").text  # what is shown now is never said later
    assert "Off: they are told nothing" in page and "data-seen" not in page and "data-views" not in page
    done = _post(lea, "/account/messages/views", "/account/messages", share="1")
    assert done.headers["location"].endswith("m=views_on")
    app.state.runtime.messages._handled["views"]["lea"] = "2999-01-01T00:00:00Z"
    after = _write(app, "After")
    page = lea.get("/account/messages").text
    assert re.findall(r'data-seen="([^"]+)"', page) == [after.id] and before.id in page
    said = _post(lea, "/account/messages/seen", "/account/messages", ids=f"{after.id},nothing")
    assert said.status_code == 204 and _states(app, after)["lea"] == "seen"
    assert _console(app).get(f"{API}/account").json()["views"] is True  # the same for the consoles
    assert _post(lea, "/account/messages/views", "/account/messages", share="").status_code == 303
    assert _states(app, after)["lea"] == "unshared"
    _post(lea, "/account/messages/seen", "/account/messages", ids=after.id)
    assert app.state.runtime.messages.recipients(after.id)[0].seen is None
    assert lea.post("/account/messages/seen", data={"ids": after.id}).status_code == 403  # no token of the page


def test_an_account_without_messages_has_nothing_to_agree_to(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    zoe = _signed(app, "zoe", "203.0.113.10")
    assert "Say which messages I saw" not in zoe.get("/account/messages").text
    assert not app.state.runtime.messages.shares_views("zoe")


def test_the_copy_of_an_account_says_what_was_said(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    (console,) = _people(app, "lea")
    _agree(console)
    first, _second = _write(app, "One"), _write(app, "Two")
    _saw(console, first.id)
    with zipfile.ZipFile(BytesIO(_signed(app).get("/account/export").content)) as archive:
        copy = json.loads(archive.read("account.json"))
    assert copy["account"]["views"] is True
    assert [m.get("seen", "")[-4:] for m in copy["messages"]] == [":00Z", ""]


# -- the administrators' pages -----------------------------------------------------------------------------


def test_a_conversation_says_what_its_account_saw(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    (lea,) = _people(app, "lea")
    boss = _operator(app)
    assert "lea does not share which messages they saw" in boss.get("/admin/messages/with/lea").text
    _agree(lea)
    one = _write(app, "One", user="lea")
    page = boss.get("/admin/messages/with/lea").text
    assert "Not seen yet" in page and "does not share" not in page
    _saw(lea, one.id)
    assert "Not seen yet" not in (page := boss.get("/admin/messages/with/lea").text) and "· Seen" in page


def test_the_list_has_pages_and_opens_one_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(views, "PER_PAGE", 2)
    app = _bridge(tmp_path)
    boss = _operator(app)
    assert "Nothing was sent to everyone or to consoles you chose yet" in boss.get("/admin/messages/sent").text
    sent = [_write(app, f"Text {n}\nmore of {n}") for n in range(3)]
    page = boss.get("/admin/messages/sent").text
    assert "Text 2" in page and "more of 2" in page and "Text 0" not in page and 'rel="next"' in page
    page = boss.get("/admin/messages/sent", params={"of": sent[1].id, "fragment": "1"}).text
    assert "more of 1" in page and "more of 2" not in page and "<html" not in page
    page = boss.get("/admin/messages/sent?page=2").text
    assert "more of 0" in page and 'rel="prev"' in page and 'rel="next"' not in page
    for odd in ("page=0", "page=x", "page=99", "of=none"):
        assert boss.get(f"/admin/messages/sent?{odd}").status_code == 200


def test_the_statistics_share_only_what_is_known(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    lea, tom, _max = _people(app, "lea", "tom", "max")
    boss = _operator(app)
    assert "Nothing was announced over the last 12 weeks" in boss.get("/admin/statistics/messages").text
    for console in (lea, tom):
        _agree(console)
    poster = _write(app, "Poster", everyone=True, display="poster", expires="2999-01-01T00:00:00Z", level="important")
    _write(app, "Plain")
    _write(app, "Not an announcement", user="lea")
    _saw(lea, poster.id)
    store, every = app.state.runtime.messages, app.state.admin_pages.lantern.every_message()
    users = {u.name: u for u in app.state.accounts.users()}
    found = views.summary(store, every, users, datetime.now(UTC))
    assert found.messages == 2
    assert [(s.name[:5], s.messages, s.seen, s.sharing, s.percent) for s in found.displays] == [
        ("Brief", 1, 0, 2, 0),
        ("Full ", 1, 1, 2, 50),
    ]
    assert [(s.name[:6], s.seen) for s in found.levels] == [("Normal", 0), ("Import", 1)]
    assert views.summary(store, every, users, datetime(2999, 1, 1, tzinfo=UTC)).messages == 0
    page = boss.get("/admin/statistics/messages").text
    assert "50%" in page and "lea" not in _text(page).split("Messages sent")[-1]
    assert "/admin/statistics/messages" in boss.get("/admin/statistics").text


def test_the_views_are_for_who_reads_the_messages() -> None:
    for path in ("/admin/messages/sent", "/admin/statistics/messages"):
        assert may("admin", "GET", path) and not may("manager", "GET", path)
    assert may("manager", "GET", "/admin/statistics")


# -- an answer is told, and a message tried first -------------------------------------------------------------


def _asked(app: Any, **to: Any) -> Any:
    ask = {"kind": "answer", "choices": [{"id": "c1", "label": "Yes"}, {"id": "c2", "label": "No"}]}
    return _write(app, "Friday?", actions=[ask], **(to or {"everyone": True}))


def _answer(console: TestClient, message: Any, choice: str) -> None:
    done = console.put(f"{API}/messages/{message.id}/answer", json={"schema": 1, "choice": choice})
    assert done.status_code == 204, done.text


def test_an_answer_is_told_once_in_a_while_and_never_what_it_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _bridge(tmp_path)
    lea, tom = _people(app, "lea", "tom")
    everyone, own = _asked(app), _asked(app, user="lea")
    _answer(lea, everyone, "c1")
    _until(lambda: _events(app, "message_answered"))
    _answer(tom, everyone, "c2")
    _answer(lea, own, "c1")
    _answer(lea, own, "c1")  # the same again changes nothing
    _until(lambda: len(_events(app, "message_answered")) == 2)
    assert sorted(_events(app, "message_answered")) == [("lea", "", ""), ("lea", "announcement", "")]
    monkeypatch.setattr(store_module, "QUIET", 0.0)
    _answer(tom, everyone, "c1")
    _until(lambda: ("tom", "announcement", "") in _events(app, "message_answered"))


def test_a_message_is_tried_on_ones_own_account_before_it_goes_to_everyone(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    (lea, tom) = _people(app, "lea", "tom")
    boss = _operator(app)
    page = boss.get("/admin/messages/new").text
    assert "Send it to me first" in page and "<option>zoe" not in page and not re.search(r"<option selected>", page)
    form = {
        "title": "Kart",
        "body": "On **Friday**?",
        "action1": "answer",
        "action1_answer1": "Yes",
        "action1_answer2": "No",
    }
    for name in ("", "zoe", "nobody"):
        refused = _post(boss, "/admin/messages/new", "/admin/messages/new", **form, **{"try": "1"}, try_on=name)
        assert refused.status_code == 400 and "Choose your account" in refused.text
    wrong = _post(
        boss, "/admin/messages/new", "/admin/messages/new", body="x", display="poster", **{"try": "1"}, try_on="lea"
    )
    assert wrong.status_code == 400 and "needs an end" in wrong.text
    tried = _post(boss, "/admin/messages/new", "/admin/messages/new", **form, **{"try": "1"}, try_on="lea")
    assert tried.status_code == 200 and "Sent to lea alone" in tried.text
    assert 'value="Yes"' in tried.text and "On **Friday**?" in tried.text  # as it was, for everyone
    assert lea.get(f"{API}/messages").json()["items"][0]["actions"][0]["kind"] == "answer"
    assert tom.get(f"{API}/messages").json()["items"] == []
    assert _events(app, "message_sent") == [("lea", "a trial", "boss")]
    assert re.search(r"<option selected>lea", boss.get("/admin/messages/new").text)  # this browser remembers it
    assert _post(boss, "/admin/messages/new", "/admin/messages/new", **form).status_code == 303
    assert len(tom.get(f"{API}/messages").json()["items"]) == 1


def test_the_newest_stays_open_until_one_is_chosen(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    old = _write(app, "Old\nmore of the old one")
    page = boss.get("/admin/messages/sent").text
    follows = html.unescape(re.findall(r'data-live="([^"]+)"', page)[0])
    chosen = html.unescape(re.findall(r'data-live="([^"]+)"', boss.get(f"/admin/messages/sent?of={old.id}").text)[0])
    _write(app, "New\nmore of the new one")
    assert [text in boss.get(follows).text for text in ("more of the new one", "more of the old one")] == [True, False]
    assert [text in boss.get(chosen).text for text in ("more of the new one", "more of the old one")] == [False, True]


def test_the_accounts_of_a_message_have_their_own_page(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    store, boss = app.state.runtime.messages, _operator(app)
    names = [f"a{n:03d}" for n in range(60)]
    for name in names:
        app.state.accounts.create_user(name, presets.PRESETS["full"])
        if name < "a040":
            store.share_views(name, True)
    sent = _write(app, "Hello")
    for name in names[:30]:
        store.saw(name, [sent.id], f"2999-01-01T00:00:{name[2:]}Z")

    def shown(page: str) -> list[str]:
        return re.findall(r'href="/admin/messages/with/(a\d+)"', page)

    page, own = boss.get("/admin/messages/sent").text, f"/admin/messages/sent/{sent.id}"
    assert shown(page) == names[: views.FEW] and f'href="{own}"' in page and "See every account (61)" in page
    page = boss.get(own).text
    assert shown(page) == names[:25] and "1 to 25 of 61" in page
    assert shown(boss.get(f"{own}?page=3").text) == names[50:]
    assert shown(boss.get(f"{own}?q=a01").text) == names[10:20]
    assert shown(boss.get(f"{own}?kind=not_yet").text) == names[30:40]
    assert shown(boss.get(f"{own}?kind=unknown").text) == names[40:]
    assert shown(boss.get(f"{own}?sort=-seen").text) == names[29:4:-1]
    assert "With an answer" not in page and "<html" not in boss.get(f"{own}?fragment=1").text
    assert boss.get("/admin/messages/sent/none").headers["location"] == "/admin/messages/sent"
