"""The conditions that choose consoles: versions, numbers and dates compared, AND and OR, and what is unknown, which
never chooses."""

from __future__ import annotations

import itertools
import json
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from lantern_bridge.conditions import (
    ABSENT,
    MAX_CONDITIONS,
    MAX_DOCUMENT,
    MAX_NUMBER,
    MAX_TEXT,
    MAX_VERSION,
    OPERATORS,
    UNKNOWN,
    Answer,
    Doubt,
    Judgement,
    Kind,
    Log,
    Operator,
    Reason,
    RuleError,
    arrange,
    dumps,
    judge,
    loads,
    parse,
    to_document,
    version_key,
)

FIELDS = {
    "system": Kind.VERSION,
    "atmosphere": Kind.VERSION,
    "playguard": Kind.VERSION,
    "played": Kind.NUMBER,
    "received": Kind.DATE,
    "model": Kind.TEXT,
    "got": Kind.EVENT,
}
YES, NO, DUNNO = Answer.YES, Answer.NO, Answer.UNKNOWN
NOON = "2026-12-22T12:00:00Z"
NOW = datetime(2026, 12, 22, 12, tzinfo=UTC)
#: A value that each kind can read, for the tests that go through all the operators
SAMPLE: dict[Kind, Any] = {
    Kind.VERSION: "23.0.1",
    Kind.NUMBER: 60,
    Kind.DATE: NOON,
    Kind.TEXT: "Lite",
    Kind.EVENT: "7d",
}
FIELD_OF = {Kind.VERSION: "system", Kind.NUMBER: "played", Kind.DATE: "received", Kind.TEXT: "model", Kind.EVENT: "got"}
EVERY = [(kind, operator) for kind, operators in OPERATORS.items() for operator in sorted(operators)]


def _row(field: str, operator: str, value: Any = None) -> dict[str, Any]:
    row = {"field": field, "operator": operator}
    return row if value is None else {**row, "value": value}


def _any(*rows: Any) -> dict[str, Any]:
    return {"match": "any", "conditions": list(rows)}


def _all(*rows: Any) -> dict[str, Any]:
    return {"match": "all", "conditions": list(rows)}


def _judge(group: dict[str, Any], **values: object) -> Judgement:
    return judge(parse({"schema": 1, **group}, FIELDS), values, now=NOW)


def _ask(field: str, operator: str, value: Any, console: object) -> Answer:
    return _judge(_all(_row(field, operator, value)), **{field: console}).answer


def _every_row(kind: Kind, operator: Operator) -> dict[str, Any]:
    if operator in {Operator.PRESENT, Operator.ABSENT}:
        return _row(FIELD_OF[kind], operator)
    if operator in {Operator.WITHIN, Operator.OLDER}:
        return _row(FIELD_OF[kind], operator, "24h")
    if operator is Operator.BETWEEN:
        high = {Kind.VERSION: "24.0", Kind.NUMBER: 90, Kind.DATE: "2026-12-23T12:00:00Z"}[kind]
        return _row(FIELD_OF[kind], operator, [SAMPLE[kind], high])
    return _row(FIELD_OF[kind], operator, SAMPLE[kind])


def _refused(document: object) -> RuleError:
    with pytest.raises(RuleError) as caught:
        parse(document, FIELDS)
    return caught.value


# -- versions --


