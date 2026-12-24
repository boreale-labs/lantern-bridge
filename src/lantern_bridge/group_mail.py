# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A message of the operators to many, by e-mail too: to whom, and until when (mail/mailings.py sends it).

An e-mail with its text goes to the accounts that receive the message and chose to get the messages of the server at
once by e-mail (notices.py): it takes the place of the one that only says there is a message. Who chose the summary has
it counted there, as ever, and the others find it on their console and on their page. An operator is told how many that
is, never who.

An account is asked about again when its turn comes, which may be days later: its choice, its address, its rights, its
quiet hours, and whether the message is still there for it to read.
"""

from __future__ import annotations

import base64
import contextlib
import logging
import sqlite3
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from lantern.server import LanternApp
from lantern.server.accounts import User
from lantern.server.messages import StoredMessage

from lantern_bridge.accounts import BridgeAccounts
from lantern_bridge.mail import FAILS, Mail, Spread, person_of
from lantern_bridge.mail.mailings import Mailing
from lantern_bridge.mail.store import Person
from lantern_bridge.mail.ways import Mail as Letter
from lantern_bridge.notices import ACCOUNT, DIGEST, MAIL, NoticeStore, Reader
from lantern_bridge.sendings import mark_of

log = logging.getLogger("lantern_bridge.mail")

SUBJECT = "message"
#: The longest title of an e-mail: past it, a mailbox shows a part of it anyway.
_TITLE = 120


@dataclass(frozen=True, slots=True)
class Audience:
    """Of the accounts a message is for (`everyone`): those that get it by `mail`, those told in their `summary`, and
    those that chose e-mail and whose address takes none any more (`refused`)."""

    everyone: int
    mail: tuple[Person, ...]
    summary: int
    refused: int

    @property
    def count(self) -> int:
        return len(self.mail)


def content_of(draft: Mapping[str, Any], image: bytes | None) -> dict[str, Any]:
    """What the e-mail holds of a message (what `composer.compose` gave): its title is the heading it starts with."""
    blocks = [dict(b) for b in draft.get("rich") or ()]
    heading = ""
    if blocks and blocks[0]["kind"] == "heading":
        heading = " ".join("".join(run["text"] for run in blocks.pop(0)["runs"]).split())
        heading = heading if len(heading) <= _TITLE else heading[: _TITLE - 1].rstrip() + "…"
    elif not blocks:
        parts = [part.strip() for part in str(draft.get("body", "")).split("\n\n")]
        blocks = [{"kind": "paragraph", "runs": [{"text": part}]} for part in parts if part]
    return {
        "heading": heading,
        "blocks": blocks,
        "signed": draft.get("author") or "",
        "picture": base64.b64encode(image).decode() if image else "",
    }


class GroupMail:
    """One for each server that is built, as `notice_events.Events`, which makes it."""

    def __init__(
        self,
        mail: Mail,
        notices: NoticeStore,
        *,
        lantern: LanternApp,
        accounts: BridgeAccounts,
        may: Callable[[User], bool],
    ) -> None:
        self.mail, self.notices, self.lantern, self.accounts = mail, notices, lantern, accounts
        self.may = may  # whether an account may read the messages of the server on its pages

    @property
    def on(self) -> bool:
        return self.mail.on and self.notices.usable

    # -- before it leaves --------------------------------------------------------------------------------------

    def audience(self, names: Collection[str] | None = None) -> Audience:
        """Who would get it now; `names`: the accounts it is for, None for everyone. One look at each file, whatever
        the number of accounts."""
        at_once, summary = (
            {(who.name, who.created) for who in self.notices.readers(ACCOUNT, SUBJECT, channel)}
            for channel in (MAIL, DIGEST)
        )
        boxes = self.mail.store.mailboxes()
        users = [u for u in self.accounts.users() if (names is None or u.name in names) and self.may(u)]
        chose = [person_of(u) for u in users if (u.name, u.created) in at_once]
        told = sum(boxes.get(person_of(u)) == "" for u in users if (u.name, u.created) in summary)
        mail = tuple(who for who in chose if boxes.get(who) == "")
        return Audience(len(users), mail, told, sum(bool(boxes.get(who)) for who in chose))

    def spread(self, count: int, before: float | None = None) -> Spread:
        return self.mail.spread(count, before)

    def show(self, draft: Mapping[str, Any], image: bytes | None, account: str, lang: str) -> Letter:
        return self.mail.show(content_of(draft, image), account, lang)

    # -- as it leaves --------------------------------------------------------------------------------------------

    def open(self, ident: str, draft: Mapping[str, Any], image: bytes | None, *, goes_on: bool = False) -> bool:
        """Before a message is written: its e-mails are to follow. Never raises: without them the message still goes."""
        try:
            if self.on:
                self.mail.mailings.open(ident, content_of(draft, image), goes_on=goes_on, now=time.time())
                return True
        except FAILS as error:
            log.error("a message to many cannot go by e-mail: %s", type(error).__name__)
        return False

    def drop(self, ident: str) -> None:
        """It was not written."""
        with contextlib.suppress(*FAILS):
            self.mail.mailings.drop(ident)

    def address(self, ident: str, names: Iterable[str] | None = None) -> int:
        """It was written to these accounts, None for everyone: those that chose so get its e-mail. How many more that
        is; none for a message that does not go by e-mail. Never raises, and the same again adds nobody twice."""
        try:
            if ident not in self.mail.mailings.live():
                return 0
            found = self.audience(None if names is None else set(names))
            added = self.mail.mailings.address(ident, found.mail, time.time())
        except FAILS as error:
            log.error("a message to many cannot go by e-mail: %s", type(error).__name__)
            return 0
        self.mail.wake()
        return added

    def covers(self, message: StoredMessage) -> bool:
        """Whether the text of a message goes by e-mail, so that nobody is also told by e-mail that it is there."""
        with contextlib.suppress(sqlite3.Error):
            return any(_is(message, ident) for ident in self.mail.mailings.live())
        return False

    # -- an account's turn -----------------------------------------------------------------------------------------

    def still(self, who: Person, ident: str) -> float | None:
        """`Mail.still`."""
        user, reader = self.accounts.user(who.name), Reader(ACCOUNT, who.name, who.created)
        if user is None or user.created != who.created or not self.may(user):
            return None
        if (SUBJECT, MAIL) not in self.notices.choices(reader):
            return None
        if not any(_is(m, ident) for m in self.lantern.messages_of(who.name)):
            return None
        return self.notices.quiet(reader).until(time.time()) or 0.0

    # -- after -------------------------------------------------------------------------------------------------------

    def progress(self, idents: Collection[str]) -> dict[str, Mailing]:
        return self.mail.mailings.every([*idents]) if idents else {}

    def running(self) -> list[Mailing]:
        """Those somebody still waits for, the last one first."""
        return [one for one in self.mail.mailings.every(self.mail.mailings.live()).values() if one.waiting]

    def days(self, one: Mailing) -> int:
        """How many days it takes to end, today included: what was sent before it goes first."""
        return self.spread(one.waiting, one.made).days

    def stop(self, ident: str) -> Mailing | None:
        """Nobody else gets its e-mail; how far it was. None when it was over."""
        done = self.mail.mailings.stop(ident, time.time())
        return self.mail.mailings.every([ident]).get(ident) if done else None

    def settle(self, going_on: Collection[str]) -> None:
        with contextlib.suppress(*FAILS):
            self.mail.mailings.settle(going_on, time.time())


def _is(message: StoredMessage, ident: str) -> bool:
    """Whether a message is the one of this sending, or one of those it wrote."""
    if message.sender != "server":
        return False
    return message.client_id == ident or (
        message.user is not None and message.client_id == mark_of(ident, message.user)
    )
