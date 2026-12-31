# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The messages between an account and whoever runs the server: who reads them, who may write, what is kept."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.server.accounts import Suspension
from lantern.server.messages import StoredMessage

from lantern_bridge import backup
from lantern_bridge.__main__ import main
from lantern_bridge.account.pages import RIGHTS
from lantern_bridge.admin import presets
from lantern_bridge.admin.permissions import may
from lantern_bridge.config import ConfigError, Messages, parse_messages, parse_text
from lantern_bridge.messages import FILE, HANDLED, BridgeMessages, open_messages, typed
from test_account_pages import _bridge, _operator, _post, _signed
from test_admin import _csrf

API = "/api/lantern/v1"
OLD_FULL = tuple(s for s in presets.PRESETS["full"] if s != "messages")  # an account made before messages


def _console(app: Any, name: str = "lea", scopes: tuple[str, ...] = presets.PRESETS["full"]) -> TestClient:
    token, _ = app.state.accounts.issue(name, "Kitchen Switch", scopes)
    return TestClient(
        app, base_url="https://testserver", client=("203.0.113.50", 1), headers={"authorization": f"Bearer {token}"}
    )


def _say(client: TestClient, body: str) -> Any:
    """A message from the account's own page, as its form sends it."""
    page = client.get("/account/messages").text
    client_id = re.search(r'name="client_id" value="([^"]+)"', page)
    form = {
        "csrf": _csrf(client.get("/account/me").text),
        "client_id": client_id.group(1) if client_id else "",
        "body": body,
    }
    return client.post("/account/messages", data=form)


def _write(console: TestClient, body: str, client_id: str = "0123456789abcdef-1") -> Any:
    return console.post(f"{API}/messages", json={"schema": 1, "client_id": client_id, "body": body})


def _bodies(client: TestClient) -> list[str]:
    return [m["body"] for m in client.get(f"{API}/messages").json()["items"]]


def _events(app: Any, kind: str) -> list[tuple[str, str, str]]:
    return [(e.subject, e.detail, e.actor) for e in app.state.runtime.history.events() if e.kind == kind]


def _stored(user: str | None, body: str, created: str = "2026-12-20T10:00:00Z") -> StoredMessage:
    ident = f"m-{user}-{body}"
    sender = "account" if user else "server"
    return StoredMessage(ident, sender, user or "", user, ident, created, body)


def _until(found: Callable[[], object]) -> None:
    end = time.monotonic() + 5
    while not found():
        assert time.monotonic() < end, "nothing came"
        time.sleep(0.01)


# -- the settings ---------------------------------------------------------------


def test_the_settings_have_bounds_and_keep_what_they_do_not_know() -> None:
    assert parse_messages(None) == Messages()
    found = parse_messages({"enabled": False, "days": 7, "later": "x"})
    assert (found.enabled, found.days, found.kept) == (False, 7, 500)
    assert found.table()["later"] == "x"
    assert parse_text("").messages.enabled


@pytest.mark.parametrize(
    "raw", ["yes", {"enabled": 1}, {"days": 0}, {"days": 366}, {"days": True}, {"kept": "9"}, {"per_minute": 61}]
)
def test_a_setting_out_of_bounds_is_refused(raw: object) -> None:
    with pytest.raises(ConfigError):
        parse_messages(raw)


# -- a console, and the operator who answers ------------------------------------------