def test_versions_in_order() -> None:
    """Every pair of the list, both ways and against itself."""
    order = [
        "0",
        "0.0.1",
        "1.0-alpha",
        "1.0-alpha.1",
        "1.0-beta",
        "1.0",
        "1.5.0-0",
        "1.5.0-dev.3",
        "1.5.0-dev.10",
        "1.5.0-dev.x",
        "1.5.0-rc.1",
        "1.5.0",
        "1.10",
        "9.9.9",
        "23.0.0",
        "23.0.1",
        "23.0.2",
        "23.0.10",
        "23.6.0",
        "23.10.0",
        "100.0",
    ]
    for (low, left), (high, right) in itertools.product(enumerate(order), repeat=2):
        assert _ask("system", "lt", right, left) is (YES if low < high else NO), (left, right)
        assert _ask("system", "le", right, left) is (YES if low <= high else NO), (left, right)
        assert _ask("system", "gt", right, left) is (YES if low > high else NO), (left, right)
        assert _ask("system", "ge", right, left) is (YES if low >= high else NO), (left, right)
        assert _ask("system", "eq", right, left) is (YES if low == high else NO), (left, right)
        assert _ask("system", "ne", right, left) is (YES if low != high else NO), (left, right)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("23.0", "23.0.0"),
        ("23", "23.0.0.0"),
        ("0", "0.0.0"),
        ("v1.5.0", "1.5"),
        ("V1.5.0", "1.5"),
        ("1.5.0+build.7", "1.5.0"),
        ("1.5.0-dev.3+abc", "1.5.0-dev.3"),
        ("1.05", "1.5"),
        ("1.5.0-RC.1", "1.5.0-rc.1"),
        ("1.5-dev.3", "1.5.0-dev.3"),
    ],
)
def test_versions_that_are_the_same(left: str, right: str) -> None:
    assert version_key(left) is not None
    assert version_key(left) == version_key(right)
    assert _ask("system", "eq", left, right) is YES
    assert _ask("system", "ne", left, right) is NO


MALFORMED: list[Any] = [
    "",
    " ",
    "unknown",
    "v",
    "vv1.0",
    ".",
    "1.",
    ".1",
    "1..2",
    "1.2.",
    "-1.0",
    "+1.0",
    "1.0-",
    "1.0+",
    "1.0-a..b",
    "1.0-a.",
    "1.0-dev_3",
    "1.2b",
    "1,2",
    "1.x",
    "1.*",
    "1 .0",
    " 1.0",
    "1.0 ",
    "1.0\n",
    "1.0\x00",
    "0x17",
    "1e3",
    "\u0662\u0663.\u0660",  # Arabic digits, which int() would read
    "\uff12\uff13.0",  # full-width digits
    "²",  # a digit for str.isdigit(), not for int()
    "1.0-²",
    "1.0-é",
    "1.0; DROP TABLE consoles",
    "1.0' OR '1'='1",
    "__import__('os')",
    "1" * (MAX_VERSION + 1),
    "1." * MAX_VERSION + "1",
    23,
    23.0,
    True,
    b"23.0",
    ["23.0"],
    {"version": "23.0"},
    (23, 0),
]


@pytest.mark.parametrize("raw", MALFORMED, ids=repr)
def test_a_malformed_version_answers_nothing_and_is_refused_in_a_rule(raw: Any) -> None:
    assert version_key(raw) is None
    for kind, operator in EVERY:
        if kind is Kind.VERSION:
            found = _judge(_all(_every_row(kind, operator)), system=raw)
            assert found == Judgement(DUNNO, (Doubt("system", Reason.UNREADABLE),)), operator
    assert _refused({"schema": 1, **_all(_row("system", "ge", raw))}).code == "value"


def test_the_longest_version_is_read() -> None:
    longest = "9" * MAX_VERSION
    assert _ask("system", "gt", "23.0", longest) is YES
    assert _ask("system", "eq", longest, longest) is YES


@pytest.mark.parametrize(
    ("console", "answer"),
    [("22.9", NO), ("23.0.0", YES), ("23.0.1", YES), ("23.6", YES), ("23.6.0", YES), ("23.6.1", NO), ("23.0-a", NO)],
)
def test_between_two_versions_holds_both_ends(console: str, answer: Answer) -> None:
    assert _ask("system", "between", ["23.0", "23.6.0"], console) is answer


# -- numbers --


@pytest.mark.parametrize(
    ("operator", "answers"),
    [
        ("eq", (NO, YES, NO)),
        ("ne", (YES, NO, YES)),
        ("gt", (NO, NO, YES)),
        ("ge", (NO, YES, YES)),
        ("lt", (YES, NO, NO)),
        ("le", (YES, YES, NO)),
    ],
)
def test_numbers(operator: str, answers: tuple[Answer, ...]) -> None:
    assert tuple(_ask("played", operator, 60, console) for console in (59.5, 60, 61)) == answers


