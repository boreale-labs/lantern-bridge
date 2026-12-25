# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What changed on a console, for those who chose to have it kept (Lantern spec § 5.10, the use ``history``).

The SDK writes it: for each app of a console, the differences between two documents, dated by the day the second one
came, and the minutes of the weeks that were over. This reads it for a page: `read()` puts the histories of a
console's apps together, so that what two of them say is said once, and turns packages into games and versions.

`past()` reads the same for the statistics (fleet.py, play_time.py), which count and name nobody: the system a console
was on, day after day, and the minutes of each week that is over.

What is not known stays so: a part no app says any more, a part said for the first time and a silence have their own
rows, and none of them reads as "installed" or "removed".
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from lantern._base import JSONObject
from lantern.server.telemetry import StoredTelemetry, TelemetryHistory, TelemetryRecords
from lantern.telemetry import week_of, week_start

from lantern_bridge.library import Projection
from lantern_bridge.telemetry import CUSTOM, MODELS, SILENCE, SILENT_DAYS, Shelf, days_between, made

_PARTS = ("app", "system", "homebrew", "apps")
#: The durations the settings offer, in days, and the months they are said in; 0 is without an end.
MONTHS = {90: 3, 180: 6, 365: 12, 545: 18, 730: 24}
_TOP = 3  # the games named for a week


@dataclass(frozen=True, slots=True)
class Thing:
    """The state of a game, a homebrew or a piece of the system. Two are the same when `mark` is."""

    mark: object
    name: str = field(compare=False)
    text: str | None = field(compare=False)  # its version; None: not known
    addons: int = field(default=0, compare=False)
    term: bool = field(default=False, compare=False)  # `name` is a word of the pages, to translate


@dataclass(frozen=True, slots=True)
class Row:
    """A line of a history. `kind`: `added`, `changed` or `removed`, from `before` to `after`; `first`, an app's first
    document, and `known`, a part said for the first time, with what they held; `unknown`, a part no app says any
    more; `silent`, no news from an app since the day `since`."""

    day: str
    kind: str
    name: str = ""
    before: Thing | None = None
    after: Thing | None = None
    term: bool = False
    system: str | None = None
    games: int | None = None
    homebrew: int | None = None
    since: str = ""


@dataclass(frozen=True, slots=True)
class Week:
    monday: str
    minutes: int | None  # None: not known
    games: tuple[tuple[str, int], ...] = ()  # the most played, with their minutes
    more: int = 0


@dataclass(slots=True)
class History:
    """The history of a console, or of one of its apps: `rows` and `weeks`, the last first."""

    since: str
    days: int | None  # how long it is kept; None: without an end
    size: int
    rows: list[Row]
    weeks: list[Week]
    silent: str | None = None  # the day of the last news, when there has been none for long

    @property
    def months(self) -> int | None:
        return MONTHS.get(self.days or 0)


def _id(part: str, value: Mapping[str, Any]) -> str:
    """What tells an item of a part from the others, as the SDK does."""
    if part == "apps":
        return str(value.get("app_id"))
    return str(value.get("id") or f"name:{value.get('name')}") if part == "homebrew" else part


def _items(part: str, value: object) -> dict[str, JSONObject]:
    listed = value if isinstance(value, list) else [value]
    return {_id(part, v): v for v in listed if isinstance(v, dict)}


def _text(value: object) -> str | None:
    return str(value) if value is not None else None


def _versioned(value: Mapping[str, Any]) -> Thing:
    text = _text(value.get("version") or value.get("build"))
    return Thing(text, str(value.get("name") or value.get("id")), text)


