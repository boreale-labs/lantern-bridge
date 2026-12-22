# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Conditions that choose consoles by what they are: "system 23.0.1 or later AND (Atmosphère older than 1.10 OR
PlayGuard older than 1.5)".

A rule is a plain JSON document, read by `parse` and judged by `judge` against the values of one console:

    {"schema": 1, "match": "all", "conditions": [
        {"field": "system", "operator": "ge", "value": "23.0.1"},
        {"match": "any", "conditions": [
            {"field": "atmosphere", "operator": "lt", "value": "1.10"},
            {"field": "played", "operator": "between", "value": [60, 600]}]}]}

The caller says which fields exist and their kind, and gives the values and the time it is: this module reads no store
and no clock, and knows no page.
Nothing of a rule is ever run or put in a query: a field is looked up in the caller's list, an operator in the table
below, and a value is only compared. A rule that is not entirely understood is refused, never judged in part.

`loads` and `dumps` are the same rule as one line of text, for the address of a page and for what is kept with a
message. The same rule always gives the same text, and every rule that is accepted fits in `MAX_DOCUMENT`.

**Unknown is not "different".** A value that was not sent, or that cannot be read, answers neither yes nor no to any
operator, `ne`, `present` and `absent` included. A console is chosen only by a yes: with "all", one unknown is enough
to leave it out; with "any", another condition that says yes still chooses it. `ABSENT` is a value of its own: the
console told what it has, and this is not there. It answers `absent`, and no to every comparison, `ne` included.

**What happened, and when** (`Kind.EVENT`): a download, for example. A console has a `Log` of it, not one value, and the
rule asks whether it happened (`done`) or not (`not_done`) in a window: the last "7d", since an instant, or between two.
A log knows nothing of before it began, and may know of a time only within a range: "not done" is said only of a window
it covers whole.