def test_zero_is_a_number_not_a_lack() -> None:
    assert _ask("played", "eq", 0, 0) is YES
    assert _ask("played", "lt", 1, 0) is YES
    assert _ask("played", "present", None, 0) is YES
    assert _ask("played", "absent", None, 0) is NO


def test_between_two_numbers_holds_both_ends() -> None:
    assert [_ask("played", "between", [10, 20], n) for n in (9, 10, 20, 20.5)] == [NO, YES, YES, NO]
    assert _ask("played", "between", [10, 10], 10) is YES


@pytest.mark.parametrize(
    "raw",
    ["60", "", True, False, float("nan"), float("inf"), float("-inf"), MAX_NUMBER + 1, -(10**400), [60], {}, 6j],
    ids=lambda raw: repr(raw)[:20],
)
def test_what_is_not_a_number(raw: Any) -> None:
    for operator in OPERATORS[Kind.NUMBER]:
        found = _judge(_all(_every_row(Kind.NUMBER, operator)), played=raw)
        assert found == Judgement(DUNNO, (Doubt("played", Reason.UNREADABLE),)), operator
    assert _refused({"schema": 1, **_all(_row("played", "ge", raw))}).code == "value"


# -- dates --


@pytest.mark.parametrize(
    "console",
    [
        NOON,
        "2026-12-22T12:00Z",
        "2026-12-22T13:00:00+01:00",
        "2026-12-22T00:30:00-11:30",
        "2026-12-22T12:00:00.9Z",
        datetime(2026, 12, 22, 12, tzinfo=UTC),
        datetime(2026, 12, 22, 13, 0, 0, 999, tzinfo=timezone(timedelta(hours=1))),
    ],
)
def test_the_same_instant_written_otherwise(console: object) -> None:
    assert _ask("received", "eq", NOON, console) is YES
    assert _ask("received", "ge", NOON, console) is YES
    assert _ask("received", "gt", NOON, console) is NO
    assert _ask("received", "ne", NOON, console) is NO


def test_dates_are_compared_as_instants_not_as_text() -> None:
    # Later on the clock, earlier in time
    assert _ask("received", "lt", NOON, "2026-12-22T12:30:00+02:00") is YES
    assert _ask("received", "gt", NOON, "2026-12-22T11:30:00-02:00") is YES


def test_between_two_dates_holds_the_start_and_not_the_end() -> None:
    day = ["2026-12-22T00:00:00+01:00", "2026-12-23T00:00:00+01:00"]
    consoles = ["2026-12-21T22:59:59Z", "2026-12-21T23:00:00Z", "2026-12-22T22:59:59Z", "2026-12-22T23:00:00Z"]
    assert [_ask("received", "between", day, console) for console in consoles] == [NO, YES, YES, NO]


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "yesterday",
        "2026-12-22",
        "2026-12-22T12:00:00",  # no offset
        "2026-12-22 12:00:00Z",
        "2026-02-30T12:00:00Z",
        "2026-13-01T12:00:00Z",
        "2026-12-22T25:00:00Z",
        "2026-12-22T12:00:00+99:00",
        "0001-01-01T00:00:00+12:00",  # before the first year, once in UTC
        "9999-12-31T23:59:59-12:00",
        "2026-12-22T12:00:00Z\n",
        "\u0662\u0660\u0662\u0666-12-22T12:00:00Z",
        "2026-W52-2T12:00:00Z",
        datetime(2026, 12, 22, 12),
        1_797_940_800,
        True,
        [],
    ],
    ids=repr,
)
def test_what_is_not_an_instant(raw: Any) -> None:
    for operator in OPERATORS[Kind.DATE]:
        found = _judge(_all(_every_row(Kind.DATE, operator)), received=raw)
        assert found == Judgement(DUNNO, (Doubt("received", Reason.UNREADABLE),)), operator
    assert _refused({"schema": 1, **_all(_row("received", "ge", raw))}).code == "value"


