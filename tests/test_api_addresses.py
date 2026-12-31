# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A token limited to some addresses, what the journal keeps of a refusal, and how a token is narrowed."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from lantern_bridge.__main__ import main
from lantern_bridge.api import addresses
from lantern_bridge.api import tokens as kept
from lantern_bridge.api.tokens import TokenError, TokenStore
from lantern_bridge.config import save
from test_account_pages import _operator, _post
from test_api import STATUS, TOKEN, _bearer, _client, _quiet, _store
from test_token_pages import PAGE, _make, _on, _secret

__all__ = ["_quiet"]
LIMIT = "/admin/config/api/limit"


def _from(client: TestClient, host: str) -> TestClient:
    return TestClient(client.app, base_url="http://bridge", client=(host, 1), raise_server_exceptions=False)


def _lines(client: TestClient, kind: str) -> list[tuple[str, str, str]]:
    events = client.app.state.runtime.history.events()  # type: ignore[attr-defined]
    return [(e.subject, e.detail, e.actor) for e in events if e.kind == kind]


@pytest.mark.parametrize(
    ("networks", "address", "taken"),
    [
        ((), "203.0.113.9", True),
        (("192.168.1.9",), "192.168.1.9", True),
        (("192.168.1.9",), "192.168.1.10", False),
        (("192.168.1.0/24",), "192.168.1.200", True),
        (("192.168.1.0/24",), "::ffff:192.168.1.200", True),
        (("fd00::/8",), "fd00::7", True),
        (("fd00::/8",), "192.168.1.9", False),
        (("192.168.1.0/24",), "?", False),
    ],
)
def test_an_address_is_taken_or_not(networks: tuple[str, ...], address: str, taken: bool) -> None:
    assert addresses.allows(networks, address) is taken


def test_a_list_has_one_form_and_only_narrows() -> None:
    assert addresses.parse("192.0.2.7/24, 192.0.2.7\n192.0.2.7/32 fd00::1") == ("192.0.2.0/24", "192.0.2.7", "fd00::1")
    for wrong in ("example.org", "192.0.2.300", "fe80::1%eth0"):
        with pytest.raises(ValueError):
            addresses.parse(wrong)
    assert addresses.narrows(("192.0.2.7",), ())
    assert addresses.narrows(("192.0.2.0/28",), ("192.0.2.0/24",))
    assert not addresses.narrows((), ("192.0.2.0/24",))
    assert not addresses.narrows(("192.0.2.0/23",), ("192.0.2.0/24",))
    assert not addresses.narrows(("fd00::/8",), ("192.0.2.0/24",))


def test_a_token_is_taken_from_its_addresses_only_and_the_journal_says_it_once_a_day(tmp_path: Path) -> None:
    client = _client(tmp_path, host="192.168.1.9")
    secret = _store(client).create("Script", ["status.read"], made_by="boss", networks="192.168.1.9")[0]
    headers = _bearer(secret)
    assert client.get(STATUS, headers=headers).status_code == 200
    assert client.get(TOKEN, headers=headers).json()["networks"] == ["192.168.1.9"]
    other = _from(client, "192.168.1.10")
    for _ in range(3):
        refused = other.get(STATUS, headers=headers)
        assert refused.status_code == 403 and refused.json()["code"] == "forbidden"
    assert _lines(client, "token_refused") == [("Script", "address 192.168.1.10", "API: Script")]
    assert _store(client).page()[0].address == "192.168.1.9"  # a refused call is not a use


def test_a_missing_right_is_a_line_too_once_a_day(tmp_path: Path) -> None:
    client = _client(tmp_path)
    headers = _bearer(_store(client).create("Script", ["library.read"], made_by="boss")[0])
    for _ in range(3):
        assert client.get(STATUS, headers=headers).status_code == 403
    assert _lines(client, "token_refused") == [("Script", "right status.read", "API: Script")]
    assert "networks" not in client.get(TOKEN, headers=headers).json()


