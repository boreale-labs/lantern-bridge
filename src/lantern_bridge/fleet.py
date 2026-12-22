# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The consoles as a whole: how many are on which system, model and app, today and day by day.

It reads the telemetry (telemetry.py) of the consoles whose user agreed to be counted (the use ``statistics``), and of
no other. A console counts once, however many of its apps speak for it.

**Day by day** is what the bridge counted, not what it kept of anybody: ``statistics.sqlite3`` (``schema`` 1) holds, for
each UTC day, how many consoles had a value ("8 on 23.6.0"), without an account, a device or a console's id. These
counts stay when a person stops or erases their telemetry, as the spec allows (L-5.10-40) and as the person's page
says; a day older than `KEEP_DAYS` is dropped. A day the bridge did not count is absent: it is never read as zero.

`View` is what the address of a page asks for (period, comparison, filters, order), and `overview` what the page shows.

**The filters** are a rule of conditions.py, judged on what each console said last. The counts of the days name nobody,
so they cannot be filtered: with a filter, the page shows the consoles of today and no chart.
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from lantern.models import TelemetryPlay
from lantern.server.accounts import parse_time
from lantern.server.telemetry import TelemetryRecords
from lantern.telemetry import week_of, week_start

from lantern_bridge.conditions import (
    ABSENT,
    UNKNOWN,
    Answer,
    Condition,
    Group,
    Kind,
    Match,
    Operator,
    Rule,
    RuleError,
    arrange,
    dumps,
    judge,
    loads,
    parse,
    to_document,
    version_key,
)
from lantern_bridge.telemetry import SILENT_DAYS, Sheet, gathered, sheet

log = logging.getLogger("lantern_bridge.fleet")

FILE = "statistics.sqlite3"
SCHEMA = 1
KEEP_DAYS = 400
#: Counted all the same, and said: a console that sent nothing for this long.
STALE = timedelta(days=SILENT_DAYS)
PERIODS = (7, 30, 90)
#: The time played goes by whole weeks: a console says neither the day nor the hour. The last is all it sends.
WEEKS = (1, 4, 12)
PAGE = 50
_USUAL = 30
_USUAL_WEEKS = 4
_COUNT = 3600.0  # the day under way is counted again this often, and settles when it ends
_DAILY = 31  # up to so many days, one bar a day; beyond, one a week
_ROWS = 12  # the values one card lists; the others are added up
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

#: (what is counted, a name, a version) -> how many consoles. An empty name and version: the console did not say.
#: `consoles` and `stale` count whole consoles; the others are `firmware`, `custom`, `model`, `app` and `module`.
#: A later version adds others without a new schema: a reader asks for those it knows.
Census = Mapping[tuple[str, str, str], int]


@dataclass(frozen=True, slots=True)
class Unit:
    """One console, once."""

    sheet: Sheet
    titles: Mapping[str, str | None] | None  # the games installed and their version, by id; None when no app says it
    stale: bool
    play: TelemetryPlay | None = None  # None when no app says it

    @property
    def games(self) -> int | None:
        return len(self.titles) if self.titles is not None else None

    @property
    def key(self) -> tuple[str, str]:
        return self.sheet.user, self.sheet.console


def units(records: TelemetryRecords, use: str, now: datetime) -> list[Unit]:
    """The consoles this use is in effect for, the last heard first."""
    out = []
    for kept in gathered(records, use):
        apps = next((doc.apps for _, doc in kept if doc.apps is not None), None)
        received = parse_time(kept[0][0].received)
        out.append(
            Unit(
                sheet(kept, None, records.settings.sections),
                {
                    # The version is the update's, the last in this order
                    a.title_id: a.version_name
                    for a in sorted(apps, key=lambda a: a.version_code)
                    if a.type in ("base", "update")
                }
                if apps is not None
                else None,
                received is None or received < now - STALE,
                next((doc.play for _, doc in kept if doc.play is not None), None),
            )
        )
    return out