def test_a_console_writes_the_operator_is_told_without_the_text_and_answers(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, console = _operator(app), _console(app)
    assert console.get("/.well-known/lantern").json()["features"]["messages"] == 1
    assert _write(console, "The save of Moss Garden is gone").status_code in (200, 201)
    _until(lambda: _events(app, "message"))
    assert _events(app, "message") == [("lea", "Kitchen Switch", "")]
    assert "Moss Garden is gone" not in json.dumps([str(e) for e in app.state.runtime.history.events()])
    assert boss.get("/admin/api/badges").json()["messages"]["n"] == 1
    listed = boss.get("/admin/messages").text
    assert "The save of Moss Garden is gone" in listed and "to answer" in listed
    talk = boss.get("/admin/messages/with/lea").text
    assert "Kitchen Switch" in talk and "Nothing to answer" in talk
    sent = _post(boss, "/admin/messages/with/lea", "/admin/messages/with/lea", body="It is back.\r\nLook again.")
    assert sent.status_code == 303
    assert _bodies(console) == ["It is back.\nLook again.", "The save of Moss Garden is gone"]
    assert console.get(f"{API}/messages").json()["items"][0]["from"] == "server"
    assert "messages" not in boss.get("/admin/api/badges").json()
    assert _events(app, "message_sent") == [("lea", "", "boss")]


def test_several_messages_in_a_row_are_told_once_until_the_answer(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    console = _console(app)
    for n in range(3):
        _write(console, f"Part {n}", f"0123456789abcdef-{n}")
    app.state.accounts.messages._pool.submit(lambda: None).result()
    assert len(_events(app, "message")) == 1
    app.state.admin_pages.lantern.write_message("Read.", user="lea")
    _write(console, "Thanks", "0123456789abcdef-9")
    app.state.accounts.messages._pool.submit(lambda: None).result()
    assert len(_events(app, "message")) == 2


def test_a_conversation_is_settled_without_an_answer_until_the_person_writes_again(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, console = _operator(app), _console(app)
    _write(console, "Thank you!")
    page = boss.get("/admin/messages/with/lea").text
    last = re.search(r'name="last" value="([^"]+)"', page)
    assert last
    _write(console, "And one more thing", "0123456789abcdef-2")  # written while the operator was reading
    settle = {"csrf": _csrf(page), "last": last.group(1)}
    boss.post("/admin/messages/with/lea/settle", data=settle)
    assert app.state.runtime.messages.waiting() == 1
    last = re.search(r'name="last" value="([^"]+)"', boss.get("/admin/messages/with/lea").text)
    assert last
    assert boss.post("/admin/messages/with/lea/settle", data={**settle, "last": last.group(1)}).status_code == 303
    assert app.state.runtime.messages.waiting() == 0
    _write(console, "Sorry, again", "0123456789abcdef-3")
    assert app.state.runtime.messages.waiting() == 1


def test_an_announcement_reaches_the_accounts_of_today(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, lea = _operator(app), _console(app)
    done = _post(
        boss, "/admin/messages/new", "/admin/messages/new", body="Maintenance tonight", days="1", level="important"
    )
    assert done.status_code == 303
    assert _events(app, "message_sent") == [("", "to everyone", "boss")]
    first = lea.get(f"{API}/messages").json()["items"][0]
    assert first["body"] == "Maintenance tonight" and first["level"] == "important" and first["expires"]
    app.state.accounts.create_user("tom", presets.PRESETS["full"])
    assert _bodies(_console(app, "tom")) == []
    assert "Maintenance tonight" in boss.get("/admin/messages/sent").text
    assert "/admin/messages/sent" in boss.get("/admin/messages").text


@pytest.mark.parametrize("fields", [{"body": "  "}, {"body": "x" * 5000}, {"body": "ok", "days": "400"}])
def test_what_an_operator_writes_is_checked_and_given_back(tmp_path: Path, fields: dict[str, str]) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    for path in ("/admin/messages/new", "/admin/messages/with/lea"):
        refused = _post(boss, path, path, **fields)
        assert refused.status_code == 400 and 'role="alert"' in refused.text
        assert fields["body"] in refused.text
    assert app.state.runtime.messages.every() == []


def test_a_form_sent_twice_is_one_message(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    page = boss.get("/admin/messages/with/lea").text
    client_id = re.search(r'name="client_id" value="([^"]+)"', page)
    assert client_id
    form = {"csrf": _csrf(page), "client_id": client_id.group(1), "body": "Hello"}
    for _ in range(2):
        assert boss.post("/admin/messages/with/lea", data=form).status_code == 303
    assert len(app.state.runtime.messages.every()) == 1


def test_the_text_of_a_person_is_never_markup(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss, lea = _operator(app), _signed(app)
    _write(_console(app), "<img src=x onerror=alert(1)>")
    for client, path in ((boss, "/admin/messages"), (boss, "/admin/messages/with/lea"), (lea, "/account/messages")):
        text = client.get(path).text
        assert "<img src=x" not in text and "&lt;img src=x" in text


def test_a_manager_and_an_observer_do_not_read_them() -> None:
    for role in ("observer", "manager"):
        assert not may(role, "GET", "/admin/messages") and not may(role, "GET", "/admin/messages/with/lea")
    assert may("admin", "GET", "/admin/messages/with/lea") and may("admin", "POST", "/admin/messages/rights")


# -- the right, which nobody gains by itself --------------------------------------------


def test_an_account_and_a_console_from_before_gain_nothing_by_themselves(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    accounts = app.state.accounts
    accounts.create_user("old", OLD_FULL)
    accounts.create_user("older", OLD_FULL)
    console = _console(app, "old", OLD_FULL)
    boss = _operator(app)
    assert _write(console, "Hello?").status_code == 403
    page = boss.get("/admin/messages").text
    assert re.search(r'name="give\.old" checked', page) and re.search(r'name="give\.older" checked', page)
    assert 'name="give.zoe">' in page  # a guest: offered, not ticked
    assert 'name="give.lea"' not in page  # has it already
    done = _post(boss, "/admin/messages/rights", "/admin/messages", **{"give.old": "on"})
    assert done.status_code == 303
    assert set(accounts.user("old").scopes) == {*OLD_FULL, "messages"}
    assert "messages" not in accounts.user("older").scopes and accounts.user("zoe").scopes == ("library",)
    assert _events(app, "account_changed") == [("old", "right added: messages", "boss")]
    # the console paired before keeps what it was given: it has to pair again
    assert _write(console, "Hello?").status_code == 403
    assert "messages" not in accounts.devices("old")[0].scopes
    assert _write(_console(app, "old"), "Hello!").status_code in (200, 201)
    assert _post(boss, "/admin/messages/rights", "/admin/messages").status_code == 400


def test_the_presets_say_who_may_write() -> None:
    assert "messages" in presets.PRESETS["full"] and "messages" in presets.PRESETS["child"]
    assert "messages" not in presets.PRESETS["guest"]
    assert "messages" in RIGHTS


# -- the account's own page ----------------------------------------------------------------


def test_a_person_reads_and_writes_on_their_page_and_sees_nobody_else(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.accounts.create_user("tom", presets.PRESETS["full"])
    lea, tom = _signed(app), _signed(app, "tom", "203.0.113.10")
    lantern = app.state.admin_pages.lantern
    lantern.write_message("Your console is ready", user="lea", author="Robin")
    assert lantern.message_counts("lea")[1] == 1
    assert "Your console is ready" not in tom.get("/account/messages").text
    first = lea.get("/account/messages").text
    assert "Your console is ready" in first and "Robin" in first and 'class="pill ok"' in first
    assert lantern.message_counts("lea")[1] == 0  # shown, so read
    assert 'class="pill ok"' not in lea.get("/account/messages").text
    assert _say(lea, "Thanks!").status_code == 303
    assert app.state.runtime.messages.conversations()[0].last.body == "Thanks!"
    mine = app.state.runtime.messages.every()[0].id
    _post(tom, f"/account/messages/{mine}/remove", "/account/messages")
    assert "Your console is ready" in lea.get("/account/messages").text
    _post(lea, f"/account/messages/{mine}/remove", "/account/messages")
    assert "Your console is ready" not in lea.get("/account/messages").text
    assert lea.get("/account/messages?c=nonsense").status_code == 200


def test_the_page_says_why_an_account_cannot_write(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    zoe, lea = _signed(app, "zoe"), _signed(app, "lea", "203.0.113.10")
    page = zoe.get("/account/messages")
    assert page.status_code == 200 and "cannot read or write messages yet" in page.text
    refused = _say(zoe, "Hello")
    assert refused.status_code == 403 and app.state.runtime.messages.every() == []
    app.state.accounts.update_user("lea", state="frozen")
    assert "/account/messages" in lea.get("/account").text
    assert "<textarea" in lea.get("/account/messages").text  # a suspension keeps the messages open
    app.state.accounts.update_user("lea", state="frozen", suspension=Suspension(messages=False))
    assert "<textarea" not in lea.get("/account/messages").text


def test_the_page_has_the_limits_of_a_console(tmp_path: Path) -> None:
    app = _bridge(tmp_path, messages=Messages(per_minute=2))
    lea = _signed(app)
    for n in range(2):
        assert _say(lea, f"Part {n}").status_code == 303
    stopped = _say(lea, "Part 3")
    assert stopped.status_code == 429 and "Part 3" in stopped.text and "Too many messages" in stopped.text


# -- off, and what is erased -----------------------------------------------------------------


def test_off_the_feature_is_absent_and_what_was_written_stays(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.admin_pages.lantern.write_message("Kept", user="lea")
    app.state.accounts.close()
    app = _bridge_again(tmp_path, Messages(enabled=False))
    console, boss, lea = _console(app), _operator(app), _signed(app)
    assert console.get("/.well-known/lantern").json()["features"]["messages"] == 0
    assert console.get(f"{API}/messages").status_code == 404
    assert "Messages are off." in boss.get("/admin/messages").text
    assert _post(boss, "/admin/messages/new", "/admin/config", body="Hello").status_code == 409
    assert boss.get("/admin/messages/with/lea").status_code == 404
    assert lea.get("/account/messages").status_code == 404 and "/account/messages" not in lea.get("/account").text
    assert [m.body for m in app.state.accounts.messages.every()] == ["Kept"]
    app.state.accounts.delete_user("lea")
    assert app.state.accounts.messages.every() == []


def _bridge_again(tmp_path: Path, messages: Messages) -> Any:
    (tmp_path / "state" / "accounts.sqlite3").unlink()  # _bridge makes its accounts anew
    return _bridge(tmp_path, messages=messages)


def test_the_settings_page_turns_them_off_and_sets_their_life(tmp_path: Path) -> None:
    from test_admin_pages import _settings, _token

    client, path = _settings(tmp_path)
    page = client.get("/admin/config/messages").text
    assert 'name="messages" checked' in page
    client.post("/admin/config/messages", data={"csrf": _token(client), "name": "Shelf", "message_days": "30"})
    text = path.read_text(encoding="utf-8")
    found = parse_text(text).messages
    assert not found.enabled and found.days == 30


def test_a_deleted_account_takes_its_messages_from_the_pages_and_the_command_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = ["--config", str(tmp_path / "config.toml")]
    for name in ("lea", "tom"):
        assert main(["account", "create", *config, name]) == 0
    store = BridgeMessages(tmp_path)
    for name in ("lea", "tom"):
        store.add(_stored(name, f"From {name}"))
        store.settle(name, "x")
    store.close()
    assert main(["account", "delete", *config, "lea", "--yes"]) == 0
    capsys.readouterr()
    store = BridgeMessages(tmp_path)
    assert [m.user for m in store.every()] == ["tom"]
    assert json.loads((tmp_path / HANDLED).read_text())["handled"] == {"tom": "x"}
    store.close()


def test_what_is_too_old_goes_without_anybody_reading(tmp_path: Path) -> None:
    store = BridgeMessages(tmp_path)
    store.add(_stored("lea", "Long ago", "2020-01-01T00:00:00Z"))
    store.add(_stored("lea", "Of tomorrow", "2999-01-01T00:00:00Z"))
    store.tidy(90)
    assert [m.body for m in store.every()] == ["Of tomorrow"]
    store.close()


def test_the_bridge_erases_them_while_they_are_off(tmp_path: Path) -> None:
    app = _bridge(tmp_path, messages=Messages(enabled=False))
    app.state.accounts.messages.add(_stored("lea", "Long ago", "2020-01-01T00:00:00Z"))
    app.state.runtime.cycle(batch=1)
    assert app.state.accounts.messages.every() == []


def test_a_listener_that_fails_does_not_lose_the_message(tmp_path: Path) -> None:
    store = BridgeMessages(tmp_path)

    def broken(_user: str, _device: str) -> None:
        raise RuntimeError("no journal")

    store.wrote = broken
    store.add(_stored("lea", "Hello"))
    store.close()
    store = BridgeMessages(tmp_path)
    assert store.waiting() == 1
    store.close()


def test_a_file_of_a_newer_bridge_is_left_alone(tmp_path: Path) -> None:
    store = BridgeMessages(tmp_path)
    store.close()
    with sqlite3.connect(tmp_path / FILE) as db:
        db.execute("PRAGMA user_version = 99")
    db.close()
    before = (tmp_path / FILE).read_bytes()
    assert open_messages(tmp_path) is None
    assert (tmp_path / FILE).read_bytes() == before


@pytest.mark.parametrize("text", ['{"schema": 2, "handled": {"lea": "x"}, "more": 1}', "not json", '{"schema": true}'])
def test_the_settled_ones_of_a_newer_bridge_are_not_written_over(tmp_path: Path, text: str) -> None:
    (tmp_path / HANDLED).write_text(text, encoding="utf-8")
    store = BridgeMessages(tmp_path)
    store.add(_stored("lea", "Hello"))
    store.settle("lea", store.every()[0].id)
    store.forget("lea")
    store.close()
    assert (tmp_path / HANDLED).read_text(encoding="utf-8") == text


def test_the_files_are_private_and_keep_what_they_do_not_know(tmp_path: Path) -> None:
    (tmp_path / HANDLED).write_text('{"schema": 1, "later": 5}', encoding="utf-8")
    store = BridgeMessages(tmp_path)
    store.settle("lea", "x")
    store.close()
    assert json.loads((tmp_path / HANDLED).read_text()) == {"schema": 1, "later": 5, "handled": {"lea": "x"}}
    if os.name != "nt":  # Windows has no such modes
        assert [(tmp_path / f).stat().st_mode & 0o777 for f in (FILE, HANDLED)] == [0o600, 0o600]


def test_the_backup_does_not_hold_them(tmp_path: Path) -> None:
    store = BridgeMessages(tmp_path)
    store.add(_stored("lea", "Between us"))
    store.settle("lea", "x")
    config, out = tmp_path / "config.toml", tmp_path / "b.zip"
    config.write_text('uid = "d3b07384-d9a0-4c9b-8f3e-2f1a6c1f0b55"\n', encoding="utf-8")
    backup.make(tmp_path, config, out, now=1_000_000)
    store.close()
    with zipfile.ZipFile(out) as archive:
        assert not {FILE, HANDLED} & set(archive.namelist())
        assert all(b"Between us" not in archive.read(name) for name in archive.namelist())


def test_a_form_text_becomes_a_message_text() -> None:
    assert typed("  a\r\nb\rc \n") == "a\nb\nc"
