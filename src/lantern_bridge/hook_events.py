# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The events the bridge tells other programs, and what each one says.

What an event says is chosen here, field by field: nothing of the journal is passed on as it is, for its details are
written for the administrators (a path, the address of a source, why a sign-in failed). Never in an event: a path, the
address of a source, a secret, a code, the text of a message, telemetry, what a person downloads.

Events of the same type are gathered for `GATHER` seconds, so that a thousand consoles are not a thousand calls: the
event then says how many (`count`) and the first `ITEMS` of them.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime

from lantern_bridge.history import Event as Line
from lantern_bridge.mirrors import WHY as MIRROR_WHY

SCHEMA = 1
GATHER = 10.0
ITEMS = 50
MAX_BODY = 20_000  # bytes, what Standard Webhooks advises
MAX_TEXT = 200

#: Every type of event, by family.
FAMILIES: Mapping[str, tuple[str, ...]] = {
    "library": ("library.added", "library.updated", "library.removed"),
    "source": ("source.down", "source.up", "source.degraded", "source.recovered"),
    "mirror": ("mirror.down", "mirror.up"),
    "request": ("request.created", "request.answered"),
    "wish": ("wish.released",),
    "pairing": ("pairing.waiting",),
    "device": ("device.paired", "device.revoked"),
    "account": ("account.created", "account.changed", "account.deleted"),
    "message": ("message.received", "message.answered"),
    "maintenance": (
        "maintenance.planned",
        "maintenance.changed",
        "maintenance.started",
        "maintenance.ended",
        "maintenance.cancelled",
    ),
    "task": ("task.finished", "task.failed"),
    "backup": ("backup.done", "backup.failed"),
    "inbox": ("inbox.filed", "inbox.set_aside", "inbox.undone"),
    "homebrew": ("homebrew.updated", "homebrew.waiting", "homebrew.failing"),
    "bridge": (
        "bridge.started",
        "bridge.update_available",
        "bridge.health_changed",
        "bridge.settings_changed",
        "bridge.signin_blocked",
        "bridge.token_created",
        "bridge.token_revoked",
        "bridge.webhook_off",
    ),
}
TYPES = frozenset(kind for kinds in FAMILIES.values() for kind in kinds)
#: The types that name an account or somebody's device: a page says so before one is chosen.
NAMING = frozenset(
    kind for family in ("request", "wish", "pairing", "device", "account", "message") for kind in FAMILIES[family]
)
#: What *Send a test* sends; no destination chooses it.
TEST = "webhook.test"

Value = str | int | None
Item = dict[str, Value]

MIRROR_CODES = {text: code for code, text in MIRROR_WHY.items()}

#: The lines of the journal that are events, and what is taken from each. The others are told by what does them
#: (`webhooks.py`), which hears of more than the pages do.
_LINES: Mapping[str, tuple[str, Callable[[Line], Item]]] = {
    "source_down": ("source.down", lambda line: {"source": line.subject}),
    "source_up": ("source.up", lambda line: {"source": line.subject}),
    "source_degraded": ("source.degraded", lambda line: {"source": line.subject}),
    "source_recovered": ("source.recovered", lambda line: {"source": line.subject}),
    "mirror_down": ("mirror.down", lambda line: {"mirror": line.subject, "why": MIRROR_CODES.get(line.detail)}),
    "mirror_up": ("mirror.up", lambda line: {"mirror": line.subject}),
    "requested": ("request.created", lambda line: {"account": line.subject}),
    "message": ("message.received", lambda line: {"account": line.subject}),
    "message_answered": (
        "message.answered",
        lambda line: {"account": line.subject, "to": "announcement" if line.detail else "message"},
    ),
    "inbox_filed": ("inbox.filed", lambda line: {"title_id": line.subject or None}),
    "inbox_aside": ("inbox.set_aside", lambda line: {"title_id": line.subject or None, "why": line.detail}),
    "inbox_undone": ("inbox.undone", lambda line: {"title_id": line.subject or None}),
    "backup_done": ("backup.done", lambda _line: {}),
    "backup_failed": ("backup.failed", lambda _line: {}),
    "homebrew_version": ("homebrew.updated", lambda line: {"homebrew": line.subject, "version": line.detail}),
    "homebrew_waiting": ("homebrew.waiting", lambda line: {"homebrew": line.subject, "version": line.detail}),
    "homebrew_failing": ("homebrew.failing", lambda line: {"homebrew": line.subject}),
    "update": ("bridge.update_available", lambda line: {"version": line.detail}),
    "settings": ("bridge.settings_changed", lambda _line: {}),
    "signin_blocked": ("bridge.signin_blocked", lambda _line: {}),
    "token_created": ("bridge.token_created", lambda line: {"token": line.subject}),
    "token_revoked": ("bridge.token_revoked", lambda line: {"token": line.subject}),
    "webhook_off": ("bridge.webhook_off", lambda line: {"webhook": line.subject}),
}


