# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What became of the consoles a message was sent to: how many no longer answer the filters they were chosen by.

It says what changed since, never why. A console may have been updated by itself, or before its person read a word: no
page may write that a message did it.

A console counts as changed, or as the same, only by what it said after its message was written. One not heard of since,
one that stopped sharing what is asked and one whose user stopped being chosen are not known: they are never counted as
"nothing changed". Filters that time alone makes false ("heard within 7 days", "downloaded in the last 24 hours") say
nothing of what a console became, and those about a message are answered by its views and its answers: neither has an
effect (`measurable`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from lantern.server.accounts import parse_time
from lantern.server.messages import StoredMessage, Target

from lantern_bridge import reminders
from lantern_bridge.conditions import Answer, Kind, Operator, Rule, judge
from lantern_bridge.fleet import FIELDS, Unit, asked_by, value_of


@dataclass(frozen=True, slots=True)
class Effect:
    changed: int = 0  # no longer answer the filters
    same: int = 0  # still do
    unknown: int = 0

    @property
    def known(self) -> int:
        return self.changed + self.same

    @property
    def consoles(self) -> int:
        return self.known + self.unknown


def _event(field: str) -> bool:
    return FIELDS[field] is Kind.EVENT


def measurable(rule: Rule | None) -> bool:
    """Whether a console that stops answering these filters did so by something that happened to it."""
    return (
        rule is not None
        and not reminders.about(rule)
        and all(
            c.field != "received"
            and not (c.operator is Operator.DONE and isinstance(c.value, str) and "T" not in c.value)  # "7d"
            for c in asked_by(rule)
        )
    )


def shares(rule: Rule | None) -> frozenset[str]:
    """What a person must still agree to for a page to name them beside these filters: to be seen and, when the filters
    are about downloads, to have theirs read."""
    downloads = rule is not None and any(c.field.startswith("got-") for c in asked_by(rule))
    return frozenset({"view", "downloads"} if downloads else {"view"})


def effect(
    rule: Rule | None,
    group: Sequence[StoredMessage],
    targets: Mapping[str, Sequence[Target]],
    fleet: Mapping[tuple[str, str], Unit],
    now: datetime,
) -> Effect | None:
    """Of the messages of one sending. `fleet`: the consoles that may still be chosen, by account and console; None
    when these filters have no effect to show."""
    if rule is None or not measurable(rule):
        return None
    names = {c.field for c in asked_by(rule)}
    # What was downloaded is in the account's activity: the console need not have spoken since
    alone = all(_event(name) for name in names)
    counts = {Answer.NO: 0, Answer.YES: 0, Answer.UNKNOWN: 0}
    for message in group:
        sent = parse_time(message.created)
        for console in {t.console for t in targets.get(message.id, ())}:
            unit = fleet.get((message.user or "", console))
            heard = parse_time(unit.sheet.received) if unit is not None else None
            answer = Answer.UNKNOWN
            if unit is not None and (alone or (heard is not None and sent is not None and heard > sent)):
                answer = judge(rule, {name: value_of(unit, name) for name in names}, now=now).answer
            counts[answer] += 1
    return Effect(counts[Answer.NO], counts[Answer.YES], counts[Answer.UNKNOWN])