def test_a_token_is_narrowed_and_never_widened(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / kept.FILE)
    token = store.create("Script", ["status.read", "library.read"], made_by="boss", networks="192.0.2.0/24")[1]
    for how, field in (
        ({"rights": ["status.read", "files.delete"]}, "rights"),
        ({"rights": []}, "rights"),
        ({"networks": ""}, "networks"),
        ({"networks": "198.51.100.1"}, "networks"),
        ({"networks": "elsewhere"}, "networks"),
    ):
        with pytest.raises(TokenError) as refused:
            store.narrow(token.id, **how)
        assert refused.value.field == field
    changed = store.narrow(token.id, rights=["status.read"], networks="192.0.2.7")
    assert changed is not None
    assert (changed[1].rights, changed[1].networks) == (("status.read",), ("192.0.2.7",))
    assert store.get(token.id) == changed[1]
    assert store.narrow("t_nothing", rights=["status.read"]) is None
    store.close()


def test_a_file_of_the_schema_before_gets_the_column_and_keeps_its_tokens(tmp_path: Path) -> None:
    path = tmp_path / kept.FILE
    store = TokenStore(path)
    secret = store.create("Script", ["status.read"], made_by="boss")[0]
    store.close()
    with sqlite3.connect(path) as db:
        for column in ("networks", "sources", "accounts"):
            db.execute(f"ALTER TABLE tokens DROP COLUMN {column}")
        db.execute("PRAGMA user_version = 2")
    store = TokenStore(path)
    found = store.find(secret)
    assert found is not None and found.networks == () and found.rights == ("status.read",)
    store.close()


def test_the_pages_limit_a_token_show_its_card_and_narrow_it(tmp_path: Path) -> None:
    app = _on(tmp_path)
    boss = _operator(app)
    assert "Not an address or a network" in _make(boss, **{"from": "elsewhere"}).text
    made = _make(boss, kind="automation", **{"from": "192.168.1.0/24"})
    _secret(made.text)
    token = app.state.accounts.tokens.everyone()[0]
    assert token.networks == ("192.168.1.0/24",)
    card = f"{PAGE}/token/{token.id}"
    assert card in boss.get(PAGE).text
    shown = boss.get(card).text
    assert "Status screen" in shown and "192.168.1.0/24" in shown and "API token created" in shown
    wider = _post(boss, LIMIT, card, id=token.id, **{"from": "", "right.status.read": "on"})
    assert wider.status_code == 400 and "only narrowed" in wider.text
    fields = {"id": token.id, "from": "192.168.1.9", "right.status.read": "on"}
    assert _post(boss, LIMIT, card, **fields).headers["location"] == f"{card}?m=token_narrowed"
    token = app.state.accounts.tokens.get(token.id)
    assert (token.rights, token.networks) == (("status.read",), ("192.168.1.9",))
    assert [e.kind for e in app.state.runtime.history.events()].count("token_narrowed") == 1
    assert boss.get(f"{PAGE}/token/t_nothing").headers["location"] == PAGE


def test_the_command_line_limits_and_narrows_a_token(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    client = _client(tmp_path)
    path = tmp_path / "config.toml"
    save(path, client.app.state.runtime.config)  # type: ignore[attr-defined]
    how = ["--config", str(path)]
    assert main(["token", "create", "Script", "--from", "192.0.2.0/24", "--template", "automation", *how]) == 0
    token = _store(client).everyone()[0]
    assert token.networks == ("192.0.2.0/24",)
    assert main(["token", "narrow", token.id, "--from", "192.0.2.7", "--drop", "sources.scan", *how]) == 0
    token = _store(client).everyone()[0]
    assert token.networks == ("192.0.2.7",) and "sources.scan" not in token.rights
    assert main(["token", "narrow", token.id, "--from", "198.51.100.1", *how]) == 1
    assert main(["token", "narrow", token.id, *how]) == 1
    capsys.readouterr()
    assert main(["token", "list", *how]) == 0
    assert "192.0.2.7" in capsys.readouterr().out
