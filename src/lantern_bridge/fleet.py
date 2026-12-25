# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The consoles as a whole: how many are on which system, model and app, which games and homebrew they have and how
many are behind, today and day by day.

It reads the telemetry (telemetry.py) of the consoles whose user agreed to be counted (the use ``statistics``), and of
no other. A console counts once, however many of its apps speak for it.

**Day by day** is what the bridge counted, not what it kept of anybody: ``statistics.sqlite3`` (``schema`` 1) holds, for
each UTC day, how many consoles had a value ("8 on 23.6.0"), without an account, a device or a console's id. These
counts stay when a person stops or erases their telemetry, as the spec allows (L-5.10-40) and as the person's page
says; a day older than `KEEP_DAYS` is dropped. A day the bridge did not count is absent: it is never read as zero.
Beside them, week by week and as long, how many consoles each thing slowed (speeds.py): of at least three, and never
the day.

`View` is what the address of a page asks for (period, comparison, filters, order), and `overview` what the page shows.

**Behind** is said of a game when the library has a newer version than the console or, when it has none, when Atlas
knows one; of a homebrew, when the server has a newer build. Without either, nothing is said. A day keeps how many
consoles were behind in something, never in what.

**The filters** are a rule of conditions.py, judged on what each console said last. The counts of the days name nobody,
so they cannot be filtered: with a filter, the figures are those of today, and the systems over the period are read
from the consoles whose user also chose to have a history kept (console_history.py). The page says how many of them
there are, and the two charts are never one over the other: they do not count the same thing.

**What was downloaded here** is read from the accounts' activity (downloads.py) for the consoles whose user agreed to
that as well, the use ``downloads``: a filter ("did not download 1.3.0 since it came"), and a column of the games.
Nothing of it is counted day by day.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock
from functools import partial
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import urlencode

from lantern.homebrew import packages_of
from lantern.models import Telemetry, TelemetryApp, TelemetryHomebrew, TelemetryPlay
from lantern.server.accounts import parse_time
from lantern.server.telemetry import StoredTelemetry, TelemetryRecords
from lantern.telemetry import week_of, week_start

from lantern_bridge.arrivals import Arrival, Arrivals
from lantern_bridge.conditions import (
    ABSENT,
    UNKNOWN,
    Answer,
    Condition,
    Group,
    Kind,
    Log,
    Match,
    Operator,
    Rule,
    RuleError,
    arrange,
    dumps,
    happened,
    judge,
    loads,
    parse,
    to_document,
    version_key,
)
from lantern_bridge.console_history import Past, past
from lantern_bridge.downloads import Downloads, Taken, titles
from lantern_bridge.telemetry import SILENT_DAYS, Sheet, Shelf, gathered, made, sheet

log = logging.getLogger("lantern_bridge.fleet")

FILE = "statistics.sqlite3"
SCHEMA = 1
KEEP_DAYS = 400
#: Counted all the same, and said: a console that sent nothing for this long.
STALE = timedelta(days=SILENT_DAYS)
PERIODS = (7, 30, 90, 365)
#: The time played goes by whole weeks: a console says neither the day nor the hour. It sends `SENT_WEEKS` of them; the
#: periods beyond, and any week up to `KEPT_WEEKS` ago, are for the consoles that have a history.
WEEKS = (1, 4, 12, 26, 52)
SENT_WEEKS = 12
KEPT_WEEKS = 105
PAGE = 50
_USUAL = 30
_USUAL_WEEKS = 4
_COUNT = 3600.0  # the day under way is counted again this often, and settles when it ends
DAILY = 31  # up to so many days, one bar a day; beyond, one a week
_ROWS = 12  # the values one card lists; the others are added up
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

#: (what is counted, a name, a version) -> how many consoles. An empty name and version: the console did not say.
#: `consoles` and `stale` count whole consoles; the others are `firmware`, `custom`, `model`, `app` and `module`, and
#: `games` and `homebrew`, whose name is one of `STATES`.
#: A later version adds others without a new schema: a reader asks for those it knows.
Census = Mapping[tuple[str, str, str], int]
#: Of a console's games, or of its homebrew: one of them at least is behind, none is, or nobody can say.
STATES = ("late", "current", "unknown")


@dataclass(frozen=True, slots=True)
class Held:
    """A game or a homebrew of a console."""

    name: str | None  # as the console says it: only for a homebrew
    version: str | None
    late: bool | None  # None: no newest version is known, or not which one the console has


def _state(held: Mapping[str, Held] | None) -> str:
    if held is None:
        return "unknown"
    verdicts = [one.late for one in held.values()]
    if any(verdicts):
        return "late"
    return "current" if False in verdicts or not verdicts else "unknown"


def _late(held: Mapping[str, Held] | None) -> int | None:
    """How many are behind, None when nobody can say."""
    return None if held is None or _state(held) == "unknown" else sum(1 for one in held.values() if one.late)


@dataclass(frozen=True, slots=True)
class Unit:
    """One console, once."""

    sheet: Sheet
    titles: Mapping[str, Held] | None  # the games installed, by id; None when no app says it
    homebrew: Mapping[str, Held] | None  # by id or, without one, by name
    stale: bool
    versions: Mapping[tuple[str, int], str] = field(default_factory=dict)  # a game's id and version code -> its name
    play: TelemetryPlay | None = None  # None when no app says it

    taken: Taken | None = None  # what it downloaded here; None when its user did not agree to have it read
    past: Past | None = None  # None when no history is kept, or when it was not asked for

    @property
    def games(self) -> int | None:
        return len(self.titles) if self.titles is not None else None

    @property
    def key(self) -> tuple[str, str]:
        return self.sheet.user, self.sheet.console

    @property
    def late(self) -> int | None:
        """How many of its games and its homebrew are behind."""
        known = [n for n in (_late(self.titles), _late(self.homebrew)) if n is not None]
        return sum(known) if known else None


def _titles(apps: Iterable[TelemetryApp], shelf: Shelf | None) -> dict[str, Held]:
    out = {}
    for app in sorted(apps, key=lambda a: a.version_code):  # the version is the update's, the last in this order
        if app.type in ("base", "update"):
            newest = shelf.newest(app.title_id) if shelf is not None else None
            late = app.version_code < newest.code if newest is not None else None
            out[app.title_id] = Held(None, app.version_name, late)
    return out


def _homebrew(entries: Iterable[TelemetryHomebrew], shelf: Shelf | None) -> dict[str, Held]:
    out: dict[str, Held] = {}
    for entry in entries:
        key = entry.id or entry.name
        if key and key not in out:
            out[key] = Held(entry.name, entry.version, shelf.behind(entry) if shelf is not None else None)
    return out