def census(fleet: Iterable[Unit]) -> Census:
    counts: Counter[tuple[str, str, str]] = Counter({("consoles", "", ""): 0, ("stale", "", ""): 0})
    for unit in fleet:
        s = unit.sheet
        # A set: two apps, or two modules, of the same name and version are still one console
        said = {
            ("consoles", "", ""),
            ("firmware", "", s.version or ""),
            ("custom", s.custom or "", s.custom_version or ""),
            ("model", s.model or "", ""),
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

    def read(self, first: date, last: date) -> dict[date, Census]:
        """The days counted from `first` to `last`, both included; the others are not there."""
        if self._db is None:
            return {}
        with self._lock:
            rows = self._db.execute(
                "SELECT day, field, name, version, count FROM counts WHERE day BETWEEN ? AND ?",
                (first.isoformat(), last.isoformat()),
            ).fetchall()
        out: dict[date, dict[tuple[str, str, str], int]] = {}
        for day, what, name, version, count in rows:
            out.setdefault(date.fromisoformat(day), {})[(what, name, version)] = count
        return dict(out)

    def since(self) -> date | None:
        """The first day counted."""
        if self._db is None:
            return None
        with self._lock:
            (day,) = self._db.execute("SELECT MIN(day) FROM counts").fetchone()
        return date.fromisoformat(day) if day else None

    def close(self) -> None:
        if self._db is not None:
            with self._lock:
                self._db.close()
                self._db = None


def counter(records: TelemetryRecords, counts: Counts) -> Callable[[], None]:
    """What counts the day under way, once an hour and as soon as a day begins, while the bridge takes telemetry."""
    last: tuple[date, float] | None = None

    def count() -> None:
        nonlocal last
        now = datetime.now(UTC)
        due = last is None or last[0] != now.date() or time.monotonic() - last[1] >= _COUNT
        if due and "statistics" in records.settings.uses:
            last = now.date(), time.monotonic()
            counts.write(now.date(), census(units(records, "statistics", now)))

    return count


# -- the filters -----------------------------------------------------------------------

_PLAIN = {"model": Kind.TEXT, "firmware": Kind.VERSION, "received": Kind.DATE}
_THING = re.compile(r"(custom|app|module|game)(-version)?:(.{1,260})", re.DOTALL)
_TITLE = re.compile(r"[0-9A-F]{16}")


class _Fields(Mapping[str, Kind]):
    """What a filter can ask: the plain fields, and for a modified system or something that runs in the background (by
    its name), an app or a game (by its id), whether it is there (`app:<id>`) and its version (`app-version:<id>`).
    Two fields, because a version nobody can read must not hide that the thing is there."""

    def __getitem__(self, name: str) -> Kind:
        if name in _PLAIN:
            return _PLAIN[name]
        found = _THING.fullmatch(name)
        if found is None or not found[3].isprintable() or (found[1] == "game" and not _TITLE.fullmatch(found[3])):
            raise KeyError(name)
        return Kind.VERSION if found[2] else Kind.TEXT

    def __iter__(self) -> Iterator[str]:
        return iter(_PLAIN)

    def __len__(self) -> int:
        return len(_PLAIN)


FIELDS = _Fields()


def _value(unit: Unit, name: str) -> object:
    """What a console says of a field. Only its games are a whole list: an app that did not speak, or something in the
    background that no app told of, may well be there."""
    s = unit.sheet
    if name in _PLAIN:
        return {"model": s.model, "firmware": s.version, "received": parse_time(s.received)}[name]
    found = _THING.fullmatch(name)
    if found is None:
        return UNKNOWN
    what, version, id_ = found.groups()
    held: Mapping[str, str | None] | None
    if what == "game":
        held = unit.titles
    elif what == "app":
        held = {key: number for key, (_, number) in s.apps.items()}
    elif what == "module":
        held = dict(s.modules)
    else:
        held = {s.custom: s.custom_version} if s.custom else None
    if held is None:
        return UNKNOWN
    if id_ not in held:
        return ABSENT if what in ("game", "custom") else UNKNOWN
    return held[id_] if version else "here"


def _asked(rule: Rule | Group) -> Iterator[Condition]:
    for one in rule.conditions:
        if isinstance(one, Group):
            yield from _asked(one)
        else:
            yield one


def choose(rule: Rule | None, fleet: Iterable[Unit], now: datetime) -> tuple[list[Unit], int]:
    """The consoles a filter keeps, and how many it leaves out because they did not say what it asks."""
    if rule is None:
        return list(fleet), 0
    names = {condition.field for condition in _asked(rule)}
    chosen, unknown = [], 0
    for unit in fleet:
        answer = judge(rule, {name: _value(unit, name) for name in names}, now=now).answer
        if answer is Answer.YES:
            chosen.append(unit)
        unknown += answer is Answer.UNKNOWN
    return chosen, unknown


def with_condition(rule: Rule | None, row: Mapping[str, object], *, either: bool = False) -> Rule:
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
    return parse({"schema": 1, "match": "all", "conditions": rows}, FIELDS)


def typed(asked: Mapping[str, str]) -> dict[str, object]:
    """The condition of the page's form: `field`, `op` and `value`. It is `parse` that checks it."""
    name, operator, value = asked.get("field", ""), asked.get("op", ""), asked.get("value", "").strip()
    if operator in (Operator.PRESENT, Operator.ABSENT):
        return {"field": name.replace("-version:", ":", 1), "operator": operator}
    if name == "received" and operator in (Operator.WITHIN, Operator.OLDER):
        value += "d"
    return {"field": name, "operator": operator, "value": value}


@dataclass(frozen=True, slots=True)
class Choices:
    """What the form offers, from the consoles there are; `names` says how to call a thing, by its field."""

    models: list[str]
    versions: list[str]  # fields
    games: list[str]  # fields
    names: Mapping[str, str]


def choices(rule: Rule | None, fleet: Sequence[Unit], title: Callable[[str], str | None]) -> Choices:
    """`title` names a game."""
    apps = {id_: name for unit in fleet for id_, (name, _) in unit.sheet.apps.items()}
    names = {f"app-version:{id_}": name for id_, name in apps.items()}
    names |= {f"custom-version:{u.sheet.custom}": u.sheet.custom for u in fleet if u.sheet.custom}
    names |= {f"module-version:{name}": name for unit in fleet for name, _ in unit.sheet.modules}
    versions = sorted(
        (f for f in names if f in FIELDS), key=lambda f: (not f.startswith("custom"), names[f].casefold())
    )
    held = {id_ for unit in fleet for id_ in unit.titles or ()}
    games = {f"game-version:{id_}": title(id_) or id_ for id_ in held}
    names |= games
    for condition in _asked(rule) if rule is not None else ():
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
        names,
    )