A key that is not known in a rule is skipped. A change in what a rule means raises `SCHEMA`, and a newer schema is
refused with the code ``newer``: the caller treats that rule as absent and does not write over it.
"""

from __future__ import annotations

import json
import operator as compare
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import Enum, StrEnum
from typing import Any, Final

SCHEMA = 1
#: In the whole rule, groups included.
MAX_CONDITIONS = 20
MAX_VERSION = 64
MAX_TEXT = 200
#: Past this, a JSON number is no longer exact everywhere.
MAX_NUMBER = 2**53
#: The text of a whole rule, in characters: it has to fit in the address of a page.
MAX_DOCUMENT = 4096
#: The longest "in the last…": what the statistics keep.
MAX_SPAN = timedelta(days=400)


class Kind(StrEnum):
    """What a field holds."""

    VERSION = "version"  # "23.0.1", compared number by number
    NUMBER = "number"
    DATE = "date"  # an instant: RFC 3339 with its offset, or an aware datetime; to the second
    TEXT = "text"  # compared without regard to case
    EVENT = "event"  # what happened, and when: a `Log`


class Operator(StrEnum):
    EQ = "eq"
    NE = "ne"
    GT = "gt"
    GE = "ge"
    LT = "lt"
    LE = "le"
    BETWEEN = "between"  # both ends included; for a date, the end is excluded
    WITHIN = "within"  # in the last "24h" or "30d", up to now; an instant still to come is not
    OLDER = "older"  # before that
    CONTAINS = "contains"
    PRESENT = "present"
    ABSENT = "absent"
    DONE = "done"  # in the window of its value: "7d", an instant (since then), or two (the end is excluded)
    NOT_DONE = "not_done"


class Match(StrEnum):
    ALL = "all"
    ANY = "any"


class Answer(StrEnum):
    YES = "yes"
    NO = "no"
    UNKNOWN = "unknown"


class Missing(Enum):
    """The two values that are not one."""

    ABSENT = "absent"  # the console told what it has, and this is not there
    UNKNOWN = "unknown"  # the console did not tell


ABSENT: Final = Missing.ABSENT
UNKNOWN: Final = Missing.UNKNOWN


class Reason(StrEnum):
    """Why a condition has no answer."""

    NOT_SENT = "not_sent"
    UNREADABLE = "unreadable"
    NOT_COVERED = "not_covered"  # what is kept does not go back so far, or does not say it to the hour


class RuleError(ValueError):
    """A rule that is refused: `code` for the page's text, `where` for the place in the document. Neither repeats
    what was written in the rule."""

    def __init__(self, code: str, where: str = "") -> None:
        super().__init__(f"{where}: {code}" if where else code)
        self.code = code
        self.where = where


@dataclass(frozen=True, slots=True)
class Log:
    """When something happened on a console, all of them aware datetimes. `at`: it did at these instants. `maybe`: it
    may have, once or more, from the first to the second of each pair, both included. `since`: from when on the log is
    whole; None: never, so that it can only say what did happen."""

    at: tuple[datetime, ...] = ()
    maybe: tuple[tuple[datetime, datetime], ...] = ()
    since: datetime | None = None


_COMPARE: dict[Operator, Callable[[Any, Any], bool]] = {
    Operator.EQ: compare.eq,
    Operator.NE: compare.ne,
    Operator.GT: compare.gt,
    Operator.GE: compare.ge,
    Operator.LT: compare.lt,
    Operator.LE: compare.le,
    Operator.CONTAINS: compare.contains,
}
_PRESENCE = frozenset({Operator.PRESENT, Operator.ABSENT})
_ROLLING = frozenset({Operator.WITHIN, Operator.OLDER})
_EVENTS = frozenset({Operator.DONE, Operator.NOT_DONE})
_ORDERED = frozenset(Operator) - _ROLLING - _EVENTS - {Operator.CONTAINS}
#: What each kind of field can be asked.
OPERATORS: dict[Kind, frozenset[Operator]] = {
    Kind.VERSION: _ORDERED,
    Kind.NUMBER: _ORDERED,
    Kind.DATE: _ORDERED | _ROLLING,
    Kind.TEXT: _PRESENCE | {Operator.EQ, Operator.NE, Operator.CONTAINS},
    Kind.EVENT: _EVENTS,
}


@dataclass(frozen=True, slots=True)
class Condition:
    """One comparison. `value` is what the rule says, in JSON's types; `operands` is the same, ready to compare."""

    field: str
    kind: Kind
    operator: Operator
    value: Any
    operands: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class Group:
    match: Match
    conditions: tuple[Condition, ...]


@dataclass(frozen=True, slots=True)
class Rule:
    """Made by `parse`, which is what checks it."""

    match: Match
    conditions: tuple[Condition | Group, ...]


@dataclass(frozen=True, slots=True)
class Doubt:
    field: str
    reason: Reason


@dataclass(frozen=True, slots=True)
class Judgement:
    """The answer for one console. `doubts` says what was missing, and is empty unless the answer is unknown."""

    answer: Answer
    doubts: tuple[Doubt, ...] = ()

    @property
    def chosen(self) -> bool:
        return self.answer is Answer.YES

    def __bool__(self) -> bool:
        # An object is true by default: `if judge(...)` would choose everybody
        return self.chosen


# -- reading a value, the same way in a rule and in what a console sent --

_VERSION = re.compile(
    r"[vV]?(?P<numbers>[0-9]+(?:\.[0-9]+)*)"
    r"(?:-(?P<pre>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)
_INSTANT = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-][0-9]{2}:[0-9]{2})"
)