class _App:
    """One app of a console: what it said last, as its history is read day by day."""

    def __init__(self, entry: StoredTelemetry, document: JSONObject, history: TelemetryHistory, shelf: Shelf) -> None:
        self.homebrew, self.shelf = entry.homebrew, shelf
        self.apps: dict[str, str] = {}  # the console's apps by name, for the homebrew listed without its id
        app = document.get("app")
        self.name = str(app.get("name")) if isinstance(app, dict) else entry.homebrew
        self.days: dict[str, list[JSONObject]] = {}
        for change in history.changes:
            self.days.setdefault(str(change.get("day")), []).append(change)
        self.items: dict[str, dict[str, JSONObject]] = {p: {} for p in _PARTS}
        self.known: set[str] = set()
        # Every document names its app: without its first one, the beginning of the history was erased by its age.
        if not any(c.get("part") == "app" and "before" not in c for c in history.changes):
            self._begin(document, history)

    def _begin(self, document: JSONObject, history: TelemetryHistory) -> None:
        """What was known before the first change kept: what is known now, each change undone."""
        items = {p: _items(p, document.get(p)) for p in _PARTS}
        known = {p for p in _PARTS if p in document}
        for change in reversed(history.changes):
            part = str(change.get("part"))
            if part not in items:
                continue
            before, after = change.get("before"), change.get("after")
            if change.get("known") is False:
                items[part] = {}
                known.add(part)
            elif isinstance(before, dict):
                items[part][_id(part, before)] = before
            elif isinstance(after, dict):
                items[part].pop(_id(part, after), None)
                if not items[part]:
                    known.discard(part)
        self.items, self.known = items, known

    def advance(self, day: str) -> None:
        for change in self.days.get(day, ()):
            part, before, after = str(change.get("part")), change.get("before"), change.get("after")
            if part not in self.items:
                continue
            if change.get("known") is False:
                self.items[part] = {}
                self.known.discard(part)
                continue
            self.known.add(part)
            if isinstance(after, dict):
                self.items[part][_id(part, after)] = after
            elif isinstance(before, dict):
                self.items[part].pop(_id(part, before), None)

    def things(self, part: str) -> dict[str, Thing]:
        """The part as a page says it. An app, a module and a homebrew of the same id are one thing."""
        items = self.items[part]
        if part == "app":
            return {self.homebrew: _versioned(items[part])} if part in items else {}
        if part == "homebrew":
            ours = self.shelf.homebrew
            return {
                self.apps.get(str(v.get("name")), key) if "id" not in v else key: _versioned(
                    v if v.get("name") or key not in ours else {**v, "name": ours[key].name}
                )
                for key, v in items.items()
            }
        return self._games(items) if part == "apps" else self._system(items.get("system", {}))

    def _games(self, items: Mapping[str, JSONObject]) -> dict[str, Thing]:
        games: dict[str, list[Mapping[str, Any]]] = {}
        for item in items.values():
            games.setdefault(str(item.get("title_id")), []).append(item)
        out = {}
        for title, held in games.items():
            top = max(
                (a for a in held if a.get("type") in ("base", "update")), key=lambda a: a["version_code"], default=None
            )
            addons = frozenset(str(a.get("app_id")) for a in held if a.get("type") == "dlc")
            code = top["version_code"] if top is not None else None
            text = None if top is None else _text(top.get("version_name")) or f"v{code}"
            out[f"game:{title}"] = Thing((code, addons), self.shelf.title(title) or title, text, len(addons))
        return out

    @staticmethod
    def _system(system: Mapping[str, Any]) -> dict[str, Thing]:
        out = {}
        if version := system.get("version"):
            out["firmware"] = Thing(version, "Firmware", version, term=True)
        if model := system.get("model"):
            out["model"] = Thing(model, "Model", MODELS.get(model, model), term=True)
        if isinstance(custom := system.get("custom"), dict):
            name = str(custom.get("name"))
            out["custom"] = Thing((name, custom.get("version")), CUSTOM.get(name, name), _text(custom.get("version")))
        for module in system.get("modules") or ():
            out[_id("homebrew", module)] = _versioned(module)
        return out


class _Console:
    """The apps of a console read together: `state`, the last word on each thing, whichever app said it."""

    def __init__(self, apps: Sequence[_App]) -> None:
        self.apps = apps
        self.state: dict[str, Thing | None] = {}
        self.says: dict[str, set[str]] = {p: {a.homebrew for a in apps if p in a.known} for p in _PARTS}
        self.rows: list[Row] = []
        names = {a.name: a.homebrew for a in apps}
        for app in apps:
            app.apps = names
        for app in apps:
            for part in app.known:
                self.state.update(app.things(part))

    def day(self, day: str) -> None:
        for app in self.apps:
            if day not in app.days:
                continue
            self.rows += [
                Row(day, "silent", app.name, since=str(c.get("since")))
                for c in app.days[day]
                if c.get("part") == SILENCE
            ]
            old = {p: app.things(p) for p in _PARTS}
            known = set(app.known)
            app.advance(day)
            self._compare(day, app, old, known)

    def _compare(self, day: str, app: _App, old: Mapping[str, dict[str, Thing]], known: set[str]) -> None:
        fresh: dict[str, dict[str, Thing]] = {}
        rows: list[Row] = []
        for part in _PARTS:
            now, says = app.things(part), self.says[part]
            if part not in app.known:
                says.discard(app.homebrew)
                if part in known and not says:
                    rows.append(Row(day, "unknown", part))
                    for key in old[part]:
                        self.state.pop(key, None)
                continue
            if part not in known and (part == "app" or not says):
                fresh[part] = now
                self.state.update(now)
            else:
                rows += self._changes(day, old[part] if part in known else {}, now)
            says.add(app.homebrew)
        if fresh:
            firmware = fresh.get("system", {}).get("firmware")
            self.rows.append(
                Row(
                    day,
                    "first" if "app" in fresh else "known",
                    app.name,
                    system=firmware.text if firmware is not None else None,
                    games=len(fresh["apps"]) if "apps" in fresh else None,
                    homebrew=len(fresh["homebrew"]) if "homebrew" in fresh else None,
                )
            )
        self.rows += rows

    def _changes(self, day: str, old: Mapping[str, Thing], now: Mapping[str, Thing]) -> list[Row]:
        rows = []
        for key in dict.fromkeys((*old, *now)):
            before, after = old.get(key), now.get(key)
            if before == after:
                continue
            before = self.state.get(key, before)  # another app may have said it already
            self.state[key] = after
            thing = after or before
            if before == after or thing is None:
                continue
            fact = key in ("firmware", "model", "custom")  # one that is not said any more is not known, not removed
            kind = "changed" if fact or (before and after) else "added" if after else "removed"
            rows.append(Row(day, kind, thing.name, before, after, thing.term))
        return sorted(rows, key=lambda r: r.name.casefold())