def units(
    records: TelemetryRecords,
    use: str,
    now: datetime,
    shelf: Shelf | None = None,
    downloads: Downloads | None = None,
    *,
    histories: bool = False,
) -> list[Unit]:
    """The consoles this use is in effect for, the last heard first. Without a `shelf`, nothing is said to be behind;
    without `downloads`, nor of what was downloaded. `histories`: with the past of those that have one."""
    out = []
    found, sections = gathered(records, use), records.settings.sections
    consoles = [[entry for entry, _ in kept] for kept in found]
    taken = downloads.of_each(consoles) if downloads is not None else [None] * len(found)
    for kept, entries, went in zip(found, consoles, taken, strict=True):
        unit = made(
            records,
            "unit" if shelf is not None else "unit alone",
            entries,
            (shelf, sections),
            partial(_unit, kept, sections, shelf),
        )
        received = parse_time(entries[0].received)
        stale = received is None or received < now - STALE
        before = past(records, entries, use, now.date()) if histories else None
        out.append(replace(unit, stale=stale, taken=went, past=before))
    return out


def _unit(kept: Sequence[tuple[StoredTelemetry, Telemetry]], sections: Sequence[str], shelf: Shelf | None) -> Unit:
    """One console, for what neither the hour nor the use changes."""
    apps = next((doc.apps for _, doc in kept if doc.apps is not None), None)
    homebrew = next((doc.homebrew for _, doc in kept if doc.homebrew is not None), None)
    return Unit(
        sheet(kept, None, sections),
        _titles(apps, shelf) if apps is not None else None,
        _homebrew(homebrew, shelf) if homebrew is not None else None,
        False,
        {(a.title_id, a.version_code): a.version_name for a in apps or () if a.version_name and a.type != "dlc"},
        next((doc.play for _, doc in kept if doc.play is not None), None),
    )


def census(fleet: Iterable[Unit]) -> Census:
    counts: Counter[tuple[str, str, str]] = Counter({("consoles", "", ""): 0, ("stale", "", ""): 0})
    # Zero is written too: a day without these was counted before the bridge looked at them
    counts.update({(what, state, ""): 0 for what in ("games", "homebrew") for state in STATES})
    for unit in fleet:
        s = unit.sheet
        # A set: two apps, or two modules, of the same name and version are still one console
        said = {
            ("consoles", "", ""),
            ("firmware", "", s.version or ""),
            ("custom", s.custom or "", s.custom_version or ""),
            ("model", s.model or "", ""),
            ("games", _state(unit.titles), ""),
            ("homebrew", _state(unit.homebrew), ""),
            *(("app", name, version) for name, version in s.apps.values()),
            *(("module", name, version or "") for name, version in s.modules),
        }
        if unit.stale:
            said.add(("stale", "", ""))
        counts.update(said)
    return counts


# -- the counts of each day ----------------------------------------------------------


class Counts:
    """The file. One of a newer schema, or that cannot be read, is left alone: nothing is counted nor shown."""

    def __init__(self, path: Path) -> None:
        self._lock = threading.Lock()
        self._db: sqlite3.Connection | None = None
        try:
            os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
            db = sqlite3.connect(path, check_same_thread=False)
            if db.execute("PRAGMA user_version").fetchone()[0] > SCHEMA:
                log.warning("%s is of a newer version: the days are not counted", path.name)
                db.close()
                return
            with db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS counts (day TEXT NOT NULL, field TEXT NOT NULL, name TEXT NOT NULL, "
                    "version TEXT NOT NULL, count INTEGER NOT NULL, PRIMARY KEY (day, field, name, version)) "
                    "WITHOUT ROWID"
                )
                db.execute(  # added since, without a new schema: nothing else reads it. `week`: its Monday
                    "CREATE TABLE IF NOT EXISTS slowed (week TEXT NOT NULL, cause TEXT NOT NULL, "
                    "count INTEGER NOT NULL, PRIMARY KEY (week, cause)) WITHOUT ROWID"
                )
                db.execute(f"PRAGMA user_version = {SCHEMA}")
            self._db = db
        except (OSError, sqlite3.Error) as error:
            log.warning("the days are not counted: %s cannot be used (%s)", path.name, type(error).__name__)

    def write(self, day: date, counts: Census) -> None:
        """The day as it stands, in place of what was counted of it before."""
        if self._db is None:
            return
        with self._lock, self._db:
            oldest = day - timedelta(days=KEEP_DAYS - 1)
            self._db.execute("DELETE FROM counts WHERE day = ? OR day < ?", (day.isoformat(), oldest.isoformat()))
            self._db.executemany(
                "INSERT INTO counts VALUES (?, ?, ?, ?, ?)", [(day.isoformat(), *key, n) for key, n in counts.items()]
            )

    def read(self, first: date, last: date, fields: Sequence[str] = ()) -> dict[date, Census]:
        """The days counted from `first` to `last`, both included; the others are not there. With `fields`, only these
        figures: many consoles make many versions of apps, a year of them takes long to read."""
        if self._db is None:
            return {}
        query, values = "SELECT day, field, name, version, count FROM counts WHERE ", [first.isoformat()]
        if fields:  # each day by its name: the key of the table then leads straight to the figures
            days = [(first + timedelta(days=n)).isoformat() for n in range((last - first).days + 1)]
            query += "day IN (SELECT value FROM json_each(?)) AND field IN (SELECT value FROM json_each(?))"
            values = [json.dumps(days), json.dumps(list(fields))]
        else:
            query += "day BETWEEN ? AND ?"
            values.append(last.isoformat())
        with self._lock:
            rows = self._db.execute(query, values).fetchall()
        out: dict[date, dict[tuple[str, str, str], int]] = {}
        for day, what, name, version, count in rows:
            out.setdefault(date.fromisoformat(day), {})[(what, name, version)] = count
        return dict(out)

    def write_slowed(self, week: date, causes: Mapping[str, int]) -> None:
        """How many consoles each thing slowed, in place of what was counted of this week before."""
        if self._db is None:
            return
        with self._lock, self._db:
            oldest = week - timedelta(days=KEEP_DAYS)
            self._db.execute("DELETE FROM slowed WHERE week = ? OR week < ?", (week.isoformat(), oldest.isoformat()))
            self._db.executemany(
                "INSERT INTO slowed VALUES (?, ?, ?)", [(week.isoformat(), *one) for one in causes.items()]
            )

    def slowed(self, first: date) -> dict[date, dict[str, int]]:
        """The weeks counted since `first`, by their Monday; the others are not there."""
        if self._db is None:
            return {}
        with self._lock:
            rows = self._db.execute(
                "SELECT week, cause, count FROM slowed WHERE week >= ? ORDER BY week, cause", (first.isoformat(),)
            ).fetchall()
        out: dict[date, dict[str, int]] = {}
        for week, cause, count in rows:
            out.setdefault(date.fromisoformat(week), {})[cause] = count
        return out

    def since(self, what: str = "consoles") -> date | None:
        """The first day this was counted."""
        if self._db is None:
            return None
        with self._lock:
            (day,) = self._db.execute("SELECT MIN(day) FROM counts WHERE field = ?", (what,)).fetchone()
        return date.fromisoformat(day) if day else None

    def last(self) -> date | None:
        """The last day counted."""
        if self._db is None:
            return None
        with self._lock:
            (day,) = self._db.execute("SELECT MAX(day) FROM counts").fetchone()
        return date.fromisoformat(day) if day else None

    def close(self) -> None:
        if self._db is not None:
            with self._lock:
                self._db.close()
                self._db = None


