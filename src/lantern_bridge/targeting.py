# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Whom to write to, chosen by what the consoles share (Lantern spec § 5.9, "A message chosen by telemetry").

Only the consoles whose user agreed to the use ``messages`` are looked at, and through that use alone. The filters are
those of the statistics (fleet.py, conditions.py): a console that did not say what is asked is never chosen. A console
is named on the page only when its user also agreed to be seen (``view``); the others are a number.

The message goes to an account, once, and says for which of its consoles: the SDK writes it, and leaves out whoever
stopped in between. The list never outlives the page. The filters are kept with the message, to say later how many of
these consoles no longer answer them, and to go on writing to those that come later when somebody asked for it
(sendings.py): never with the name of anybody.

Whether a message sent before was seen or answered chooses too (reminders.py), alone or with those filters.
"""

from __future__ import annotations

import dataclasses
import hashlib
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, ClassVar

from lantern.server import LanternApp
from lantern.server.accounts import Accounts, parse_time, utc
from lantern.server.http import ProblemError
from lantern.server.messages import StoredMessage, Target
from lantern.server.telemetry import StoredTelemetry, TelemetryRecords

from lantern_bridge import reminders
from lantern_bridge.conditions import Kind, Rule, dumps, parse
from lantern_bridge.downloads import Downloads
from lantern_bridge.fleet import FIELDS, PAGE, Unit, View, choose, read_view, units, value_of
from lantern_bridge.outbox import IDENT
from lantern_bridge.reminders import ALL_FIELDS, Echo
from lantern_bridge.sendings import Sending, Sendings, mark_of
from lantern_bridge.suspending import messages_open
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
    draft: str = ""  # the message being written, which a change of the filters must not lose
    fields: ClassVar[Mapping[str, Kind]] = ALL_FIELDS

    def asked(self, **changes: object) -> dict[str, object]:
        age = changes.get("age", self.age)
        draft = {"draft": self.draft} if self.draft else {}
        return View.asked(self, **changes) | ({"age": age} if age != _AGE else {}) | draft


def read_aim(asked: Mapping[str, str], today: date) -> Aim:
    """The page has no period and no order: only the filters and the page number are read as the statistics do."""
    view = read_view({k: asked[k] for k in ("filter", "page") if k in asked}, today, fields=ALL_FIELDS)
    if not reminders.readable(view.rule):
        view = dataclasses.replace(view, rule=None, odd=True)
    age = asked.get("age", str(_AGE))
    known = age in map(str, AGES)
    fields: dict[str, Any] = {f.name: getattr(view, f.name) for f in dataclasses.fields(View)}
    fields["odd"] = view.odd or not known
    draft = asked.get("draft", "")
    return Aim(
        **fields,
        age=int(age) if known else _AGE,
        draft=draft if IDENT.fullmatch(draft) else "",
    )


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
    masked: int = 0  # never looked at: not to be named, and these filters would say who they are
    unasked: int = 0  # shown to the administrators, but not to be chosen: their user did not agree to it
    mark: str = ""  # of these filters and this very list

    @property
    def users(self) -> list[str]:
        return sorted({u.sheet.user for u in self.chosen})

    @property
    def named(self) -> list[Unit]:
        """Those the page may name, the last heard first."""
        return sorted(filter(_nameable, self.chosen), key=lambda u: u.sheet.received, reverse=True)

    @property
    def entries(self) -> list[StoredTelemetry]:
        return [entry for unit in self.chosen for entry in unit.sheet.entries]

    def pages(self) -> int:
        return max(1, -(-len(self.named) // PAGE))

    def rows(self, page: int) -> list[Unit]:
        page = min(page, self.pages())
        return self.named[(page - 1) * PAGE : page * PAGE]


def readers(accounts: Accounts | None) -> set[str]:
    """The accounts that can read a message."""
    users = accounts.users() if accounts is not None else []
    return {u.name for u in users if messages_open(u)}


def may_go_on(rule: Rule | None) -> bool:
    """Whether these filters may choose consoles by themselves later: never by what became of a message, so that nobody
    is written to again and again for not having seen one."""
    return rule is not None and not reminders.about(rule)


def _nameable(unit: Unit) -> bool:
    return all("view" in entry.uses for entry in unit.sheet.entries)


def pick(
    records: TelemetryRecords,
    readers: Collection[str],
    aim: Aim,
    now: datetime,
    *,
    shelf: Shelf | None = None,
    downloads: Downloads | None = None,
    echoes: Mapping[str, Echo] | None = None,
) -> Pick:
    """The consoles the filters choose now. `readers`: the accounts that can read a message. Without a filter nobody is
    chosen: what goes to everyone is an announcement. `shelf`: what is outdated is judged by. `downloads`: what each
    downloaded, for those whose user agreed to that as well. `echoes`: what came back of the messages the filters ask
    about."""
    fleet = units(records, USE, now, shelf, downloads)
    keys = {u.key for u in fleet}
    unasked = len({(e.user, e.console) for e in records.entries(use="view")} - keys)
    return dataclasses.replace(_among(fleet, readers, aim, now, echoes or {}), unasked=unasked)


def _among(fleet: list[Unit], readers: Collection[str], aim: Aim, now: datetime, echoes: Mapping[str, Echo]) -> Pick:
    if aim.rule is None:
        return Pick(fleet, [])
    asked = reminders.about(aim.rule)

    def tell(unit: Unit, name: str) -> object:
        return value_of(unit, name) if name in FIELDS else reminders.value(unit, name, echoes)

    judged = [u for u in fleet if _nameable(u)] if reminders.mixes(aim.rule) else fleet
    found, unknown = choose(aim.rule, judged, now, tell if asked else value_of)
    able = [u for u in found if u.sheet.user in readers]
    limit = now - timedelta(days=aim.age) if aim.age else None
    fresh = [u for u in able if limit is None or ((at := parse_time(u.sheet.received)) is not None and at >= limit)]
    told = "\n".join([dumps(aim.rule), *sorted(f"{user} {console}" for user, console in (u.key for u in fresh))])
    mark = hashlib.sha256(told.encode()).hexdigest()
    return Pick(
        fleet,
        fresh,
        unknown,
        len(able) - len(fresh),
        len(found) - len(able),
        masked=len(fleet) - len(judged),
        mark=mark,
    )


@dataclass(frozen=True, slots=True)
class Reminder:
    """A button under a message sent: whom it writes to, how many accounts that is now, and where it leads."""

    ask: str  # one of reminders.ASKS, or "answer"
    answer: str  # its words, for "answer"
    accounts: int
    href: str


def remind(
    records: TelemetryRecords, readers: Collection[str], echo: Echo, now: datetime, *, views: bool
) -> list[Reminder]:
    """The reminders a message may be followed by, those that reach nobody left out. Each opens the page that chooses,
    where the message is still to write: nothing is sent from here. `views`: whether the views are taken."""
    asks = [("not_seen", "")] if views else []
    if echo.asks:
        asks += [("not_answered", ""), *(("answer", ident) for ident in echo.asks)]
    fleet, out = units(records, USE, now), []
    for ask, ident in asks:
        what, value = reminders.ASKS.get(ask, ("answer", ident))
        row = {"field": f"{what}:{echo.id}", "operator": "eq", "value": value}
        rule = parse({"schema": 1, "match": "all", "conditions": [row]}, ALL_FIELDS)
        found = _among(fleet, readers, dataclasses.replace(read_aim({}, now.date()), rule=rule), now, {echo.id: echo})
        if found.chosen:
            out.append(Reminder(ask, echo.asks.get(ident, ""), len(found.users), address(rule, now.date())))
    return out


def check(lantern: LanternApp, sending: str, body: str) -> None:
    """Whether a text may be sent, before anybody is there to receive it. ProblemError as when it is."""
    lantern._draft({"client_id": sending, "body": body}, sender="server", by="", user=None)


def follow_up(
    lantern: LanternApp,
    sendings: Sendings,
    one: Sending,
    now: datetime,
    *,
    shelf: Shelf | None = None,
    downloads: Downloads | None = None,
    wrote: Callable[[str, str], object] | None = None,
) -> int:
    """Writes a sending that goes on to the accounts whose consoles answer its filters now and that it did not write to
    yet; how many that is. An account that holds the same text already, from another sending or an announcement, is left
    alone. `wrote`: called with the sending and each account it reached. Raises ValueError when it can no longer be
    sent."""
    records, store = lantern.telemetry, lantern.messages
    if records is None or store is None or USE not in records.settings.uses:
        raise ValueError("the messages to chosen consoles are off")
    if one.rule is None or not may_go_on(one.rule):
        raise ValueError("its filters cannot be read")
    aim = dataclasses.replace(read_aim({}, now.date()), rule=one.rule, age=one.age)
    found = pick(records, readers(lantern.accounts), aim, now, shelf=shelf, downloads=downloads)
    done, written = sendings.marks(one.id), 0
    for user in found.users:
        mark = mark_of(one.id, user)
        if mark in done:
            continue
        with sendings.lock:  # somebody who stops it waits for this message at most
            if not sendings.live(one.id):
                break
            if store.find("server", "", mark) is None:  # else it was written, and a cut kept it from being noted
                if any(_same_text(m, one) for m in (*store.every(user), *store.view(user))):
                    continue
                draft: dict[str, Any] = dict(one.draft) | {"expires": until(one.shown, now)}
                try:
                    if (image := sendings.image(one.id)) is not None:  # erased meanwhile, when no message showed it
                        lantern.keep_message_image(image)
                    entries = [e for e in found.entries if e.user == user]
                    if not lantern.write_to_consoles(draft.pop("body"), entries, client_id=one.id, **draft):
                        continue
                except ProblemError as error:
                    if error.status != 409:  # it is there already: written at the same time, as the settings changed
                        raise ValueError(f"the server refuses its message ({error.status})") from error
                written += 1
            if wrote is not None:  # first: after a cut the account is looked at again, and nothing is done twice
                wrote(one.id, user)
            sendings.wrote(one.id, [mark])
    return written


def _same_text(message: StoredMessage, one: Sending) -> bool:
    said = one.draft
    return message.sender == "server" and (message.body, message.rich, message.image, message.actions) == (
        said.get("body"),
        said.get("rich"),
        said.get("image"),
        said.get("actions"),
    )


def until(days: str, start: datetime) -> str | None:
    """When a message shown for `days` ends, counted from when it leaves."""
    return utc(start + timedelta(days=int(days))) if days else None


def sendings(
    messages: Iterable[StoredMessage], targeted: Collection[str], of: Mapping[str, str] | None = None
) -> list[list[StoredMessage]]:
    """What the administrators sent to many, the last sending first: each announcement alone, and together the messages
    of one choice by telemetry (`targeted`: their ids), one for each account. An answer to one account is not listed.
    `of`: the sending of each message, where it is known (Sendings.of): one that goes on writes days apart."""
    known = of or {}
    out: list[list[StoredMessage]] = []
    for message in messages:  # as they were written
        if message.user is None:
            out.append([message])
            continue
        if message.id not in targeted:
            continue
        for group in reversed(out):
            ours = known.get(group[0].id), known.get(message.id)
            if ours[0] == ours[1] if any(ours) else _together(group, message):
                group.append(message)
                break
        else:
            out.append([message])
    return out[::-1]


def unnamed(
    records: TelemetryRecords | None,
    messages: Iterable[StoredMessage],
    targets: Mapping[str, Sequence[Target]],
    needs: Collection[str] = ("view",),
) -> set[str]:
    """The messages chosen by telemetry (`targets`: theirs, by id) that no page may tie to their account: its user did
    not agree to be seen, or stopped since. That it was chosen would say what its console has. `needs`:
    every use they must agree to (effects.shares)."""
    agreed = [e for e in records.entries(use="view") if set(needs) <= set(e.uses)] if records is not None else []
    seen = {(e.user, e.console, e.homebrew) for e in agreed}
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
