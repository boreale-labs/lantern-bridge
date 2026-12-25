# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What came back from the messages the administrators sent (Lantern spec § 5.9): who saw them, and who answered what.

A view is said only by a person who agreed to say it. Of anybody else the pages say that it is not known, never "not
seen": an account that does not share its views, and one that agreed after the message was sent, since what it saw
before is never said. The same people are left out of every share.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from lantern.server.accounts import User, utc
from lantern.server.messages import Recipient, StoredMessage

from lantern_bridge.composer import DISPLAY_NAMES, LEVEL_NAMES
from lantern_bridge.messages import BridgeMessages

SEEN, NOT_YET, LATER, UNSHARED = "seen", "not_yet", "later", "unshared"
PER_PAGE = 20
FEW = 8  # accounts named under a message; the others are on their own page
WEEKS = 12


@dataclass(frozen=True, slots=True)
class Reader:
    """An account a message was sent to: `state` one of the four above, `seen` when it saw it, `answer` its words."""

    user: str
    state: str
    seen: str | None = None
    answer: str | None = None
    named: bool = True  # False: a page counts it, and never says who it is


@dataclass(frozen=True, slots=True)
class Sent:
    message: StoredMessage
    readers: tuple[Reader, ...]
    asks: tuple[tuple[str, int], ...] | None  # each answer it offers and how many gave it; None: it asks nothing

    def count(self, *states: str) -> int:
        return sum(r.state in states for r in self.readers)

    @property
    def seen(self) -> int:
        return self.count(SEEN)

    @property
    def sharing(self) -> int:
        """Those of whom it is known whether they saw it."""
        return self.count(SEEN, NOT_YET)

    @property
    def answered(self) -> int:
        return sum(r.answer is not None for r in self.readers)

    @property
    def title(self) -> str:
        return first_words(self.message)


def first_words(message: StoredMessage) -> str:
    """Its title, or its first line."""
    return next((line.strip() for line in message.body.split("\n") if line.strip()), "")


def state(message: StoredMessage, found: Recipient, since: str | None) -> str:
    """What may be said of whether an account saw a message. `since`: when it agreed to say it, None if not known."""
    if not found.views:
        return UNSHARED
    if found.seen is not None:
        return SEEN
    return NOT_YET if since is not None and since <= message.created else LATER


def follow(
    store: BridgeMessages,
    message: StoredMessage,
    users: Mapping[str, User],
    *others: StoredMessage,
    unnamed: Collection[str] = (),
) -> Sent:
    """A message and those it was sent to; `others`: the same one, written to other accounts in the same sending. An
    account that may not read messages, and never did, is not one that has yet to: it is left out.
    `unnamed`: the ids of those whose account no page may name."""
    asked = next((a for a in message.actions or () if a["kind"] == "answer"), None)
    offered = asked["choices"] if asked is not None else None
    labels = (
        {str(c["id"]): str(c["label"]) for c in offered if isinstance(c, dict)} if isinstance(offered, list) else {}
    )
    since = store.views_since()
    readers = tuple(
        Reader(r.user, state(one, r, since.get(r.user)), r.seen, labels.get(r.choice or ""), one.id not in unnamed)
        for one in (message, *others)
        for r in store.recipients(one.id)
        if (user := users.get(r.user)) is not None and (r.choice or r.seen or "messages" in user.scopes)
    )
    asks = tuple((label, sum(r.answer == label for r in readers)) for label in labels.values())
    return Sent(message, readers, asks if asked is not None else None)


def announcements(messages: Iterable[StoredMessage]) -> list[StoredMessage]:
    """What was sent to everyone, the newest first."""
    return [m for m in messages if m.user is None][::-1]


@dataclass(frozen=True, slots=True)
class Share:
    name: str  # English, translated by the page
    messages: int
    seen: int
    sharing: int

    @property
    def percent(self) -> int:
        return round(100 * self.seen / self.sharing) if self.sharing else 0


def _shares(sent: Sequence[Sent], names: Mapping[str, str], of: Callable[[StoredMessage], str]) -> list[Share]:
    out = []
    for key, name in names.items():
        held = [s for s in sent if of(s.message) == key]
        if held:
            out.append(Share(name, len(held), sum(s.seen for s in held), sum(s.sharing for s in held)))
    return out


@dataclass(frozen=True, slots=True)
class Summary:
    """The announcements of the last weeks: the share seen by the way they are shown, and by priority."""

    messages: int
    displays: list[Share]
    levels: list[Share]


def summary(
    store: BridgeMessages, messages: Iterable[StoredMessage], users: Mapping[str, User], now: datetime
) -> Summary:
    first = utc(now - timedelta(weeks=WEEKS))
    sent = [follow(store, m, users) for m in announcements(messages) if m.created >= first]
    return Summary(
        len(sent),
        # an app shows a message that asks for nothing as a brief notification at most (L-5.9-29)
        _shares(sent, DISPLAY_NAMES, lambda m: "list" if m.level == "quiet" else m.display or "brief"),
        _shares(sent, LEVEL_NAMES, lambda m: m.level or "info"),
    )