def counter(
    records: TelemetryRecords, counts: Counts, shelf: Callable[[], Shelf | None] = lambda: None
) -> Callable[[], None]:
    """What counts the day under way, once an hour and as soon as a day begins, while the bridge takes telemetry."""
    last: tuple[date, float] | None = None

    def count() -> None:
        nonlocal last
        now = datetime.now(UTC)
        due = last is None or last[0] != now.date() or time.monotonic() - last[1] >= _COUNT
        if due and "statistics" in records.settings.uses:
            last = now.date(), time.monotonic()
            counts.write(now.date(), census(units(records, "statistics", now, shelf())))

    return count


# -- the filters -----------------------------------------------------------------------

_PLAIN = {
    "model": Kind.TEXT,
    "firmware": Kind.VERSION,
    "received": Kind.DATE,
    "late-games": Kind.NUMBER,  # how many are behind
    "late-homebrew": Kind.NUMBER,
}
_THING = re.compile(r"((?:custom|app|module)(?=-version|:)|game|homebrew)(-version|-late)?:(.{1,260})", re.DOTALL)
#: A download, of any version or of the one of this code: `got-game:<title id>`, `got-game@65536:<title id>`.
_GOT = re.compile(r"got-(game|homebrew)(?:@([0-9]{1,10}))?:(.{1,260})", re.DOTALL)
_TITLE = re.compile(r"[0-9A-F]{16}")


class _Fields(Mapping[str, Kind]):
    """What a filter can ask: the plain fields, and for a modified system or something that runs in the background (by
    its name), an app, a game or a homebrew (by its id), whether it is there (`app:<id>`) and its version
    (`app-version:<id>`). Two fields, because a version nobody can read must not hide that the thing is there. A game
    or a homebrew can be behind as well (`game-late:<id>` is present), and was downloaded here or not (`_GOT`)."""

    def __getitem__(self, name: str) -> Kind:
        if name in _PLAIN:
            return _PLAIN[name]
        if (got := _GOT.fullmatch(name)) is not None:
            if not got[3].isprintable() or (got[1] == "game" and not _TITLE.fullmatch(got[3])):
                raise KeyError(name)
            return Kind.EVENT
        found = _THING.fullmatch(name)
        if found is None or not found[3].isprintable() or (found[1] == "game" and not _TITLE.fullmatch(found[3])):
            raise KeyError(name)
        return Kind.VERSION if found[2] == "-version" else Kind.TEXT

    def __iter__(self) -> Iterator[str]:
        return iter(_PLAIN)

    def __len__(self) -> int:
        return len(_PLAIN)


FIELDS = _Fields()


def value_of(unit: Unit, name: str) -> object:
    """What a console says of a field. Only its games and its homebrew are whole lists: an app that did not speak, or
    something in the background that no app told of, may well be there."""
    s = unit.sheet
    if name in _PLAIN:
        return {
            "model": s.model,
            "firmware": s.version,
            "received": parse_time(s.received),
            "late-games": _late(unit.titles),
            "late-homebrew": _late(unit.homebrew),
        }[name]
    if (got := _GOT.fullmatch(name)) is not None:
        return unit.taken.log(got[3], int(got[2]) if got[2] else None) if unit.taken is not None else UNKNOWN
    found = _THING.fullmatch(name)
    if found is None:
        return UNKNOWN
    what, asks, id_ = found.groups()
    held: Mapping[str, str | None] | None
    if what in ("game", "homebrew"):
        things = unit.titles if what == "game" else unit.homebrew
        if asks == "-late" and things is not None and id_ in things:
            late = things[id_].late
            return UNKNOWN if late is None else "here" if late else ABSENT
        held = {key: one.version for key, one in things.items()} if things is not None else None
    elif what == "app":
        held = {key: number for key, (_, number) in s.apps.items()}
    elif what == "module":
        held = dict(s.modules)
    else:
        held = {s.custom: s.custom_version} if s.custom else None
    if held is None:
        return UNKNOWN
    if id_ not in held:
        return ABSENT if what in ("game", "homebrew", "custom") else UNKNOWN
    return held[id_] if asks else "here"


def asked_by(rule: Rule | Group) -> Iterator[Condition]:
    """Every condition of a rule, those of its groups included."""
    for one in rule.conditions:
        if isinstance(one, Group):
            yield from asked_by(one)
        else:
            yield one


def choose(
    rule: Rule | None, fleet: Iterable[Unit], now: datetime, tell: Callable[[Unit, str], object] = value_of
) -> tuple[list[Unit], int]:
    """The consoles a filter keeps, and how many it leaves out because they did not say what it asks. `tell`: what is
    known of a field for a console, for a page that has more of them."""
    if rule is None:
        return list(fleet), 0
    names = {condition.field for condition in asked_by(rule)}
    chosen, unknown = [], 0
    for unit in fleet:
        answer = judge(rule, {name: tell(unit, name) for name in names}, now=now).answer
        if answer is Answer.YES:
            chosen.append(unit)
        unknown += answer is Answer.UNKNOWN
    return chosen, unknown


def with_condition(
    rule: Rule | None, row: Mapping[str, object], *, either: bool = False, fields: Mapping[str, Kind] = FIELDS
) -> Rule:
    """The rule with one more condition, which has to be true as well, or, with `either`, it or the last one. Raises
    `RuleError`."""
    rows: list[Any] = to_document(rule)["conditions"] if rule is not None else []
    if rule is not None and rule.match is Match.ANY:
        rows = [{"match": "any", "conditions": rows}]
    if either and rows:
        last = rows.pop()
        held = last["conditions"] if last.get("match") == "any" else [last]
        rows.append({"match": "any", "conditions": [*held, *([row] if row not in held else [])]})
    elif row not in rows:
        rows.append(row)
    return parse({"schema": 1, "match": "all", "conditions": rows}, fields)


def _downloaded(
    asked: Mapping[str, str], newest: Callable[[str], tuple[int, datetime | None] | None]
) -> dict[str, object]:
    """The condition of the form of downloads: `version` (any, or the newest here) and `when` (in the last `value`
    hours or days, since the newest version came, or from `start` to `end`, in UTC). A time that is not known is
    refused as ``window``."""
    name, when = asked.get("field", ""), asked.get("when", "")
    one = newest(name) if asked.get("version") == "newest" or when == "arrived" else None
    if asked.get("version") == "newest":
        if one is None:
            raise RuleError("window")
        name = name.replace(":", f"@{one[0]}:", 1)
    value: object = asked.get("value", "").strip() + ("h" if asked.get("unit") == "h" else "d")
    if when == "arrived":
        if one is None or one[1] is None:
            raise RuleError("window")
        value = one[1].isoformat()
    elif when == "between":
        value = [f"{asked.get(end, '').strip()}Z" for end in ("start", "end")]
    row = {"field": name, "operator": asked.get("op", ""), "value": value}
    try:
        parse({"schema": 1, "match": "all", "conditions": [row]}, FIELDS)
    except RuleError as error:
        raise RuleError("window") from error
    return row


