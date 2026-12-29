# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What a feed holds: what its person's consoles show, and nothing more.

The strictest age limit there is on the person holds, the account's or that of any of their consoles, as for the tokens
of the API: an address does not say which console it stands for. What left the library leaves the feed.

What came for one game within an hour is one entry: a game often comes with its update and its DLC, in several passes.
Its id is made of the game and of when the first of them came, dates the journal keeps for good: an entry that changes
(another DLC, a better name) stays the same one, and a reader does not show it twice.

The feed of the operators holds what needs attention (``problems.py``), an entry for each problem, which says when it
is over. An operator reads there what the home page would show them, without a name.

A maintenance is one entry too, from when people are told of it (``maintenance_notices.py``) until thirty days after.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from itertools import islice
from typing import TYPE_CHECKING

from lantern.models import RatingCap
from lantern.server.about import in_language, language_of
from lantern.server.accounts import User, parse_time

from lantern_bridge.admin.i18n import counter, translator
from lantern_bridge.admin.permissions import may
from lantern_bridge.admin.words import duration, number
from lantern_bridge.feeds.atom import Entry
from lantern_bridge.feeds.store import LIBRARY, MAINTENANCE, Feed
from lantern_bridge.game_requests import DECLINED, OPEN
from lantern_bridge.identify import edition_title
from lantern_bridge.mail.texts import moment
from lantern_bridge.maintenance import Kept, MaintenanceOff
from lantern_bridge.problems import Problem

if TYPE_CHECKING:
    from lantern_bridge.accounts import BridgeAccounts
    from lantern_bridge.runtime import Runtime
from lantern_bridge.sight import Limit

ENTRIES = 50
TOGETHER = 3600.0  # seconds between the first and the last thing of one entry
_DATED = 2000  # the last versions that came, looked at to find fifty entries
_MONTH = 30 * 86400.0
_KEPT = 64  # lists of the library kept ready: one for each choice, language and age limit


@dataclass(slots=True)
class _Came:
    """What came for one game within an hour."""

    title_id: str
    first: float
    versions: list[tuple[str, int, float]]


class Contents:
    """The entries of the feeds of one server."""

    def __init__(self, runtime: Runtime, accounts: BridgeAccounts) -> None:
        self.runtime, self.accounts = runtime, accounts
        self._lists: OrderedDict[tuple[str, ...], tuple[int, list[Entry]]] = OrderedDict()
        self._lock = threading.Lock()

    def entries(self, feed: Feed, user: User) -> list[Entry]:
        """What the feed of this account says now, the newest first."""
        if feed.kind == MAINTENANCE:
            return self.maintenances(feed.lang)
        if feed.kind == LIBRARY:
            return self.library(feed.parts, feed.lang, self.accounts.strictest_cap(user))
        return self.answers(feed, self.accounts.limit(user, strictest=True))

    # -- what came to the library ----------------------------------------------------------------

    def library(self, parts: tuple[str, ...], lang: str, cap: RatingCap | None) -> list[Entry]:
        """Made once for all the people who chose the same, read the same language and have the same limit, until the
        library changes. A feed is read outside of the bridge, by who has its address: it never tells of a game that
        comes from a friend's."""
        said = json.dumps(cap.to_json(), sort_keys=True) if cap is not None else ""
        key, edition = (" ".join(parts), lang, said), self.runtime.projection.edition
        with self._lock:  # a thousand readers after a change wait for one list, instead of making a thousand
            kept = self._lists.pop(key, None)
            if kept is None or kept[0] != edition:
                kept = (edition, self._library(parts, lang, cap))
            self._lists[key] = kept
            while len(self._lists) > _KEPT:
                self._lists.popitem(last=False)
        return kept[1]

    def _library(self, parts: tuple[str, ...], lang: str, cap: RatingCap | None) -> list[Entry]:
        projection = self.runtime.projection
        there: dict[tuple[str, int], tuple[str, str, str]] = {}  # a version -> its title, part and name
        for app in projection.library.apps():
            if projection.lent(app.id) is not None:
                continue
            for other in app.includes or ():  # an update or a DLC merged into the game
                part = "update" if int(other.app_id, 16) & 0xFFF == 0x800 else "dlc"
                there.setdefault((other.app_id, other.version_code), (app.title_id, part, ""))
            there[(app.app_id, app.version_code)] = (app.title_id, app.type, app.version_name or "")
        out = []
        for came in self._gathered(there):
            sheet = projection.title(came.title_id)
            if sheet is None or projection.hides(came.title_id, cap):
                continue
            kept = [(*there[(i, code)][1:], at) for i, code, at in came.versions if (i, code) in there]
            kept = [one for one in kept if one[0] in parts]
            if kept:
                out.append(_told(came, sheet.name or came.title_id, kept, parts, lang))
            if len(out) == ENTRIES:
                break
        return sorted(out, key=lambda e: (-e.updated, e.key))

    def _gathered(self, there: dict[tuple[str, int], tuple[str, str, str]]) -> list[_Came]:
        """The versions that came, by game and by hour, the newest first. Those that left count for the hour, so that
        an entry keeps its id when a part of it goes."""
        found: dict[str, list[_Came]] = {}
        for app_id, code, at in reversed(self.runtime.history.latest_arrivals(_DATED)):
            title_id = there[(app_id, code)][0] if (app_id, code) in there else title_of(app_id)
            hours = found.setdefault(title_id, [])
            if not hours or at - hours[-1].first > TOGETHER:
                hours.append(_Came(title_id, at, []))
            hours[-1].versions.append((app_id, code, at))
        return sorted((c for hours in found.values() for c in hours), key=lambda c: (-c.first, c.title_id))

    # -- the answers to the requests -------------------------------------------------------------

    def answers(self, feed: Feed, limit: Limit) -> list[Entry]:
        store, t = self.runtime.asks, translator(feed.lang)
        out = []
        for r in store.requests(feed.account) if store is not None else ():
            when = parse_time(r.updated or r.created)
            if r.status == OPEN or when is None:
                continue
            if self.runtime.projection.title(r.title_id) is not None and limit.hides(r.title_id):
                continue
            name, at = self.runtime.game_name(r.title_id) or r.name or r.title_id, when.timestamp()
            if r.status == DECLINED:
                why = t(r.reason) if r.reason == "Declined on the AeroFoil." else r.reason
                title, text = t("{game}: request declined", game=name), why or t("No reason was given.")
            else:
                title, text = t("{game}: added", game=name), t("The game you asked for is in the library.")
            out.append(Entry(f"request {r.id}", title, text, at, at, "/account/requests"))
        return sorted(out, key=lambda e: (-e.updated, e.key))[:ENTRIES]

    # -- the maintenances ------------------------------------------------------------------------

    def maintenances(self, lang: str) -> list[Entry]:
        """Those people were told of, the same entry from the first word to the last."""
        keeper = self.runtime.maintenance
        try:
            kept = keeper.store.told(time.time() - _MONTH) if keeper is not None else []
        except (MaintenanceOff, sqlite3.Error, ValueError):
            return []
        return [_maintenance(one, lang) for one in kept if "at" in one.state][:ENTRIES]

    # -- what needs attention --------------------------------------------------------------------

    def watched(self, role: str, lang: str) -> list[Entry]:
        """What an operator of this role would see on the home page, those that go on before those that are over.
        Raises `ProblemsOff` when the file cannot be used."""
        shown = (p for p in self.runtime.problems.listed() if not p.seen.private or may(role, "GET", p.seen.page))
        entries = [_problem(p, role, lang) for p in islice(shown, ENTRIES)]
        return sorted(entries, key=lambda e: (-e.updated, e.key))


