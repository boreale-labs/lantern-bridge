# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The channel `mail` of the notices: what the holder of an account chose to get at the address they confirmed, each
time or in a summary.

A mailbox is no locked screen: the message names the games, but for those an age limit hides. It never holds the text
of a message of the server, which is read on its page: one the operators also send by e-mail comes with its text from
group_mail.py, in the place of the word that says it is there. What concerns the security of an account is no choice
and does
not come from here: `Mail.tell_account` always sends it.
"""

from __future__ import annotations

from collections.abc import Callable

from lantern.server.accounts import User

from lantern_bridge.mail import Mail
from lantern_bridge.mail.store import DAY, NOTICE, WEEK
from lantern_bridge.notices import ACCOUNT, HOME, MAIL, Line, Reader, Subject, words

#: What may go there.
SUBJECTS = ("message", "request_answered", "games")
#: Games named under one sentence.
NAMED = 12


class MailChannel:
    key = MAIL
    label = "By e-mail"

    def __init__(
        self,
        mail: Mail,
        *,
        user: Callable[[Reader], User | None],
        game: Callable[[User, str], str | None],
        counter: Callable[[str], Callable[..., str]],
    ) -> None:
        self.mail = mail
        self.user = user  # the account of a reader, if it is still that one
        self.game = game  # the name of a game this account may see
        self.counter = counter  # the texts, in the language of the address (`i18n.counter`)

    def offers(self, subject: Subject) -> bool:
        return self.mail.on and subject.kind == ACCOUNT and subject.key in SUBJECTS

    def ready(self, who: Reader) -> bool:
        user = self.user(who) if self.mail.on and who.kind == ACCOUNT else None
        return user is not None and self.mail.mailbox(user) is not None

    def write(self, who: Reader, lines: list[Line], summary: str) -> None:
        user = self.user(who)
        box = self.mail.mailbox(user) if user is not None else None
        if user is None or box is None:
            return
        count, items, page = self.counter(box.lang), [], HOME[ACCOUNT]
        for key in SUBJECTS:
            mine = [x for x in lines if x.subject == key]
            many = sum(x.count for x in mine)
            if not summary:  # those whose text goes by e-mail are not told of twice (group_mail.py)
                many -= sum(len(ids.split("\n")) for x in mine if (ids := x.facts.get("mailed")))
            if many <= 0:
                continue
            said = words(who, key, {"count": str(many)}, count)
            games = dict.fromkeys(i for x in mine for i in x.facts.get("games", "").split("\n") if i)
            names = [name for i in games if (name := self.game(user, i))]
            more = ["…"] if len(names) > NAMED else []
            items.append((said.body, ", ".join(names[:NAMED] + more)))
            page = said.page
        if items:
            kind = {"day": DAY, "week": WEEK}.get(summary, NOTICE)
            self.mail.tell_chosen(user, kind, items, page if len(items) == 1 else HOME[ACCOUNT])