@pytest.mark.parametrize(
    ("console", "day", "week"),
    [
        ("2026-12-22T12:00:00Z", YES, YES),
        ("2026-12-22T12:00:00.9Z", YES, YES),
        ("2026-12-21T12:00:00Z", YES, YES),
        ("2026-12-21T11:59:59Z", NO, YES),
        ("2026-12-15T12:00:00Z", NO, YES),
        ("2026-12-15T11:59:59Z", NO, NO),
        ("2026-12-22T12:00:01Z", NO, NO),  # still to come: a clock that is wrong
    ],
)
def test_in_the_last_hours_or_days(console: str, day: Answer, week: Answer) -> None:
    assert _ask("received", "within", "24h", console) is day
    assert _ask("received", "within", "1d", console) is day
    assert _ask("received", "within", "7d", console) is week


def test_older_than() -> None:
    consoles = ["2026-12-15T11:59:59Z", "2026-12-15T12:00:00Z", NOON, "2027-01-01T00:00:00Z"]
    assert [_ask("received", "older", "7d", console) for console in consoles] == [YES, NO, NO, NO]


def test_a_rolling_window_follows_the_time_it_is_given() -> None:
    rule = parse({"schema": 1, **_all(_row("received", "within", "24h"))}, FIELDS)
    values = {"received": NOON}
    assert judge(rule, values, now=NOW + timedelta(hours=24)).chosen
    assert not judge(rule, values, now=NOW + timedelta(hours=24, seconds=1)).chosen
    paris = timezone(timedelta(hours=1))
    assert judge(rule, values, now=datetime(2026, 12, 23, 13, tzinfo=paris)).chosen
    with pytest.raises(ValueError, match="offset"):
        judge(rule, values, now=datetime(2026, 12, 22, 12))


@pytest.mark.parametrize("raw", ["", "0h", "24", "h", "-1d", "1.5d", "24H", "1w", "401d", "99999h", "24h ", 24, None])
def test_what_is_not_a_span(raw: Any) -> None:
    assert _refused({"schema": 1, **_all(_row("received", "within", raw))}).code == "value"


def test_the_longest_span() -> None:
    assert _ask("received", "within", "400d", "2025-11-17T12:00:00Z") is YES
    assert _ask("received", "within", "9600h", "2025-11-17T11:59:59Z") is NO


# -- text --


def test_text() -> None:
    assert _ask("model", "eq", "switch lite", "Switch Lite") is YES
    assert _ask("model", "ne", "OLED", "Switch Lite") is YES
    assert _ask("model", "contains", "LITE", "Switch Lite") is YES
    assert _ask("model", "contains", "Switch Lite 2", "Switch Lite") is NO
    # Only text: no pattern, no joker
    assert _ask("model", "contains", ".*", "Switch Lite") is NO
    assert _ask("model", "contains", "%", "Switch Lite") is NO


@pytest.mark.parametrize(
    "raw", ["", "  ", "x" * (MAX_TEXT + 1), "Lite\ud800", 1, ["Lite"]], ids=lambda raw: repr(raw)[:20]
)
def test_what_is_not_a_text(raw: Any) -> None:
    # "contains nothing" would be everybody
    assert _refused({"schema": 1, **_all(_row("model", "contains", raw))}).code == "value"
    assert _ask("model", "ne", "OLED", raw) is DUNNO


# -- unknown and absent --


@pytest.mark.parametrize(("kind", "operator"), EVERY)
def test_an_unknown_value_never_chooses(kind: Kind, operator: Operator) -> None:
    rule = parse({"schema": 1, **_all(_every_row(kind, operator))}, FIELDS)
    unknown = Judgement(DUNNO, (Doubt(FIELD_OF[kind], Reason.NOT_SENT),))
    for values in ({}, {FIELD_OF[kind]: None}, {FIELD_OF[kind]: UNKNOWN}, {"other": "23.0"}):
        found = judge(rule, values, now=NOW)
        assert found == unknown
        assert not found.chosen
        assert not found