def of_line(line: Line) -> tuple[str, Item] | None:
    """The event a line of the journal is, or None."""
    known = _LINES.get(line.kind)
    return (known[0], known[1](line)) if known is not None else None


@dataclass(slots=True)
class Group:
    """Events of one type, gathered."""

    kind: str
    at: float  # unix time of the first
    due: float  # when it leaves, on the clock that never goes back
    count: int = 0
    items: list[Item] = field(default_factory=list)

    def add(self, items: Iterable[Item], count: int) -> None:
        self.count += count
        room = ITEMS - len(self.items)
        for item in list(items)[: max(0, room)]:
            self.items.append({k: v[:MAX_TEXT] if isinstance(v, str) else v for k, v in item.items() if v is not None})


class Gatherer:
    """What waits to become events. Never more than one group of `ITEMS` things for each type, whatever happens."""

    def __init__(self, seconds: float = GATHER) -> None:
        self.seconds = seconds
        self._lock = threading.Lock()
        self._groups: dict[str, Group] = {}

    def add(self, kind: str, items: Iterable[Item], count: int) -> bool:
        """True when it opened a group, whose time is then to be waited for."""
        with self._lock:
            group = self._groups.get(kind)
            opened = group is None
            if group is None:
                group = self._groups[kind] = Group(kind, time.time(), time.monotonic() + self.seconds)
            group.add(items, count)
            return opened

    def take(self, *, everything: bool = False) -> list[Group]:
        """The groups whose time has come, the oldest first; they are no longer here."""
        now = time.monotonic()
        with self._lock:
            ready = [g for g in self._groups.values() if everything or g.due <= now]
            for group in ready:
                del self._groups[group.kind]
        return sorted(ready, key=lambda g: g.at)

    def give_back(self, group: Group) -> None:
        """A group that could not be written down: it goes again in a while, with what came meanwhile."""
        with self._lock:
            newer = self._groups.get(group.kind)
            if newer is not None:
                group.add(newer.items, newer.count)
            group.due = time.monotonic() + max(self.seconds, 1.0)
            self._groups[group.kind] = group

    def wait(self) -> float | None:
        """Seconds until the next group leaves; None when there is none."""
        with self._lock:
            due = min((g.due for g in self._groups.values()), default=None)
        return None if due is None else max(0.0, due - time.monotonic())

    def forget(self, account: str) -> None:
        with self._lock:
            for group in self._groups.values():
                group.items = without(group.items, account)


def without(items: Iterable[Item], account: str) -> list[Item]:
    return [item for item in items if item.get("account") != account]


def body(group: Group, bridge: Mapping[str, str]) -> str:
    """The document that is sent, under `MAX_BODY` bytes: items are left out until it is (`count` stays true)."""
    when = datetime.fromtimestamp(group.at, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    items = list(group.items)
    while True:
        text = json.dumps(
            {
                "schema": SCHEMA,
                "type": group.kind,
                "timestamp": when,
                "bridge": dict(bridge),
                "data": {"count": group.count, "items": items},
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        if len(text.encode()) <= MAX_BODY or not items:
            return text
        items = items[: len(items) // 2]
