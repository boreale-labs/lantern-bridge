# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the consoles say of themselves once their user agreed (Lantern spec § 5.10), as the bridge keeps and shows it.

The SDK does the protocol, the agreement and the file (``telemetry.sqlite3``, ``schema`` 1). This adds the bridge's
settings, what erases it from the command line, and what the pages show: `Sheet`, one console read from the documents
of its apps.

The bridge makes these uses of telemetry: ``view``, the people who run it see a console's sheet, ``statistics``, it
counts it with the others (fleet.py), and ``messages``, they choose by it whom to write to (targeting.py).
``rankings`` counts its games in the lists every account sees (rankings.py). ``downloads`` adds to the last three what
the console downloaded here, read from the account's activity (downloads.py), as long as the bridge keeps one. A use is
announced only by the version that makes it. ``history``, a choice of its own, keeps what changed too (see
console_history.py). The documents go to no log, and the file is not in the bridge's own backup: a restoration would
bring back what somebody erased.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, cast

from lantern._base import DocumentError, JSONObject
from lantern.homebrew import packages_of
from lantern.models import Telemetry, TelemetryApp, TelemetryHomebrew, TelemetryPlay
from lantern.server.sqlite_telemetry import SqliteTelemetry, TelemetrySchemaError
from lantern.server.telemetry import StoredTelemetry, TelemetryHistory, TelemetryRecords, TelemetrySettings, compact
from lantern.telemetry import MAIN_USES, week_of, week_start

from lantern_bridge.config import TELEMETRY_MAIN_USES, TELEMETRY_SECTIONS, TelemetryPlan
from lantern_bridge.library import Projection
from lantern_bridge.rankings import PLATFORM, given
from lantern_bridge.speeds import SECTION as SPEEDS
from lantern_bridge.speeds import Speed
from lantern_bridge.speeds import read as read_speed

log = logging.getLogger("lantern_bridge.telemetry")

FILE = "telemetry.sqlite3"
#: What the bridge does with it: a use joins this list with the page that makes it.
USES = ("view", "statistics")
#: A console is silent past these days without a word; the part of a history that says so is the bridge's own.
SILENT_DAYS, SILENCE = 30, "silence"
_SWEEP = 3600.0
_WEEKS = 4  # how many weeks of play a sheet adds up
#: The words of the pages for what a document holds (translated there).
SECTION_NAMES = {
    "system": "System",
    "apps": "Games",
    "homebrew": "Homebrew",
    "play": "Play time",
    "transfers": "Download speed",
}
MODELS = {
    "switch": "Switch",
    "switch-lite": "Switch Lite",
    "switch-oled": "Switch OLED",
    "switch-2": "Switch 2",
}
CUSTOM = {"atmosphere": "Atmosphère"}


#: The words of the pages for what a server does with it (translated there).
USE_NAMES = {
    "view": "See each console",
    "statistics": "Statistics",
    "messages": "Write to chosen consoles",
    "rankings": "Rankings",
    "downloads": "Downloads",
    "history": "History",
}


def offered(plan: TelemetryPlan, *, messages: bool, activity_days: int) -> tuple[str, ...]:
    """The uses this server names to the apps, in the text's order; none with the telemetry off. `messages` and
    `activity_days`: see `settings_of`."""
    if not plan.enabled:
        return ()
    more = {
        "messages": messages and plan.messages,
        "rankings": bool(given(plan, activity_days)),
        "downloads": activity_days > 0,
        "history": plan.history,
    }
    uses = (*USES, *(use for use, on in more.items() if on))
    uses = tuple(use for use in uses if use not in plan.refused)
    return uses if set(uses) & set(TELEMETRY_MAIN_USES) else ()