@pytest.mark.parametrize(("kind", "operator"), EVERY)
def test_absent_answers_absent_only(kind: Kind, operator: Operator) -> None:
    """A game that is not there has no version, not even a different one."""
    found = _judge(_all(_every_row(kind, operator)), **{FIELD_OF[kind]: ABSENT})
    assert found == Judgement(YES if operator is Operator.ABSENT else NO)


@pytest.mark.parametrize("kind", [kind for kind in Kind if kind is not Kind.EVENT])
def test_a_value_is_present(kind: Kind) -> None:
    assert _ask(FIELD_OF[kind], "present", None, SAMPLE[kind]) is YES
    assert _ask(FIELD_OF[kind], "absent", None, SAMPLE[kind]) is NO


# -- AND, OR and groups --

#: "system is 23 or later" for each answer
_SAYS: dict[Answer, object] = {YES: "23.0", NO: "22.0", DUNNO: UNKNOWN}


@pytest.mark.parametrize(
    ("left", "right", "both", "either"),
    [
        (YES, YES, YES, YES),
        (YES, NO, NO, YES),
        (YES, DUNNO, DUNNO, YES),
        (NO, NO, NO, NO),
        (NO, DUNNO, NO, DUNNO),
        (DUNNO, DUNNO, DUNNO, DUNNO),
    ],
)
def test_and_or(left: Answer, right: Answer, both: Answer, either: Answer) -> None:
    rows = [_row("system", "ge", "23.0"), _row("atmosphere", "ge", "23.0")]
    for one, other in ((left, right), (right, left)):
        values = {"system": _SAYS[one], "atmosphere": _SAYS[other]}
        for wrap in (lambda group: group, _all, _any):  # a group alone says what its list says
            assert _judge(wrap(_all(*rows)), **values).answer is both
            assert _judge(wrap(_any(*rows)), **values).answer is either


STUDY = _all(_row("system", "ge", "23.0.1"), _any(_row("atmosphere", "lt", "1.10"), _row("playguard", "lt", "1.5.0")))


@pytest.mark.parametrize(
    ("system", "atmosphere", "playguard", "answer"),
    [
        ("23.0.1", "1.9.5", "1.5.0", YES),
        ("23.6.0", "1.10.0", "1.5.0-dev.3", YES),
        ("23.6.0", "1.10.0", "1.5.0", NO),
        ("23.0.0", "1.9.5", "1.4.0", NO),
        ("23.6.0", UNKNOWN, "1.4.0", YES),
        ("23.6.0", UNKNOWN, "1.5.0", DUNNO),
        ("23.6.0", "garbage", ABSENT, DUNNO),
        ("23.6.0", "1.10.0", ABSENT, NO),
        (UNKNOWN, "1.9.5", "1.4.0", DUNNO),
        ("22.0", UNKNOWN, UNKNOWN, NO),
    ],
)
def test_the_rule_of_the_plan(system: object, atmosphere: object, playguard: object, answer: Answer) -> None:
    assert _judge(STUDY, system=system, atmosphere=atmosphere, playguard=playguard).answer is answer


def test_the_doubts_are_those_that_left_the_console_out() -> None:
    found = _judge(STUDY, atmosphere="garbage", playguard="1.5.0")
    assert found.doubts == (Doubt("system", Reason.NOT_SENT), Doubt("atmosphere", Reason.UNREADABLE))
    # The group is settled without Atmosphère: it is not what is missing
    assert _judge(STUDY, atmosphere="garbage", playguard="1.4.0").doubts == (Doubt("system", Reason.NOT_SENT),)
    # The same field asked twice is told once
    twice = _all(_row("system", "ge", "22.0"), _row("system", "lt", "24.0"))
    assert _judge(twice).doubts == (Doubt("system", Reason.NOT_SENT),)


# -- the document --


