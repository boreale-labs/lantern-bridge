# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The copy of an account's data: all that is kept of it, no secret, and nothing of anybody else."""

from __future__ import annotations

import io
import json
import re
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.models import RatingCap
from lantern.server.messages import StoredMessage, Subject
from lantern.server.title_requests import StoredRequest

from lantern_bridge.account import export
from lantern_bridge.admin import presets
from lantern_bridge.config import AccountPages, Messages
from test_account_pages import HERE, WORD, _bridge, _browser, _console, _link, _operator, _pair, _signed


def _taken(browser: TestClient) -> tuple[dict[str, Any], zipfile.ZipFile, bytes]:
    reply = browser.get("/account/export")
    assert reply.status_code == 200, reply.text
    assert reply.headers["content-type"] == "application/zip" and reply.headers["cache-control"] == "no-store"
    found = zipfile.ZipFile(io.BytesIO(reply.content))
    assert found.testzip() is None
    whole = b"".join(found.read(name) for name in found.namelist())
    return json.loads(found.read("account.json")), found, whole


def _message(ident: str, user: str | None, body: str, **more: Any) -> StoredMessage:
    fields = {"sender": "server", "by": "boss-of-the-server", "created": "2026-12-20T10:00:00Z", **more}
    return StoredMessage(id=ident, user=user, client_id=f"client-{ident}", body=body, **fields)


