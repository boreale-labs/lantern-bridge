# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Since when a version can be had here: what "since a version" means on the pages of statistics.

The bridge dates each version of a game when it first offers it (history.py, `arrivals`). A version that was there
before these dates began has only its file's date, and a homebrew only the day it was published: `Arrival.source` tells
which, and the pages say so. A version is named by its application's id and its version code (a homebrew by its id and
its build), never by its place on the disk.
"""

from __future__ import annotations

import heapq
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from lantern.homebrew import packages_of
from lantern.server.accounts import parse_time

from lantern_bridge.history import History
from lantern_bridge.identify import edition_title
from lantern_bridge.library import Projection

LATEST = 50  # the last versions to come, of any game
_KEY = re.compile(r"(?P<id>.{1,260}):(?P<code>[0-9]{1,10})", re.DOTALL)
_APP = re.compile(r"[0-9A-F]{16}")


@dataclass(frozen=True, slots=True)
class Arrival:
    id: str  # an application id, or a homebrew's
    code: int  # its version code, or the homebrew's build
    name: str
    version: str
    at: datetime
    source: str  # "here", the server noted it; "file", the date of the file; "published", that of a homebrew

    @property
    def key(self) -> str:
        """What an address says for it."""
        return f"{self.id}:{self.code}"


def game_of(app_id: str) -> str | None:
    """The title a game or its update belongs to; None for an add-on, or for what is not an application's id."""
    if not _APP.fullmatch(app_id):
        return None
    if (game := edition_title(app_id)) is not None:
        return game
    low = int(app_id, 16) & 0x1FFF
    return f"{int(app_id, 16) - low:016X}" if low in (0, 0x800) else None


class Arrivals:
    """For one page: what it reads of the library is read once."""

    def __init__(self, history: History, projection: Projection) -> None:
        self.history, self.projection = history, projection
        self._names: dict[tuple[str, int], str] | None = None

    def latest(self, titles: Iterable[str] = (), *, now: datetime, days: int) -> list[Arrival]:
        """The versions to choose from, the newest first: the last ones to come here, those of these `titles` and the
        homebrew, as far back as `days`."""
        wanted = set(titles)
        found = {(id_, code): at for id_, code, at in self.history.latest_arrivals(LATEST * 4) if game_of(id_)}
        keys = list(found)[:LATEST]
        files = {key: at for key, at in self.projection.dates().items() if game_of(key[0])}
        keys += heapq.nlargest(LATEST, files, key=lambda key: files[key])
        keys += [key for key in files if game_of(key[0]) in wanted]
        out = [one for id_, code in dict.fromkeys(keys) if (one := self._game(id_, code, files)) is not None]
        out += [one for entry in self.projection.library.homebrew(()) if (one := self._homebrew(entry.id)) is not None]
        oldest = now - timedelta(days=days)
        return sorted((a for a in out if oldest <= a.at <= now), key=lambda a: (-a.at.timestamp(), a.name, a.id))

    def find(self, key: str) -> Arrival | None:
        """The version an address names; None for one this server never had, or no longer knows the date of."""
        said = _KEY.fullmatch(key)
        if said is None:
            return None
        id_, code = said["id"], int(said["code"])
        if game_of(id_) is not None:
            return self._game(id_, code, None)
        found = self._homebrew(id_)
        return found if found is not None and found.code == code else None

    def of_title(self, title_id: str, code: int) -> Arrival | None:
        """The version of a game with this code: its update or, without one, the game."""
        if game_of(title_id) != title_id:
            return None
        update = f"{int(title_id, 16) + 0x800:016X}"
        return next((one for id_ in (update, title_id) if (one := self._game(id_, code, None)) is not None), None)

    def of_homebrew(self, id_: str) -> Arrival | None:
        return self._homebrew(id_)

    def _game(self, app_id: str, code: int, files: dict[tuple[str, int], float] | None) -> Arrival | None:
        at = self.history.arrival(app_id, code)
        source = "here"
        if at is None:
            at, source = (files if files is not None else self.projection.dates()).get((app_id, code)), "file"
        title = game_of(app_id)
        if at is None or title is None:
            return None
        sheet, atlas = self.projection.title(title), self.projection.atlas
        name = sheet.name if sheet is not None and sheet.name else atlas.title_name(title) if atlas else None
        version = self._versions().get((app_id, code)) or f"v{code}"
        return Arrival(app_id, code, name or title, version, datetime.fromtimestamp(int(at), UTC), source)

    def _versions(self) -> dict[tuple[str, int], str]:
        if self._names is None:
            self._names = {
                (a.app_id, a.version_code): a.version_name for a in self.projection.library.apps() if a.version_name
            }
        return self._names

    def _homebrew(self, id_: str) -> Arrival | None:
        entry = next((e for e in self.projection.library.homebrew(()) if e.id == id_), None)
        at = parse_time(entry.updated) if entry is not None else None
        if entry is None or at is None or not packages_of(entry):
            return None
        return Arrival(entry.id, entry.build, entry.name, entry.version, at, "published")