# -- what an address asks for ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class View:
    """The same for every page of statistics, so that a page is found again, or shared, by its address. It holds no
    name. `days` is a period that follows today; without it, `first` and `last` are the dates somebody chose. `weeks`,
    `week_from` and `week_to` (their Mondays) are the same for the time played (play_time.py)."""

    first: date
    last: date
    days: int | None = _USUAL
    compare: bool = False
    sort: str = "received"
    down: bool = True
    page: int = 1
    rule: Rule | None = None  # the filters
    weeks: int | None = _USUAL_WEEKS
    week_from: date | None = None
    week_to: date | None = None
    odd: bool = False  # the address asked for something that cannot be read: this is the usual view instead

    def asked(self, **changes: object) -> dict[str, object]:
        """What an address says for this view with `changes`: what is usual is left out."""
        v = replace(self, **{"page": 1, **changes})  # type: ignore[arg-type]
        asked: dict[str, object] = {"days": v.days} if v.days else {"from": v.first, "to": v.last}
        if v.days == _USUAL:
            asked = {}
        if v.weeks is None and v.week_from is not None and v.week_to is not None:
            asked |= {"week_from": week_of(v.week_from), "week_to": week_of(v.week_to)}
        elif v.weeks not in (None, _USUAL_WEEKS):
            asked["weeks"] = v.weeks
        if v.rule is not None:
            asked["filter"] = dumps(v.rule)
        if v.compare:
            asked["compare"] = 1
        if (v.sort, v.down) != ("received", True):
            asked |= {"sort": v.sort, "dir": "desc" if v.down else "asc"}
        if v.page > 1:
            asked["page"] = v.page
        return asked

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
            with_condition(self.rule, {"field": "received", "operator": "within", "value": "399d"})
        except RuleError:
            return False
        return True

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


def play_weeks(today: date) -> list[date]:
    """The Mondays of the weeks a console can speak of: the one under way and those before it."""
    monday = today - timedelta(days=today.weekday())
    return [monday - timedelta(weeks=n) for n in range(WEEKS[-1] - 1, -1, -1)]