def asked(plan: TelemetryPlan, uses: Sequence[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """What the owner requires and proposes that still stands: a choice the server no longer offers is not asked for
    (the page says so), and nothing is required once none of the four uses a document needs is among them."""
    there = {*plan.sections, *uses}
    required = tuple(c for c in plan.required if c in there)
    if not set(required) & set(TELEMETRY_MAIN_USES):
        required = ()
    return required, tuple(c for c in plan.proposed if c in there and c not in required)


def held_from(plan: TelemetryPlan) -> datetime | None:
    return datetime.fromisoformat(plan.held_from) if plan.held_from else None


def settings_of(plan: TelemetryPlan, *, messages: bool, activity_days: int) -> TelemetrySettings:
    """What the SDK holds to, and tells the apps. Off, no use is offered: what is kept can still be erased. `messages`:
    whether this server has messages, without which nobody is chosen to be written to. `activity_days`: for how
    many days it keeps what the devices download, 0 for not at all."""
    uses = offered(plan, messages=messages, activity_days=activity_days)
    required, proposed = asked(plan, uses)
    if (required, proposed) != (plan.required, plan.proposed):
        log.warning("part of what the settings require or propose of the consoles is no longer offered: left out")
    return TelemetrySettings(
        sections=plan.sections,
        uses=uses,
        days=plan.days,
        history_days=plan.history_days or None,
        rankings_accounts=plan.rankings_accounts,
        rankings=given(plan, activity_days),
        unranked=[(PLATFORM, title_id) for title_id in plan.rankings_without],
        required=required,
        proposed=proposed,
        held_from=held_from(plan) if required else None,
    )


class BridgeTelemetry(SqliteTelemetry):
    """The SDK's store, which also notes in a history that a console had been silent: what changed meanwhile is dated
    by the day it came back, and nobody must read the time between as "nothing changed".

    What the pages make of it stays in memory for up to an hour (`made`), so that one about a thousand consoles does
    not read them all each time. The entries themselves are asked for each time: they alone say what is there, and for
    which uses."""

    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.erased = 0  # goes up when the speeds of a console may have gone, so that their count is made again
        self._made: dict[tuple[str, str, str], tuple[tuple[object, ...], Any]] = {}

    def made[T](
        self, what: str, entries: Sequence[StoredTelemetry], of: tuple[object, ...], make: Callable[[], T]
    ) -> T:
        """What `make` gives for the `entries` of a console, made again when one of them, or anything of `of`, changed
        in any way."""
        key, now = (entries[0].user, entries[0].console, what), (*entries, *of)
        known = self._made.get(key)
        if known is not None and known[0] == now:
            return cast("T", known[1])
        value = make()
        self._made[key] = now, value
        return value

    def drop(self, key: tuple[str, str, str], ended: str | None = None) -> None:
        super().drop(key, ended)
        self.erased += 1
        self._let_go(lambda held: held[:2] == key[:2])

    def forget(self, user: str) -> None:
        super().forget(user)
        self.erased += 1
        self._let_go(lambda held: held[0] == user)

    def _let_go(self, which: Callable[[tuple[str, str, str]], bool]) -> None:
        for key in [key for key in list(self._made) if which(key)]:
            self._made.pop(key, None)

    def let_go(self) -> None:
        """Holds nothing in memory any more: the command line may have erased some of it."""
        self._made.clear()

    def save(self, entry: StoredTelemetry, document: JSONObject, history: TelemetryHistory | None) -> StoredTelemetry:
        if history is not None and entry.since is not None:
            old = next((e for e in self.entries(entry.user) if e.key == entry.key), None)
            back = entry.received[:10]
            if old is not None and old.since is not None and days_between(old.received, back) > SILENT_DAYS:
                changes = [c for c in history.changes if str(c.get("day")) < back]
                note: JSONObject = {"day": back, "part": SILENCE, "since": old.received[:10]}
                history = replace(history, changes=(*changes, note, *history.changes[len(changes) :]))
                entry = replace(entry, history_size=len(compact(history.to_json()).encode()))
        if not _counted(entry) and any(e.key == entry.key and _counted(e) for e in self.entries(entry.user)):
            self.erased += 1  # stopped
        return super().save(entry, document, history)


def _counted(entry: StoredTelemetry) -> bool:
    """Whether its speeds are counted with those of the others."""
    return SPEEDS in entry.sections and "statistics" in entry.uses


def days_between(first: str, last: str) -> int:
    """The days from one date or moment to another, as the store writes them."""
    return (date.fromisoformat(last[:10]) - date.fromisoformat(first[:10])).days


def open_telemetry(state_dir: Path) -> SqliteTelemetry | None:
    """The store; None, and the file left alone, when a newer bridge wrote it or it cannot be read."""
    try:
        return BridgeTelemetry(state_dir / FILE)
    except TelemetrySchemaError as error:
        log.warning("telemetry is off: %s", error)
    except (OSError, sqlite3.Error) as error:
        log.warning("telemetry is off: %s cannot be used (%s)", FILE, type(error).__name__)
    return None


def sweeper(records: TelemetryRecords) -> Callable[[], None]:
    """What erases the entries that are too old, once an hour at most, also when nobody reads them."""
    last: float | None = None

    def sweep() -> None:
        nonlocal last
        if last is None or time.monotonic() - last >= _SWEEP:
            last = time.monotonic()
            records.sweep()
            if isinstance(records.store, BridgeTelemetry):
                records.store.let_go()

    return sweep


def erase_all(records: TelemetryRecords) -> int:
    """Erases what every console sent, and says how many entries that was. It is the server's doing, not a person's
    refusal: their agreement is not marked as ended."""
    with records._lock:  # the SDK calls the store under it
        entries = records.store.entries()
        for entry in entries:
            records.store.drop(entry.key)
    return len(entries)


# -- one console, for a page ------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Item:
    """A game or a homebrew of a console. `version` is what is installed there, None when it is not known; `newer` the
    version this server has beyond it; `known` whether the server has the thing at all."""

    id: str
    name: str | None
    version: str | None = None
    newer: str | None = None
    known: bool = False
    elsewhere: bool = False  # `newer` is out, says Atlas: this server has no version of the game
    addons: int = 0
    minutes: int | None = None
    manual: bool = False  # copied to the card by hand


@dataclass(slots=True)
class Sheet:
    """A console as its apps describe it: each section from the last document that has it."""

    entries: list[StoredTelemetry]  # one for each app, the last received first
    apps: dict[str, tuple[str, str]] = field(default_factory=dict)  # homebrew id -> the app's name and version
    model: str | None = None
    version: str | None = None
    custom: str | None = None
    custom_version: str | None = None
    modules: list[tuple[str, str | None]] = field(default_factory=list)
    games: list[Item] | None = None  # None: no app says which; played ones alone when `listed` is false
    listed: bool = False  # an app says which games are installed
    homebrew: list[Item] | None = None
    minutes: int | None = None  # played in `weeks`; None: not known
    weeks: int = 0
    partial: bool = False  # one of these weeks is not covered whole
    by_week: dict[str, int] = field(default_factory=dict)  # the minutes of each week covered, `2026-W52`
    speed: Speed | None = None  # how fast it downloads from here, and what slows it (speeds.py)
    refused: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)  # neither sent nor refused

    @property
    def user(self) -> str:
        return self.entries[0].user

    @property
    def console(self) -> str:
        return self.entries[0].console

    @property
    def page(self) -> str:
        """Where an operator reads it: the page of the device heard last, which may speak for another now."""
        return f"/admin/devices/{self.entries[0].device_id}?console={self.console}"

    @property
    def received(self) -> str:
        return self.entries[0].received

    @property
    def device(self) -> str:
        return ", ".join(dict.fromkeys(e.device for e in self.entries))

    @property
    def installed(self) -> int | None:
        return sum(1 for g in self.games or () if g.version is not None) if self.listed else None

    @property
    def late(self) -> int | None:
        """How many of its games have a newer version; None when no app says which are installed."""
        return sum(1 for g in self.games or () if g.newer is not None) if self.listed else None


def _is_update(app_id: str, title_id: str) -> bool:
    """Whether what is merged into a game's file is its update, and not one of its add-ons."""
    try:
        return int(app_id, 16) == int(title_id, 16) + 0x800
    except ValueError:
        return False


@dataclass(frozen=True, slots=True)
class Newest:
    """The newest version of a game: the library's or, when it has none, the one Atlas knows."""

    code: int
    name: str  # "v65536" when nothing here gives it a better one
    atlas: bool = False


class Shelf:
    """What the library has and how it names things, for the sheets of one page. `wanted`: only these titles."""

    def __init__(self, projection: Projection, wanted: Iterable[str] | None = None) -> None:
        self.projection = projection
        titles = set(wanted) if wanted is not None else None
        self.latest: dict[str, tuple[int, str]] = {}
        for app in projection.library.apps():
            if (titles is not None and app.title_id not in titles) or projection.lent(app.id) is not None:
                continue  # a friend's version is not one this server has for everybody
            held = [(app.version_code, app.version_name)] if app.type in ("base", "update") else []
            held += [(o.version_code, None) for o in app.includes or () if _is_update(o.app_id, app.title_id)]
            for code, name in held:
                if code >= self.latest.get(app.title_id, (-1, ""))[0]:
                    self.latest[app.title_id] = code, name or f"v{code}"
        self.homebrew = {entry.id: entry for entry in projection.library.homebrew(())}
        self._newest: dict[str, Newest | None] = {}

    @staticmethod
    def of(projection: Projection) -> Shelf:
        """The shelf of the whole library as it is now: the same one until something of it changes, for what is made of
        it to be kept as long."""
        now = projection.mark()
        held = projection.shelf
        if held is not None and len(held[0]) == len(now) and all(a is b for a, b in zip(held[0], now, strict=True)):
            return cast("Shelf", held[1])
        shelf = Shelf(projection)  # after its mark: a change meanwhile is read the next time
        projection.shelf = now, shelf
        return shelf

    def newest(self, title_id: str) -> Newest | None:
        if title_id not in self._newest:
            self._newest[title_id] = self._find(title_id)
        return self._newest[title_id]

    def _find(self, title_id: str) -> Newest | None:
        if (held := self.latest.get(title_id)) is not None:
            return Newest(*held)
        atlas = self.projection.atlas
        known = atlas.latest(title_id) if atlas is not None else None
        return Newest(known.version, f"v{known.version}", True) if known is not None else None

    def behind(self, entry: TelemetryHomebrew) -> bool | None:
        """Whether this server has a newer version of a console's homebrew; None when nobody can say. Two versions are
        compared by their build alone: their texts have no order of their own."""
        ours = self.homebrew.get(entry.id) if entry.id else None
        if ours is None or entry.build is None or not packages_of(ours):
            return None
        return entry.build < ours.build

    def title(self, title_id: str) -> str | None:
        sheet, atlas = self.projection.title(title_id), self.projection.atlas
        if sheet is not None and sheet.name:
            return sheet.name
        return atlas.title_name(title_id) if atlas is not None else None


def _weeks(play: TelemetryPlay) -> list[str]:
    """The last weeks the document covers, four at most."""
    first, last = week_start(play.first_week), week_start(play.last_week)
    if first is None or last is None:
        return []
    days = [last - timedelta(weeks=n) for n in range(_WEEKS)]
    return [week_of(day) for day in days if day >= first]


def _by_week(play: TelemetryPlay) -> dict[str, int]:
    """The minutes of every week the document covers, a year of them at most: one without a game is a zero."""
    first, last = week_start(play.first_week), week_start(play.last_week)
    if first is None or last is None:
        return {}
    days = [last - timedelta(weeks=n) for n in range(53)]
    return {w: sum(t.weeks.get(w, 0) for t in play.titles) for w in (week_of(day) for day in days if day >= first)}


def _games(apps: Sequence[TelemetryApp], played: dict[str, int] | None, shelf: Shelf) -> list[Item]:
    here: dict[str, list[TelemetryApp]] = {}
    for app in apps:
        here.setdefault(app.title_id, []).append(app)
    items = []
    for title_id in dict.fromkeys((*here, *(t for t, n in (played or {}).items() if n))):
        found = here.get(title_id, [])
        top = max((a for a in found if a.type in ("base", "update")), key=lambda a: a.version_code, default=None)
        latest = shelf.newest(title_id)
        items.append(
            Item(
                id=title_id,
                name=shelf.title(title_id),
                version=(top.version_name or f"v{top.version_code}") if top is not None else None,
                newer=latest.name if latest and top is not None and latest.code > top.version_code else None,
                known=latest is not None and top is not None,
                elsewhere=latest is not None and latest.atlas,
                addons=sum(1 for a in found if a.type == "dlc"),
                minutes=played.get(title_id, 0) if played is not None else None,
            )
        )
    return sorted(items, key=lambda i: (-(i.minutes or 0), (i.name or i.id).casefold(), i.id))


def _homebrew(document: Telemetry, shelf: Shelf) -> list[Item]:
    items = []
    for entry in document.homebrew or ():
        ours = shelf.homebrew.get(entry.id) if entry.id else None
        items.append(
            Item(
                id=entry.id or "",
                name=entry.name or (ours.name if ours is not None else None),
                version=entry.version or (str(entry.build) if entry.build is not None else None),
                newer=ours.version if ours is not None and shelf.behind(entry) else None,
                known=ours is not None and entry.build is not None,
                manual=entry.source == "manual",
            )
        )
    return sorted(items, key=lambda i: (i.name or i.id).casefold())


def sheet(
    kept: Sequence[tuple[StoredTelemetry, Telemetry]],
    projection: Projection | None,
    wanted: Sequence[str] = TELEMETRY_SECTIONS,
    shelf: Shelf | None = None,
) -> Sheet:
    """One console from what its apps sent, the last received first. `wanted`: the sections the server asks for.
    Without a `projection`, the games and the homebrew are not read against the library, nor listed. `shelf`: the
    library read once, for many consoles."""
    out = Sheet([entry for entry, _ in kept])
    out.apps = {entry.homebrew: (doc.app.name, doc.app.version) for entry, doc in kept}

    def last(section: str) -> Telemetry | None:
        return next((doc for _, doc in kept if getattr(doc, section) is not None), None)

    if (found := last("system")) is not None and (system := found.system) is not None:
        out.model = MODELS.get(system.model, system.model) if system.model else None
        out.version = system.version
        if system.custom is not None:
            out.custom = CUSTOM.get(system.custom.name, system.custom.name)
            out.custom_version = system.custom.version
        out.modules = [(m.name, m.version) for m in system.modules or ()]
    played: dict[str, int] | None = None
    if (found := last("play")) is not None and found.play is not None:
        weeks = _weeks(found.play)
        played = {t.title_id: sum(t.weeks.get(w, 0) for w in weeks) for t in found.play.titles}
        out.minutes, out.weeks = sum(played.values()), len(weeks)
        out.by_week = _by_week(found.play)
        out.partial = bool(set(weeks) & set(found.play.partial or ()))
    if (found := last(SPEEDS)) is not None and found.transfers is not None:
        said = last("system")
        out.speed = read_speed(found.transfers, said.system.model if said is not None and said.system else None)
    listed = last("apps")
    apps = listed.apps or [] if listed is not None else []
    if projection is not None:
        shelf = shelf or Shelf(projection, {a.title_id for a in apps})
        if listed is not None or played is not None:
            out.games, out.listed = _games(apps, played, shelf), listed is not None
        if (found := last("homebrew")) is not None:
            out.homebrew = _homebrew(found, shelf)
    missing = [s for s in wanted if last(s) is None]
    kept_back = {s for entry, _ in kept for s in (*entry.refused, *entry.stopped)}
    out.refused = [s for s in missing if s in kept_back]
    out.unknown = [s for s in missing if s not in kept_back]
    return out


def _read(document: JSONObject) -> Telemetry | None:
    try:
        return Telemetry.from_json(document)
    except DocumentError:  # a file somebody edited
        return None


def made[T](
    records: TelemetryRecords,
    what: str,
    entries: Sequence[StoredTelemetry],
    of: tuple[object, ...],
    make: Callable[[], T],
) -> T:
    """`BridgeTelemetry.made`, where the records are kept by it."""
    store = records.store
    return store.made(what, entries, of, make) if isinstance(store, BridgeTelemetry) else make()


def _document(records: TelemetryRecords, entry: StoredTelemetry, use: str) -> Telemetry | None:
    """The document of an entry this use is in effect for. The main uses read the same of it, all there is."""

    def read() -> Telemetry | None:
        document = records.document(*entry.key, use=use)
        return _read(document) if document is not None else None

    return made(records, f"document {entry.homebrew}", [entry], (), read) if use in MAIN_USES else read()


def gathered(
    records: TelemetryRecords, use: str, *, user: str | None = None, console: str | None = None
) -> list[list[tuple[StoredTelemetry, Telemetry]]]:
    """What the consoles this use is in effect for sent, the last heard first: every one, those of an account, or one.
    Two apps of one console are together."""
    kept: dict[tuple[str, str], list[tuple[StoredTelemetry, Telemetry]]] = {}
    for entry in records.entries(user, use=use):
        if console not in (None, entry.console):
            continue
        if (read := _document(records, entry, use)) is not None:
            kept.setdefault((entry.user, entry.console), []).append((entry, read))
    return list(kept.values())


def consoles(
    records: TelemetryRecords,
    projection: Projection,
    use: str,
    *,
    user: str | None = None,
    console: str | None = None,
) -> list[Sheet]:
    """The sheets of the consoles `gathered` finds, one for each."""
    shelf, sections = Shelf.of(projection), records.settings.sections
    return [
        made(
            records,
            "sheet",
            [entry for entry, _ in some],
            (shelf, sections),
            partial(sheet, some, projection, sections, shelf),
        )
        for some in gathered(records, use, user=user, console=console)
    ]


# -- for the account itself ---------------------------------------------------------


def without_hidden(document: JSONObject, hides: Callable[[str], bool]) -> JSONObject:
    """A document without the games the account's age limit hides (L-5.10-26)."""

    def shown(games: object) -> list[JSONObject]:
        listed = games if isinstance(games, list) else []
        return [g for g in listed if isinstance(g, dict) and not hides(str(g.get("title_id")))]

    out = dict(document)
    if "apps" in out:
        out["apps"] = [*shown(out["apps"])]
    if isinstance(play := out.get("play"), dict):
        out["play"] = {**play, "titles": [*shown(play.get("titles"))]}
    return out


def own(
    records: TelemetryRecords, projection: Projection, user: str, hides: Callable[[str], bool]
) -> list[tuple[StoredTelemetry, Sheet]]:
    """What an account's consoles sent, app by app, as its person reads it before erasing any of it."""
    out = []
    for entry in records.entries(user):
        document = records.document(*entry.key)
        read = _read(without_hidden(document, hides)) if document is not None else None
        if read is not None:
            out.append((entry, sheet([(entry, read)], projection, records.settings.sections, Shelf.of(projection))))
    return out
