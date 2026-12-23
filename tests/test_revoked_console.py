# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A console that leaves takes what it shared with it, and nothing of what the account keeps."""

from __future__ import annotations

from pathlib import Path

import pytest

import test_app_backups as backups
import test_telemetry as shared
from lantern_bridge.config import AerofoilSource
from test_account_pages import _bridge, _post, _signed
from test_aerofoil import _save

API = "/api/lantern/v1"


@pytest.mark.parametrize("how", ["itself", "the account"])
def test_a_console_revoked_leaves_what_the_account_keeps_to_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    monkeypatch.setenv("AERO_PASSWORD", "x")
    source = AerofoilSource("aero", "https://aero.example.org", user="u", password_env="AERO_PASSWORD")
    app = _bridge(tmp_path, sources=[source])
    runtime = app.state.runtime
    monkeypatch.setattr(runtime.saves.logins, "of", lambda _: None)
    old, new = shared._full(app, name="Old"), shared._full(app, name="New")
    assert shared._send(old, apps=shared.APPS).status_code < 300 and shared._kept(new) != []
    data = backups._seal()
    sent = backups._send(old, data)
    assert sent.status_code == 201
    ident = sent.json()["backup_id"]
    save, packed = _save("device")
    runtime.saves.inner.keep("lea", save, packed)
    asked = old.post(f"{API}/requests", json={"schema": 1, "platform": "switch", "title_id": "0100ABCD00030000"})
    assert asked.status_code == 201

    if how == "itself":
        assert old.delete(f"{API}/account/devices/current").status_code == 204
    else:
        (device,) = [d for d in app.state.accounts.devices("lea") if d.device == "Old"]
        assert _post(_signed(app), f"/account/devices/{device.id}/signout").status_code == 303
    assert old.get(f"{API}/account").status_code == 401

    assert shared._kept(new) == []  # what it shared left with it
    assert backups._ids(new) == [ident]
    assert new.get(f"{API}/app-backups/{backups.GUARD}/{ident}").content == data
    assert [s["save_id"] for s in new.get(f"{API}/saves?platform=switch").json()["saves"]] == [save.save_id]
    assert [r["title_id"] for r in new.get(f"{API}/requests").json()["requests"]] == ["0100ABCD00030000"]
