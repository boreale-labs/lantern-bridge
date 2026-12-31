# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The channel `mail` of the notices: what the holder of an account, or an operator, chose to get at the address they
confirmed, each time or in a summary.

A mailbox is no locked screen: the message names the games, but for those an age limit hides. It never holds the text
of a message of the server, which is read on its page: one the operators also send by e-mail comes with its text from
group_mail.py, in the place of the word that says it is there. What concerns the security of an account is no choice
and does not come from here: `Mail.tell_account` always sends it.

An operator is told what goes wrong (alerts.py) with the words of the feed of what needs attention: the id of a source,
never a path, an address nor the words of an error. Of the rest, a message says that it happened, and names nobody.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING

from lantern.server.accounts import User

from lantern_bridge import wish_releases
from lantern_bridge.follows import named
from lantern_bridge.mail import Mail
from lantern_bridge.mail.store import ALERT, DAY, NOTICE, WEEK, Mailbox, Person, operator_person
from lantern_bridge.mail.texts import moment
from lantern_bridge.notices import (
    ACCOUNT,
    BACK,
    HOME,
    MAIL,
    OPERATOR,
    Line,
    Reader,
    Subject,
    passed,
    span,
    told_text,
    words,
)
from lantern_bridge.notices import SUBJECTS as ALL

if TYPE_CHECKING:
    from lantern_bridge.alerts import Alerts, Told

#: What an account may have there; an operator, all that they may be told of.
SUBJECTS = ("message", "request_answered", "child_asked", "sent_game", "followed", "wish_out", "games", "maintenance")
#: Games named under one sentence.
NAMED = 12


def person_of_operator(who: Reader) -> Person:
    """How the e-mail knows an operator."""
    return operator_person(who.name, who.created)


class MailChannel:
    key = MAIL
    label = "By e-mail"

    def __init__(
        self,
        mail: Mail,
        *,
        user: Callable[[Reader], User | None],
        game: Callable[[User, str], str | None],
        wished: Callable[[User, str, str], str | None],
        counter: Callable[[str], Callable[..., str]],
    ) -> None:
        self.mail = mail
        self.user = user  # the account of a reader, if it is still that one
        self.game = game  # the name of a game this account may see
        self.wished = wished  # and of a wished one, which the library may not have
        self.counter = counter  # the texts, in the language of the address (`i18n.counter`)
        self.alerts: Alerts | None = None  # what goes wrong, in words; the application gives it

    def offers(self, subject: Subject) -> bool:
        return self.mail.on and (subject.kind == OPERATOR or subject.key in SUBJECTS)

    @property
    def stuck(self) -> bool:
        return self.mail.alerts_wait

    def address(self, who: Reader) -> Mailbox | None:
        """The address an operator confirmed."""
        return self.mail.mailbox(person_of_operator(who))

    def ready(self, who: Reader) -> bool:
        if who.kind == OPERATOR:
            box = self.address(who) if self.mail.on else None
            return box is not None and not box.stopped
        user = self.user(who) if self.mail.on and who.kind == ACCOUNT else None
        return user is not None and self.mail.mailbox(user) is not None

    def write(self, who: Reader, lines: list[Line], summary: str) -> None:
        if who.kind == OPERATOR:
            self._tell_operator(who, lines, summary)
            return
        user = self.user(who)
        box = self.mail.mailbox(user) if user is not None else None
        if user is None or box is None:
            return
        count, items, page = self.counter(box.lang), [], HOME[ACCOUNT]
        for key in SUBJECTS:
            mine = [x for x in lines if x.subject == key]
            if key == "maintenance":
                for line in mine:
                    if summary and (line.facts.get("what") == BACK or passed(line.facts)):
                        continue  # by then it is no news
                    said = words(who, key, line.facts, count)
                    items.append((said.body, _under(line, box.lang)))
                    page = said.page
                continue
            if key == "wish_out":
                out = [row for line in mine for row in wish_releases.lines(line.facts)]
                named_out = [(n, day, url) for i, day, url, name in out if (n := self.wished(user, i, name))]
                if named_out:
                    said = words(who, key, {"count": str(len(named_out))}, count)
                    for name, day, url in named_out[:NAMED]:
                        items.append((said.body, " · ".join(part for part in (name, day, url) if part)))
                    page = said.page
                continue
            many = sum(x.count for x in mine)
            if not summary:  # those whose text goes by e-mail are not told of twice (group_mail.py)
                many -= sum(len(ids.split("\n")) for x in mine if (ids := x.facts.get("mailed")))
            if many <= 0:
                continue
            said = words(who, key, {"count": str(many)}, count)
            facts = {k: "\n".join(x.facts[k] for x in mine if x.facts.get(k)) for k in ("games", "came")}
            names = named(facts, partial(self.game, user), self.mail.translate(box.lang))
            more = ["…"] if len(names) > NAMED else []
            items.append((said.body, ", ".join(names[:NAMED] + more)))
            page = said.page
        if items:
            kind = {"day": DAY, "week": WEEK}.get(summary, NOTICE)
            self.mail.tell_chosen(user, kind, items, page if len(items) == 1 else HOME[ACCOUNT])

    def _tell_operator(self, who: Reader, lines: list[Line], summary: str) -> None:
        box = self.address(who)
        if box is None:
            return
        count, tr = self.counter(box.lang), self.mail.translate(box.lang)
        told: dict[tuple[str, float], Told] = {}
        rest, page = [], HOME[OPERATOR]
        for subject in ALL:
            mine = [x for x in lines if subject.kind == OPERATOR and x.subject == subject.key]
            if not mine:
                continue
            if subject.alert and self.alerts is not None:
                for line in mine:
                    told |= {(one.key, one.began): one for one in self.alerts.said(who, line.facts, tr)}
                page = subject.page
            elif subject.key == "maintenance":  # of one that is over by the time of a summary, nothing is to be done
                for line in mine if not summary else ():
                    said = words(who, subject.key, line.facts, count)
                    rest.append((said.body, said.span))
                    page = said.page
            else:
                said = words(who, subject.key, {**mine[0].facts, "count": str(sum(x.count for x in mine))}, count)
                rest.append((said.body, ""))
                page = said.page
        if summary and (told or rest) and self.alerts is not None:  # and what they were told of before, if it lasts
            told |= {(one.key, one.began): one for one in self.alerts.going(who, tr)}
        # that the e-mails do not leave would arrive once they do
        wrong = [one for one in told.values() if one.ended is not None or one.key != "mail"]
        wrong.sort(key=lambda one: (one.ended is not None, -one.began))
        items = [(one.text, _when(one, tr)) for one in wrong] + rest
        if items:
            kind = {"day": DAY, "week": WEEK}.get(summary, ALERT if wrong else NOTICE)
            self.mail.tell_chosen(person_of_operator(who), kind, items, page if len(items) == 1 else HOME[OPERATOR])


def _under(line: Line, lang: str) -> str:
    """When a maintenance is, and the words of the operator."""
    return " · ".join(part for part in (span(line.facts), told_text(line.facts, lang)) if part)


def _when(one: Told, tr: Callable[..., str]) -> str:
    if one.ended is not None:
        return tr("From {began} to {ended}", began=moment(one.began), ended=moment(one.ended))
    return tr("Since {when}", when=moment(one.began))
