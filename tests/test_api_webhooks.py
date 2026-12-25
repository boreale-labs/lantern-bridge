# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The webhooks through the API: how they do and what was sent, the gestures, and what is never said."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from lantern_bridge.api import BASE
from lantern_bridge.api.rights import MEMBER_RIGHTS, RIGHTS
from lantern_bridge.config import ApiPlan
from lantern_bridge.hook_store import Destination
from lantern_bridge.webhooks import Webhooks, _Answer
from test_account_pages import _bridge
from test_api_reading import _bearer, _client, _member
from test_api_writing import _do, _journal

#: Every address that acts here, for a webhook that is not there: the right it asks for, and a body it takes.
WRITES: dict[tuple[str, str], tuple[str, dict[str, Any] | None]] = {
    ("POST", "/webhooks/wh_none/test"): ("settings.write", None),
    ("POST", "/webhooks/wh_none/pause"): ("settings.write", None),
    ("POST", "/webhooks/wh_none/resume"): ("settings.write", None),
    ("POST", "/webhooks/wh_none/deliveries/1/again"): ("settings.write", None),
}
READS = ("/webhooks/wh_none", "/webhooks/wh_none/deliveries")


def _open(tmp_path: Path) -> tuple[Any, Webhooks, Destination]:
    app = _bridge(tmp_path, api=ApiPlan(True, True, tuple(MEMBER_RIGHTS)))
    hooks: Webhooks = app.state.webhooks
    return app, hooks, hooks.store.add("Lamp", "https://hooks.example.org/very-secret", ["backup.done"], ["10.1.2.3"])


def _refused(hooks: Webhooks, ident: str, code: int = 500) -> str | None:
    """The next call is made, and is not taken."""
    found, one = hooks.store.next_for(ident, time.time() + 1e9), hooks.store.destination(ident)
    assert found is not None and one is not None
    return hooks._settle(one, found[0], _Answer(code, "status"), 12)


@pytest.mark.parametrize("call", [*(("GET", path) for path in READS), *WRITES])
def test_each_asks_for_its_right_and_is_closed_to_members(tmp_path: Path, call: tuple[str, str]) -> None:
    app, (method, path) = _open(tmp_path)[0], call
    right = WRITES[call][0] if call in WRITES else "settings.read"
    client = _client(app)
    assert client.request(method, BASE + path).status_code == 401
    refused = client.request(method, BASE + path, headers=_bearer(app, *(r for r in RIGHTS if r != right)))
    assert refused.status_code == 403 and right in refused.json()["detail"]
    assert client.request(method, BASE + path, headers=_member(app)).status_code == 403
    assert client.request(method, BASE + path, headers=_bearer(app, right)).status_code == 404


def test_it_says_how_each_one_does_and_never_where_it_sends(tmp_path: Path) -> None:
    app, hooks, one = _open(tmp_path)
    hooks.store.record("backup.done", time.time(), "{}")
    (line,) = _do(app, "GET", "/webhooks", None, "settings.read")["items"]
    assert (line["name"], line["state"], line["trouble"], line["taken"], line["lost"]) == ("Lamp", "idle", False, 0, 0)
    _refused(hooks, one.id, 404)
    said = _do(app, "GET", f"/webhooks/{one.id}", None, "settings.read")
    assert (said["state"], said["problem"], said["code"], said["trouble"]) == ("failing", "status", 404, False)
    sent = _do(app, "GET", f"/webhooks/{one.id}/deliveries", None, "settings.read")
    assert sent["total"] == 1 and sent["items"][0]["tries"] == 1 and sent["items"][0]["next"] > sent["items"][0]["last"]
    everything = _bearer(app, *RIGHTS)
    for path in ("/webhooks", f"/webhooks/{one.id}", f"/webhooks/{one.id}/deliveries"):
        text = _client(app).get(BASE + path, headers=everything).text
        for secret in ("very-secret", "hooks.example.org", one.secret, "10.1.2.3"):
            assert secret not in text, path


def test_what_was_sent_is_read_by_pages(tmp_path: Path) -> None:
    app, hooks, one = _open(tmp_path)
    for _ in range(5):
        hooks.store.record("backup.done", time.time(), "{}")
    seen, cursor = [], ""
    for _ in range(3):
        page = _do(app, "GET", f"/webhooks/{one.id}/deliveries?page_size=2{cursor}", None, "settings.read")
        seen += [line["id"] for line in page["items"]]
        cursor = f"&cursor={page.get('next')}"
    assert seen == [5, 4, 3, 2, 1] and page["total"] == 5 and "next" not in page


def test_one_that_was_turned_off_is_turned_on_again_with_a_trial_and_nothing_old(tmp_path: Path) -> None:
    app, hooks, one = _open(tmp_path)
    for _ in range(3):
        hooks.store.record("backup.done", time.time(), "{}")
    assert _refused(hooks, one.id, 410) == "gone"
    said = _do(app, "GET", f"/webhooks/{one.id}", None, "settings.read")
    assert (said["state"], said["off_because"], said["code"], said["trouble"]) == ("off", "gone", 410, True)
    for path in ("test", "deliveries/1/again"):
        _do(app, "POST", f"/webhooks/{one.id}/{path}", None, "settings.write", status=409)
    said = _do(app, "POST", f"/webhooks/{one.id}/resume", None, "settings.write")
    assert said["state"] != "off" and "off_because" not in said
    waiting = [d.type for d in hooks.store.deliveries(one.id) if d.state == "waiting"]
    assert waiting == ["webhook.test"]
    _do(app, "POST", f"/webhooks/{one.id}/resume", None, "settings.write")  # on already: nothing more is sent
    assert len(hooks.store.deliveries(one.id)) == 4 and len(_journal(app, "settings")) == 1


def test_a_call_is_sent_again_and_a_webhook_is_paused(tmp_path: Path) -> None:
    app, hooks, one = _open(tmp_path)
    hooks.store.record("backup.done", time.time(), "{}")
    path = f"/webhooks/{one.id}/deliveries/1/again"
    _do(app, "POST", path, None, "settings.write", status=409)  # it has not left yet
    _refused(hooks, one.id)
    _do(app, "POST", path, None, "settings.write", status=202)
    assert (hooks.store.next_time(one.id), hooks.store.deliveries(one.id)[0].attempts) == (0.0, 1)
    assert _do(app, "POST", f"/webhooks/{one.id}/pause", None, "settings.write")["state"] == "paused"
    assert [d.state for d in hooks.store.deliveries(one.id)] == ["dropped"]
    _do(app, "POST", f"/webhooks/{one.id}/deliveries/{'9' * 30}/again", None, "settings.write", status=409)
