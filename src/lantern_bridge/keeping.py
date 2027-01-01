# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Which games of the far sources are here before anybody asks for them: those somebody pinned, and the updates many
consoles will want.

`Keeper.plan` says it to the cache (`GameCache.order`) after each reading of the library; the cache reads them when the
hours allow it, and nothing is written down about it: after a restart the same library gives the same orders, and what
had arrived is still there.

* **A pinned game** never makes room. Its game, its newest update and its DLC are kept; an update that is replaced by a
  newer one is let go. The pins are in ``pinned-games.json`` (0600, `schema` 1), in the order they were made, in the
  backup too. A file of a newer `schema`, or one that cannot be read, counts as absent and is never written over; what
  this version does not know in it is kept.
* **An update** is read ahead when at least `ENOUGH` consoles are expected to ask for it: those that say they have the
  game in an older version (telemetry, for the consoles that agreed to be counted), or those that took the game itself
  lately. It is worth that number, which halves every two weeks after the update came: whoever wanted it has it by then,
  and under half of `ENOUGH` it is not ordered any more.
  One that was here before the bridge noted when things come is not new, and is not read ahead.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from math import inf
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lantern_bridge.fleet import units
from lantern_bridge.game_cache import Kept, Order, Remote, fading
from lantern_bridge.telemetry import Shelf

if TYPE_CHECKING:
    from lantern.server.telemetry import TelemetryRecords

    from lantern_bridge.game_cache import GameCache
    from lantern_bridge.identify import Identity
    from lantern_bridge.library import Projection
    from lantern_bridge.mirroring import Mirroring
    from lantern_bridge.runtime import Runtime

log = logging.getLogger("lantern_bridge.keeping")

FILE = "pinned-games.json"
SCHEMA = 1
#: The most games that may be pinned.
MOST = 1000
#: The consoles expected to ask for an update for it to be read before they do.
ENOUGH = 3
#: Seconds between two looks at what the consoles say they have.
LOOK_EVERY = 600.0
_ID = re.compile(r"[0-9A-F]{16}")