def version_key(raw: object) -> tuple[Any, ...] | None:
    """What orders versions, or None for one that cannot be read. Numbers are compared as numbers (23.0.1 < 23.0.10),
    a missing one is 0 (23.0 = 23.0.0), a leading `v` and a `+build` are ignored, and a pre-release comes before its
    release, in the order of Semantic Versioning (1.5.0-dev.3 < 1.5.0-dev.10 < 1.5.0), without regard to case."""
    if not isinstance(raw, str) or len(raw) > MAX_VERSION:
        return None
    found = _VERSION.fullmatch(raw)
    if found is None:
        return None
    numbers = [int(part) for part in found["numbers"].split(".")]
    while numbers and numbers[-1] == 0:
        numbers.pop()
    if found["pre"] is None:
        return tuple(numbers), (1,)
    parts = found["pre"].lower().split(".")
    return tuple(numbers), (0, tuple((0, int(part), "") if part.isdigit() else (1, 0, part) for part in parts))


def _number(raw: object) -> int | float | None:
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    # False for NaN and the infinities too
    return raw if abs(raw) <= MAX_NUMBER else None


def _instant(raw: object) -> datetime | None:
    try:
        if isinstance(raw, str) and _INSTANT.fullmatch(raw):
            raw = datetime.fromisoformat(raw)
        # Without an offset, nobody knows which instant it is
        if not isinstance(raw, datetime) or raw.utcoffset() is None:
            return None
        return raw.astimezone(UTC).replace(microsecond=0)
    except (ValueError, OverflowError):  # 30 February; the year 1 or 9999 pushed out by its offset
        return None


_SPAN = re.compile(r"(?P<count>[1-9][0-9]{0,3})(?P<unit>[hd])")


def _span(raw: object) -> timedelta | None:
    found = _SPAN.fullmatch(raw) if isinstance(raw, str) else None
    if found is None:
        return None
    count = int(found["count"])
    span = timedelta(hours=count) if found["unit"] == "h" else timedelta(days=count)
    return span if span <= MAX_SPAN else None


def _text(raw: object) -> str | None:
    if not isinstance(raw, str) or len(raw) > MAX_TEXT:
        return None
    if any("\ud800" <= letter <= "\udfff" for letter in raw):  # half a character: it could not be written anywhere
        return None
    return raw.strip().casefold() or None


def _log(raw: object) -> Log | None:
    return raw if isinstance(raw, Log) else None


_READ: dict[Kind, Callable[[object], Any]] = {
    Kind.VERSION: version_key,
    Kind.NUMBER: _number,
    Kind.DATE: _instant,
    Kind.TEXT: _text,
    Kind.EVENT: _log,
}


# -- reading a rule --


def parse(document: object, fields: Mapping[str, Kind]) -> Rule:
    """The rule of a document made of JSON's types; `fields` is what can be asked. Raises `RuleError`."""
    if not isinstance(document, Mapping):
        raise RuleError("not_a_rule")
    schema = document.get("schema")
    if type(schema) is not int or schema < 1:  # `True` is an int
        raise RuleError("schema", "schema")
    if schema > SCHEMA:
        raise RuleError("newer", "schema")
    rows = _rows(document, "")
    parsed: list[Condition | Group] = []
    count = 0
    for at, row in enumerate(rows):
        where = f"conditions[{at}]"
        if isinstance(row, Mapping) and "conditions" in row:
            inner = _rows(row, where)
            count += len(inner)
            if count > MAX_CONDITIONS:
                raise RuleError("too_many", where)
            conditions = tuple(_condition(one, fields, f"{where}.conditions[{n}]") for n, one in enumerate(inner))
            parsed.append(Group(_match(row, where), conditions))
        else:
            count += 1
            if count > MAX_CONDITIONS:
                raise RuleError("too_many", where)
            parsed.append(_condition(row, fields, where))
    rule = Rule(_match(document, ""), tuple(parsed))
    if len(dumps(rule)) > MAX_DOCUMENT:
        raise RuleError("too_long")
    return rule


def loads(text: str, fields: Mapping[str, Kind]) -> Rule:
    """The rule of a text made by `dumps`, or typed by anybody: it goes through all of `parse`. Raises `RuleError`."""
    if len(text) > MAX_DOCUMENT:
        raise RuleError("too_long")
    try:
        document = json.loads(text)
    except (ValueError, RecursionError):
        raise RuleError("not_a_rule") from None
    return parse(document, fields)


