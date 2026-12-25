# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""How a message of the administrators leaves, from the pages or when its time comes (outbox.py).

It is read from its form at that very moment, against what the bridge offers then: a game may have left the library, a
person may have been deleted, consoles may have changed since it was written. "Everyone" is who has an account then, and
filters choose anew. When something no longer holds, the message stays and says why.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Collection, Mapping
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from lantern.server import LanternApp
from lantern.server.accounts import utc
from lantern.server.http import ProblemError
from lantern.server.messages import StoredMessage

from lantern_bridge import composer, effects, reminders, targeting
from lantern_bridge.messages import BridgeMessages, refusal
from lantern_bridge.outbox import Item, OutboxError
from lantern_bridge.sendings import MOST, SPANS, Sending, mark_of
from lantern_bridge.telemetry import Shelf

if TYPE_CHECKING:
    from lantern_bridge.downloads import Downloads
    from lantern_bridge.runtime import Runtime

NOBODY = "No console matched its filters any more."
_MANY = "Too many messages go on already: stop one first."


@dataclasses.dataclass(frozen=True, slots=True)
class Delivery:
    lantern: LanternApp
    runtime: Runtime
    store: BridgeMessages
    downloads: Callable[[], Downloads | None]

    def shelf(self) -> composer.Shelf:
        """What a message's button may open."""
        return composer.Shelf(self.lantern, self.runtime.projection, self.runtime.browser.catalog)

    def compose(self, fields: Mapping[str, str]) -> dict[str, Any]:
        """The message of a form; ComposeError when it is not right."""
        draft = composer.compose(fields, self.lantern.message_parts, self.shelf())
        try:
            targeting.check(self.lantern, "0" * 16, draft["body"])
        except ProblemError as error:
            raise composer.ComposeError(refusal(error), "body") from error
        return draft

    def chosen(self, aim: targeting.Aim, now: datetime) -> targeting.Pick:
        """The consoles these filters choose now."""
        records = self.lantern.telemetry
        if records is None or targeting.USE not in records.settings.uses:
            raise composer.ComposeError("Messages to chosen consoles are off.")
        said = targeting.sendings(
            self.lantern.every_message(),
            self.store.targets(),
            self.store.sendings.of(self.lantern.every_message()),
        )
        held = reminders.echoes(self.store, said, self.store.targets(), reminders.about(aim.rule))
        return targeting.pick(
            records,
            targeting.readers(self.lantern.accounts),
            aim,
            now,
            shelf=Shelf.of(self.runtime.projection),
            downloads=self.downloads(),
            echoes=held,
        )

    def goes_on(self, aim: targeting.Aim, fields: Mapping[str, str], ident: str) -> None:
        """ComposeError when a message cannot go on to the consoles that come later."""
        if fields.get("follow", "") not in map(str, SPANS):
            raise composer.ComposeError("Choose a duration from the list.", "follow")
        if not targeting.may_go_on(aim.rule) or not self.store.sendings.usable:
            raise composer.ComposeError("This message cannot go on to those that come later.")
        going = self.store.sendings.going_on()
        if len(going) >= MOST and all(one.id != ident for one in going):
            raise composer.ComposeError(_MANY)

    # -- by e-mail too (group_mail.py) -----------------------------------------------------

    def _mailed(self, item: Item, draft: Mapping[str, Any]) -> bool:
        """Before a message to many is written: whether its e-mails follow."""
        group = self.runtime.group_mail
        if group is None or item.to == "one" or not item.fields.get("mail"):
            return False
        image = draft.get("image")
        data = self.store.image_data(image) if image else None
        return group.open(item.id, draft, data, goes_on=bool(item.fields.get("go_on")))

    def _address(self, item: Item, names: Collection[str] | None = None) -> str:
        """Once it is written, whom it goes to by e-mail; what the journal adds."""
        group = self.runtime.group_mail
        if group is None or not group.on or item.to == "one" or not item.fields.get("mail"):
            return ""
        return f", by e-mail: {group.address(item.id, names)}"

    # -- when it leaves --------------------------------------------------------------------

    def written(self, item: Item) -> bool:
        """Whether somebody received it already."""
        if item.to != "consoles":
            return self.store.find("server", "", item.id) is not None
        users = self.lantern.accounts.users() if self.lantern.accounts is not None else []
        return any(self.store.find("server", "", mark_of(item.id, user.name)) is not None for user in users)

    def __call__(self, item: Item, since: float) -> str:
        """Writes it, and what the journal says of it. The same message again changes nothing for who received it."""
        fields = dict(item.fields)
        start = datetime.fromtimestamp(int(since), UTC)
        if item.to != "consoles" and self.written(item):  # a cut came before it was noted
            return "" if item.to == "one" else "to everyone" + self._address(item)
        mailed = False
        try:
            if (image := self.store.outbox.image(item.id)) is not None:  # the messages' store erases what none shows
                fields["image"] = self.lantern.keep_message_image(image)
            draft = self.compose(fields)
            draft["expires"] = targeting.until(fields.get("days", ""), start)
            mailed = self._mailed(item, draft)
            if item.to == "consoles":
                return self._consoles(item, fields, draft, start)
            user = fields.get("user", "") if item.to == "one" else None
            accounts = self.lantern.accounts
            if user is not None and (accounts is None or accounts.user(user) is None):
                raise OutboxError("The person it was for no longer has an account.")
            self.lantern.write_message(**draft, user=user, everyone=user is None, client_id=item.id)
        except (composer.ComposeError, ProblemError, OutboxError) as error:
            if mailed and self.runtime.group_mail is not None:
                self.runtime.group_mail.drop(item.id)
            if isinstance(error, OutboxError):
                raise
            raise OutboxError(refusal(error) if isinstance(error, ProblemError) else str(error)) from error
        return "" if user is not None else "to everyone" + self._address(item)

    def _consoles(self, item: Item, fields: dict[str, str], draft: dict[str, Any], start: datetime) -> str:
        aim, go_on = targeting.read_aim(fields, start.date()), bool(fields.get("go_on"))
        if aim.odd or aim.rule is None:
            raise composer.ComposeError("Its filters cannot be read any more.")
        found = self.chosen(aim, start)
        if item.approved is not None:  # sent at once: to those the page showed, and to no other
            keep = [u for u in found.chosen if mark_of(item.id, u.sheet.user) in item.approved]
            found = dataclasses.replace(found, chosen=keep)
        last = None
        if go_on:
            self.goes_on(aim, fields, item.id)
            last = utc(start + timedelta(days=int(fields["follow"])))
        elif not found.chosen and not self.written(item):
            raise OutboxError(NOBODY)
        body = dict(draft)
        body.pop("expires")
        one = Sending(item.id, utc(start), aim.rule, aim.age, last, None, item.owner, fields.get("days", ""), body)
        sent = self._send(one, found, draft)
        said = f"to consoles chosen by telemetry, accounts: {len(sent)}"
        mailed = self._address(item, {m.user for m in sent if m.user})
        said += f", then to those that come later, until {last[:10]}" if last is not None else ""
        return said + mailed

    def _send(self, one: Sending, found: targeting.Pick, draft: dict[str, Any]) -> list[StoredMessage]:
        """Writes to the consoles found, and keeps what the sending needs later (sendings.py)."""
        sendings, goes_on, image = self.store.sendings, one.until is not None, one.draft.get("image")
        with sendings.lock:
            before = next((s for s in sendings.every() if s.id == one.id), None)
            if before is not None and goes_on and dict(before.draft) != dict(one.draft):
                raise OutboxError("This form was another sending's.")
            kept = before is not None
            if not kept and (goes_on or effects.measurable(one.rule)):
                sendings.keep(one, self.store.image_data(image) if image and goes_on else None)
            try:
                said = dict(draft)
                sent = self.lantern.write_to_consoles(said.pop("body"), found.entries, client_id=one.id, **said)
            except ProblemError:
                if not kept and not sendings.marks(one.id):
                    sendings.drop(one.id)
                raise
            sendings.wrote(one.id, [m.client_id for m in sent])
        return sent
