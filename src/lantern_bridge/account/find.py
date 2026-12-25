# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the search box (Ctrl K) of a person's own pages finds beside the pages: the games they may see and their
consoles, and nothing of what they may not: a game their age limit hides is not found, nor counted (shelf.py)."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from lantern_bridge.account.shelf import Asked
from lantern_bridge.admin.find import SHOWN, best
from lantern_bridge.finding import words

if TYPE_CHECKING:
    from lantern.server.accounts import User

    from lantern_bridge.account.pages import Space


def find(space: Space, user: User, asked: str, t: Callable[..., str]) -> list[dict[str, Any]]:
    """The groups that found something, as the script draws them (admin/find.py)."""
    sought = words(asked)
    if not sought:
        return []
    groups: list[dict[str, Any]] = []
    if space.browses(user):
        asks = " ".join(asked.split())
        found = space.shelves.browse(user, Asked(q=asks), {}, 1)
        games = found.titles[:SHOWN]
        drawn = space.icons(games)
        lines = [
            {
                "label": one.name,
                "href": "/account/game?" + urlencode({"platform": "switch", "title_id": one.title_id}),
                "initials": one.initials,
                "tone": one.tone,
                "image": f"/account/game/{one.title_id}/image/icon" if one.title_id in drawn else "",
            }
            for one in games
        ]
        if lines:
            more = "/account/games?" + urlencode({"q": asks}) if found.total > len(lines) else ""
            groups.append({"name": t("Games"), "icon": "library", "lines": lines, "more": more, "total": found.total})
    consoles = best(space.accounts.devices(user.name), lambda one: one.device, sought)
    if consoles:  # all of them: they are on one page, where each has its own place
        lines = [{"label": one.device, "href": f"/account#device-{one.id}"} for one in consoles[:SHOWN]]
        groups.append({"name": t("My devices"), "icon": "consoles", "lines": lines, "more": "", "total": len(consoles)})
    return groups