def dumps(rule: Rule) -> str:
    """The one text of a rule: `to_document` in JSON, without spaces, the keys always in the same order."""
    return json.dumps(to_document(rule), ensure_ascii=False, separators=(",", ":"))


def _rows(document: Mapping[Any, Any], where: str) -> list[Any]:
    place = f"{where}.conditions" if where else "conditions"
    rows = document.get("conditions")
    if not isinstance(rows, list):
        raise RuleError("not_a_list", place)
    if not rows:  # "all" of nothing would be everybody
        raise RuleError("empty", place)
    if len(rows) > MAX_CONDITIONS:
        raise RuleError("too_many", place)
    return rows


def _match(document: Mapping[Any, Any], where: str) -> Match:
    raw = document.get("match")
    if not isinstance(raw, str) or raw not in Match:
        raise RuleError("match", f"{where}.match" if where else "match")
    return Match(raw)


def _condition(row: object, fields: Mapping[str, Kind], where: str) -> Condition:
    if not isinstance(row, Mapping):
        raise RuleError("not_a_condition", where)
    if "conditions" in row:
        raise RuleError("too_deep", where)
    name = row.get("field")
    if not isinstance(name, str) or name not in fields:
        raise RuleError("field", f"{where}.field")
    kind = fields[name]
    raw = row.get("operator")
    if not isinstance(raw, str) or raw not in Operator or Operator(raw) not in OPERATORS[kind]:
        raise RuleError("operator", f"{where}.operator")
    operator = Operator(raw)
    place = f"{where}.value"
    value = row.get("value")
    if operator in _PRESENCE:
        if value is not None:
            raise RuleError("value", place)
        return Condition(name, kind, operator, None, ())
    if operator in _EVENTS and not isinstance(value, list):
        since = _span(value) or _operand(_instant, value, place)
        return Condition(name, kind, operator, _plain(value, since), (since,))
    if operator is not Operator.BETWEEN and operator not in _EVENTS:
        operand = _operand(_span if operator in _ROLLING else _READ[kind], value, place)
        return Condition(name, kind, operator, _plain(value, operand), (operand,))
    if not isinstance(value, list) or len(value) != 2:
        raise RuleError("value", place)
    read = _instant if operator in _EVENTS else _READ[kind]
    low, high = (_operand(read, end, f"{place}[{n}]") for n, end in enumerate(value))
    # An end that is excluded has to come after the start, or the range holds nothing
    if low > high or (kind in (Kind.DATE, Kind.EVENT) and low == high):
        raise RuleError("range", place)
    return Condition(name, kind, operator, [_plain(value[0], low), _plain(value[1], high)], (low, high))


def _operand(read: Callable[[object], Any], value: object, where: str) -> Any:
    operand = read(value)
    if operand is None:
        raise RuleError("value", where)
    return operand


def _plain(value: Any, operand: Any) -> Any:
    """The value as it is kept: as written, but an instant in UTC."""
    return operand.isoformat().replace("+00:00", "Z") if isinstance(operand, datetime) else value


def to_document(rule: Rule) -> dict[str, Any]:
    """The document of a rule, which `parse` reads back as the same rule."""
    return {"schema": SCHEMA, **_group_document(rule)}


def _group_document(group: Rule | Group) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for one in group.conditions:
        if isinstance(one, Group):
            rows.append(_group_document(one))
            continue
        row: dict[str, Any] = {"field": one.field, "operator": one.operator.value}
        if one.operator not in _PRESENCE:
            row["value"] = list(one.value) if isinstance(one.value, list) else one.value
        rows.append(row)
    return {"match": group.match.value, "conditions": rows}


# -- judging --


