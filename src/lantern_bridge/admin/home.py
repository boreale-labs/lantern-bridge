# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the home page shows under the list of ``attention.py``: the state of the bridge, one line for each part, the
games people take the most, and what came to the library lately.

A line says what is; what somebody has to do about it is in the list above, with its button. The texts are English,
translated by the page, and hold no plural: a count is said beside its word.
"""

from __future__ import annotations

import shutil
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from lantern_bridge import health
from lantern_bridge.arrivals import Arrivals, game_of
from lantern_bridge.conditions import happened
from lantern_bridge.game_cache import WRONG

if TYPE_CHECKING:
    from lantern_bridge.fleet import Unit
    from lantern_bridge.runtime import Runtime
    from lantern_bridge.telemetry import Shelf

OK, WAIT, BAD, INFO, OFF = "ok", "wait", "bad", "info", "off"
_LEVEL = {health.OK: OK, health.WARN: WAIT, health.FAIL: BAD}
WEEK = timedelta(days=7)
LATELY = timedelta(days=30)
SHOWN = 3


@dataclass(frozen=True, slots=True)
class Line:
    """One part of the bridge. `text` may hold {when}, which the page fills with `at`."""

    name: str  # English
    level: str
    text: str  # English
    fields: Mapping[str, object] = field(default_factory=dict)
    at: float | None = None
    href: str = ""
    external: bool = False
    done: int = 0  # of `total`: a bar is drawn when `total` is not zero
    total: int = 0
    more: str = ""  # English: a second, smaller text, with the same fields


@dataclass(frozen=True, slots=True)
class Pick:
    """A game or a homebrew the page shows: its cover comes from the catalogue when the library has it."""

    id: str
    name: str
    count: int = 0  # how many consoles took it
    kind: str = ""  # game, update or homebrew
    version: str = ""
    at: datetime | None = None


def _sources(runtime: Runtime, checks: Mapping[str, str]) -> Line:
    name, href = "Sources", "/admin/sources"
    if not runtime.games_on:
        return Line(name, OFF, "not read while Games is off", href=href)
    seen = {s.id: runtime.stats.sources.get(s.id) for s in runtime.config.sources}
    if not seen:
        return Line(name, OFF, "none yet", href="/admin/start")
    unread = [id_ for id_, state in seen.items() if state is None or state.reachable is None]
    down = [id_ for id_ in seen if checks.get(f"source:{id_}") == health.FAIL]
    slow = [id_ for id_, state in seen.items() if state is not None and state.degraded]
    if down:
        return Line(name, BAD, "no answer from {names}", {"names": ", ".join(down)}, href=href)
    if slow:
        return Line(name, WAIT, "slow or unstable: {names}", {"names": ", ".join(slow)}, href=href)
    if unread:
        return Line(name, WAIT, "not read yet: {names}", {"names": ", ".join(unread)}, href=href)
    oldest = min((s.scanned for s in seen.values() if s is not None and s.scanned is not None), default=None)
    if oldest is None:
        return Line(name, OK, "they answer", href=href)
    late = any(checks.get(f"scan:{id_}") for id_ in seen)
    return Line(name, WAIT if late else OK, "read {when}", at=oldest, href=href)


def _games(state: Mapping[str, Any], size: Callable[[float], str], duration: Callable[[float], str]) -> Line:
    href = "/admin/library"
    if not state.get("games_on", True):
        return Line("Games", OFF, "off", href="/admin/config/services#service-games")
    if state["pending"]:
        fields = {
            "done": state["hashed"],
            "total": state["total"],
            "size": size(state["pending_bytes"]),
            "time": duration(state["eta"]) if state["eta"] else "",
        }
        more = "{size} to go, about {time}" if state["eta"] else "{size} to go"
        text = "files verified: {done} of {total}"
        return Line("Games", INFO, text, fields, href=href, done=state["hashed"], total=state["total"], more=more)
    if not state["titles"]:
        return Line("Games", OFF, "no game yet", href=href)
    return Line("Games", OK, "{count}, all verified", {"count": state["titles"]}, href=href)


def _backup(runtime: Runtime, checks: Mapping[str, str]) -> Line:
    name, href, schedule = "Backup", "/admin/config/backup", runtime.backups
    sender = runtime.archiver.sender
    if sender is not None and sender.error:
        return Line(name, WAIT, "the copy did not leave this machine", href=href)
    if schedule is None:
        return Line(name, OFF, "not scheduled", href=href)
    if schedule.error:
        return Line(name, WAIT, "the last one failed", href=href)
    last = schedule.last()
    if last is None:
        return Line(name, WAIT, "none made yet", href=href)
    return Line(name, _LEVEL[checks.get("backup", health.OK)], "made {when}", at=last, href=href)


def _disk(runtime: Runtime, checks: Mapping[str, str], size: Callable[[float], str]) -> Line:
    try:
        free = shutil.disk_usage(runtime.state_dir).free
    except OSError:
        return Line("Disk", WAIT, "it cannot be read")
    return Line("Disk", _LEVEL[checks.get("disk", health.OK)], "{size} free", {"size": size(free)})


def _kept(runtime: Runtime, size: Callable[[float], str]) -> Line | None:
    """The games of the shops kept here; nothing to say without a shop."""
    if runtime.cache is None or not runtime.far:
        return None
    name, href, kept = "Kept games", "/admin/library/kept", runtime.cache.standing()
    if not kept.on:
        return Line(name, OFF, "off", href=href)
    if kept.trouble in WRONG:
        return Line(name, WAIT, "nothing is kept", href=href)
    return Line(name, OK, "{size} of {room}", {"size": size(kept.held), "room": size(kept.room)}, href=href)


def _version(runtime: Runtime, version: str) -> Line:
    updates = runtime.updates
    if updates is not None and updates.available:
        fields = {"version": str(updates.latest)}
        return Line("Version", INFO, "{version} is out", fields, href=updates.page or "", external=True)
    current = updates is not None and updates.checked is not None and updates.error is None
    return Line("Version", OK, "{version}, up to date" if current else "{version}", {"version": version})


def lines(
    runtime: Runtime,
    state: Mapping[str, Any],
    version: str,
    size: Callable[[float], str],
    duration: Callable[[float], str],
) -> list[Line]:
    checks = {check.name: check.status for check in health.run(runtime)}
    out = [_sources(runtime, checks), _games(state, size, duration)]
    behind = sum(1 for t in runtime.browser.catalog().titles.values() if t.update_exists)
    if behind:
        out.append(Line("Newer versions", INFO, "missing here: {count}", {"count": behind}, href="/admin/library"))
    if (kept := _kept(runtime, size)) is not None:
        out.append(kept)
    out += [_disk(runtime, checks, size), _backup(runtime, checks)]
    public = runtime.config.public
    text = "public, without pairing" if public else "paired consoles only"
    out.append(Line("Access", INFO if public else OK, text, href="/admin/config/access"))
    out.append(_version(runtime, version))
    return out


def most_taken(
    units: Sequence[Unit], shelf: Shelf, until: datetime, since: datetime | None = None, shown: int = SHOWN
) -> tuple[list[Pick], int]:
    """What the most consoles downloaded, in the seven days before `until` unless `since` says otherwise, and how many
    consoles share what they download: the others are not in it, and a download nobody can date is not counted. When
    none of what they took has a name (the library is still to be read), there is nothing to show, rather than
    "nothing was downloaded"."""
    sharing = [unit.taken for unit in units if unit.taken is not None]
    since = since or until - WEEK
    counts: Counter[str] = Counter()
    for taken in sharing:
        for what in {line.what for line in taken.lines}:
            if happened(taken.log(what), since, until):
                counts[what] += 1
    names = {id_: entry.name for id_, entry in shelf.homebrew.items()}
    named = ((id_, shelf.title(id_) or names.get(id_), n) for id_, n in counts.items())
    picks = [Pick(id_, name, n) for id_, name, n in named if name]
    if counts and not picks:
        return [], 0
    return sorted(picks, key=lambda p: (-p.count, p.name.casefold(), p.id))[:shown], len(sharing)


def lately(runtime: Runtime, now: datetime) -> list[Pick]:
    """The last games, updates and homebrew to come, each game once."""
    out: dict[str, Pick] = {}
    for one in Arrivals(runtime.history, runtime.projection).latest(now=now, days=LATELY.days):
        title = game_of(one.id)
        if one.name in (one.id, title):  # the library is still to be read: a bare id says nothing to a person
            continue
        kind = "homebrew" if one.source == "published" else "update" if title != one.id else "game"
        # A version nobody named is only a number of the system's own: it says nothing to a person
        version = "" if one.version == f"v{one.code}" else one.version
        if kind == "game" and one.code == 0:
            version = ""
        out.setdefault(title or one.id, Pick(title or one.id, one.name, kind=kind, version=version, at=one.at))
        if len(out) == SHOWN:
            break
    return list(out.values())