def typed(
    asked: Mapping[str, str], newest: Callable[[str], tuple[int, datetime | None] | None] = lambda _: None
) -> dict[str, object]:
    """The condition of the page's form: `field`, `op` and `value`. It is `parse` that checks it. `newest`: the code of
    the newest version here of what a field of downloads names, and since when. May raise `RuleError`."""
    if _GOT.fullmatch(asked.get("field", "")):
        return _downloaded(asked, newest)
    name, operator, value = asked.get("field", ""), asked.get("op", ""), asked.get("value", "").strip()
    if operator in (Operator.PRESENT, Operator.ABSENT):
        return {"field": name.replace("-version:", ":", 1), "operator": operator}
    if operator == "late" and name in _PLAIN:
        return {"field": name, "operator": Operator.GT, "value": 0}
    if operator == "late":
        return {"field": name.replace("-version:", "-late:", 1), "operator": Operator.PRESENT}
    if name == "received" and operator in (Operator.WITHIN, Operator.OLDER):
        value += "d"
    return {"field": name, "operator": operator, "value": value}


@dataclass(frozen=True, slots=True)
class Choices:
    """What the form offers, from the consoles there are; `names` says how to call a thing, by its field."""

    models: list[str]
    versions: list[str]  # fields
    games: list[str]  # fields
    homebrew: list[str]  # fields
    downloads: list[str]  # fields; empty when no console shares its downloads
    names: Mapping[str, str]


def _homebrew_names(fleet: Iterable[Unit], shelf: Shelf) -> dict[str, str]:
    """How to call each homebrew: as this server does or, for one it does not have, as a console does."""
    said: dict[str, str] = {}
    for unit in fleet:
        for key, one in (unit.homebrew or {}).items():
            if one.name:
                said.setdefault(key, one.name)
            else:
                said.setdefault(key, key)
    return said | {key: shelf.homebrew[key].name for key in said if key in shelf.homebrew}


def _called(what: str, id_: str, code: int | None, shelf: Shelf, arrivals: Arrivals | None) -> str:
    """A game or a homebrew and, when a condition asks for one, its version."""
    ours = shelf.homebrew.get(id_) if what == "homebrew" else None
    name = (ours.name if ours is not None else shelf.title(id_) if what == "game" else None) or id_
    if code is None:
        return name
    if ours is not None and ours.build == code:
        return f"{name} {ours.version}"
    known = arrivals.of_title(id_, code) if arrivals is not None and what == "game" else None
    return f"{name} {known.version if known is not None else f'v{code}'}"


def newest_here(shelf: Shelf, arrivals: Arrivals) -> Callable[[str], tuple[int, datetime | None] | None]:
    """For the form of downloads: the newest version this server has of what a field names, and since when."""

    def newest(name: str) -> tuple[int, datetime | None] | None:
        got = _GOT.fullmatch(name)
        if got is None:
            return None
        if got[1] == "homebrew":
            ours = shelf.homebrew.get(got[3])
            came = arrivals.of_homebrew(got[3])
            return (ours.build, came.at if came is not None else None) if ours is not None else None
        top = shelf.newest(got[3])
        if top is None or top.atlas:
            return None
        came = arrivals.of_title(got[3], top.code)
        return top.code, came.at if came is not None else None

    return newest


def choices(rule: Rule | None, fleet: Sequence[Unit], shelf: Shelf, arrivals: Arrivals | None = None) -> Choices:
    title = shelf.title
    apps = {id_: name for unit in fleet for id_, (name, _) in unit.sheet.apps.items()}
    names = {f"app-version:{id_}": name for id_, name in apps.items()}
    names |= {f"custom-version:{u.sheet.custom}": u.sheet.custom for u in fleet if u.sheet.custom}
    names |= {f"module-version:{name}": name for unit in fleet for name, _ in unit.sheet.modules}
    versions = sorted(
        (f for f in names if f in FIELDS), key=lambda f: (not f.startswith("custom"), names[f].casefold())
    )
    held = {id_ for unit in fleet for id_ in unit.titles or ()}
    games = {f"game-version:{id_}": title(id_) or id_ for id_ in held}
    homebrew = {f"homebrew-version:{key}": name for key, name in _homebrew_names(fleet, shelf).items()}
    names |= games | homebrew
    got: dict[str, str] = {}
    if any(unit.taken is not None for unit in fleet):
        here = titles(unit.taken for unit in fleet)
        got = {f"got-game:{id_}": title(id_) or id_ for id_ in held | {t for t in here if _TITLE.fullmatch(t)}}
        ours = {key for key in shelf.homebrew if f"homebrew-version:{key}" in homebrew or key in here}
        got |= {f"got-homebrew:{key}": shelf.homebrew[key].name for key in ours}
        names |= got
    for condition in asked_by(rule) if rule is not None else ():
        if (asks := _GOT.fullmatch(condition.field)) is not None:
            names[condition.field] = _called(asks[1], asks[3], int(asks[2]) if asks[2] else None, shelf, arrivals)
            continue
        found = _THING.fullmatch(condition.field)
        if found is not None:
            what, _, id_ = found.groups()
            known = names.get(f"{what}-version:{id_}") or (title(id_) if what == "game" else None)
            names[condition.field] = known or id_
    return Choices(
        sorted({u.sheet.model for u in fleet if u.sheet.model}, key=str.casefold),
        ["firmware", *versions],
        # Those nobody can name, last
        sorted((f for f in games if f in FIELDS), key=lambda f: (f.endswith(games[f]), games[f].casefold(), f)),
        sorted((f for f in homebrew if f in FIELDS), key=lambda f: (homebrew[f].casefold(), f)),
        sorted((f for f in got if f in FIELDS), key=lambda f: (f.endswith(got[f]), got[f].casefold(), f)),
        names,
    )