def _played(histories: Iterable[TelemetryHistory]) -> dict[str, dict[str, int]]:
    """The minutes by game of each week kept. What two apps say of the same week is said once."""
    played: dict[str, dict[str, int]] = {}
    for history in histories:
        for week, minutes in history.play.items():
            held = played.setdefault(week, {})
            for title, count in minutes.items():
                held[title] = max(count, held.get(title, 0))
    return played


def _weeks(histories: Iterable[TelemetryHistory], shelf: Shelf) -> list[Week]:
    """The weeks from the first one kept to the last, those nobody said in between among them."""
    played = _played(histories)
    mondays = sorted(day for week in played if (day := week_start(week)) is not None)
    if not mondays:
        return []
    out, day = [], mondays[-1]
    while day >= mondays[0]:
        games = played.get(week_of(day))
        top = sorted((games or {}).items(), key=lambda g: (-g[1], g[0]))
        named = tuple((shelf.title(title) or title, count) for title, count in top[:_TOP])
        total = sum(games.values()) if games is not None else None
        out.append(Week(day.isoformat(), total, named, max(0, len(top) - _TOP)))
        day -= timedelta(weeks=1)
    return out


def without_hidden(history: TelemetryHistory, hides: Callable[[str], bool]) -> TelemetryHistory:
    """A history without the games the account's age limit hides (L-5.10-26)."""

    def shown(change: JSONObject) -> bool:
        item = change.get("after") or change.get("before")
        return change.get("part") != "apps" or not isinstance(item, dict) or not hides(str(item.get("title_id")))

    return TelemetryHistory(
        tuple(c for c in history.changes if shown(c)),
        {w: {t: n for t, n in games.items() if not hides(t)} for w, games in history.play.items()},
    )


def read(
    records: TelemetryRecords,
    projection: Projection,
    entries: Iterable[StoredTelemetry],
    *,
    use: str | None = None,
    hides: Callable[[str], bool] = lambda _: False,
    today: date | None = None,
) -> History | None:
    """The history these entries of one console have together, None without any. `use`: what it is read for, None for
    the account itself, whose age limit `hides` some games."""
    kept: list[tuple[StoredTelemetry, JSONObject, TelemetryHistory]] = []
    for entry in entries:
        history, document = records.history(*entry.key, use=use), records.document(*entry.key, use=use)
        if history is not None and document is not None and entry.since is not None:
            kept.append((entry, document, without_hidden(history, hides)))
    if not kept:
        return None
    shelf = Shelf.of(projection)
    console = _Console([_App(e, _shown(d, hides), h, shelf) for e, d, h in reversed(kept)])
    days = sorted({day for app in console.apps for day in app.days})
    for day in days:
        console.day(day)
    spans = [_span(records, entry) for entry, _, _ in kept]
    last = max(entry.received for entry, _, _ in kept)
    now = (today or datetime.now(UTC).date()).isoformat()
    return History(
        since=min(e.since for e, _, _ in kept if e.since is not None),
        days=None if None in spans else max(s for s in spans if s is not None),
        size=sum(e.history_size for e, _, _ in kept),
        rows=console.rows[::-1],
        weeks=_weeks((h for _, _, h in kept), shelf),
        silent=last[:10] if days_between(last, now) > SILENT_DAYS else None,
    )