class Pins:
    """``pinned-games.json``. Safe to share between threads."""

    def __init__(self, path: Path) -> None:
        self.path = path
        #: Why the file cannot be used (then nothing is pinned, and nothing is written), or None.
        self.locked: str | None = None
        self._found: dict[str, dict[str, Any]] = {}
        self._document: dict[str, Any] = {}
        self._lock = threading.Lock()
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as error:
            self._lock_out(f"it cannot be read ({type(error).__name__})")
            return
        schema = document.get("schema") if isinstance(document, dict) else None
        games = document.get("games") if isinstance(document, dict) else None
        if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1 or not isinstance(games, list):
            self._lock_out("it is not a file of pinned games")
        elif schema > SCHEMA:
            self._lock_out(f"it has schema {schema}, this version reads up to {SCHEMA}")
        else:
            self._document = {k: v for k, v in document.items() if k not in ("schema", "games")}
            for one in games:
                if isinstance(one, dict) and _ID.fullmatch(str(one.get("title_id"))):
                    self._found[one["title_id"]] = one

    def _lock_out(self, why: str) -> None:
        self.locked = why
        log.warning("%s is left as it is: %s; no game is pinned", self.path.name, why)

    def all(self) -> list[str]:
        """The title ids, the first pinned first."""
        with self._lock:
            return list(self._found)

    def set(self, title_id: str, on: bool) -> bool:
        """Pins a game or lets go of it; whether that changed anything. Raises `OSError` when it cannot be written:
        nothing is changed then."""
        with self._lock:
            if on == (title_id in self._found):
                return False
            if self.locked is not None:
                raise OSError(f"{self.path.name} cannot be used: {self.locked}")
            after = {k: v for k, v in self._found.items() if k != title_id}
            if on:
                after[title_id] = {"title_id": title_id, "since": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}
            tmp = self.path.with_name(f".{self.path.name}.tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump({**self._document, "schema": SCHEMA, "games": [*after.values()]}, handle, indent=2)
                tmp.replace(self.path)
            finally:
                tmp.unlink(missing_ok=True)
            self._found = after
            return True


def behind(records: TelemetryRecords, projection: Projection) -> Mapping[str, int]:
    """How many consoles say they have each game in an older version than the library's: of those that agreed to be
    counted, and none by name."""
    if "statistics" not in records.settings.uses:
        return {}
    counts: Counter[str] = Counter()
    for unit in units(records, "statistics", datetime.now(UTC), Shelf.of(projection)):
        if not unit.stale:
            counts.update(title_id for title_id, held in (unit.titles or {}).items() if held.late)
    return counts


@dataclass(frozen=True, slots=True)
class Row:
    """A game of the cache with what the library says of it. `why`: `pinned`, `update`, `asked`, `seen` (a console
    took it a while ago) or `mirror` (a copy for another bridge)."""

    kept: Kept
    title_id: str  # empty for one that left the library
    name: str
    type: str
    version: str
    source: str
    why: str

    @property
    def state(self) -> str:
        """`whole`, `part`, `reading`, `no_room`, `waiting`, or `local` for a pinned game no far source has."""
        kept = self.kept
        if not kept.sha256:
            return "local"
        if kept.whole or (kept.size and kept.held >= kept.size):
            return "whole"
        if kept.filling:
            return "reading"
        return "no_room" if kept.no_room else "part" if kept.held else "waiting"


class Keeper:
    def __init__(self, runtime: Runtime, state_dir: Path) -> None:
        self.runtime = runtime
        self.pins = Pins(state_dir / FILE)
        #: The consoles that have an older version, by title; the application sets it when the bridge takes telemetry.
        self.behind: Callable[[], Mapping[str, int]] = dict
        #: The copies this bridge keeps as the mirror of another one; the application sets it.
        self.mirroring: Mirroring | None = None
        self._looked: tuple[float, Mapping[str, int]] | None = None
        self._lock = threading.Lock()  # one plan at a time: the last one made is the last one given

    def plan(self) -> None:
        """Tells the cache what to have ready."""
        cache = self.runtime.cache
        if cache is not None:
            with self._lock:
                orders = self.orders(cache)
                if self.mirroring is not None:
                    mine = {order.remote.sha256 for order in orders}
                    orders += [order for order in self.mirroring.orders() if order.remote.sha256 not in mine]
                cache.order(orders)

    def late(self) -> Mapping[str, int]:
        """How many consoles say they have an older version of each game."""
        now = time.monotonic()
        if self._looked is None or now - self._looked[0] >= LOOK_EVERY:
            self._looked = now, self.behind()
        return self._looked[1]

    def orders(self, cache: GameCache) -> list[Order]:
        """The pinned games as they were pinned, then the updates, the most wanted first."""
        titles: dict[str, list[tuple[Identity, Remote]]] = {}
        for identity, remote in self.runtime.projection.far.values():
            titles.setdefault(identity.title_id, []).append((identity, remote))
        pinned = [t for t in self.pins.all() if t in titles]
        orders = [Order(remote, inf, t) for t in pinned for _, remote in _needed(titles[t], cache)]
        config = self.runtime.config.cache
        if not config.ahead or not config.enabled:
            return orders
        late, now, updates = self.late(), time.time(), []
        for title_id, files in titles.items():
            update = next(((i, r) for i, r in _needed(files, cache) if i.type == "update"), None)
            if update is None or title_id in pinned:
                continue
            identity, remote = update
            if remote.source in self.runtime.friends:  # their line is not taken before somebody asks
                continue
            took = max((cache.lately(r.sha256) for i, r in files if r is not remote and i.type != "dlc"), default=0.0)
            wanted = max(late.get(title_id, 0), took)
            if round(wanted) < ENOUGH:  # asked before the journal, for most games of a large library
                continue
            came = self.runtime.history.arrival(identity.app_id, identity.version_code)
            worth = wanted * fading(now - came) if came is not None else 0.0
            if worth >= ENOUGH / 2:  # so three consoles are enough for two weeks
                updates.append(Order(remote, worth, title_id))
        return orders + sorted(updates, key=lambda order: -order.worth)

    def mirrored_here(self) -> int:
        """The files held here for another bridge, as its mirror: turning off what keeps games deletes them too."""
        cache, mirroring = self.runtime.cache, self.mirroring
        if cache is None or mirroring is None:
            return 0
        return sum(mirroring.name(kept.sha256) is not None for kept in cache.kept())

    def rows(self) -> list[Row]:
        """What is kept, and what is to be."""
        cache, projection = self.runtime.cache, self.runtime.projection
        far, pins, rows = projection.far, self.pins.all(), []
        pinned = set(pins)
        for kept in cache.kept() if cache is not None else ():
            copy = self.mirroring.name(kept.sha256) if self.mirroring is not None else None
            if copy is not None and (kept.sha256 not in far or kept.asked < 0.5):
                rows.append(Row(kept, "", copy, "", "", "", "mirror"))
                continue
            if kept.sha256 not in far:
                rows.append(Row(kept, "", "", "", "", "", "asked" if kept.asked >= 0.5 else "seen"))
                continue
            identity, remote = far[kept.sha256]
            title = projection.title(identity.title_id)
            why = "asked" if kept.asked >= 0.5 else "seen"
            if kept.worth == inf and identity.title_id in pinned:
                why = "pinned"
            elif kept.worth > kept.asked:
                why = "update"
            version = identity.version_name or (f"v{identity.version_code}" if identity.version_code else "")
            name = (title.name if title is not None else "") or identity.name
            rows.append(Row(kept, identity.title_id, name, identity.type, version, remote.source, why))
        there = {identity.title_id for identity, _ in far.values()}
        for title_id in pins:  # pinned, and served from a folder of this machine now, or gone: it can be let go
            if title_id not in there:
                nothing = Kept("", 0, 0, False, 0.0, inf, None, False)
                title = projection.title(title_id)
                rows.append(Row(nothing, title_id, title.name if title is not None else title_id, "", "", "", "pinned"))
        return rows

    def holds(self, title_id: str) -> bool:
        """Whether a far source has something of this game: it may then be pinned."""
        return any(identity.title_id == title_id for identity, _ in self.runtime.projection.far.values())


def _needed(files: list[tuple[Identity, Remote]], cache: GameCache) -> list[tuple[Identity, Remote]]:
    """What a console needs of a game: the game, its newest update and its DLC, each once. Of two files of the same
    thing, the one the consoles take, else the smallest."""
    best: dict[str, tuple[Identity, Remote]] = {}
    for identity, remote in files:
        held = best.get(identity.app_id)
        if held is None or _rank(identity, remote, cache) > _rank(*held, cache):
            best[identity.app_id] = identity, remote
    order = {"base": 0, "update": 1}
    return sorted(best.values(), key=lambda f: (order.get(f[0].type, 2), f[0].app_id))


def _rank(identity: Identity, remote: Remote, cache: GameCache) -> tuple[int, float, int, str]:
    return identity.version_code, round(cache.lately(remote.sha256)), -remote.size, remote.sha256