# -- what an address asks for ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class View:
    """The same for every page of statistics, so that a page is found again, or shared, by its address. It holds no
    name. `days` is a period that follows today; without it, `first` and `last` are the dates somebody chose. `weeks`,
    `week_from` and `week_to` (their Mondays) are the same for the time played (play_time.py). `since` stands for both:
    from the day a version came here, or the first whole week after it, until now."""

    first: date
    last: date
    days: int | None = _USUAL
    compare: bool = False
    sort: str = "received"
    down: bool = True
    page: int = 1
    more: int = 1  # the page of a second list, where there is one
    rule: Rule | None = None  # the filters
    weeks: int | None = _USUAL_WEEKS
    week_from: date | None = None
    week_to: date | None = None
    since: Arrival | None = None
    odd: bool = False  # the address asked for something that cannot be read: this is the usual view instead
    fields: ClassVar[Mapping[str, Kind]] = FIELDS  # what its filters can ask

    def asked(self, **changes: object) -> dict[str, object]:
        """What an address says for this view with `changes`: what is usual is left out."""
        if self.since is not None and changes.keys() & {"days", "weeks"}:  # another period, for every page
            changes = {"since": None, "days": _USUAL, "weeks": _USUAL_WEEKS, **changes}
        v = replace(self, **{"page": 1, "more": 1, **changes})  # type: ignore[arg-type]
        asked: dict[str, object] = {"days": v.days} if v.days else {"from": v.first, "to": v.last}
        if v.days == _USUAL:
            asked = {}
        if v.weeks is None and v.week_from is not None and v.week_to is not None:
            asked |= {"week_from": week_of(v.week_from), "week_to": week_of(v.week_to)}
        elif v.weeks not in (None, _USUAL_WEEKS):
            asked["weeks"] = v.weeks
        if v.since is not None:
            asked = {"since": v.since.key}
        if v.rule is not None:
            asked["filter"] = dumps(v.rule)
        if v.compare:
            asked["compare"] = 1
        if (v.sort, v.down) != ("received", True):
            asked |= {"sort": v.sort, "dir": "desc" if v.down else "asc"}
        if v.page > 1:
            asked["page"] = v.page
        if v.more > 1:
            asked["more"] = v.more
        return asked

    def order(self, columns: Collection[str], usual: str) -> tuple[str, bool]:
        """How to sort a list that has these columns, and whether downwards: another list's order is not this one's."""
        return (self.sort, self.down) if self.sort in columns or usual == self.sort else (usual, True)

    def query(self, **changes: object) -> str:
        """The address of this view with `changes`, ready to follow a page's path."""
        asked = self.asked(**changes)
        return f"?{urlencode(asked)}" if asked else ""

    def without(self, at: int) -> str:
        """The address of this view without one of its filters."""
        rule = self.rule
        rest = rule.conditions[:at] + rule.conditions[at + 1 :] if rule is not None else ()
        return self.query(rule=replace(rule, conditions=rest) if rule is not None and rest else None)

    @property
    def open(self) -> bool:
        """Whether one more filter can be added."""
        try:
            with_condition(self.rule, {"field": "received", "operator": "within", "value": "399d"}, fields=self.fields)
        except RuleError:
            return False
        return True

    @property
    def window(self) -> tuple[datetime, datetime]:
        """The period to the second, for what has an hour: from the first, included, to the second, excluded."""
        start = datetime.combine(self.first, clock(), UTC)
        if self.since is not None:
            start = max(start, self.since.at)
        return start, datetime.combine(self.last, clock(), UTC) + timedelta(days=1)

    @property
    def before(self) -> tuple[date, date]:
        """The period of the same length just before this one."""
        length = self.last - self.first
        return self.first - timedelta(days=1) - length, self.first - timedelta(days=1)


def _date(text: str | None) -> date | None:
    try:
        return date.fromisoformat(text) if text and _DAY.fullmatch(text) else None
    except ValueError:
        return None


#: What an address says of a period.
_PERIOD = ("days", "from", "to", "weeks", "week_from", "week_to", "since")


def play_weeks(today: date, count: int = SENT_WEEKS) -> list[date]:
    """The Mondays of the last `count` weeks, the one under way among them: without a history, a console speaks of no
    other than those it sends."""
    monday = today - timedelta(days=today.weekday())
    return [monday - timedelta(weeks=n) for n in range(count - 1, -1, -1)]


def read_view(
    asked: Mapping[str, str],
    today: date,
    find: Callable[[str], Arrival | None] = lambda _: None,
    fields: Mapping[str, Kind] = FIELDS,
) -> View:
    """The view of an address. What cannot be read gives the usual view, and says so: never a wrong figure. `find`: the
    version an address names (arrivals.py)."""
    usual = View(today - timedelta(days=_USUAL - 1), today)
    oldest = today - timedelta(days=KEEP_DAYS - 1)
    odd = replace(usual, odd=True)
    if "since" in asked:
        since = find(asked["since"])
        if since is None or since.at.date() > today:
            return odd
        asked = {key: value for key, value in asked.items() if key not in _PERIOD}
        weeks_known = play_weeks(today, KEPT_WEEKS)
        came = since.at.date()
        monday = came + timedelta(days=7 - came.weekday())  # the week it came in is not whole
        usual = replace(
            usual, first=max(came, oldest), days=None, weeks=None, week_from=max(monday, weeks_known[0]), since=since
        )
        usual = replace(usual, week_to=weeks_known[-1])
    if usual.since is not None:
        view = usual
    elif "from" in asked or "to" in asked:
        first, last = _date(asked.get("from")), _date(asked.get("to"))
        if first is None or last is None or first > last or first > today or last < oldest:
            return odd
        view = replace(usual, first=max(first, oldest), last=min(last, today), days=None)
    elif (days := asked.get("days", str(_USUAL))) in map(str, PERIODS):
        view = replace(usual, first=today - timedelta(days=int(days) - 1), days=int(days))
    else:
        return odd
    if usual.since is not None:
        pass
    elif "week_from" in asked or "week_to" in asked:
        begin, end = week_start(asked.get("week_from")), week_start(asked.get("week_to"))
        oldest_week, *_, now = play_weeks(today, KEPT_WEEKS)
        if begin is None or end is None or begin > end or begin > now or end < oldest_week:
            return odd
        view = replace(view, weeks=None, week_from=max(begin, oldest_week), week_to=min(end, now))
    elif (weeks := asked.get("weeks", str(_USUAL_WEEKS))) in map(str, WEEKS):
        view = replace(view, weeks=int(weeks))
    else:
        return odd
    sort, way = asked.get("sort", "received"), asked.get("dir", "desc")
    page, more = asked.get("page", "1"), asked.get("more", "1")
    known = sort in COLUMNS or sort in THINGS or sort == "played" or (sort.startswith("app:") and len(sort) <= 260)
    if not known or way not in ("asc", "desc") or not all(re.fullmatch(r"[1-9][0-9]{0,5}", n) for n in (page, more)):
        return odd
    if "filter" in asked:
        try:
            view = replace(view, rule=loads(asked["filter"], fields))
        except RuleError:  # of a newer bridge too: everybody instead of the few that were asked would be a wrong figure
            return odd
    compare = asked.get("compare") == "1"
    return replace(view, compare=compare, sort=sort, down=way == "desc", page=int(page), more=int(more))


# -- the page of the whole ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Row:
    """A value and how many consoles have it. `before`: at the end of the period before, None without a comparison."""

    name: str
    version: str
    count: int
    before: int | None = None
    newest: bool = False
    others: int = 0  # this row adds up so many values
    what: str = ""  # the field it counts

    @property
    def change(self) -> int | None:
        return None if self.before is None else self.count - self.before


@dataclass(frozen=True, slots=True)
class Band:
    """The consoles of neighbouring versions, one colour of the chart: `low` and `high` are the versions it goes from
    and to. `kind`: `newest`, `same` (the major version of the newest), `older`, or `unknown`; or one of `STATES`."""

    kind: str
    low: str = ""
    high: str = ""


@dataclass(frozen=True, slots=True)
class Bar:
    """A day, or the last day counted of a week. `parts` follow the bands; None: nothing was counted."""

    first: date
    last: date
    day: date | None = None
    parts: tuple[int, ...] | None = None

    @property
    def total(self) -> int:
        return sum(self.parts or ())