# -- for the statistics ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Spell:
    """From `day` on, an app says that the console is on this system; None: it does not say."""

    day: date
    version: str | None


@dataclass(frozen=True, slots=True)
class Past:
    """What the histories of a console's apps say of its past, for a count: no name, and no game but in `play`."""

    since: date
    play: Mapping[str, Mapping[str, int]]  # week -> game -> minutes, for the weeks that were over
    spells: tuple[_Spell, ...] = ()  # in order

    def firmware(self, day: date) -> str | None:
        """The system the console was on at the end of this day, None when it is not known."""
        found = None
        for spell in self.spells:
            if spell.day > day:
                break
            found = spell.version
        return found


def _spells(history: TelemetryHistory, entry: StoredTelemetry, document: JSONObject, today: date) -> list[_Spell]:
    """What one app says of the system. It is not known from the day after its last news before a silence of more than
    `SILENT_DAYS`, until the day it is back."""

    def version(system: object) -> str | None:
        return _text(system.get("version")) if isinstance(system, dict) else None

    first = date.fromisoformat(str(entry.since))
    changes = [c for c in history.changes if c.get("part") == "system"]
    out: list[_Spell] = []
    if not any(c.get("part") == "app" and "before" not in c for c in history.changes):
        # The first document was erased by its age: before the first change kept, what that change replaced
        held = changes[0].get("before") if changes else document.get("system")
        out.append(_Spell(first, version(held)))
    out += [_Spell(date.fromisoformat(str(c["day"])), version(c.get("after"))) for c in changes]
    silences = [
        (date.fromisoformat(str(c["since"])), date.fromisoformat(str(c["day"])))
        for c in history.changes
        if c.get("part") == SILENCE
    ]
    last = date.fromisoformat(entry.received[:10])
    if (today - last).days > SILENT_DAYS:
        silences.append((last, date.max))
    for gone, back in silences:
        held_after = [s for s in out if s.day <= back]
        out = [s for s in out if s.day <= gone or s.day >= back]
        out.append(_Spell(max(gone + timedelta(days=1), first), None))
        if back != date.max and not any(s.day == back for s in out) and held_after:
            out.append(_Spell(back, held_after[-1].version))  # it came back as it was
        out.sort(key=lambda s: s.day)
    return out


def _together(apps: Sequence[Sequence[_Spell]]) -> tuple[_Spell, ...]:
    """The system as the apps of a console say it together: of those that say one, the one whose word is the latest."""
    out: list[_Spell] = []
    for day in sorted({spell.day for spells in apps for spell in spells}):
        said = [last for spells in apps if (last := next((s for s in reversed(spells) if s.day <= day), None))]
        known = [spell for spell in said if spell.version is not None]
        version = max(known, key=lambda s: s.day).version if known else None
        if not out or out[-1].version != version:
            out.append(_Spell(day, version))
    return tuple(out)


def past(records: TelemetryRecords, entries: Sequence[StoredTelemetry], use: str, today: date) -> Past | None:
    """The past of one console, from the histories this use, a main one, is in effect for; None without any."""
    if not any(entry.since is not None for entry in entries):
        return None
    return made(records, "past", entries, (today,), lambda: _past(records, entries, use, today))


def _past(records: TelemetryRecords, entries: Sequence[StoredTelemetry], use: str, today: date) -> Past | None:
    kept = []
    for entry in entries:
        history, document = records.history(*entry.key, use=use), records.document(*entry.key, use=use)
        if history is not None and document is not None and entry.since is not None:
            kept.append((entry, document, history))
    if not kept:
        return None
    return Past(
        min(date.fromisoformat(str(entry.since)) for entry, _, _ in kept),
        _played(history for _, _, history in kept),
        _together([_spells(history, entry, document, today) for entry, document, history in kept]),
    )


def _shown(document: JSONObject, hides: Callable[[str], bool]) -> JSONObject:
    apps = document.get("apps")
    if not isinstance(apps, list):
        return document
    return {**document, "apps": [a for a in apps if isinstance(a, dict) and not hides(str(a.get("title_id")))]}


def _span(records: TelemetryRecords, entry: StoredTelemetry) -> int | None:
    """How long an entry's history is kept: the fewer of what its person was told and of the settings."""
    told = records.entry_json(entry).get("history")
    days = told.get("days") if isinstance(told, dict) else None
    return days if isinstance(days, int) else None


def endless(records: TelemetryRecords, entries: Iterable[StoredTelemetry]) -> bool:
    """Whether one of these stays however long its console is silent: its history has no end."""
    return any(e.since is not None and _span(records, e) is None for e in entries)
