# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Who sees what of the library: the one answer the protocol, the pages, the notices, the feeds and the API all give.

Three things hide a game from an account, and what they hide is as if the bridge did not have it:

- its age limit (SPEC.md § 5.6);
- for the account of another bridge, what is not shared with it (`shares`). A game served here from another Lantern
  server is never shown to one, whatever was chosen: a game goes through one bridge, never two;
- for a person, the games only a friend's bridge has, unless they are shown to everybody or to this person. When
  nobody knows their age, those stay hidden from whoever has an age limit, even one that lets the unrated through.

A `Sight` is asked for each game of each list: it answers from what the library is made of now (`library.Projection`),
in memory. Two people for whom the same is hidden have equal ones, and what is made for one serves the other.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from lantern import ratings
from lantern.models import App, Homebrew, RatingCap
from lantern.server.library import Account

from lantern_bridge.shares import EVERYTHING, GAMES, SOURCES, Share, Shares

if TYPE_CHECKING:
    from lantern_bridge.catalog import FileInfo, TitleInfo
    from lantern_bridge.library import Place, Projection

PLATFORM = "switch"
#: What an account is given when nobody can say what it may see.
_CLOSED = Share("", "")


@dataclass(frozen=True, slots=True)
class Sight:
    """What the view of the toolkit asks (`lantern.server.views`): all but the age limit, which it applies itself."""

    library: Projection
    share: Share | None = None  # what another bridge is given; None: a person
    barred: frozenset[str] = frozenset()  # the friends' bridges whose games this person does not see
    limited: bool = False  # whether an age limit holds

    def sees(self, place: Place) -> bool:
        share = self.share
        if share is not None:
            if place.source in self.library.linked:
                return False
            return (
                share.what == EVERYTHING
                or (share.what == SOURCES and bool(place.holders & share.sources))
                or (share.what == GAMES and place.title_id in share.titles)
            )
        if place.holders <= self.barred:
            return False
        return not (self.limited and place.holders <= self.library.friends and not self.library.rated(place.title_id))

    def app(self, app: App) -> bool:
        return self.app_gone(app.id)

    def title(self, platform: str, title_id: str) -> bool:
        return self.title_gone(platform, title_id)

    def homebrew(self, entry: Homebrew) -> bool:
        return self.share is None

    def app_gone(self, app_id: str) -> bool:
        place = self.library.places.get(app_id) or self.library.left_places.get(app_id)
        return self.sees(place) if place is not None else self.share is None

    def title_gone(self, platform: str, title_id: str) -> bool:
        known = platform == PLATFORM
        places = (self.library.of_title.get(title_id) or self.library.left_titles.get(title_id)) if known else None
        return any(map(self.sees, places)) if places else self.share is None


@dataclass(frozen=True, slots=True)
class Limit:
    """All that hides a game from an account, its age limit included, for the bridge's own pages, notices and feeds."""

    library: Projection
    cap: RatingCap | None = None
    sight: Sight | None = None  # None: nothing but the age limit

    @property
    def key(self) -> str:
        """The same for all those from whom the same is hidden."""
        cap = json.dumps(self.cap.to_json(), sort_keys=True) if self.cap is not None else ""
        if self.sight is None:
            return cap
        share = self.sight.share
        given = [share.what, sorted(share.sources), sorted(share.titles)] if share is not None else None
        return json.dumps([cap, sorted(self.sight.barred), given])

    def hides(self, title_id: str) -> bool:
        if self.sight is not None and not self.sight.title(PLATFORM, title_id):
            return True
        sheet = self.library.title(title_id)
        return ratings.hidden(sheet.ratings if sheet is not None else None, self.cap)

    def hides_homebrew(self, entry: Homebrew) -> bool:
        return (self.sight is not None and not self.sight.homebrew(entry)) or ratings.hidden(entry.ratings, self.cap)

    def shows_part(self, title_id: str, part: str) -> bool:
        """Whether something of this kind (`base`, `update` or `dlc`) is there for them, of a game they see."""
        if self.sight is None:
            return True
        same = [p for p in self.library.of_title.get(title_id, ()) if p.kind == part]
        return not same or any(map(self.sight.sees, same))

    def trim(self, title: TitleInfo) -> TitleInfo:
        """A game without the files that are hidden: its size, its versions and its DLC are those of the rest."""
        return title if self.sight is None else replace(title, files=[f for f in title.files if self.shows(f)])

    def shows(self, file: FileInfo) -> bool:
        """Whether a file of a game they see is there for them."""
        if self.sight is None:
            return True
        if file.source in self.sight.barred:
            return False
        place = self.library.places.get("a_" + file.sha256[:12]) if file.sha256 else None
        return self.sight.sees(place) if place is not None else self.sight.share is None


class Sights:
    """What each account sees now, by what `shares.json` and the settings say."""

    def __init__(self, library: Projection, shares: Shares, *, scopes: Callable[[str], Collection[str]]) -> None:
        self.library, self.shares = library, shares
        self._scopes = scopes  # the rights of an account, asked only when nobody can say whether it is a bridge's

    def of(self, name: str | None, cap: RatingCap | None) -> Sight | None:
        """None: this account sees all there is, within its age limit."""
        share = self.shares.of(name)
        if share is None and self.shares.locked is not None and name and set(self._scopes(name)) <= {"library"}:
            share = _CLOSED
        if share is not None:
            return Sight(self.library, share)
        friends = self.library.friends
        if not friends:
            return None
        found = {source: self.shares.readers(source) for source in friends}
        barred = frozenset(s for s, r in found.items() if not (r.everyone or (name and name in r.accounts)))
        return Sight(self.library, None, barred, cap is not None) if barred or cap is not None else None

    def view(self, account: Account) -> Sight | None:
        """What the toolkit asks for each request. The operators, on their pages, are no account: they see it all."""
        if "admin" in account.scopes and not account.name:
            return None
        return self.of(account.name, account.rating_cap)

    def limit(self, name: str | None, cap: RatingCap | None) -> Limit:
        return Limit(self.library, cap, self.of(name, cap))