def title_of(app_id: str) -> str:
    """The title a version belongs to, once it left the library."""
    try:
        number = int(app_id, 16)
    except ValueError:
        return app_id
    if (game := edition_title(app_id)) is not None:
        return game
    if number & 0x1000:  # a DLC: its ids follow those of the game
        number -= 0x1000
    return f"{number & ~0xFFF:016X}"


def _problem(problem: Problem, role: str, lang: str) -> Entry:
    """The entry of a problem, the same one from its beginning to its end."""
    t, seen = translator(lang), problem.seen
    title = t(seen.text, name=seen.name)
    if problem.ended is not None:
        title = t("Over: {problem}", problem=title)
        text = t("It is over. It lasted {time}.", time=duration(problem.ended - problem.began, lang))
    elif seen.count:
        text = t("Waiting now: {count}.", count=number(seen.count, lang))
    else:
        text = t("The pages of the bridge say more.")
    page = seen.page if may(role, "GET", seen.page) else "/admin"
    return Entry(f"problem {problem.id}", title, text, problem.began, problem.changed, page)


def _maintenance(one: Kept, lang: str) -> Entry:
    t, window, changed = translator(lang), one.window, float(one.state["changed"])
    if one.ended is not None:
        title, changed = t("Maintenance over") if window.begun else t("Maintenance called off"), one.ended
    elif window.begun:
        title, changed = t("In maintenance"), max(changed, window.start)
    else:
        title = t("Maintenance planned")
    if window.end is not None:
        said = [t("From {began} to {ended}", began=moment(window.start), ended=moment(one.ended or window.end))]
    else:
        said = [t("Since {when}", when=moment(window.start)) if window.begun else moment(window.start)]
    if window.text and one.ended is None:
        said.append(in_language(window.text, language_of(window.text, [lang], "en")))
    return Entry(
        f"maintenance {window.id}", title, " · ".join(said), one.state["at"], changed, "/account/notifications"
    )


def _told(came: _Came, name: str, kept: list[tuple[str, str, float]], parts: tuple[str, ...], lang: str) -> Entry:
    """The entry of what came for a game: its title says the most important of it, its text all of it."""
    t, n = translator(lang), counter(lang)
    game = any(part == "base" for part, _, _ in kept)
    updates = [v for part, v, _ in kept if part == "update"]
    extras = sum(part == "dlc" for part, _, _ in kept)
    version = next((v for v in reversed(updates) if v), "")
    said = []
    if game:
        said.append(t("game"))
    if updates:
        said.append(t("update {number}", number=version) if version else t("update"))
    if extras:
        said.append(n("{count} DLC", "{count} DLCs", extras))
    title = t("{game}: new game", game=name) if game else t("{game}: {what}", game=name, what=", ".join(said))
    when = [at for _, _, at in kept]
    # the choice is in the id: two feeds of one person may tell of the same game in different words
    key = f"library {came.title_id} {int(came.first)} {' '.join(parts)}"
    return Entry(key, title, t("New in the library: {what}.", what=", ".join(said)), min(when), max(when), "/account")