@pytest.mark.parametrize(
    ("document", "code", "where"),
    [
        (None, "not_a_rule", ""),
        ([], "not_a_rule", ""),
        ("system >= 23", "not_a_rule", ""),
        (STUDY, "schema", "schema"),
        ({"schema": True, **STUDY}, "schema", "schema"),
        ({"schema": "1", **STUDY}, "schema", "schema"),
        ({"schema": 0, **STUDY}, "schema", "schema"),
        ({"schema": 2, **STUDY}, "newer", "schema"),
        ({"schema": 2, "anything": "else"}, "newer", "schema"),
        ({"schema": 1, "match": "all"}, "not_a_list", "conditions"),
        ({"schema": 1, "match": "all", "conditions": {}}, "not_a_list", "conditions"),
        ({"schema": 1, **_all()}, "empty", "conditions"),
        ({"schema": 1, **_any(_all())}, "empty", "conditions[0].conditions"),
        ({"schema": 1, "conditions": [_row("system", "present")]}, "match", "match"),
        ({"schema": 1, "match": "none", "conditions": [_row("system", "present")]}, "match", "match"),
        ({"schema": 1, "match": ["all"], "conditions": [_row("system", "present")]}, "match", "match"),
        ({"schema": 1, **_all({"conditions": [_row("system", "present")]})}, "match", "conditions[0].match"),
        ({"schema": 1, **_all("system")}, "not_a_condition", "conditions[0]"),
        ({"schema": 1, **_all(_any(None))}, "not_a_condition", "conditions[0].conditions[0]"),
        ({"schema": 1, **_all(_any(_all(_row("system", "present"))))}, "too_deep", "conditions[0].conditions[0]"),
        ({"schema": 1, **_all(_row("serial", "present"))}, "field", "conditions[0].field"),
        ({"schema": 1, **_all(_row("System", "present"))}, "field", "conditions[0].field"),
        ({"schema": 1, **_all({"operator": "present"})}, "field", "conditions[0].field"),
        ({"schema": 1, **_all({"field": ["system"], "operator": "present"})}, "field", "conditions[0].field"),
        ({"schema": 1, **_all(_row("system", ">=", "23"))}, "operator", "conditions[0].operator"),
        ({"schema": 1, **_all(_row("system", "contains", "23"))}, "operator", "conditions[0].operator"),
        ({"schema": 1, **_all(_row("model", "gt", "Lite"))}, "operator", "conditions[0].operator"),
        ({"schema": 1, **_all(_row("system", "__class__", "23"))}, "operator", "conditions[0].operator"),
        ({"schema": 1, **_all({"field": "system", "operator": {}})}, "operator", "conditions[0].operator"),
        ({"schema": 1, **_all(_row("system", "ge"))}, "value", "conditions[0].value"),
        ({"schema": 1, **_all(_row("system", "present", "23"))}, "value", "conditions[0].value"),
        ({"schema": 1, **_all(_row("system", "between", "23"))}, "value", "conditions[0].value"),
        ({"schema": 1, **_all(_row("system", "between", ["23"]))}, "value", "conditions[0].value"),
        ({"schema": 1, **_all(_row("system", "between", ["22", "23", "24"]))}, "value", "conditions[0].value"),
        ({"schema": 1, **_all(_row("system", "between", ["22", "x"]))}, "value", "conditions[0].value[1]"),
        ({"schema": 1, **_all(_row("system", "between", ["24", "23"]))}, "range", "conditions[0].value"),
        ({"schema": 1, **_all(_row("received", "between", [NOON, NOON]))}, "range", "conditions[0].value"),
    ],
)
def test_a_rule_that_is_not_understood_is_refused(document: object, code: str, where: str) -> None:
    error = _refused(document)
    assert (error.code, error.where) == (code, where)


def test_a_refusal_does_not_repeat_what_was_written() -> None:
    hostile = "<script>alert(1)</script>"
    for row in (_row(hostile, "present"), _row("system", hostile, "1"), _row("system", "ge", hostile)):
        assert hostile not in str(_refused({"schema": 1, **_all(row)}))


