# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The channel `console` of the notices: what the holder of an account chose to read in the Lantern apps of their
consoles too. Only the answers to their game requests go there: what an operator writes is there already.

It is a message of the server (Lantern spec § 5.9) of the level `quiet`: the apps keep it in their list, with no count
and no alert, and never over a game. The bridge writes it by itself, so it is a *note* (`messages.NOTE`): the
operators see it in no conversation, no list and no count, and a person has `messages.NOTES` of them at most.

It is written in the language the account last asked for a game in, on a console or on its page. A game that an age
limit of the account or of one of its consoles hides is not named, as everywhere away from a console that is known.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from lantern.limits import clip, printable
from lantern.messages import plain_rich
from lantern.server import LanternApp
from lantern.server.accounts import User
from lantern.server.messages import Subject as About
from lantern.server.title_requests import StoredRequest

from lantern_bridge.admin.i18n import translator
from lantern_bridge.game_requests import DECLINED, OPEN
from lantern_bridge.messages import NOTE
from lantern_bridge.notices import ACCOUNT, CONSOLE, Line, Reader, Subject, words

SUBJECTS = ("request_answered",)
SCOPE = "messages"
#: Games named in one message; the page of the requests has them all.
NAMED = 10
#: Bytes of a name in a message, and of the words of an operator beside others.
NAME, WORD = 120, 160


@dataclass(frozen=True, slots=True)
class Answer:
    """A request that was answered, as its person may read it."""

    request: StoredRequest
    name: str
    here: bool  # its sheet can be opened

    def title(self, t: Callable[..., str]) -> str:
        said = "{game}: request declined" if self.request.status == DECLINED else "{game}: added"
        return t(said, game=clip(_line(self.name), NAME))

    def why(self, t: Callable[..., str]) -> str:
        """The words of the operator, on one line."""
        reason = self.request.reason if self.request.status == DECLINED else None
        return _line(t(reason) if reason == "Declined on the AeroFoil." else reason or "")


def _line(text: str) -> str:
    return " ".join(printable(text).split())


def _runs(text: str) -> list[dict[str, Any]]:
    return [{"text": text}]


def compose(
    answers: Sequence[Answer], total: int, size: int, *, t: Callable[..., str], many: str, page: bool
) -> dict[str, Any]:
    """What `write_message()` takes. `total`: how many answers there are, those that are not named included; `many`:
    the sentence that counts them; `size`: the most bytes of a text; `page`: whether the person has the page of the
    requests in their app."""
    screen: list[dict[str, Any]] = [{"kind": "open_screen", "screen": "requests"}] if page else []
    if total == 1 and answers:
        one = answers[0]
        if one.request.status == DECLINED:
            text = one.why(t) or t("No reason was given.")
        else:
            text = t("The game you asked for is in the library.")
        head = one.title(t)
        blocks: list[dict[str, Any]] = [
            {"kind": "heading", "runs": _runs(head)},
            {"kind": "paragraph", "runs": _runs(clip(text, size - len(head.encode()) - 2))},
        ]
        asked = one.request
        if one.here:
            screen = [{"kind": "open_title", "platform": asked.platform, "title_id": asked.title_id}]
        # a game that is not in the library has no name for the apps, which would say its identifier
        about = About("title", asked.platform, asked.title_id) if one.here else None
        return _message(blocks, screen) | {"subject": about}
    items: list[str] = []
    room = size - len(many.encode()) - 2 - 6  # the empty line, and "- …" after the last one
    for one in answers[:NAMED]:
        why = clip(one.why(t), WORD)
        text = f"{one.title(t)} · {why}" if why else one.title(t)
        room -= len(text.encode()) + 3
        if room < 0:
            break
        items.append(text)
    if items and len(items) < total:
        items.append("…")
    blocks = [{"kind": "heading", "runs": _runs(many)}]
    if items:
        blocks.append({"kind": "list", "items": [{"runs": _runs(text)} for text in items]})
    return _message(blocks, screen)


def _message(blocks: list[dict[str, Any]], actions: list[dict[str, Any]]) -> dict[str, Any]:
    body = plain_rich(blocks)
    return {"body": body, "rich": blocks, "actions": actions or None}


class ConsoleChannel:
    key = CONSOLE
    label = "In the apps of my consoles"
    stuck = False

    def __init__(
        self,
        lantern: LanternApp,
        *,
        user: Callable[[Reader], User | None],
        reads: Callable[[User], bool],
        game: Callable[[User, StoredRequest], tuple[str, bool] | None],
        lang: Callable[[Reader, User], str],
        counter: Callable[[str], Callable[..., str]],
    ) -> None:
        self.lantern = lantern
        self.user = user  # the account of a reader, if it is still that one
        self.reads = reads  # whether it may read the messages of the server
        self.game = game  # the name of a game it asked for, and whether it can open it; None for one it may not see
        self.lang = lang
        self.counter = counter

    def offers(self, subject: Subject) -> bool:
        """The level `quiet` goes with the rest of what a message holds beyond a text: without it, nothing is written,
        for it would count as a message of the operators."""
        there = self.lantern.messages is not None and self.lantern.message_parts.quiet
        return there and self.lantern.accounts is not None and subject.kind == ACCOUNT and subject.key in SUBJECTS

    def ready(self, who: Reader) -> bool:
        """Whether an app of one of their consoles reads the messages: one paired without that right does not."""
        user, accounts = self.user(who), self.lantern.accounts
        if user is None or accounts is None or not self.reads(user):
            return False
        return any(SCOPE in d.scopes and not d.suspended for d in accounts.devices(user.name))

    def write(self, who: Reader, lines: list[Line], summary: str) -> None:
        user, store = self.user(who), self.lantern.requests
        if user is None or store is None or summary:
            return
        asked = {i for line in lines for i in line.facts.get("games", "").split("\n") if i}
        found: dict[str, StoredRequest] = {}  # the last answer of each game: one asked again waits for another
        for r in sorted(store.requests(user.name), key=lambda r: (r.created, r.id)):
            if r.title_id in asked and r.status != OPEN:
                found[r.title_id] = r
        if not found:  # withdrawn meanwhile
            return
        lang = self.lang(who, user)
        shown = [(r, said) for r in found.values() if (said := self.game(user, r)) is not None]
        answers = [Answer(r, name, here) for r, (name, here) in shown]
        answers.sort(key=lambda a: a.request.updated or a.request.created, reverse=True)
        many = words(who, SUBJECTS[0], {"count": str(len(found))}, self.counter(lang)).body
        message = compose(
            answers,
            len(found),
            self.lantern.message_limits.size,
            t=translator(lang),
            many=many,
            page="requests" in user.scopes,
        )
        self.lantern.write_message(**message, user=user.name, by=NOTE, language=lang, level="quiet")