@dataclass(slots=True)
class Overview:
    view: View
    day: date | None  # the day the figures are of: the last one counted in the period
    earlier: date | None = None  # the day they are compared with
    since: date | None = None  # the first day ever counted
    comparable: bool = False
    consoles: Row | None = None
    stale: Row | None = None
    newest: Row | None = None  # the newest system seen
    custom: Row | None = None  # the newest version seen of the modified system most of them have
    firmware: list[Row] = field(default_factory=list)
    customs: list[Row] = field(default_factory=list)
    models: list[Row] = field(default_factory=list)
    apps: list[Row] = field(default_factory=list)
    bands: list[Band] = field(default_factory=list)
    bars: list[Bar] = field(default_factory=list)
    top: int = 2  # the top of the chart's scale
    weekly: bool = False
    total: int = 0  # with a filter: how many consoles are counted, and how many did not say what it asks
    unknown: int = 0
    kept: int = 0  # with a filter: how many of the consoles it keeps have a history that began by the end of the period

    @property
    def gaps(self) -> bool:
        return any(bar.parts is None for bar in self.bars)


def _newest(versions: Iterable[str]) -> str | None:
    known = [(key, v) for v in versions if (key := version_key(v)) is not None]
    return max(known)[1] if known else None


def _rows(what: str, counts: Census, earlier: Census | None, everyone: Census) -> list[Row]:
    """The values of one field, the names most consoles have first, and for each the newest version first; what is not
    known comes last. The newest version is that of `everyone`, whom a filter does not change."""
    found = {(name, version): n for (kind, name, version), n in counts.items() if kind == what}
    if earlier is not None:  # what nobody has any more is a change too
        found = {(name, version): 0 for kind, name, version in earlier if kind == what} | found
    weight = Counter[str]()
    for (name, _), n in found.items():
        weight[name] += n
    rows = []
    for name in sorted(weight, key=lambda n: (-weight[n], n.casefold(), n)):
        versions = [v for n, v in found if n == name]
        seen = {v for (kind, n, v), count in everyone.items() if kind == what and n == name and count}
        top = _newest(sorted(seen))
        for version in arrange(sorted(versions), Kind.VERSION, lambda v: v, descending=True):
            before = earlier.get((what, name, version), 0) if earlier is not None else None
            newest = version == top and len(seen | set(versions)) > 1
            rows.append(Row(name, version, found[(name, version)], before, newest, what=what))
    rows.sort(key=lambda r: not (r.name or r.version))
    if len(rows) > _ROWS + 1:
        rest = rows[_ROWS:]
        gone = sum(r.before or 0 for r in rest) if earlier is not None else None
        rows = [*rows[:_ROWS], Row("", "", sum(r.count for r in rest), gone, others=len(rest))]
    return rows


def _major(version: str) -> int:
    key = version_key(version)
    return key[0][0] if key is not None and key[0] else 0


def _systems(days: Iterable[Census]) -> set[str]:
    return {version for counts in days for (what, _, version), n in counts.items() if what == "firmware" and n}


def _bands(days: Iterable[Census], everyone: Iterable[Census] = ()) -> list[Band]:
    """The versions seen over the period in three groups at most, and the consoles that did not say. The newest is that
    of `everyone` too, whom a filter does not change."""
    seen = _systems(days)
    if (top := _newest(_systems(everyone))) is not None:
        seen.add(top)
    known = arrange(sorted(v for v in seen if version_key(v)), Kind.VERSION, lambda v: v)
    out = []
    if known:
        top = known[-1]
        rest = [v for v in known[:-1] if version_key(v) != version_key(top)]
        older = [v for v in rest if _major(v) != _major(top)]
        same = [v for v in rest if _major(v) == _major(top)]
        out += [Band("older", older[0], older[-1])] if older else []
        out += [Band("same", same[0], same[-1])] if same else []
        out += [Band("newest", top, top)]
    return [*out, Band("unknown")] if len(known) < len(seen) else out


def _parts(bands: Sequence[Band], counts: Census) -> tuple[int, ...]:
    totals: Counter[str] = Counter()
    newest = next((version_key(b.high) for b in bands if b.kind == "newest"), None)
    for (what, _, version), n in counts.items():
        if what != "firmware":
            continue
        key = version_key(version)
        if key is None or newest is None:
            totals["unknown"] += n
        elif key == newest:
            totals["newest"] += n
        else:
            totals["same" if key[0][:1] == newest[0][:1] else "older"] += n
    return tuple(totals[band.kind] for band in bands)


def _scale(peak: int) -> int:
    """The top of the scale: a round number close to the peak, whose half is a whole one too."""
    size = 1
    while True:
        for tenths in (20, 24, 30, 40, 50, 60, 80, 100, 120, 160) if size > 1 else (20, 40, 60, 80, 100, 120, 160):
            if tenths * size // 10 >= peak:
                return tenths * size // 10
        size *= 10


def _bars(view: View, days: Mapping[date, Census], parts: Callable[[Census], tuple[int, ...]], step: int) -> list[Bar]:
    out: list[Bar] = []
    last = view.last
    while last >= view.first:
        first = max(view.first, last - timedelta(days=step - 1))
        day = max((d for d in days if first <= d <= last), default=None)
        out.append(Bar(first, last, day, parts(days[day]) if day is not None else None))
        last = first - timedelta(days=1)
    return out[::-1]


def _figures(out: Overview, now: Census, then: Census | None, everyone: Census) -> None:
    """The figures of a day. `everyone` differs from `now` with a filter: the newest version is not the filter's."""

    def whole(what: str) -> Row:
        key = (what, "", "")
        return Row("", "", now.get(key, 0), then.get(key, 0) if then is not None else None, what=what)

    def top(what: str, name: str) -> Row | None:
        best = _newest(v for (kind, n, v), count in everyone.items() if kind == what and n == name and count)
        if best is None:
            return None
        before = then.get((what, name, best), 0) if then is not None else None
        return Row(name, best, now.get((what, name, best), 0), before, what=what)

    out.consoles, out.stale, out.newest = whole("consoles"), whole("stale"), top("firmware", "")
    out.firmware, out.customs = _rows("firmware", now, then, everyone), _rows("custom", now, then, everyone)
    out.models = _rows("model", now, then, everyone)
    out.apps = [*_rows("app", now, then, everyone), *_rows("module", now, then, everyone)]
    out.custom = top("custom", out.customs[0].name) if out.customs and out.customs[0].name else None


def overview(view: View, counts: Counts, live: tuple[date, Census] | None) -> Overview:
    """The figures at the end of the period, and the systems over it. `live`: today, as it is now."""
    start, end = view.before
    days = counts.read(start, view.last)
    if live is not None and view.last == live[0]:
        days[live[0]] = live[1]
    here = {d: c for d, c in days.items() if d >= view.first}
    out = Overview(view, max(here, default=None), since=counts.since() or (live[0] if live else None))
    earlier = max((d for d in days if d <= end), default=None)
    # Both periods whole: the counts had begun when the one before did
    out.comparable = earlier is not None and out.since is not None and out.since <= start
    if out.day is None:
        return out
    then = None
    if view.compare and out.comparable and earlier is not None:
        out.earlier, then = earlier, days[earlier]

    _figures(out, days[out.day], then, days[out.day])
    length = (view.last - view.first).days + 1
    out.weekly = length > DAILY
    out.bands = _bands(here.values())
    out.bars = _bars(view, here, partial(_parts, out.bands), 7 if out.weekly else 1)
    out.top = _scale(max((bar.total for bar in out.bars), default=0))
    return out


