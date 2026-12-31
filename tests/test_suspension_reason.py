# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A suspension says why and until when, and keeps the messages open unless somebody closes them (spec § 5.11):
given from the pages and the command line, read by the person suspended, and lifted by its date."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from lantern.server.accounts import Suspension

from lantern_bridge import people, suspending
from lantern_bridge.actions import Refused
from test_account_pages import _bridge, _operator, _signed
from test_admin import _csrf
from test_api_people import _open
from test_api_writing import _do
from test_cli_accounts import _run

LATER = "2999-01-01T12:00:00Z"
PAST = "2000-01-01T00:00:00Z"


def _post_state(boss: Any, address: str, **fields: str) -> Any:
    page = boss.get(address.rsplit("/", 1)[0] + "/access").text
    return boss.post(address, data={"csrf": _csrf(page), **fields})


def test_an_account_is_frozen_with_a_reason_and_an_end_from_its_page(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    accounts, boss = app.state.accounts, _operator(app)
    sent = _post_state(
        boss, "/admin/accounts/lea/state", state="frozen", reason="Back on Monday.\n", at=LATER, messages="1"
    )
    assert sent.status_code == 303
    kept = accounts.user("lea").suspension
    assert (kept.reason, kept.until, kept.messages, kept.language) == ("Back on Monday.", LATER, True, "en")
    page = boss.get("/admin/accounts/lea/access").text
    assert boss.get("/admin/static/suspension.js").status_code == 200
    assert "Back on Monday.</textarea>" in page and f'data-at="{LATER}"' in page
    # saved again with the box unticked: the same account, its messages closed
    _post_state(boss, "/admin/accounts/lea/state", state="frozen", reason="Back on Monday.", at=LATER)
    assert accounts.user("lea").suspension.messages is False
    _post_state(boss, "/admin/accounts/lea/state", state="active")
    assert accounts.user("lea").frozen is False and accounts.user("lea").suspension is None


@pytest.mark.parametrize(
    ("fields", "said"),
    [
        ({"reason": "é" * 300}, "too long"),
        ({"at": PAST}, "still to come"),
        ({"when": "soon"}, "day and a time"),
    ],
)
def test_what_cannot_be_kept_is_refused_and_stays_in_the_form(
    tmp_path: Path, fields: dict[str, str], said: str
) -> None:
    app = _bridge(tmp_path)
    boss = _operator(app)
    sent = _post_state(boss, "/admin/accounts/lea/state", state="frozen", messages="1", **fields)
    assert sent.status_code == 400 and said in sent.text
    assert app.state.accounts.user("lea").frozen is False


def test_a_console_is_suspended_with_a_reason_and_its_owner_reads_it(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    accounts, boss = app.state.accounts, _operator(app)
    device = accounts.issue("lea", "Kitchen Switch", ("library",))[1]
    sent = _post_state(
        boss, f"/admin/devices/{device.id}/suspend", state="suspended", reason="Lent to a friend.", messages="1"
    )
    assert sent.status_code == 303
    assert accounts.devices("lea")[0].suspension.reason == "Lent to a friend."
    assert "Lent to a friend." in _signed(app).get("/account").text


def test_the_end_is_said_as_a_time_not_as_markup(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    app.state.accounts.update_user("lea", state="frozen", suspension=Suspension(until=LATER))
    page = _signed(app).get("/account").text
    assert f'datetime="2999-01-01T12:00:00' in page and "&lt;time" not in page


def test_a_suspension_whose_date_passed_is_over_everywhere(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    accounts, boss = app.state.accounts, _operator(app)
    device = accounts.issue("lea", "Kitchen Switch", ("library",))[1]
    accounts.update_user("lea", state="frozen", suspension=Suspension(until=PAST))
    accounts.update_device(device.id, suspended=True, suspension=Suspension(until=PAST))
    assert people.suspensions(accounts) == []
    assert "frozen" not in boss.get("/admin/accounts/lea/access").text.split('id="state"')[0].split("<h1")[-1]
    assert "Lift the suspension" not in boss.get(f"/admin/devices/{device.id}/access").text


def test_messages_stay_open_unless_closed(tmp_path: Path) -> None:
    app = _bridge(tmp_path)
    accounts = app.state.accounts
    user = accounts.update_user("lea", scopes=("library", "messages"), state="frozen")
    assert suspending.messages_open(user)
    assert not suspending.messages_open(replace(user, suspension=Suspension(messages=False)))


def test_the_reason_takes_no_control_character() -> None:
    with pytest.raises(Refused):
        suspending.built("a\x07b", None, True, "en")
    assert suspending.built("  ", None, True, "en") == Suspension()


def test_the_api_takes_it_and_says_it(tmp_path: Path) -> None:
    app = _open(tmp_path)
    asked = {"reason": "Back on Monday.", "language": "en", "until": LATER, "messages": False}
    done = _do(app, "PATCH", "/accounts/zoe", {"state": "frozen", "suspension": asked})
    assert (done["state"], done["suspension"]) == ("frozen", asked)
    _do(app, "PATCH", "/accounts/zoe", {"state": "active", "suspension": asked}, status=400)
    _do(app, "PATCH", "/accounts/zoe", {"state": "frozen", "suspension": {"until": PAST}}, status=400)
    done = _do(app, "PATCH", "/accounts/zoe", {"state": "active"})
    assert (done["state"], done.get("suspension")) == ("active", None)


def test_the_command_line_takes_it(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _run(tmp_path, capsys, "account", "create", "lea")[0] == 0
    given = ("--reason", "Back on Monday.", "--until", LATER, "--no-messages")
    assert _run(tmp_path, capsys, "account", "freeze", "lea", *given)[0] == 0
    out = _run(tmp_path, capsys, "account", "list", "--json")[1]
    assert f'"until": "{LATER}"' in out and '"messages": false' in out
    code, _, err = _run(tmp_path, capsys, "account", "freeze", "lea", "--until", PAST)
    assert code == 1 and "still to come" in err
