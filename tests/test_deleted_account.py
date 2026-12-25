# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A deleted account leaves nothing in the bridge's folder, whoever deletes it: the pages, the API or a terminal."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lantern.uid import new_uid

from lantern_bridge.__main__ import main
from lantern_bridge.app import make_app
from lantern_bridge.config import ApiPlan, Config, load, save
from test_admin import PASSWORD, _csrf

NAME = "lea-of-the-attic"
#: The journal says that the account was deleted, and by whom; the event for the webhooks says it too.
SAID = {"activity.sqlite3:events", "api-events.sqlite3:events"}
#: The columns that hold the name of an account.
OWNER = {"user", "account", "username", "label"}


def _start(state: Path) -> Any:
    path = state / "config.toml"
    if not path.exists():
        save(path, Config(uid=new_uid(), name="Test shelf", api=ApiPlan(True, True, ())))
    return make_app(load(path), state, run=False, config_path=path)


def _stop(app: Any) -> None:
    app.state.webhooks.close()
    app.state.runtime.close()
    app.state.accounts.close()


def _tables(path: Path) -> list[str]:
    with sqlite3.connect(path) as db:
        rows = db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
        return [str(row[0]) for row in rows]


def _left(state: Path, device: str) -> set[str]:
    """Where the account or its console is still named."""
    found = set()
    for path in state.rglob("*"):
        if path.suffix == ".sqlite3":
            for table in _tables(path):
                with sqlite3.connect(path) as db:
                    cells = [cell for row in db.execute(f'SELECT * FROM "{table}"') for cell in row]
                if any(NAME in str(cell) or device in str(cell) for cell in cells):
                    found.add(f"{path.name}:{table}")
        elif path.is_file() and not path.name.endswith(("-wal", "-shm")) and NAME.encode() in path.read_bytes():
            found.add(path.name)
    return found


def _fill(state: Path, created: str, device: str) -> set[str]:
    """A line of the account in every table that has a place for one, those of tomorrow included."""
    filled = set()
    for path in state.rglob("*.sqlite3"):
        if path.name == "accounts.sqlite3":
            continue
        for table in _tables(path):
            if table == "destinations":  # their name is not a person's
                continue
            with sqlite3.connect(path) as db:
                columns = db.execute(f'PRAGMA table_info("{table}")').fetchall()
                names = {c[1] for c in columns}
                measured = path.name == "network.sqlite3"
                event = path.name == "api-events.sqlite3" and "body" in names
                owner = names & OWNER or ({"name"} if {"name", "created"} <= names else set())
                if not (owner or measured or event):
                    continue
                values: list[object] = []
                for _, name, kind, _, _, key in columns:
                    if name in owner:
                        values.append(f"Living room · {NAME}" if name == "label" else NAME)
                    elif name in ("created", "account_created", "born"):
                        values.append(created)
                    elif name == "kind":
                        values.append("console" if measured else "account")
                    elif name == "key":
                        values.append(f"device:{device}")
                    elif event and name == "type":
                        values.append("account.changed")
                    elif event and name == "body":
                        values.append(json.dumps({"data": {"count": 1, "items": [{"account": NAME}]}}))
                    elif kind.upper().startswith(("INT", "REAL")):
                        values.append(int(time.time()) if key else 1)
                    else:
                        values.append("x")
                db.execute(f'INSERT INTO "{table}" VALUES ({",".join("?" * len(values))})', values)
                filled.add(f"{path.name}:{table}")
    return filled


def _by_the_pages(app: Any) -> None:
    browser = TestClient(app, base_url="http://bridge", client=("127.0.0.1", 50000), follow_redirects=False)
    code = app.state.admin.setup_code()
    browser.post("/admin/setup", data={"code": code, "name": "boss", "password": PASSWORD})
    browser.post("/admin/login", data={"name": "boss", "password": PASSWORD})
    csrf = _csrf(browser.get(f"/admin/accounts/{NAME}").text)
    assert browser.post(f"/admin/accounts/{NAME}/delete", data={"csrf": csrf}).status_code == 303


def _by_the_api(app: Any) -> None:
    secret = app.state.accounts.tokens.create("Script", ("people.delete",), made_by="boss")[0]
    client = TestClient(app, base_url="http://bridge", client=("127.0.0.1", 50000))
    answer = client.delete(
        f"/api/bridge/v1/accounts/{NAME}", params={"confirm": NAME}, headers={"Authorization": f"Bearer {secret}"}
    )
    assert answer.status_code == 200


@pytest.mark.parametrize("way", ["pages", "api", "terminal"])
def test_nothing_is_left_of_a_deleted_account(tmp_path: Path, way: str) -> None:
    app = _start(tmp_path)
    accounts = app.state.accounts
    user = accounts.create_user(NAME, ("library", "requests"))
    _, device = accounts.issue(NAME, "Living room", ("library",))
    _stop(app)
    filled = _fill(tmp_path, user.created, device.id)
    assert {"mail.sqlite3:people", "network.sqlite3:usual", "requests.sqlite3:requests", "sync.sqlite3:items"} <= filled
    assert {"activity.sqlite3:machines", "api-events.sqlite3:events", "feeds.sqlite3:feeds"} <= filled
    assert filled <= _left(tmp_path, device.id)
    if way == "terminal":
        assert main(["account", "delete", "--config", str(tmp_path / "config.toml"), NAME, "--yes"]) == 0
    else:
        app = _start(tmp_path)
        (_by_the_pages if way == "pages" else _by_the_api)(app)
        _stop(app)
    assert _left(tmp_path, device.id) - SAID == set()
    with sqlite3.connect(tmp_path / "api-events.sqlite3") as db:
        kept = [body for (body,) in db.execute("SELECT body FROM events WHERE type = 'account.changed'")]
    assert kept and not any(re.search(NAME, body) for body in kept)


def test_another_console_whose_name_ends_the_same_stays(tmp_path: Path) -> None:
    _stop(_start(tmp_path))
    with sqlite3.connect(tmp_path / "activity.sqlite3") as db:
        for key, label in (("device:1", "TV · lea"), ("device:2", "TV · lea · zoe"), ("device:3", "TV · rosalea")):
            db.execute(
                "INSERT INTO machines (key, label, address, agent, first, last, requests, sent) "
                "VALUES (?, ?, '192.0.2.1', '', 1, 1, 1, 1)",
                (key, label),
            )
    app = _start(tmp_path)
    traffic, history = app.state.runtime.traffic, app.state.runtime.history
    traffic.forget("lea")
    assert {m.key for m in history.machines()} == {"device:2", "device:3"} == set(traffic.clients)
    _stop(app)
