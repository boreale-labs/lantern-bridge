# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the search box (Ctrl K) finds beside the pages: games, homebrew, accounts, consoles, sources and
settings, in one answer.

With a thousand consoles nobody goes through a list to reach one of them. Each group holds what the operator may open
and nothing else (permissions.py), the best answers first, and says where the rest of them is.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlencode

from lantern_bridge.admin import settings
from lantern_bridge.admin.permissions import may
from lantern_bridge.finding import plain, rank, words

if TYPE_CHECKING:
    from lantern_bridge.admin import Admin

SHOWN = 5  # answers of one group; the last line of the group leads to the others


def best[T](things: Iterable[T], text: Callable[[T], str], sought: list[str]) -> list[T]:
    """Those whose text has every word, the closest first; two as close stay as they came."""
    found = [(r, n, one) for n, one in enumerate(things) if (r := rank(plain(text(one)), sought)) is not None]
    return [one for _, _, one in sorted(found, key=lambda x: x[:2])]


def find(
    admin: Admin,
    role: str | None,
    asked: str,
    topics: Sequence[settings.Topic],
    t: Callable[..., str],
    *,
    hidden: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """The groups that found something, as the script draws them: a name, its lines, and the list with all of them."""
    sought = words(asked)
    if not sought:
        return []
    runtime, accounts, q = admin.runtime, admin.lantern.accounts, urlencode({"q": " ".join(asked.split())})
    groups: list[dict[str, Any]] = []

    def group(name: str, icon: str, page: str, lines: list[dict[str, Any]], total: int) -> None:
        if lines:
            more = f"{page}?{q}" if total > len(lines) else ""
            groups.append({"name": t(name), "icon": icon, "lines": lines, "more": more, "total": total})

    if may(role, "GET", "/admin/library"):
        titles = runtime.browser.catalog().titles
        by_id = titles.get(sought[0].upper()) if len(sought) == 1 else None
        games = [by_id] if by_id is not None else best(titles.values(), lambda one: one.name, sought)
        lines = []
        for one in games[:SHOWN]:
            sheet = runtime.projection.title(one.title_id)
            href = f"/admin/library/{one.title_id}"
            image = f"{href}/image/icon" if sheet is not None and sheet.icon is not None else ""
            lines.append(
                {"label": one.name, "hint": one.title_id, "href": href, "initials": one.initials}
                | {"tone": one.tone, "image": image}
            )
        group("Games", "library", "/admin/library", lines, len(games))
    if may(role, "GET", "/admin/homebrew"):
        apps = best(runtime.projection.library.homebrew(()), lambda one: f"{one.name} {one.id}", sought)
        lines = [{"label": one.name, "hint": one.version, "href": "/admin/homebrew"} for one in apps[:SHOWN]]
        group("Homebrew", "homebrew", "/admin/homebrew", lines, len(apps))
    if accounts is not None and may(role, "GET", "/admin/accounts"):
        people = best(accounts.users(), lambda one: one.name, sought)
        lines = [
            {"label": one.name, "href": f"/admin/accounts/{quote(one.name, safe='')}", "avatar": one.name[:1].upper()}
            for one in people[:SHOWN]
        ]
        group("Accounts", "accounts", "/admin/accounts", lines, len(people))
    if accounts is not None and may(role, "GET", "/admin/devices"):
        devices = best(accounts.devices(), lambda one: f"{one.device} {one.user}", sought)
        lines = [{"label": one.device, "hint": one.user, "href": f"/admin/devices/{one.id}"} for one in devices[:SHOWN]]
        group("Consoles", "consoles", "/admin/devices", lines, len(devices))
    if may(role, "GET", "/admin/sources"):
        sources = best(admin.config.sources, lambda one: one.id, sought)
        lines = [
            {"label": one.id, "href": f"/admin/sources#source-{quote(one.id, safe='')}"} for one in sources[:SHOWN]
        ]
        group("Sources", "sources", "/admin/sources", lines, len(sources))
    if topics:
        fields = settings.search(asked, topics, t, hidden)
        lines = [
            {
                "label": t(one.field.label if one.field else one.topic.label),
                "hint": t(one.topic.label) if one.field else "",
                "href": one.href,
            }
            for one in fields[:SHOWN]
        ]
        group("Settings", "settings", "/admin/config", lines, len(fields))
    return groups
