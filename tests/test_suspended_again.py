# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A suspended console that signs out and pairs again is recognised by its key and refused, until an operator lifts
the suspension (spec § 5.11, L-5.11-11 and L-5.11-12)."""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Any

from lantern import signatures as sig

from lantern_bridge import cli_accounts
from test_account_pages import _ask, _bridge, _operator, _post, _signed
from test_admin import _csrf

KEY = sig.DeviceKey(bytes([7] * 32)).public
PROTOCOL = "/api/lantern/v1"


def _suspended_then_gone(app: Any, user: str = "lea", name: str = "Kitchen Switch") -> str:
    """What signing out while suspended leaves behind; the id of the hold."""
    accounts = app.state.accounts
    device = accounts.issue(user, name, ("library",), key=KEY)[1]
    device = accounts.update_device(device.id, suspended=True)
    accounts.hold(device)
    accounts.revoke(device.id)
    return str(device.id)


def test_a_suspended_console_that_signs_out_leaves_its_key_behind(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    accounts = app.state.accounts
    key = sig.DeviceKey(bytes([7] * 32))
    token, device = accounts.issue("lea", "Switch", ("library",), key=key.public)
    accounts.update_device(device.id, suspended=True)
    console = _operator(app)
    url = f"https://bridge.lan{PROTOCOL}/account/devices/current"
    headers = {"Authorization": f"Bearer {token}"}
    sig.sign_request(key, "DELETE", url, headers, None)
    done = console.delete(url, headers=headers)
    assert done.status_code == 204, done.text
    assert [(h.id, h.user) for h in accounts.holds()] == [(device.id, "lea")]


def test_the_approval_page_refuses_it_and_lifts_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    accounts = app.state.accounts
    boss = _operator(app)
    held = _suspended_then_gone(app)
    entry = _ask(boss, key=KEY)
    page = boss.get(f"/admin/pair?code={entry.code}").text
    assert "cannot be approved until the suspension is lifted" in page
    assert 'value="approve"' not in page and 'value="refuse"' in page
    assert f"/admin/holds/{held}/release" in page
    # sent by hand all the same: refused, and no account is made for it
    csrf = _csrf(page)
    refused = boss.post(
        f"/admin/pairings/{entry.id}", data={"csrf": csrf, "decision": "approve", "user": "newcomer", "preset": "full"}
    )
    assert refused.status_code == 409 and entry.state == "pending" and accounts.user("newcomer") is None
    lifted = boss.post(f"/admin/holds/{held}/release", data={"csrf": csrf, "pair": entry.code})
    assert lifted.headers["location"] == f"/admin/pair?code={entry.code.replace('-', '')}"
    assert accounts.holds() == []
    page = boss.get(f"/admin/pair?code={entry.code}").text
    assert 'value="approve"' in page
    boss.post(
        f"/admin/pairings/{entry.id}", data={"csrf": csrf, "decision": "approve", "user": "lea", "preset": "full"}
    )
    assert entry.state == "approved"


def test_every_page_that_approves_says_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    _suspended_then_gone(app)
    _ask(boss, key=KEY)
    for path in ("/admin/pairings", "/admin/start"):
        page = boss.get(path)
        if "Kitchen Switch" in page.text:
            assert "cannot be approved until the suspension is lifted" in page.text, path


def test_a_console_with_a_new_key_is_warned_about(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    _suspended_then_gone(app)
    accounts = app.state.accounts
    accounts.update_user("zoe", state="frozen")
    entry = _ask(boss, key=sig.DeviceKey(bytes([8] * 32)).public)
    page = boss.get(f"/admin/pair?code={entry.code}").text
    assert "Something is suspended on these accounts" in page and "suspended: Kitchen Switch" in page
    assert "frozen account" in page and 'value="approve"' in page
    member = _signed(app)
    mine = member.get(f"/account/pair?code={entry.code}").text
    assert "One of your consoles is suspended" in mine and 'value="approve"' in mine


def test_nobody_lets_it_back_on_their_own_account(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    accounts = app.state.accounts
    _suspended_then_gone(app, user="zoe")  # held for another account: refused all the same
    member = _signed(app)
    entry = _ask(member, key=KEY)
    page = f"/account/pair?code={entry.code}"
    assert "your account cannot let it back in" in member.get(page).text
    sent = _post(member, "/account/pair", page, code=entry.code, decision="approve", **{"scope.library": "on"})
    assert sent.status_code == 403 and entry.state == "pending" and accounts.devices("lea") == []


def test_the_account_page_lists_it_and_lifts_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    accounts = app.state.accounts
    boss = _operator(app)
    held = _suspended_then_gone(app)
    page = boss.get("/admin/accounts/lea").text
    assert "Signed out while suspended" in page and "Kitchen Switch" in page
    done = boss.post(f"/admin/holds/{held}/release", data={"csrf": _csrf(page)})
    assert done.headers["location"] == "/admin/accounts/lea?m=device_changed"
    assert accounts.holds() == []
    assert "Signed out while suspended" not in boss.get("/admin/accounts/lea").text
    assert re.search(r"Kitchen Switch: active", str([e.detail for e in app.state.runtime.history.events()]))


def test_the_command_line_lists_it_and_lifts_it(tmp_path: Path, capsys: Any) -> None:
    app = _bridge(tmp_path)
    held = _suspended_then_gone(app)
    state = tmp_path / "state"
    args = argparse.Namespace(action="list", account=None, json=False, config=state / "config.toml")
    assert cli_accounts._device(args, app.state.accounts, state) == 0
    assert "suspended, signed out" in capsys.readouterr().out
    args = argparse.Namespace(action="resume", id=held, config=state / "config.toml")
    assert cli_accounts._device(args, app.state.accounts, state) == 0
    assert app.state.accounts.holds() == []