def judge(rule: Rule, values: Mapping[str, object], *, now: datetime) -> Judgement:
    """Whether the console of `values` is chosen. A field that is not in `values`, or that is None, was not sent.
    `now` ends "in the last…": give the same one to all the consoles of a list."""
    instant = _instant(now)
    if instant is None:
        raise ValueError("`now` needs its offset")
    return _judge(rule, values, instant)


def _judge(one: Rule | Group | Condition, values: Mapping[str, object], now: datetime) -> Judgement:
    if isinstance(one, Condition):
        return _judge_condition(one, values.get(one.field, UNKNOWN), now)
    answers = [_judge(inner, values, now) for inner in one.conditions]
    # What settles the group on its own, whatever is unknown beside it
    settles = Answer.NO if one.match is Match.ALL else Answer.YES
    if any(each.answer is settles for each in answers):
        return Judgement(settles)
    doubts = tuple(dict.fromkeys(doubt for each in answers for doubt in each.doubts))
    if doubts:
        return Judgement(Answer.UNKNOWN, doubts)
    return Judgement(Answer.YES if one.match is Match.ALL else Answer.NO)


def _judge_condition(condition: Condition, raw: object, now: datetime) -> Judgement:
    if raw is None or raw is UNKNOWN:
        return Judgement(Answer.UNKNOWN, (Doubt(condition.field, Reason.NOT_SENT),))
    if raw is ABSENT:
        return _answer(condition.operator is Operator.ABSENT)
    value = _READ[condition.kind](raw)
    if value is None:
        return Judgement(Answer.UNKNOWN, (Doubt(condition.field, Reason.UNREADABLE),))
    if condition.kind is Kind.EVENT:
        done = happened(value, *_window(condition, now))
        if done is None:
            return Judgement(Answer.UNKNOWN, (Doubt(condition.field, Reason.NOT_COVERED),))
        return _answer(done is (condition.operator is Operator.DONE))
    if condition.operator in _PRESENCE:
        return _answer(condition.operator is Operator.PRESENT)
    if condition.operator in _ROLLING:
        start = now - condition.operands[0]
        return _answer(value < start if condition.operator is Operator.OLDER else start <= value <= now)
    if condition.operator is Operator.BETWEEN:
        low, high = condition.operands
        return _answer(low <= value and (value < high if condition.kind is Kind.DATE else value <= high))
    return _answer(_COMPARE[condition.operator](value, condition.operands[0]))


def _window(condition: Condition, now: datetime) -> tuple[datetime, datetime]:
    """From when, included, to when, excluded. Now is included: nothing kept is later."""
    first, *rest = condition.operands
    end = now + timedelta(seconds=1)
    if isinstance(first, timedelta):
        return now - first, end
    return first, rest[0] if rest else end


def happened(log: Log, start: datetime, end: datetime) -> bool | None:
    """Whether it happened from `start`, included, to `end`, excluded; None when the log cannot tell."""
    if any(start <= at < end for at in log.at):
        return True
    if any(first < end and last >= start for first, last in log.maybe):
        return None
    return False if log.since is not None and log.since <= start else None


def arrange[T](items: Iterable[T], kind: Kind, value: Callable[[T], object], *, descending: bool = False) -> list[T]:
    """The items in the order of a field, versions number by number. What has no value stays at the end in both
    directions: first what is `ABSENT`, then what is unknown or cannot be read. Equal items keep their order."""
    known: list[tuple[Any, T]] = []
    absent: list[T] = []
    unknown: list[T] = []
    for item in items:
        raw = value(item)
        key = _READ[kind](raw)
        if key is not None:
            known.append((key, item))
        else:
            (absent if raw is ABSENT else unknown).append(item)
    known.sort(key=lambda pair: pair[0], reverse=descending)
    return [item for _, item in known] + absent + unknown


def _answer(yes: bool) -> Judgement:
    return Judgement(Answer.YES if yes else Answer.NO)