def read_view(asked: Mapping[str, str], today: date) -> View:
    """The view of an address. What cannot be read gives the usual view, and says so: never a wrong figure."""
    usual = View(today - timedelta(days=_USUAL - 1), today)
    oldest = today - timedelta(days=KEEP_DAYS - 1)
    odd = replace(usual, odd=True)
    if "from" in asked or "to" in asked:
        first, last = _date(asked.get("from")), _date(asked.get("to"))
        if first is None or last is None or first > last or first > today or last < oldest:
            return odd
        view = replace(usual, first=max(first, oldest), last=min(last, today), days=None)
    elif (days := asked.get("days", str(_USUAL))) in map(str, PERIODS):
        view = replace(usual, first=today - timedelta(days=int(days) - 1), days=int(days))
    else:
        return odd
    if "week_from" in asked or "week_to" in asked:
        begin, end = week_start(asked.get("week_from")), week_start(asked.get("week_to"))
        now, oldest_week = play_weeks(today)[-1], play_weeks(today)[0]
        if begin is None or end is None or begin > end or begin > now or end < oldest_week:
            return odd
        view = replace(view, weeks=None, week_from=max(begin, oldest_week), week_to=min(end, now))
    elif (weeks := asked.get("weeks", str(_USUAL_WEEKS))) in map(str, WEEKS):
        view = replace(view, weeks=int(weeks))
    else:
        return odd
    sort, way, page = asked.get("sort", "received"), asked.get("dir", "desc"), asked.get("page", "1")
    known = sort in COLUMNS or sort == "played" or (sort.startswith("app:") and len(sort) <= 260)
    if not known or way not in ("asc", "desc") or not re.fullmatch(r"[1-9][0-9]{0,5}", page):
        return odd
    if "filter" in asked:
        try:
            view = replace(view, rule=loads(asked["filter"], FIELDS))
        except RuleError:  # of a newer bridge too: everybody instead of the few that were asked would be a wrong figure
            return odd
    return replace(view, compare=asked.get("compare") == "1", sort=sort, down=way == "desc", page=int(page))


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
    and to. `kind`: `newest`, `same` (the major version of the newest), `older`, or `unknown`."""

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


def _bands(days: Iterable[Census]) -> list[Band]:
    """The versions seen over the period in three groups at most, and the consoles that did not say."""
    seen = {version for counts in days for (what, _, version), n in counts.items() if what == "firmware" and n}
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
    """The top of the scale: an even round number, so that its half is one too."""
    size = 1
    while True:
        for step in (2, 4, 6, 8, 10, 12, 16):
            if step * size >= peak:
                return step * size
        size *= 10


def _bars(view: View, days: Mapping[date, Census], bands: Sequence[Band], step: int) -> list[Bar]:
    out: list[Bar] = []
    last = view.last
    while last >= view.first:
        first = max(view.first, last - timedelta(days=step - 1))
        day = max((d for d in days if first <= d <= last), default=None)
        out.append(Bar(first, last, day, _parts(bands, days[day]) if day is not None else None))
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
    out.weekly = length > _DAILY
    out.bands = _bands(here.values())
    out.bars = _bars(view, here, out.bands, 7 if out.weekly else 1)
    out.top = _scale(max((bar.total for bar in out.bars), default=0))
    return out


def filtered(view: View, fleet: Sequence[Unit], now: datetime) -> Overview:
    """The figures of the consoles the filters keep, as they are now: whatever the period, and without a chart."""
    chosen, unknown = choose(view.rule, fleet, now)
    out = Overview(view, now.date(), total=len(fleet), unknown=unknown)
    _figures(out, census(chosen), None, census(fleet))
    return out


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
        elif row.what == "model":
            asked |= {"field": "model", "value": row.name}
        elif row.what == "app":
            if len(ids.get(row.name, ())) != 1:  # two apps of the same name are counted together
                return ""
            asked["field"] = f"app-version:{next(iter(ids[row.name]))}"
        else:
            asked["field"] = f"{row.what}-version:{row.name}"
        try:
            return view.query(rule=with_condition(view.rule, asked))
        except RuleError:
            return ""

    return lead


# -- the list ------------------------------------------------------------------------------

COLUMNS: dict[str, tuple[Kind, Callable[[Unit], object]]] = {
    "console": (Kind.TEXT, lambda u: f"{u.sheet.user} {u.sheet.device}"[:200]),
    "model": (Kind.TEXT, lambda u: u.sheet.model),
    "firmware": (Kind.VERSION, lambda u: u.sheet.version),
    "custom": (Kind.VERSION, lambda u: u.sheet.custom_version),
    "games": (Kind.NUMBER, lambda u: u.games),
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
    unknown: int = 0  # left out by the filters: they did not say what these ask


def listing(
    records: TelemetryRecords, view: View, now: datetime, played: Callable[[Unit], int | None] = lambda _: None
) -> Listing:
    """The consoles behind the figures, one by one: those that are counted and whose user also agreed to be seen.
    A filter names a console only for what it shows: it is judged on what may be seen, not on what is only counted.
    `played`: the minutes of a console over the weeks of the view."""
    counted = units(records, "statistics", now)
    keys = {u.key for u in counted}
    seen = [u for u in units(records, "view", now) if u.key in keys]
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
    if view.sort in COLUMNS:
        kind, value = COLUMNS[view.sort]
    elif view.sort == "played":
        kind, value = Kind.NUMBER, played
    else:
        id_ = view.sort.removeprefix("app:")
        kind, value = Kind.VERSION, lambda u: u.sheet.apps[id_][1] if id_ in u.sheet.apps else None
    found = arrange(found, kind, value, descending=view.down)
    if view.sort == "custom":  # two systems' versions do not compare: one system after the other
        found = arrange(found, Kind.TEXT, lambda u: u.sheet.custom)
    pages = max(1, -(-len(found) // PAGE))
    page = min(view.page, pages)
    shown = found[(page - 1) * PAGE : page * PAGE]
    return Listing(shown, len(found), len(rest), apps, page, pages, unknown + silent)
