# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""One gesture on several consoles or accounts: those ticked, or every one a search finds, and only those."""

from __future__ import annotations

import re
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient

from lantern_bridge import people
from test_admin import _admin, _client


def _fleet(client: TestClient, count: int = 60) -> list[Any]:
    accounts = client.app.state.accounts  # type: ignore[attr-defined]
    for name in ("ada", "ben"):
        accounts.create_user(name, ["library"])
    return [accounts.issue("ada" if n % 2 else "ben", f"Console {n:02d}", ["library"])[1] for n in range(count)]


def _form(client: TestClient, path: str) -> dict[str, str]:
    page = client.get(path).text
    bar = page[page.index("data-bulk") :]
    return dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', bar[: bar.index("</form>")]))


def _kept(client: TestClient) -> dict[str, bool]:
    return {d.device: d.suspended for d in client.app.state.accounts.devices()}  # type: ignore[attr-defined]


def _journal(client: TestClient, kind: str) -> list[Any]:
    return [e for e in client.app.state.runtime.history.events(1000) if e.kind == kind]  # type: ignore[attr-defined]


def test_the_consoles_ticked_are_suspended_then_back(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    fleet = _fleet(client, 4)
    form = _form(client, "/admin/devices") | {"ids": f"{fleet[0].id},{fleet[1].id},d_nobody"}
    done = client.post("/admin/devices/group", data=form | {"do": "suspend"})
    assert done.status_code == 303 and done.headers["location"] == "/admin/devices?m=devices_changed"
    assert [name for name, off in _kept(client).items() if off] == ["Console 01", "Console 00"]
    assert "The selected consoles were changed." in client.get(done.headers["location"]).text
    lines = _journal(client, "device_changed")
    assert {(e.subject, e.detail) for e in lines} == {
        ("ben", "Console 00: suspended"),
        ("ada", "Console 01: suspended"),
    }
    assert all(e.actor for e in lines)
    # the same again changes nothing, and says nothing
    again = client.post("/admin/devices/group", data=form | {"do": "suspend"})
    assert again.headers["location"] == "/admin/devices" and len(_journal(client, "device_changed")) == 2
    client.post("/admin/devices/group", data=form | {"do": "resume"})
    assert not any(_kept(client).values())


def test_all_of_them_means_those_the_search_finds_on_every_page(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    _fleet(client)
    form = _form(client, "/admin/devices?q=ada&page=2")
    assert form["q"] == "ada" and form["next"] == "/admin/devices?q=ada&amp;page=2"
    form |= {"all": "1", "next": "/admin/devices?q=ada&page=2", "do": "revoke"}
    done = client.post("/admin/devices/group", data=form)
    assert done.status_code == 303 and done.headers["location"] == "/admin/devices?q=ada&page=2&m=devices_revoked"
    kept = client.app.state.accounts.devices()  # type: ignore[attr-defined]
    assert len(kept) == 30 and {d.user for d in kept} == {"ben"}
    assert len(_journal(client, "revoked")) == 30


def test_all_of_them_is_refused_once_the_list_is_another(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    _fleet(client)
    form = _form(client, "/admin/devices") | {"all": "1", "do": "revoke"}
    client.app.state.accounts.issue("ada", "One more", ["library"])  # type: ignore[attr-defined]
    refused = client.post("/admin/devices/group", data=form)
    assert refused.status_code == 409 and "The list has changed since: nothing was done." in refused.text
    assert len(_kept(client)) == 61
    assert client.post("/admin/devices/group", data=form | {"mark": ""}).status_code == 409
    assert len(_kept(client)) == 61


def test_a_group_gesture_needs_a_known_verb_the_form_and_somebody_signed_in(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    fleet = _fleet(client, 2)
    form = _form(client, "/admin/devices") | {"ids": fleet[0].id}
    assert client.post("/admin/devices/group", data=form | {"do": "delete"}).status_code == 400
    assert client.post("/admin/accounts/group", data=form | {"do": "delete"}).status_code == 400
    assert client.post("/admin/devices/group", data=form | {"do": "revoke", "csrf": "x"}).status_code == 403
    # the way back is a page of this list, never an address somebody wrote
    for odd in ("https://example.org/", "//example.org", "/admin/library?x=1", "/admin/devices?x=//example.org"):
        done = client.post("/admin/devices/group", data=form | {"do": "suspend", "next": odd})
        assert done.headers["location"].startswith("/admin/devices") and "example.org" not in done.headers["location"]
        client.post("/admin/devices/group", data=form | {"do": "resume"})
    client.cookies.clear()
    assert "/login" in client.post("/admin/devices/group", data=form | {"do": "revoke"}).headers["location"]
    assert len(_kept(client)) == 2


def test_accounts_are_frozen_and_thawed_together(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    _fleet(client, 2)
    accounts = client.app.state.accounts  # type: ignore[attr-defined]
    form = _form(client, "/admin/accounts")
    done = client.post("/admin/accounts/group", data=form | {"ids": "ada,nobody", "do": "freeze"})
    assert done.headers["location"] == "/admin/accounts?m=accounts_changed"
    assert (accounts.user("ada").state, accounts.user("ben").state) == ("frozen", "active")
    form = _form(client, "/admin/accounts")
    client.post("/admin/accounts/group", data=form | {"all": "1", "do": "freeze"})
    assert {u.state for u in accounts.users() if u.name != "boss"} == {"frozen"}
    assert accounts.user("boss").state == "active"  # the only owner is never shut out, even among everybody
    assert len(_journal(client, "account_changed")) == 2  # one was so already
    client.post("/admin/accounts/group", data=form | {"ids": "ada,ben", "do": "thaw"})
    assert {u.state for u in accounts.users()} == {"active"}


def test_a_console_is_found_without_reading_the_others(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    fleet = _fleet(client, 6)
    accounts = client.app.state.accounts  # type: ignore[attr-defined]
    asked: list[str | None] = []
    every = accounts.devices

    def reading(user: str | None = None) -> Any:
        asked.append(user)
        return every(user)

    accounts.devices = reading
    found = people.device(accounts, fleet[3].id)
    assert found is not None and found.device == "Console 03" and asked == ["ada"]
    assert people.device(accounts, "d_nobody") is None and people.device(None, "d") is None


def test_who_is_here_is_the_same_asked_for_one_or_for_all(tmp_path: Path) -> None:
    client = _admin(_client(tmp_path))
    accounts = client.app.state.accounts  # type: ignore[attr-defined]
    accounts.create_user("ada", ["library"])
    _, here = accounts.issue("ada", "Here", ["library"])
    _, away = accounts.issue("ada", "Away", ["library"])
    traffic = client.app.state.runtime.traffic  # type: ignore[attr-defined]
    now = time.time()
    traffic.clients |= {
        f"device:{here.id}": SimpleNamespace(last=now),
        f"device:{away.id}": SimpleNamespace(last=now - 86400),
        "address:192.0.2.1": SimpleNamespace(last=now),
    }
    assert traffic.here() == {here.id} and traffic.online(here.id) and not traffic.online(away.id)