def test_the_copy_holds_the_account_its_devices_and_what_they_did(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.runtime.cycle()
    console = _console(app, _pair(app, "lea", "Switch", presets.PRESETS["full"]))
    file = console.get("/api/lantern/v1/apps?platform=switch").json()["items"][0]["file"]
    assert console.get(file).status_code == 200
    app.state.runtime.history.event("paired", "lea", "Switch", actor="boss-of-the-server")
    reply = _signed(app).get("/account/export")
    assert re.fullmatch(
        r'attachment; filename="lantern-account-lea-\d{4}-\d\d-\d\d\.zip"', reply.headers["content-disposition"]
    )
    doc, found, _ = _taken(_signed(app))
    assert found.namelist() == ["account.json"]
    assert doc["schema"] == export.SCHEMA == 1 and doc["server"]["name"] == "Test shelf"
    account = doc["account"]
    assert account["name"] == "lea" and account["state"] == "active" and "saves" in account["scopes"]
    assert account["sign_in"] == {
        "password": True,
        "two_factor": None,
        "passkeys": [],
        "single_sign_on": None,
        "proxy": None,
    }
    (device,) = doc["devices"]
    assert device["name"] == "Switch" and "library" in device["scopes"] and device["last_used"]
    assert device["traffic"]["address"] == "203.0.113.50" and device["traffic"]["sent"] >= 400
    assert [day["sent"] >= 400 for day in device["traffic"]["days"]] == [True]
    download, signed_in = doc["activity"]
    assert signed_in["kind"] == "signed_in" and download["kind"] == "download"
    assert download["title_id"] == "0100ABCD00020000" and download["device"] == "Switch"
    (went,) = download["files"]
    assert (went["part"], went["id"], went["version_code"], went["sent"]) == ("base", "0100ABCD00020000", 0, 400)
    assert went["last"]
    assert [(e["kind"], e["detail"]) for e in doc["journal"]] == [("paired", "Switch")]
    assert doc["messages"] == doc["requests"] == doc["saves"] == doc["invitations"] == []


def test_no_secret_and_nobody_else_is_in_the_copy(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    accounts = app.state.accounts
    token = _pair(app, "lea", "Switch", presets.PRESETS["full"])
    _pair(app, "zoe", "Console of Zoe", ("library",))
    until = (datetime.now(UTC) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    mine = accounts.create_invitation("lea", ("library",), until, 1, note="a word between operators")
    accounts.create_invitation("zoe", ("library",), until, 1)
    how: dict[str, Any] = {"made_by": "boss-of-the-server", "member_rights": ("library.read",)}
    opens, _ = accounts.tokens.create("Mine", ["library.read"], owner=accounts.user("lea"), **how)
    accounts.tokens.create("Of zoe", ["library.read"], owner=accounts.user("zoe"), **how)
    accounts.tokens.create("Of the bridge", ["status.read"], made_by="boss-of-the-server")
    messages = accounts.messages
    messages.add(_message("m1", "lea", "Hello Lea"))
    messages.add(_message("m2", "zoe", "Only for Zoe"))
    messages.add(_message("m3", None, "To those of today"), to=["lea", "zoe"])
    messages.add(_message("m4", None, "To Zoe alone"), to=["zoe"])
    history = app.state.runtime.history
    history.event("account_changed", "zoe", "about Zoe", actor="lea")
    history.event("source_down", "lea", "a source that has the same name")
    history.event("account_changed", "lea", "of an older account of that name", now=1000.0)
    browser = _signed(app)
    waiting = _link(app)
    doc, _, whole = _taken(browser)
    entry = next(e for e in json.loads(app.state.people.path.read_text())["people"] if e["name"] == "lea")
    device = accounts.devices("lea")[0]
    secrets = [
        token,
        opens,
        device.token_hash,
        mine.code,
        entry["hash"],
        entry["stamp"],
        entry["link"]["hash"],
        waiting,
        WORD,
    ]
    for secret in [*secrets, browser.cookies["lb_signed"]]:
        assert secret and str(secret).encode() not in whole
    for other in (b"zoe", b"Zoe alone", b"boss-of-the-server", b"between operators", b"same name", b"of that name"):
        assert other not in whole.lower() and other not in whole, other
    assert [m["body"] for m in doc["messages"]] == ["Hello Lea", "To those of today"]
    (invitation,) = doc["invitations"]
    assert invitation["id"] == mine.id and invitation["devices"] == 1 and invitation["used"] == 0
    (made,) = doc["api_tokens"]
    assert made["name"] == "Mine" and made["rights"] == ["library.read"] and made["expires"] > made["created"]
    assert doc["journal"] == []


def test_the_messages_say_who_wrote_and_what_was_removed_or_read(tmp_path: Path) -> None:
    app = _bridge(tmp_path, messages=Messages(enabled=False))  # off: what was written is still kept, so still given
    messages = app.state.accounts.messages
    first = messages.add(_message("m1", "lea", "From me", sender="account", by="lea", device="Switch"))
    messages.add(_message("m2", "lea", "The answer", author="The team"))
    messages.hide("lea", "m1")
    messages.mark_read("lea", first.seq)
    doc, _, _ = _taken(_signed(app))
    one, two = doc["messages"]
    assert (one["from"], one["device"], one["removed"], one["read"]) == ("account", "Switch", True, True)
    assert (two["from"], two["author"], two["removed"], two["read"]) == ("server", "The team", False, False)


def test_a_title_the_age_limit_hides_is_not_given_away(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.runtime.cycle()
    console = _console(app, _pair(app, "lea", "Switch", ("library",)))
    file = console.get("/api/lantern/v1/apps?platform=switch").json()["items"][0]["file"]
    assert console.get(file).status_code == 200
    subject = Subject("title", "switch", "0100ABCD00020000")
    app.state.accounts.messages.add(_message("m1", "lea", "About a game", subject=subject))
    browser = _signed(app)
    doc, _, _ = _taken(browser)
    assert doc["messages"][0]["subject"] == {"kind": "title", "platform": "switch", "id": "0100ABCD00020000"}
    app.state.accounts.update_user("lea", rating_cap=RatingCap(age=7, unrated="hide"))
    doc, _, whole = _taken(browser)
    assert doc["account"]["rating_cap"] == {"age": 7, "unrated": "hide"}
    assert [line["kind"] for line in doc["activity"]] == ["signed_in"] and "subject" not in doc["messages"][0]
    assert b"0100ABCD00020000" not in whole and b"Moss" not in whole


def test_the_backups_come_whole_with_the_requests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from lantern_bridge.config import AerofoilSource
    from test_aerofoil import _save

    monkeypatch.setenv("AERO_PASSWORD", "x")
    source = AerofoilSource("aero", "https://aero.example.org", user="u", password_env="AERO_PASSWORD")
    app = _bridge(tmp_path, sources=[source])
    runtime = app.state.runtime
    monkeypatch.setattr(runtime.saves.logins, "of", lambda _: None)
    save, data = _save("device")
    gone, more = _save("bcat")
    runtime.saves.inner.keep("lea", save, data)
    runtime.saves.inner.keep("lea", gone, more)
    runtime.saves.inner._archive_path(gone.save_id).unlink()  # its file was lost: the copy says so and goes on
    other, theirs = _save("account")
    runtime.saves.inner.keep("zoe", other, theirs)
    for ident, user in (("r1", "lea"), ("r2", "zoe")):
        runtime.requests.add(StoredRequest(ident, user, "switch", "0100ABCD00030000", "open", "2026-12-20T10:00:00Z"))
    doc, found, _ = _taken(_signed(app))
    name = f"saves/{save.save_id}.zip"
    assert sorted(found.namelist()) == ["account.json", name] and found.read(name) == data
    assert {s["save_id"]: s["file"] for s in doc["saves"]} == {save.save_id: name, gone.save_id: None}
    assert [r["id"] for r in doc["requests"]] == ["r1"]


def test_the_copy_needs_the_session_of_the_account(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    assert _browser(app).get("/account/export").headers["location"] == "/account/login"
    boss = _operator(app)
    assert boss.get(f"{HERE}/account/export").headers["location"] == "/account/login"
    assert _browser(app, "http://bridge.example.org", "192.168.1.9").get("/account/export").status_code == 403


def test_the_copies_are_counted_for_each_account(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    browser = _signed(app)
    codes = [browser.get("/account/export").status_code for _ in range(7)]
    assert codes == [200] * 6 + [429]
    assert _signed(app, "zoe", "198.51.100.1").get("/account/export").status_code == 200


def test_the_page_offers_the_copy_and_a_frozen_account_has_it_too(tmp_path: Path) -> None:
    app = _bridge(tmp_path, account_pages=AccountPages(activity_days=0))
    browser = _signed(app)
    app.state.accounts.update_user("lea", state="disabled")
    assert 'href="/account/export"' in browser.get("/account/me").text
    doc, _, _ = _taken(browser)
    assert doc["account"]["state"] == "disabled" and doc["activity"] == []