def test_twenty_conditions_groups_included() -> None:
    row = _row("system", "present")
    ten = [row] * (MAX_CONDITIONS // 2)
    parse({"schema": 1, **_all(*[row] * MAX_CONDITIONS)}, FIELDS)
    parse({"schema": 1, **_all(*ten, _any(*ten))}, FIELDS)
    for rows in (
        [row] * (MAX_CONDITIONS + 1),
        [_any(*[row] * (MAX_CONDITIONS + 1))],
        [*ten, _any(*ten), row],
        [*ten, _any(*ten, row)],
        [_any(row)] * (MAX_CONDITIONS + 1),
    ):
        assert _refused({"schema": 1, **_all(*rows)}).code == "too_many"


def test_a_very_deep_document_is_refused_at_once() -> None:
    deep: dict[str, Any] = _row("system", "present")
    for _ in range(100_000):
        deep = {"match": "all", "conditions": [deep]}
    error = _refused({"schema": 1, **deep})
    assert error.code == "too_deep"
    while "conditions" in deep:  # taken apart by hand: freeing it in one go would recurse as deep
        deep = deep["conditions"][0]


def test_a_key_that_is_not_known_is_skipped() -> None:
    row = {**_row("system", "ge", "23.0"), "note": "added later"}
    group = {**_any(row), "colour": "blue"}
    assert _judge({**_all(group), "name": "Living room"}, system="23.6.0").chosen


def test_a_rule_is_written_and_read_back() -> None:
    rows = [_every_row(kind, operator) for kind, operator in EVERY]
    for at in range(0, len(rows), 10):
        document = {"schema": 1, **_all(rows[at], _any(*rows[at : at + 10]))}
        rule = parse(document, FIELDS)
        assert to_document(rule) == document
        assert json.loads(dumps(rule)) == document
        assert loads(dumps(rule), FIELDS) == rule
        assert dumps(loads(dumps(rule), FIELDS)) == dumps(rule)


def test_an_instant_is_kept_in_utc() -> None:
    rule = parse({"schema": 1, **_all(_row("received", "ge", "2026-12-22T13:00:00.5+01:00"))}, FIELDS)
    assert to_document(rule)["conditions"][0]["value"] == NOON


def test_the_text_of_a_rule_does_not_move() -> None:
    """Addresses and messages keep it: a change here is a change of `schema`."""
    text = (
        '{"schema":1,"match":"all","conditions":[{"field":"system","operator":"ge","value":"23.0.1"},'
        '{"match":"any","conditions":[{"field":"played","operator":"between","value":[60,600]},'
        '{"field":"model","operator":"eq","value":"Modèle A"},{"field":"atmosphere","operator":"absent"}]}]}'
    )
    assert dumps(loads(text, FIELDS)) == text
    # Written in another order, with spaces and a key that is not known: the same rule, the same text
    turned = json.dumps({"later": 1, **dict(reversed(json.loads(text).items()))}, indent=2)
    assert dumps(loads(turned, FIELDS)) == text


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("", "not_a_rule"),
        ("system>=23", "not_a_rule"),
        ("{", "not_a_rule"),
        ("null", "not_a_rule"),
        ("[" * MAX_DOCUMENT, "not_a_rule"),
        ('{"schema":2}', "newer"),
        ('{"schema":1}', "not_a_list"),
        ('{"schema":1,"match":"all","conditions":[{"field":"played","operator":"ge","value":NaN}]}', "value"),
        ('{"schema":1,"match":"all","conditions":[{"field":"played","operator":"ge","value":1e999}]}', "value"),
        ('{"schema":1,"match":"all","conditions":[{"field":"model","operator":"eq","value":"\\ud800"}]}', "value"),
        (" " * (MAX_DOCUMENT + 1), "too_long"),
    ],
    ids=lambda text: text[:30],
)
def test_a_text_that_is_not_a_rule(text: str, code: str) -> None:
    with pytest.raises(RuleError) as caught:
        loads(text, FIELDS)
    assert caught.value.code == code


def test_a_rule_that_is_accepted_always_has_a_text() -> None:
    def named(letters: int) -> dict[str, Any]:
        return {"schema": 1, **_any(*[_row("model", "contains", "x" * letters)] * MAX_CONDITIONS)}

    assert _refused(named(MAX_TEXT)).code == "too_long"
    longest = parse(named(150), FIELDS)
    assert len(dumps(longest)) <= MAX_DOCUMENT
    assert loads(dumps(longest), FIELDS) == longest


