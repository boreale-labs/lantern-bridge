# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Every page of a child's account, and the games it is too young for: one too old, one whose age nobody knows yet,
right after a start that found the source of the ages out too."""

from __future__ import annotations

import json
import re
from html import unescape
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from lantern_bridge import wish_list
from lantern_bridge.admin import presets
from test_account_export import _taken
from test_account_pages import WORD, _browser, _post, _signed
from test_unknown_ages import CHILD, FROST, MOSS, Bridge

TIDE = "0100ABCD00030000"
PAGES = (
    "/account",
    "/account?fragment=opening",
    "/account/games",
    "/account/games?q=fros",
    "/account/games?q=calm",
    "/account/games?only=new",
    f"/account/game?platform=switch&title_id={FROST}",
    f"/account/game?platform=switch&title_id={TIDE}",
    f"/account/share?platform=switch&title_id={FROST}",
    "/account/find?q=fros",
    "/account/find?q=calm",
    "/account/wishes",
    "/account/follows",
    "/account/follows?q=fros",
    "/account/requests",
    "/account/sent",
    "/account/activity",
    "/account/status",
    "/account/notifications",
    "/account/messages",
    "/account/privacy",
    "/account/family",
    "/account/feeds",
    "/account/telemetry",
    "/account/app-backups",
    "/account/me",
    "/account/security",
)


def _walk(browser: TestClient) -> dict[str, str]:
    """What each page of the account says, those its pages lead to included."""
    said: dict[str, str] = {}
    left = list(PAGES)
    while left:
        path = left.pop(0)
        if path in said or len(said) > 200:
            continue
        reply = browser.get(path)
        said[path] = unescape(reply.text) if reply.headers.get("content-type", "").startswith(("text", "app")) else ""
        for link in re.findall(r'href="(/account[^"#]*)', reply.text):
            if not re.search(r"/(static|export|logout|lang)\b", link):
                left.append(unescape(link))
    return said


def _full(bridge: Bridge) -> Any:
    accounts = bridge.app.state.accounts
    accounts.update_user("kid", scopes=presets.PRESETS["full"])
    return accounts


def test_a_child_reads_nowhere_the_name_of_a_game_it_may_not_have(tmp_path: Path) -> None:
    before = Bridge(tmp_path)
    before.turn()
    accounts = _full(before)
    accounts.update_user("kid", rating_cap=None)  # before the limit, it found the game, wished for it and followed it
    kid = _signed(before.app, "kid")
    game = f"/account/game?platform=switch&title_id={FROST}"
    assert "Frost" in kid.get(game).text and "Frost" in kid.get("/account/games").text
    fields = {"platform": "switch", "ids": FROST, "id": FROST}
    assert _post(kid, "/account/game/wish", game, wished="yes", **fields).status_code == 303
    assert _post(kid, "/account/follows", game, do=f"yes:game:{FROST}").status_code == 303
    assert "Frost" in kid.get("/account/wishes").text and "Frost" in kid.get("/account/follows").text
    accounts.update_user("kid", rating_cap=CHILD)
    said = _walk(kid)
    assert any("Moss" in text for text in said.values()), "the pages show the games it may have"
    assert [path for path, text in said.items() if "Frost" in text] == []
    (followed,) = _taken(kid)[0]["notifications"]["follows"]
    assert followed["id"] == FROST and "name" not in followed
    assert [w.name for w in wish_list.wishes(accounts.sync, "kid")] == ["Frost"], "the wish itself is kept as it was"

    (tmp_path / "games" / f"Calm Tide [{TIDE}][v0].nsp").write_bytes(b"tide" * 9)
    again = Bridge(tmp_path, out=True)  # a cold start, and the ages cannot be read
    again.runtime.rescan()
    again.turn()
    assert set(again.apps("grown")) == {FROST, MOSS, TIDE} and set(again.apps("kid")) == {MOSS}
    kid = _browser(again.app)
    assert kid.post("/account/login", data={"name": "kid", "password": WORD}).status_code == 200
    said = _walk(kid)
    assert any("Moss" in text for text in said.values())
    assert [path for path, text in said.items() if re.search("Frost|Calm", text)] == []
    for title in (FROST, TIDE):
        for kind in ("icon", "banner"):
            assert kid.get(f"/account/game/{title}/image/{kind}").status_code == 404
    assert FROST not in json.dumps(kid.get("/account/find?q=fros").json())
