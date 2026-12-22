# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Whom to write to, chosen by what the consoles share (Lantern spec § 5.9, "A message chosen by telemetry").

Only the consoles whose user agreed to the use ``messages`` are looked at, and through that use alone. The filters are
those of the statistics (fleet.py, conditions.py): a console that did not say what is asked is never chosen. A console
is named on the page only when its user also agreed to be seen (``view``); the others are a number.

The message goes to an account, once, and says for which of its consoles: the SDK writes it, and leaves out whoever
stopped in between. Nothing here is kept: neither the filters nor the list outlive the page, so that nothing says later
what a console was once chosen by.
"""

from __future__ import annotations

import dataclasses
import hashlib
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from lantern.server.accounts import parse_time
from lantern.server.messages import StoredMessage, Target
from lantern.server.telemetry import StoredTelemetry, TelemetryRecords

from lantern_bridge.conditions import Rule, dumps
from lantern_bridge.downloads import Downloads
from lantern_bridge.fleet import PAGE, Unit, View, choose, read_view, units
from lantern_bridge.telemetry import Shelf

USE = "messages"
#: How old what a console said may be, in days; 0: whatever its age.
AGES = (7, 30, 90, 0)
_AGE = 30
#: The messages of one sending are written in a row: further apart, the same text was sent twice.
_ROW = timedelta(minutes=1)


@dataclass(frozen=True)
class Aim(View):
    """What the address of the page says: the filters, and how recent the news of a console has to be."""

    age: int = _AGE

    def asked(self, **changes: object) -> dict[str, object]:
        age = changes.get("age", self.age)
        return View.asked(self, **changes) | ({"age": age} if age != _AGE else {})


def read_aim(asked: Mapping[str, str], today: date) -> Aim:
    """The page has no period and no order: only the filters and the page number are read as the statistics do."""
    view = read_view({k: asked[k] for k in ("filter", "page") if k in asked}, today)
    age = asked.get("age", str(_AGE))
    known = age in map(str, AGES)
    fields = {f.name: getattr(view, f.name) for f in dataclasses.fields(View)}
    return Aim(**fields | {"odd": view.odd or not known}, age=int(age) if known else _AGE)


def address(rule: Rule, today: date) -> str:
    """The address of the page for filters set somewhere else."""
    return "/admin/messages/consoles" + dataclasses.replace(read_aim({}, today), rule=rule).query()


@dataclass(frozen=True, slots=True)
class Pick:
    fleet: list[Unit]  # every console that may be chosen
    chosen: list[Unit]
    unknown: int = 0  # left out: they did not say what is asked
    old: int = 0  # left out: without news for too long
    barred: int = 0  # left out: their account does not read messages
    unasked: int = 0  # shown to the administrators, but not to be chosen: their user did not agree to it
    mark: str = ""  # of these filters and this very list

    @property
    def users(self) -> list[str]:
        return sorted({u.sheet.user for u in self.chosen})

    @property
    def named(self) -> list[Unit]:
        """Those the page may name, the last heard first."""
        seen = [u for u in self.chosen if all("view" in e.uses for e in u.sheet.entries)]
        return sorted(seen, key=lambda u: u.sheet.received, reverse=True)

    @property
    def entries(self) -> list[StoredTelemetry]:
        return [entry for unit in self.chosen for entry in unit.sheet.entries]

    def pages(self) -> int:
        return max(1, -(-len(self.named) // PAGE))

    def rows(self, page: int) -> list[Unit]:
        page = min(page, self.pages())
        return self.named[(page - 1) * PAGE : page * PAGE]


def pick(
    records: TelemetryRecords,
    readers: Collection[str],
    aim: Aim,
    now: datetime,
    *,
    shelf: Shelf | None = None,
    downloads: Downloads | None = None,
) -> Pick:
    """The consoles the filters choose now. `readers`: the accounts that can read a message. Without a filter nobody is
    chosen: what goes to everyone is an announcement. `shelf`: what is outdated is judged by. `downloads`: what each
    downloaded, for those whose user agreed to that as well."""
    fleet = units(records, USE, now, shelf, downloads)
    keys = {u.key for u in fleet}
    unasked = len({(e.user, e.console) for e in records.entries(use="view")} - keys)
    if aim.rule is None:
        return Pick(fleet, [], unasked=unasked)
    found, unknown = choose(aim.rule, fleet, now)
    able = [u for u in found if u.sheet.user in readers]
    limit = now - timedelta(days=aim.age) if aim.age else None
    fresh = [u for u in able if limit is None or ((at := parse_time(u.sheet.received)) is not None and at >= limit)]
    told = "\n".join([dumps(aim.rule), *sorted(f"{user} {console}" for user, console in (u.key for u in fresh))])
    mark = hashlib.sha256(told.encode()).hexdigest()
    return Pick(fleet, fresh, unknown, len(able) - len(fresh), len(found) - len(able), unasked, mark)


def until(days: str, drawn: str, now: datetime) -> str | None:
    """When a message shown for `days` ends, counted from when its form was drawn (within the hour): the same form sent
    again is then the same message, and finishes what a cut left unsent."""
    if not days:
        return None
    start = parse_time(drawn)
    if start is None or not now - timedelta(hours=1) <= start <= now:
        start = now
    return (start.astimezone(UTC) + timedelta(days=int(days))).strftime("%Y-%m-%dT%H:%M:%SZ")


def sendings(messages: Iterable[StoredMessage], targeted: Collection[str]) -> list[list[StoredMessage]]:
    """What the administrators sent to many, the last sending first: each announcement alone, and together the messages
    of one choice by telemetry (`targeted`: their ids), one for each account. An answer to one account is not listed."""
    out: list[list[StoredMessage]] = []
    for message in messages:  # as they were written
        if message.user is None:
            out.append([message])
            continue
        if message.id not in targeted:
            continue
        for group in reversed(out):
            if _together(group, message):
                group.append(message)
                break
        else:
            out.append([message])
    return out[::-1]


def unnamed(
    records: TelemetryRecords | None, messages: Iterable[StoredMessage], targets: Mapping[str, Sequence[Target]]
) -> set[str]:
    """The messages chosen by telemetry (`targets`: theirs, by id) that no page may tie to their account: its user did
    not agree to be seen, or stopped since. That it was chosen would say what its console has."""
    seen = {(e.user, e.console, e.homebrew) for e in records.entries(use="view")} if records is not None else set()
    return {
        m.id
        for m in messages
        if (held := targets.get(m.id)) is not None
        and not (held and all((m.user, t.console, t.homebrew) in seen for t in held))
    }


def _together(group: Sequence[StoredMessage], message: StoredMessage) -> bool:
    last, at = parse_time(group[-1].created), parse_time(message.created)
    return (
        group[0].user is not None
        and last is not None
        and at is not None
        and at - last <= _ROW
        and all(m.user != message.user for m in group)
        and dataclasses.replace(group[-1], user=message.user).same_content(message)
    )
