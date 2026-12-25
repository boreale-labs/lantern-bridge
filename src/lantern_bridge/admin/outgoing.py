# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the pages say of the messages that have not left (outbox.py): when a form asks to be sent, and the one list of
the drafts, of what waits for its time and of what did not leave.

A form gives its moment twice. ``when`` is what the person reads, a day and a time without a zone; ``at`` is the same
moment in UTC, which the script writes since only the browser knows the zone of the person (``gap`` for a time that the
clocks jump over that day). Without the script the time is the server's, whose zone the page names.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from lantern.server.accounts import parse_time

from lantern_bridge import composer
from lantern_bridge.admin.listing import Column, Listing, arrange
from lantern_bridge.outbox import AHEAD, Item

PATH = "/admin/messages/outbox"
GAP = "The clocks go forward that day and jump over this time: choose another."
_WORDS = 80


def _local(text: str) -> datetime:
    """A day and a time of the server's zone; the first one when the clocks go back over it."""
    try:
        typed = datetime.strptime(text, "%Y-%m-%dT%H:%M")
    except ValueError:
        raise composer.ComposeError("Choose a day and a time.", "when") from None
    found = typed.astimezone()
    if found.astimezone(UTC).astimezone().replace(tzinfo=None) != typed:
        raise composer.ComposeError(GAP, "when")
    return found


def moment(fields: Mapping[str, str], now: datetime) -> float | None:
    """When a form asks to leave, None for at once; ComposeError when it cannot be then."""
    if fields.get("leaves") != "later":
        return None
    if fields.get("at") == "gap":
        raise composer.ComposeError(GAP, "when")
    found = parse_time(fields.get("at", "")) or _local(fields.get("when", ""))
    if found <= now:
        raise composer.ComposeError("Choose a time that is still to come.", "when")
    if found > now + AHEAD:
        raise composer.ComposeError("Choose a day within a year.", "when")
    return found.timestamp()


def shown_when(fields: Mapping[str, str]) -> str:
    """The moment of a form as its field takes it, in the zone of the server: the script writes the person's own."""
    found = parse_time(fields.get("at", ""))
    return found.astimezone().strftime("%Y-%m-%dT%H:%M") if found is not None else fields.get("when", "")


def headline(fields: Mapping[str, str]) -> str:
    """The first words of a message being written; empty when it has none."""
    if title := " ".join(fields.get("title", "").split()):
        return title
    for block in composer.read_blocks(composer.typed_text(fields)):
        for runs in [block["runs"]] if "runs" in block else [item["runs"] for item in block["items"]]:
            text = " ".join("".join(run["text"] for run in runs).split())
            if text:
                return text if len(text) <= _WORDS else text[: _WORDS - 1].rstrip() + "…"
    return ""


def plain(fields: Mapping[str, str]) -> bool:
    """Whether a draft is a text and nothing else, which the box of a conversation can hold."""
    return (
        not any(fields.get(k) for k in ("title", "image", "author", "days", "action1", "action2", "action3"))
        and fields.get("level", "info") == "info"
        and fields.get("leaves", "") != "later"
    )


@dataclass(frozen=True, slots=True)
class Row:
    item: Item
    words: str
    to: str  # whom it is for, as the page says it

    @property
    def state(self) -> str:
        return "missed" if self.item.missed else "waiting" if self.item.waits else "draft"

    @property
    def left(self) -> int:
        """How long it can still be stopped, in milliseconds: a length, since a browser's clock may be wrong."""
        return max(0, round(((self.item.leaves or 0.0) - time.time()) * 1000))

    @property
    def href(self) -> str:
        """A draft goes on in the editor; the others are read first."""
        return f"/admin/messages/new?draft={self.item.id}" if self.state == "draft" else f"{PATH}/{self.item.id}"


def rows(items: Sequence[Item], tr: Callable[..., str]) -> list[Row]:
    def to(one: Item) -> str:
        if one.to == "one":
            return one.fields.get("user", "") or tr("Nobody yet")
        return tr("Everyone") if one.to == "everyone" else tr("Consoles you choose")

    return [Row(one, headline(one.fields) or tr("No text yet"), to(one)) for one in items]


def listing(found: list[Row], asked: Mapping[str, str], tr: Callable[..., str]) -> Listing[Row]:
    """What did not leave first, then what leaves next, then the drafts, the last changed first."""

    def first(row: Row) -> tuple[int, float]:
        one = row.item
        if row.state == "draft":
            return 2, -one.changed
        return (0 if row.state == "missed" else 1), one.leaves or 0.0

    return arrange(
        found,
        asked,
        PATH,
        {
            "next": Column(tr("What comes first"), first),
            "words": Column(tr("Message"), lambda r: r.words),
            "to": Column(tr("Who receives it"), lambda r: r.to),
            "when": Column(tr("When"), lambda r: r.item.leaves or r.item.changed, down=True),
        },
        default="next",
        text=lambda r: f"{r.words} {r.to} {composer.typed_text(r.item.fields)}",
        kinds=[
            ("missed", tr("Did not leave"), lambda r: r.state == "missed"),
            ("waiting", tr("Waiting"), lambda r: r.state == "waiting"),
            ("draft", tr("Drafts"), lambda r: r.state == "draft"),
        ],
    )