def filtered(view: View, fleet: Sequence[Unit], now: datetime, counts: Counts | None = None) -> Overview:
    """The figures of the consoles the filters keep, as they are now, and the systems over the period of those of them
    that have a history: a console is in a day from the one its history began. `counts` tells which was the newest."""
    chosen, unknown = choose(view.rule, fleet, now)
    everyone = census(fleet)
    out = Overview(view, now.date(), total=len(fleet), unknown=unknown)
    _figures(out, census(chosen), None, everyone)

    pasts = [u.past for u in chosen if u.past is not None and u.past.since <= view.last]
    out.kept, out.since = len(pasts), min((p.since for p in pasts), default=None)
    length = (view.last - view.first).days + 1
    out.weekly = length > DAILY
    step = 7 if out.weekly else 1
    days: dict[date, Census] = {}
    for back in range(0, length, step):  # the last day of each bar
        day = view.last - timedelta(days=back)
        if here := [p for p in pasts if p.since <= day]:
            days[day] = Counter(("firmware", "", p.firmware(day) or "") for p in here)
    if not days:
        return out
    whole = list(counts.read(view.first, view.last).values()) if counts is not None else []
    if view.last == now.date():
        whole.append(everyone)
    out.bands = _bands(days.values(), whole)
    out.bars = _bars(view, days, partial(_parts, out.bands), step)
    out.top = _scale(max(bar.total for bar in out.bars))
    return out


def narrowed(view: View, row: Mapping[str, object]) -> str:
    """The address of the list of consoles with one more condition, empty when there is no room for it."""
    try:
        return view.query(rule=with_condition(view.rule, row), sort="received", down=True)
    except RuleError:
        return ""


def leads(view: View, fleet: Iterable[Unit]) -> Callable[[Row], str]:
    """What gives a figure of today the address of the consoles behind it: the filters of the page and that value. It
    is empty for one that no filter says exactly, such as "not known" or a version that cannot be read."""
    ids: dict[str, set[str]] = {}
    for unit in fleet:
        for id_, (name, _) in unit.sheet.apps.items():
            ids.setdefault(name, set()).add(id_)

    def lead(row: Row) -> str:
        if not row.count or row.others:
            return ""
        asked: dict[str, object] = {"operator": "eq", "value": row.version}
        if row.what == "stale":
            asked = {"field": "received", "operator": "older", "value": f"{SILENT_DAYS}d"}
        elif row.what == "firmware":
            asked["field"] = "firmware"
        elif row.what in ("games", "homebrew"):  # what is not known cannot be chosen
            if row.name == "unknown":
                return ""
            operator = "gt" if row.name == "late" else "eq"
            asked = {"field": f"late-{row.what}", "operator": operator, "value": 0}
        elif row.what == "model":
            asked |= {"field": "model", "value": row.name}
        elif row.what == "app":
            if len(ids.get(row.name, ())) != 1:  # two apps of the same name are counted together
                return ""
            asked["field"] = f"app-version:{next(iter(ids[row.name]))}"
        else:
            asked["field"] = f"{row.what}-version:{row.name}"
        return narrowed(view, asked)

    return lead


# -- the games and the homebrew ----------------------------------------------------------------


@dataclass(slots=True)
class Trend:
    """How many consoles are behind in a game, or in a homebrew, and that over the period."""

    late: Row
    current: Row
    unknown: Row
    bands: list[Band] = field(default_factory=list)
    bars: list[Bar] = field(default_factory=list)
    top: int = 2
    weekly: bool = False

    @property
    def gaps(self) -> bool:
        return any(bar.parts is None for bar in self.bars)


@dataclass(slots=True)
class Behind:
    view: View
    day: date | None  # as in `Overview`, and so are the next three
    earlier: date | None = None
    since: date | None = None
    comparable: bool = False
    games: Trend | None = None  # None: the day has no figure
    homebrew: Trend | None = None


def _trend(what: str, now: Census, then: Census | None) -> Trend:
    late, current, unknown = (
        Row(state, "", now.get((what, state, ""), 0), then.get((what, state, ""), 0) if then else None, what=what)
        for state in STATES
    )
    return Trend(late, current, unknown)


def behind(view: View, counts: Counts, live: tuple[date, Census] | None) -> Behind:
    """How many consoles were behind at the end of the period, and over it. A day of before the bridge counted this is
    not a day without anything behind: it is not counted. `live`: today, as it is now."""
    start, end = view.before
    days = {d: c for d, c in counts.read(start, view.last).items() if ("games", "late", "") in c}
    if live is not None and view.last == live[0]:
        days[live[0]] = live[1]
    here = {d: c for d, c in days.items() if d >= view.first}
    out = Behind(view, max(here, default=None), since=counts.since("games") or (live[0] if live else None))
    earlier = max((d for d in days if d <= end), default=None)
    out.comparable = earlier is not None and out.since is not None and out.since <= start
    if out.day is None:
        return out
    then = None
    if view.compare and out.comparable and earlier is not None:
        out.earlier, then = earlier, days[earlier]
    weekly = (view.last - view.first).days + 1 > DAILY

    def drawn(what: str, trend: Trend) -> Trend:
        trend.bands, trend.weekly = [Band(state) for state in STATES], weekly
        trend.bars = _bars(view, here, lambda c: tuple(c.get((what, s, ""), 0) for s in STATES), 7 if weekly else 1)
        trend.top = _scale(max((bar.total for bar in trend.bars), default=0))
        return trend

    now = days[out.day]
    out.games = drawn("games", _trend("games", now, then))
    out.homebrew = drawn("homebrew", _trend("homebrew", now, then))
    return out


def behind_now(view: View, chosen: Iterable[Unit], now: datetime) -> Behind:
    """The same for the consoles the filters keep, as they are now and without a chart."""
    said = census(chosen)
    return Behind(view, now.date(), games=_trend("games", said, None), homebrew=_trend("homebrew", said, None))


@dataclass(frozen=True, slots=True)
class Thing:
    """A game or a homebrew, and how many consoles have it."""

    field: str  # "game:<id>", what a filter asks
    name: str
    newest: str | None  # None: not known, and neither is who is behind
    atlas: bool  # the newest is the one Atlas knows: this server has none
    held: int
    late: int | None  # None: nobody can say
    taken: int | None = None  # how many downloaded it over the period; None: nobody can say


#: The columns of the two lists of games and homebrew, which are sorted together.
THINGS: dict[str, tuple[Kind, Callable[[Thing], object]]] = {
    "title": (Kind.TEXT, lambda t: t.name[:200]),
    "newest": (Kind.VERSION, lambda t: t.newest),
    "held": (Kind.NUMBER, lambda t: t.held),
    "late": (Kind.NUMBER, lambda t: t.late),
    "taken": (Kind.NUMBER, lambda t: t.taken),
}


@dataclass(frozen=True, slots=True)
class Things:
    """A page of the games, or of the homebrew. `said`: how many consoles told which they have."""

    rows: list[Thing]
    total: int
    said: int
    page: int
    pages: int


@dataclass(frozen=True, slots=True)
class Shelves:
    games: Things
    homebrew: Things
    sort: str
    down: bool
    sharing: int = 0  # how many consoles share what they download