# -- sorting --


def test_versions_are_sorted_number_by_number_and_what_is_unknown_stays_last() -> None:
    consoles: list[tuple[str, object]] = [
        ("a", "23.0.10"),
        ("b", None),
        ("c", "9.2"),
        ("d", ABSENT),
        ("e", "23.0.1"),
        ("f", "garbage"),
        ("g", "23.0.1-dev.1"),
        ("h", "23.0.1.0"),
        ("i", UNKNOWN),
    ]
    up = arrange(consoles, Kind.VERSION, lambda console: console[1])
    down = arrange(consoles, Kind.VERSION, lambda console: console[1], descending=True)
    assert "".join(name for name, _ in up) == "cgehadbfi"
    assert "".join(name for name, _ in down) == "aehgcdbfi"


def test_the_other_kinds_are_sorted_too() -> None:
    assert arrange([10, None, 9.5, 0], Kind.NUMBER, lambda n: n) == [0, 9.5, 10, None]
    assert arrange(["b", "", "C", "a"], Kind.TEXT, lambda n: n) == ["a", "b", "C", ""]
    late, early = "2026-12-22T11:30:00-02:00", "2026-12-22T12:30:00+02:00"
    assert arrange([late, "2026-12-22", early], Kind.DATE, lambda n: n) == [early, late, "2026-12-22"]


# -- what happened, and when --


def _at(hours: float) -> datetime:
    return NOW - timedelta(hours=hours)


def _got(log: Log, value: Any) -> tuple[Answer, Answer]:
    """Whether it is done, and whether it is not done."""
    return _ask("got", "done", value, log), _ask("got", "not_done", value, log)


@pytest.mark.parametrize(
    ("value", "done"),
    [
        ("2h", NO),
        ("3h", YES),  # the start is included
        ("7d", YES),
        ("2026-12-22T09:00:00Z", YES),
        ("2026-12-22T10:00:00+01:00", YES),
        ("2026-12-22T09:00:01Z", NO),
        (["2026-12-22T08:00:00Z", "2026-12-22T09:00:00Z"], NO),  # the end is not
        (["2026-12-22T08:00:00Z", "2026-12-22T09:00:01Z"], YES),
    ],
)
def test_a_window_says_when_something_has_to_have_happened(value: Any, done: Answer) -> None:
    log = Log(at=(_at(3),), since=_at(24 * 30))
    assert _got(log, value) == (done, NO if done is YES else YES)


def test_not_done_is_only_said_of_a_window_that_is_known_whole() -> None:
    assert _got(Log(since=_at(48)), "48h") == (NO, YES)
    assert _got(Log(since=_at(47)), "48h") == (DUNNO, DUNNO)
    assert _got(Log(since=None), "1h") == (DUNNO, DUNNO)
    assert _got(Log(at=(_at(5),), since=None), "48h") == (YES, NO), "what did happen is known all the same"
    found = _judge(_all(_row("got", "not_done", "48h")), got=Log(since=_at(1)))
    assert found.doubts == (Doubt("got", Reason.NOT_COVERED),) and not found


def test_a_time_known_within_a_range_does_not_answer_a_window_inside_it() -> None:
    log = Log(maybe=((_at(6), _at(2)),), since=_at(500))
    assert _got(log, ["2026-12-22T07:00:00Z", "2026-12-22T08:00:00Z"]) == (DUNNO, DUNNO)
    assert _got(log, "1h") == (NO, YES)
    assert _got(Log(at=(_at(2),), maybe=log.maybe, since=_at(500)), "3h") == (YES, NO)


@pytest.mark.parametrize(
    "value", [None, "", "7", "0d", "401d", 7, [], [NOON], [NOON, NOON], ["7d", NOON], "2026-12-22"]
)
def test_a_window_that_cannot_be_read_is_refused(value: Any) -> None:
    with pytest.raises(RuleError):
        parse(_all(_row("got", "done", value)), FIELDS)
