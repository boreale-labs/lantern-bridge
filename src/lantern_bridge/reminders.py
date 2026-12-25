# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Whether a message sent before was seen or answered, as something to choose consoles by (targeting.py): a reminder.

Three fields, each about one sending by the id of one of its messages: ``seen:<id>`` and ``answered:<id>`` are "yes" or
"no", ``answer:<id>`` is the id of the answer given. Only the pages that choose whom to write to read them.

"Not seen" is said only of a person who shares their views and did before the message was sent (views.py): of anybody
else it is unknown, and an unknown never chooses. Whoever the message was not sent to is neither: nothing chooses them.
A reminder is written by hand each time. What sends by itself must refuse a rule that `about` finds a message in.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from lantern.server.messages import StoredMessage, Target

from lantern_bridge.conditions import ABSENT, UNKNOWN, Condition, Kind, Operator, Rule
from lantern_bridge.fleet import FIELDS, Unit, asked_by
from lantern_bridge.messages import BridgeMessages
from lantern_bridge.views import NOT_YET, SEEN, first_words, state

_FIELD = re.compile(r"(seen|answered|answer):([A-Za-z0-9_-]{1,64})")
_YES_NO = ("yes", "no")
#: What the form offers for a message, and the condition each makes.
ASKS = {
    "seen": ("seen", "yes"),
    "not_seen": ("seen", "no"),
    "answered": ("answered", "yes"),
    "not_answered": ("answered", "no"),
}


class _Fields(Mapping[str, Kind]):
    """The filters of the statistics, and those about a message."""

    def __getitem__(self, name: str) -> Kind:
        return Kind.TEXT if _FIELD.fullmatch(name) else FIELDS[name]

    def __iter__(self) -> Iterator[str]:
        return iter(FIELDS)

    def __len__(self) -> int:
        return len(FIELDS)


ALL_FIELDS = _Fields()


def about(rule: Rule | None) -> dict[str, list[Condition]]:
    """The conditions of a rule that are about a message, by its id."""
    out: dict[str, list[Condition]] = {}
    for condition in asked_by(rule) if rule is not None else ():
        if (found := _FIELD.fullmatch(condition.field)) is not None:
            out.setdefault(found[2], []).append(condition)
    return out


def readable(rule: Rule | None) -> bool:
    """Whether what a rule asks of messages is what the pages write: a value, and "is" alone."""
    return all(
        c.operator is Operator.EQ and (c.field.startswith("answer:") or c.value in _YES_NO)
        for held in about(rule).values()
        for c in held
    )


def mixes(rule: Rule | None) -> bool:
    """Whether a rule asks of a message and of something else as well. The pages name who saw or answered a message, so
    the two together would say what the console of a person holds."""
    found = about(rule)
    return (
        bool(found)
        and rule is not None
        and (len(found) > 1 or sum(1 for _ in asked_by(rule)) > sum(map(len, found.values())))
    )


def condition(asked: Mapping[str, str]) -> dict[str, object] | None:
    """The condition of the form about a message (`message`: its id, `op`: one of `ASKS`); None for another form. It is
    `conditions.parse` that checks it."""
    if "message" not in asked:
        return None
    what, value = ASKS.get(asked.get("op", ""), ("", ""))
    return {"field": f"{what}:{asked['message']}", "operator": Operator.EQ, "value": value}


@dataclass(frozen=True, slots=True)
class Reply:
    state: str  # one of views.py
    choice: str | None = None
    consoles: frozenset[str] | None = None  # those the message was for; None: the whole account


@dataclass(frozen=True, slots=True)
class Echo:
    """What came back of one sending, by account."""

    id: str
    title: str
    asks: Mapping[str, str] = field(default_factory=dict)  # the answers it offers, by id
    replies: Mapping[str, Reply] = field(default_factory=dict)


def echo(store: BridgeMessages, group: Sequence[StoredMessage], targets: Mapping[str, Sequence[Target]]) -> Echo:
    first = group[0]
    offered = next((a.get("choices") for a in first.actions or () if a["kind"] == "answer"), None)
    since = store.views_since()
    replies = {
        r.user: Reply(
            state(message, r, since.get(r.user)),
            r.choice,
            frozenset(t.console for t in targets[message.id]) if message.id in targets else None,
        )
        for message in group
        for r in store.recipients(message.id)
    }
    asks = {str(c["id"]): str(c["label"]) for c in offered if isinstance(c, dict)} if isinstance(offered, list) else {}
    return Echo(first.id, first_words(first), asks, replies)


def echoes(
    store: BridgeMessages | None,
    said: Iterable[Sequence[StoredMessage]],
    targets: Mapping[str, Sequence[Target]],
    ids: Collection[str],
) -> dict[str, Echo]:
    """Those of the sendings (`said`, targeting.sendings) an id of `ids` belongs to. One that is erased is missing."""
    if store is None or not ids:
        return {}
    return {ident: echo(store, group, targets) for group in said for ident in ids if any(m.id == ident for m in group)}


def value(unit: Unit, name: str, held: Mapping[str, Echo]) -> object:
    """What is known of a field about a message for the account of a console."""
    found = _FIELD.fullmatch(name)
    one = held.get(found[2]) if found is not None else None
    if found is None or one is None:
        return UNKNOWN
    user, console = unit.key
    reply = one.replies.get(user)
    if reply is None:
        return ABSENT  # it was not sent there
    if reply.consoles is not None and console not in reply.consoles:
        # Without any console left, its person stopped being chosen: which one it was for is not known any more
        return ABSENT if reply.consoles else UNKNOWN
    if found[1] == "seen":
        return {SEEN: "yes", NOT_YET: "no"}.get(reply.state, UNKNOWN)
    if not one.asks:
        return UNKNOWN
    if found[1] == "answered":
        return "yes" if reply.choice else "no"
    return reply.choice or ABSENT