def shelves(view: View, chosen: Sequence[Unit], shelf: Shelf) -> Shelves:
    """What these consoles have, as they said last. It names no console."""
    sort, down = view.order(THINGS, "late")

    def tally(lists: Sequence[Mapping[str, Held]]) -> dict[str, list[bool | None]]:
        out: dict[str, list[bool | None]] = {}
        for held in lists:
            for key, one in held.items():
                out.setdefault(key, []).append(one.late)
        return out

    def behind(verdicts: Sequence[bool | None]) -> int | None:
        known = [late for late in verdicts if late is not None]
        return sum(known) if known else None

    def cut(things: list[Thing], said: int, page: int) -> Things:
        things.sort(key=lambda t: (-t.held, t.name.casefold(), t.field))
        kind, value = THINGS[sort]
        things = arrange(things, kind, value, descending=down)
        pages = max(1, -(-len(things) // PAGE))
        page = min(page, pages)
        return Things(things[(page - 1) * PAGE : page * PAGE], len(things), said, page, pages)

    # A version the library or Atlas only numbers has the name a console gives it
    named: dict[tuple[str, int], str] = {}
    played = [u.titles for u in chosen if u.titles is not None]
    for unit in chosen:
        named.update(unit.versions)
    start, end = view.window
    sharing = [u.taken for u in chosen if u.taken is not None]

    took: dict[str, list[Taken]] = {}
    for one in sharing:
        for what in {line.what for line in one.lines}:
            took.setdefault(what, []).append(one)
    # Those that have no line of a thing did not download it, or cannot tell: the same for every thing
    mute = {id(one) for one in sharing if happened(Log((), (), one.since), start, end) is None}

    def downloaded(key: str) -> int | None:
        """How many downloaded it; none is only said when it is known of each of them."""
        by = took.get(key, [])
        found = [happened(one.log(key), start, end) for one in by]
        if yes := sum(1 for did in found if did):
            return yes
        return 0 if sharing and None not in found and mute <= {id(one) for one in by} else None

    games = []
    for id_, verdicts in tally(played).items():
        newest = shelf.newest(id_)
        shown = None
        if newest is not None:
            plain = newest.name == f"v{newest.code}"
            shown = named.get((id_, newest.code), newest.name) if plain else newest.name
        atlas = newest is not None and newest.atlas
        games.append(
            Thing(
                f"game:{id_}", shelf.title(id_) or id_, shown, atlas, len(verdicts), behind(verdicts), downloaded(id_)
            )
        )
    brewed = [u.homebrew for u in chosen if u.homebrew is not None]
    names = _homebrew_names(chosen, shelf)
    homebrew = []
    for key, verdicts in tally(brewed).items():
        ours = shelf.homebrew.get(key)
        version = ours.version if ours is not None and packages_of(ours) else None
        late, taken = behind(verdicts), downloaded(key)
        homebrew.append(Thing(f"homebrew:{key}", names[key], version, False, len(verdicts), late, taken))
    return Shelves(cut(games, len(played), view.page), cut(homebrew, len(brewed), view.more), sort, down, len(sharing))


def paths(view: View, today: date) -> Callable[[Thing, str], str]:
    """What gives a game or a homebrew the address of the consoles that have it (`held`), of those that are behind
    (`late`), or of those that downloaded it over the period (`taken`)."""
    start, end = (at.isoformat() for at in view.window)

    def lead(thing: Thing, what: str) -> str:
        if what == "taken":
            name = f"got-{thing.field}"
            row = {"field": name, "operator": "done", "value": start if view.last == today else [start, end]}
            return narrowed(view, row) if name in FIELDS else ""
        name = thing.field.replace(":", "-late:", 1) if what == "late" else thing.field
        return narrowed(view, {"field": name, "operator": "present"}) if name in FIELDS else ""

    return lead


# -- the list ------------------------------------------------------------------------------

COLUMNS: dict[str, tuple[Kind, Callable[[Unit], object]]] = {
    "console": (Kind.TEXT, lambda u: f"{u.sheet.user} {u.sheet.device}"[:200]),
    "model": (Kind.TEXT, lambda u: u.sheet.model),
    "firmware": (Kind.VERSION, lambda u: u.sheet.version),
    "custom": (Kind.VERSION, lambda u: u.sheet.custom_version),
    "games": (Kind.NUMBER, lambda u: u.games),
    "late": (Kind.NUMBER, lambda u: u.late),
    "received": (Kind.DATE, lambda u: parse_time(u.sheet.received)),
}


@dataclass(frozen=True, slots=True)
class Listing:
    units: list[Unit]
    total: int
    unlisted: int  # counted, but their user did not agree to be shown one by one
    apps: list[tuple[str, str]]  # a column for each of the two apps most of them have: its id and its name
    page: int
    pages: int
    sort: str
    down: bool
    unknown: int = 0  # left out by the filters: they did not say what these ask


def listing(
    records: TelemetryRecords,
    view: View,
    now: datetime,
    shelf: Shelf | None = None,
    *,
    played: Callable[[Unit], int | None] = lambda _: None,
    downloads: Downloads | None = None,
    counted: Sequence[Unit] | None = None,
) -> Listing:
    """The consoles behind the figures, one by one: those that are counted and whose user also agreed to be seen.
    A filter names a console only for what it shows: it is judged on what may be seen, not on what is only counted.
    `played`: the minutes of a console over the weeks of the view. `counted`: those of the statistics, read already."""
    if counted is None:
        counted = units(records, "statistics", now, shelf, downloads)
    keys = {u.key for u in counted}
    seen = [u for u in units(records, "view", now, shelf, downloads, histories=True) if u.key in keys]
    found, unknown = choose(view.rule, seen, now)
    shown_keys = {u.key for u in seen}
    rest, silent = choose(view.rule, [u for u in counted if u.key not in shown_keys], now)
    names: dict[str, str] = {}
    held: Counter[str] = Counter()
    for unit in found:
        for id_, (name, _) in unit.sheet.apps.items():
            held[id_] += 1
            names.setdefault(id_, name)
    apps = [(id_, names[id_]) for id_ in sorted(held, key=lambda i: (-held[i], names[i].casefold(), i))[:2]]
    sort, down = view.order([*COLUMNS, "played", *([view.sort] if view.sort.startswith("app:") else ())], "received")
    if sort in COLUMNS:
        kind, value = COLUMNS[sort]
    elif sort == "played":
        kind, value = Kind.NUMBER, played
    else:
        id_ = sort.removeprefix("app:")
        kind, value = Kind.VERSION, lambda u: u.sheet.apps[id_][1] if id_ in u.sheet.apps else None
    found = arrange(found, kind, value, descending=down)
    if sort == "custom":  # two systems' versions do not compare: one system after the other
        found = arrange(found, Kind.TEXT, lambda u: u.sheet.custom)
    pages = max(1, -(-len(found) // PAGE))
    page = min(view.page, pages)
    shown = found[(page - 1) * PAGE : page * PAGE]
    return Listing(shown, len(found), len(rest), apps, page, pages, sort, down, unknown + silent)
