# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""E-mail: the messages of the bridge to the people who use it, by Resend or any SMTP server. Off until it is set.

`Mail` lives as long as the bridge; a settings reload only tells it the new settings (`configure`). Whoever has
something to say hands it over and goes on: it is written down sealed (`store.py`), and one thread sends it, one message
at a time and slowly, tries again what a service could not take, never twice what it may have taken, and stops for a
while when the service refuses the bridge itself. A message that could not leave within its time is given up: a link
that no longer serves is not worth sending.

What holds everywhere:

- an account's address is optional, confirmed by its person, and in no log; the lines of this module name a kind of
  message and its id, never who gets it;
- links start with the address of the settings, never with the one of a request;
- asking for a new password is answered before anything is looked up, so neither the answer nor its time tells whether
  an account exists;
- what a person chose to get (`tell_chosen`) leaves after all the rest, within a share of the day (`mail.chosen_a_day`)
  that leaves room for the links in the allowance of the service, and stops with one press on its link;
- an address that takes no mail gets none any more, but the link that confirms it again; one whose reader called a
  message spam gets no chosen message (`Store.stopped`). SMTP servers say so at once, Resend later (`returns.py`);
- an operator may confirm an address of their own, with a code typed where they are signed in, for the notifications
  they choose. No message to them opens anything nor changes a password: who holds the mail service would otherwise
  hold their accounts;
- what goes wrong on the bridge counts in the share of the day too, but leaves first of it, and `ALERTS_KEPT` of the
  share are kept for it as long as an operator has an address.
"""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import queue
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lantern.server.accounts import User

from lantern_bridge.config import MailPlan
from lantern_bridge.mail import ways
from lantern_bridge.mail.mailings import Mailings
from lantern_bridge.mail.returns import Door, Return, signing_key
from lantern_bridge.mail.store import (
    ALERT,
    COMPLAINT,
    EVENTS,
    FAILED,
    FILE,
    MESSAGE,
    NOTICE,
    REFUSED,
    SENT,
    WAITING,
    Code,
    Letter,
    Mailbox,
    MailOff,
    Person,
    Store,
)
from lantern_bridge.mail.texts import KINDS, Translate, moment, write
from lantern_bridge.sealing import Sealer, SealError

if TYPE_CHECKING:
    from lantern_bridge.accounts import BridgeAccounts

log = logging.getLogger("lantern_bridge.mail")

#: Seconds before each new try of a message.
STEPS = (30.0, 120.0, 600.0, 3600.0, 14400.0)
#: How long a message may wait: also how long Resend knows the id of one it took.
LIFE = 24 * 3600.0
#: How long the links serve.
CHECK, RESET = 24 * 3600.0, 30 * 60.0
#: Seconds between two messages: Resend takes ten a second for a whole team, a small server far fewer.
PACE = {"resend": 0.5, "smtp": 1.0}
#: Seconds between two looks at the queue: the command line writes in it too.
LOOK = 15.0
#: Messages an account may cause: new passwords and checks an hour, of any kind a day.
RESETS, CHECKS, DAY = 3, 5, 20
#: Messages a person chose to get each time, a day: what comes on top is in their list on the bridge.
NOTICES = 10
#: The same for the alerts of an operator, which `alerts.py` already keeps few.
ALERTS = 20
#: How long an alert may wait: past it, the page and the devices have said it.
ALERT_LIFE = 6 * 3600.0
#: Of the messages people chose that may leave in a day, those only an alert may use; never more than a quarter.
ALERTS_KEPT = 10
#: How long the code that confirms the address of an operator serves.
TYPED = 30 * 60.0
#: Accounts of one address that get a link when it is given instead of a name.
SHARED = 5

#: What a method raises when nothing could be kept or read: a full disk, a file of a newer bridge, a key that is gone.
FAILS = (sqlite3.Error, MailOff, SealError)


#: Accounts looked at in one step for whom a message to many is no longer: the rest waits for the next step.
_ROW = 200


@dataclass(frozen=True, slots=True)
class Spread:
    """How long messages to many take to leave. `share`: a day at most, 0 without a limit; `today`: those that can
    leave before midnight UTC; `days`: how many it takes, the first included."""

    share: int
    today: int
    days: int


def person_of(user: User | Person) -> Person:
    return user if isinstance(user, Person) else Person(user.name, user.created)


def secret_of(plan: MailPlan) -> str:
    """What the secret of a service is sealed for: written again when the server or the user changes, so that a new
    server is never handed the password of another."""
    return "mail:resend" if plan.way == "resend" else f"mail:smtp:{plan.host}:{plan.user}"


#: What the journal says of an account whose messages stop.
STOPPED = {REFUSED: "its address takes no mail", COMPLAINT: "a message was called spam"}


def _plain(_: str) -> Translate:
    return lambda text, /, **fields: text.format(**fields) if fields else text


class Mail:
    def __init__(
        self,
        state_dir: Path,
        *,
        steps: Sequence[float] = STEPS,
        pace: float | None = None,
        way: Callable[[MailPlan, str, str | None], ways.Way] | None = None,
    ) -> None:
        # httpx says every request at INFO
        for name in ("httpx", "httpcore"):
            logging.getLogger(name).setLevel(logging.WARNING)
        self.store = Store(state_dir / FILE)
        self.sealer = Sealer(state_dir)
        self.mailings = Mailings(self.store, self.sealer)
        #: Whether an account is still to get the message of this id: None when it is not, else the moment from which it
        #: may (its quiet hours). The application gives it; without it, nothing of a message to many leaves.
        self.still: Callable[[Person, str], float | None] | None = None
        self.plan, self.name = MailPlan(), ""
        self.translate: Callable[[str], Translate] = _plain  # the application gives the catalogs
        self.accounts: BridgeAccounts | None = None
        self.told: Callable[[str, str, str], None] | None = None  # the journal: a kind, an account, a detail
        self.door = Door(self)  # where Resend says what became of a message
        self._signing: tuple[bytes | None] | None = None  # the key of its calls, once it was looked for
        self.trouble = ""  # why nothing leaves (a word of `ways.WHY`), until something does
        self.noted: Callable[[str | None], None] = lambda error: None  # told how it goes; set by the runtime
        self._until = 0.0  # when to try again after such a trouble
        self._steps, self._pace, self._make = tuple(steps), pace, way or _way
        self._way: ways.Way | None = None
        self._sending = threading.RLock()  # one message at a time, the test one included
        self._asked: queue.Queue[str] = queue.Queue(maxsize=200)
        self._thread: threading.Thread | None = None
        self._tick, self._stop = threading.Event(), threading.Event()
        self._pruned = 0.0

    # -- the settings ------------------------------------------------------------------------------------------------

    def configure(self, plan: MailPlan, name: str, accounts: BridgeAccounts | None) -> None:
        """The settings, and the accounts, from now on."""
        with self._sending:
            changed = (plan.table(), name) != (self.plan.table(), self.name)
            if plan.way != self.plan.way:
                self._signing = None
            self.plan, self.name, self.accounts = plan, name, accounts
            if changed:
                self._again()
        if accounts is not None and self.store.usable:
            try:
                self.store.keep([person_of(user) for user in accounts.users()])
            except FAILS as error:
                log.error("the addresses of deleted accounts are still kept: %s", type(error).__name__)
        self._tick.set()

    def _again(self) -> None:
        if self._way is not None:
            self._way.close()
        self._way, self.trouble, self._until = None, "", 0.0

    @property
    def on(self) -> bool:
        """Whether the bridge writes to people."""
        return self.plan.enabled and self.store.usable

    def has_secret(self, plan: MailPlan) -> bool:
        return self.store.secret(secret_of(plan)) is not None

    def keep_secret(self, plan: MailPlan, secret: str | None) -> None:
        """Keeps the key or the password of a service, sealed; None forgets it. SealError, MailOff or sqlite3.Error when
        it cannot be."""
        about = secret_of(plan)
        self.store.keep_secret(about, self.sealer.seal(secret, about) if secret else None)
        with self._sending:
            self._again()
        if secret is None:
            self._signing = None
            self.door.again()
        self._tick.set()

    def keep_signing(self, secret: str) -> None:
        """Keeps what Resend signs its calls with, sealed. Raises as `keep_secret`."""
        about = "mail:resend" + EVENTS
        self.store.keep_secret(about, self.sealer.seal(secret, about))
        self._signing = None
        self.door.again()

    @property
    def listens(self) -> bool:
        """Whether a secret is kept for the calls of Resend."""
        return self.store.secret("mail:resend" + EVENTS) is not None

    def signing_key(self) -> bytes | None:
        """The key of Resend's calls; None when the bridge expects none. Looked up once: anybody can call."""
        if not self.on or self.plan.way != "resend":
            return None
        kept = self._signing
        if kept is None:
            about = "mail:resend" + EVENTS
            try:
                sealed = self.store.secret(about)
            except sqlite3.Error:
                return None
            secret = self.sealer.open(sealed, about) if sealed is not None else None
            kept = self._signing = (signing_key(secret) if secret is not None else None,)
        return kept[0]

    def _open(self) -> ways.Way | None:
        """The way out, as it is set; None when its secret is missing."""
        if self._way is None:
            about = secret_of(self.plan)
            sealed = self.store.secret(about)
            secret = self.sealer.open(sealed, about) if sealed is not None else None
            if secret is None and (self.plan.way == "resend" or self.plan.user):
                return None
            self._way = self._make(self.plan, self.plan.name or self.name, secret)
        return self._way

    # -- writing -----------------------------------------------------------------------------------------------------

    def _queue(
        self,
        kind: str,
        person: Person,
        account: str,
        to: str,
        lang: str,
        *,
        code: str = "",
        facts: dict[str, str] | None = None,
        life: float = LIFE,
        **more: Any,
    ) -> bool:
        ident, now = secrets.token_hex(16), time.time()
        content = json.dumps({"to": to, "lang": lang, "account": account, "code": code, "facts": facts or {}, **more})
        done = self.store.add(
            ident, kind, person, self.sealer.seal(content, f"mail:letter:{ident}"), now=now, until=now + life
        )
        if done:
            log.debug("message %s (%s) waits to leave", ident[:8], kind)
        self._tick.set()
        return done

    def _mail(self, letter: Letter) -> ways.Mail | None:
        """A message as it leaves; None when it cannot be read any more."""
        about = f"mail:letter:{letter.id}"
        text = self.sealer.open(letter.content, about) if letter.content is not None else None
        if text is None or letter.kind not in KINDS:
            return None
        said: dict[str, Any] = json.loads(text)
        if (many := said.pop("mailing", None)) is not None:
            written = self.mailings.content(many)
            if written is None:
                return None
            said |= composed(written)
        return self._written(letter.id, letter.kind, **said)

    def _written(
        self,
        ident: str,
        kind: str,
        *,
        to: str,
        lang: str,
        account: str,
        code: str = "",
        facts: dict[str, str],
        **more: Any,
    ) -> ways.Mail:
        return write(
            ident,
            to,
            kind,
            server=self.name,
            site=self.plan.site,
            account=account,
            lang=lang,
            tr=self.translate(lang),
            code=code,
            facts=facts,
            **more,
        )

    def tell_account(self, user: User, kind: str, **facts: str) -> bool:
        """Tells an account something about itself, at the address it confirmed; does nothing without one. Never raises
        and never waits: whether a message was written down."""
        try:
            if not self.on or kind not in KINDS:
                return False
            person = person_of(user)
            box = self.store.mailbox(person)
            if box is None or box.stopped == REFUSED:
                return False
            now = time.time()
            if self.store.made_since(person, now - 86400) >= DAY:
                log.warning("a message (%s) was not written: its account got %d today", kind, DAY)
                return False
            return self._queue(kind, person, user.name, box.address, box.lang, facts={"when": moment(now), **facts})
        except FAILS as error:
            log.error("a message (%s) could not be written: %s", kind, type(error).__name__)
            return False

    def tell_chosen(self, user: User | Person, kind: str, items: Sequence[tuple[str, str]], page: str) -> bool:
        """Sends an account, or an operator, what they chose to get (a kind of `CHOSEN`): see `texts.write`. Never
        raises and never waits: whether a message was written down."""
        try:
            person, now = person_of(user), time.time()
            box = self.store.mailbox(person) if self.on else None
            if box is None or box.stopped:
                return False
            most = {NOTICE: NOTICES, ALERT: ALERTS}.get(kind)
            if most is not None and self.store.made_since(person, now - 86400, kind) >= most:
                log.info("a chosen message (%s) was not written: its person got %d today", kind, most)
                return False
            stop = self.store.stop_code(person)
            life = ALERT_LIFE if kind == ALERT else LIFE
            said: dict[str, Any] = {"items": items, "page": page, "stop": stop}
            return self._queue(kind, person, person.shown, box.address, box.lang, life=life, **said)
        except FAILS as error:
            log.error("a message (%s) could not be written: %s", kind, type(error).__name__)
            return False

    def wake(self) -> None:
        """There is something to send."""
        self._tick.set()

    # -- a message to many ---------------------------------------------------------------------------------------------

    def spread(self, count: int, before: float | None = None) -> Spread:
        """How `count` more messages would leave, after those that wait already. `before`: only those of messages sent
        before that moment."""
        share, now = self.share, time.time()
        if not share:
            return Spread(0, count, 1)
        left = max(share - self.store.chosen_since(now // 86400 * 86400), 0)
        ahead = self.store.chosen_waiting() + self.mailings.waiting(before)
        today = min(max(left - ahead, 0), count)
        return Spread(share, today, 1 + max(ahead + count - left + share - 1, 0) // share)

    def show(self, content: dict[str, Any], account: str, lang: str) -> ways.Mail:
        """A message to many as `account` would get it: for a page, nothing leaves."""
        facts: dict[str, str] = {}
        stop = "0" * 32
        return self._written(
            "0" * 32, MESSAGE, to="", lang=lang, account=account, facts=facts, stop=stop, **composed(content)
        )

    def _feed(self, now: float) -> bool:
        """Makes the letter of the next account a message to many is for. False when nobody's turn has come."""
        if self.still is None:
            return False
        for _ in range(_ROW):
            found = self.mailings.next(now)
            if found is None:
                return False
            ident, who = found
            box, due = self.store.mailbox(who), self.still(who, ident)
            if box is None or box.stopped or due is None:
                self.mailings.leave_out(ident, who)
            elif due > now:
                self.mailings.later(ident, who, due)
            else:
                letter, stop = secrets.token_hex(16), self.store.stop_code(who)
                said = {"to": box.address, "lang": box.lang, "account": who.name, "facts": {}, "stop": stop}
                sealed = self.sealer.seal(json.dumps({**said, "mailing": ident}), f"mail:letter:{letter}")
                if self.mailings.hand_over(ident, who, letter, sealed, now=now, until=now + LIFE):
                    log.debug("message %s (%s) waits to leave", letter[:8], MESSAGE)
                return True
        return True

    def stopped_by(self, code: str) -> User | Person | None:
        """The account, or the operator, whose chosen messages a link stops."""
        person = self.store.stops(code)
        if person is not None and person.operator:
            return person
        user = self.accounts.user(person.name) if person is not None and self.accounts is not None else None
        return user if user is not None and person == person_of(user) else None

    @property
    def share(self) -> int:
        """How many of the messages people chose may leave in a day, but for the alerts; 0 without a limit."""
        most = self.plan.chosen_a_day
        return most - min(ALERTS_KEPT, most // 4) if most and self.store.operators() else most

    def _spent(self, share: int) -> bool:
        return share > 0 and self.store.chosen_since(time.time() // 86400 * 86400) >= share

    @property
    def share_used(self) -> bool:
        """Whether the messages people chose wait for tomorrow (midnight UTC, as Resend counts)."""
        return self._spent(self.share)

    @property
    def alerts_wait(self) -> bool:
        """Whether an alert written now would not leave: e-mail is off or in trouble, or the day is used up."""
        try:
            return not self.on or bool(self.trouble) or self._spent(self.plan.chosen_a_day)
        except sqlite3.Error:
            return True

    def mailbox(self, user: User | Person) -> Mailbox | None:
        """The address an account, or an operator, confirmed."""
        try:
            return self.store.mailbox(person_of(user))
        except sqlite3.Error:
            return None

    # -- the addresses that take no more mail ------------------------------------------------------------------------

    def returned(self, event: str, what: Return) -> bool:
        """Resend tells that a message came back. False when it could not be written down: it is to tell it again."""
        try:
            now = time.time()
            people = self.store.returned(event, what.letter, what.to, why=what.why, stops=what.stops, now=now)
        except FAILS as error:
            log.error("what became of a message could not be kept: %s", type(error).__name__)
            return False
        if people is not None:
            log.info("message %s: %s", what.letter[:8], ways.WHY[what.why])
            self._stopped(people, what.stops)
        return True

    def _stopped(self, people: Sequence[Person], why: str) -> None:
        for person in people:
            log.warning("the messages to an account stop: %s", STOPPED[why])
            if self.told is not None and not person.operator:  # the journal has the names of accounts
                self.told("mail_stopped", person.shown, STOPPED[why])

    def resume(self, user: User) -> bool:
        """An operator lets the messages of an account leave again. Whether they were stopped."""
        return self.store.resume(person_of(user), time.time())

    def lost_check(self, user: User) -> bool:
        """Whether the last link that was to confirm an address for this account did not arrive."""
        person = person_of(user)
        try:
            letter, box = self.store.last(person, "check"), self.store.mailbox(person)
        except sqlite3.Error:
            return False
        if letter is None or letter.state != FAILED or (box is not None and box.since > letter.made):
            return False
        return letter.why in ("refused", "back", "later", "suppressed")

    # -- the address of an account ------------------------------------------------------------------------------------

    def ask_check(self, user: User, address: str, lang: str) -> bool:
        """Sends the link that confirms an address. False when the account asked too often."""
        person, now = person_of(user), time.time()
        if self.store.made_since(person, now - 3600, "check") >= CHECKS:
            return False
        code = secrets.token_hex(20)
        self.store.add_code(code, Code("check", person, address, lang, "", now + CHECK))
        return self._queue("check", person, user.name, address, lang, code=code)

    def confirm(self, code: str) -> User | None:
        """The link was used: the address is the account's from now on, and the one it had is told."""
        found = self.store.use_code(code, "check", time.time())
        user = self._still(found)
        if found is None or user is None:
            return None
        self._tie(user, found)
        return user

    def ask_code(self, person: Person, address: str, lang: str) -> bool:
        """Sends the code an operator types to confirm an address. False when they asked too often."""
        now = time.time()
        if self.store.made_since(person, now - 3600, "code") >= CHECKS:
            return False
        code = f"{secrets.randbelow(10**8):08d}"
        self.store.add_code(_typed(person, code), Code("code", person, address, lang, "", now + TYPED))
        said = {"code": f"{code[:4]} {code[4:]}"}
        return self._queue("code", person, person.shown, address, lang, facts=said, life=TYPED)

    def enter_code(self, person: Person, code: str) -> bool:
        """The code was typed: the address is this operator's from now on. The caller counts the tries."""
        digits = "".join(c for c in code if c.isdecimal())
        found = self.store.use_code(_typed(person, digits), "code", time.time())
        if found is None or found.person != person:
            return False
        self._tie(person, found)
        return True

    def _tie(self, user: User | Person, found: Code) -> None:
        was = self.store.mailbox(found.person)
        self.store.tie(found.person, found.address, found.lang, time.time())
        if was is not None and was.address.lower() != found.address.lower() and was.stopped != REFUSED:
            self._left(found.person, was)

    def _left(self, person: Person, was: Mailbox) -> None:
        more: dict[str, Any] = {"page": "/admin/me"} if person.operator else {}
        self._queue("address", person, person.shown, was.address, was.lang, **more)

    def remove(self, user: User | Person) -> None:
        """Forgets the address of an account or an operator, which is told there: somebody else may have done it."""
        was = self.store.untie(person_of(user))
        if was is not None and self.on and was.stopped != REFUSED:
            self._left(person_of(user), was)

    def farewell(self, user: User) -> None:
        """The account is deleted: all there is of it goes. Its address gets a last word, and is kept no longer than it
        takes to send. Never raises."""
        try:
            box = self.store.mailbox(person_of(user))
            if self.store.usable:
                self.store.forget(user.name)
            if box is not None and self.on and box.stopped != REFUSED:
                self._queue("closed", Person("", ""), user.name, box.address, box.lang)
        except FAILS as error:
            log.error("the address of a deleted account may still be kept: %s", type(error).__name__)

    def _still(self, found: Code | None) -> User | None:
        """The account a code is for, if it is still that one."""
        user = self.accounts.user(found.person.name) if found is not None and self.accounts is not None else None
        return user if user is not None and found is not None and user.created == found.person.created else None

    # -- a new password -----------------------------------------------------------------------------------------------

    def ask_reset(self, said: str) -> None:
        """Somebody gave the name of an account or an address to get a new password. Looks nothing up: the thread does,
        later, so the caller has nothing to tell and nothing to show for it."""
        with contextlib.suppress(queue.Full):
            self._asked.put_nowait(said)
        self._tick.set()

    def _reset(self, said: str) -> None:
        accounts = self.accounts
        if accounts is None or not self.on:
            return
        people = [p for p in self.store.at(said) if not p.operator][:SHARED] if "@" in said else []
        users = [user for p in people if (user := accounts.user(p.name)) is not None and user.created == p.created]
        named = accounts.user(said)
        if named is not None and all(user.name != named.name for user in users):
            users.append(named)
        for user in users:
            person = person_of(user)
            box, now = self.store.mailbox(person), time.time()
            if box is None or box.stopped == REFUSED or not accounts.people.access(user).password:
                continue  # who signs in elsewhere has no password here
            if accounts.people.roles_of(user):
                continue  # a mailbox never opens the administration: who manages the roles sets that password
            if self.store.made_since(person, now - 3600, "reset") >= RESETS:
                log.info("a new password was asked for too often: no message")
                continue
            code = secrets.token_hex(20)
            what = Code("reset", person, box.address, box.lang, accounts.people.stamp(user), now + RESET)
            self.store.add_code(code, what)
            self._queue("reset", person, user.name, box.address, box.lang, code=code, life=RESET)

    def reset_opens(self, code: str) -> User | None:
        """The account a link still gives a new password to. Uses nothing up."""
        return self._reset_for(self.store.code(code, "reset", time.time()))

    def use_reset(self, code: str) -> User | None:
        """The same, once."""
        return self._reset_for(self.store.use_code(code, "reset", time.time()))

    def _reset_for(self, found: Code | None) -> User | None:
        user = self._still(found)
        if user is None or found is None or self.accounts is None or self.accounts.people.roles_of(user):
            return None  # a link asked before a role came serves no more
        return user if secrets.compare_digest(self.accounts.people.stamp(user), found.stamp) else None

    # -- the first access ---------------------------------------------------------------------------------------------

    def send_first(self, user: User, address: str, lang: str, code: str, days: int) -> bool:
        """Sends the link of a first access; using it also confirms the address."""
        person, life = person_of(user), days * 86400.0
        self.store.add_code(code, Code("first", person, address, lang, "", time.time() + life))
        return self._queue("first", person, user.name, address, lang, code=code, facts={"days": str(days)})

    def first_used(self, user: User, code: str) -> None:
        """A first-access link served: if it came by e-mail, its address is the account's. Never raises."""
        try:
            found = self.store.use_code(code, "first", time.time())
            if found is not None and found.person == person_of(user):
                self._tie(user, found)
        except FAILS as error:
            log.error("the address of a first access could not be kept: %s", type(error).__name__)

    def send_invitation(self, address: str, lang: str, *, code: str, shown: str, until: float, server: str) -> bool:
        """Sends the code that pairs a console. `code`: what its link asks for, `shown`: the code to type. The address
        is not kept."""
        facts = {"server_address": server, "code": shown, "until": moment(until)}
        life = max(min(LIFE, until - time.time()), 1.0)
        return self._queue("console", Person("", ""), "", address, lang, code=code, facts=facts, life=life)

    # -- signing in ---------------------------------------------------------------------------------------------------

    def signed_in(self, user: User, browser: str | None, agent: str) -> str | None:
        """An account signed in from this browser (what its cookie holds): tells the account when it is a new one.
        The new value of the cookie, or None to leave it. Never raises."""
        try:
            if not self.on or self.store.mailbox(person_of(user)) is None:
                return None
            token = browser if browser and len(browser) <= 64 else secrets.token_urlsafe(24)
            if self.store.seen(person_of(user), token, time.time()) is False:
                self.tell_account(user, "signin", browser=agent)
            return token
        except FAILS as error:
            log.error("a browser could not be remembered: %s", type(error).__name__)
            return None

    # -- the pages ----------------------------------------------------------------------------------------------------

    def test(self, to: str, lang: str) -> ways.Answer:
        """Sends the test message now, whatever waits, and says what became of it. Waits for the network."""
        ident = secrets.token_hex(16)
        with self._sending:
            way = self._open()
            if way is None:
                return ways.Answer(ways.STOP, "secret")
            answer = way.send(self._written(ident, "test", to=to, lang=lang, account="", facts={}))
            if answer.what == ways.SENT:
                self.trouble, self._until = "", 0.0
                self.noted(None)
            with contextlib.suppress(*FAILS):
                state = SENT if answer.what == ways.SENT else FAILED
                self.store.note(ident, "test", state, way=self.plan.way, why=answer.why, now=time.time())
        self._tick.set()
        return answer

    def document(self, user: User) -> dict[str, Any] | None:
        """What is kept of an account, for the copy its person takes; None when there is nothing."""
        person = person_of(user)
        box, letters, browsers = (
            self.store.mailbox(person),
            self.store.recent(1000, person),
            self.store.browsers(person),
        )
        if box is None and not letters and not browsers:
            return None
        return {
            "address": box.address if box is not None else None,
            "language": box.lang if box is not None else None,
            "confirmed": moment(box.since) if box is not None else None,
            **({"stopped": box.stopped, "stopped_since": moment(box.stopped_at)} if box and box.stopped else {}),
            "messages": [
                *({"kind": one.kind, "made": moment(one.made), "state": one.state} for one in letters),
                *({"kind": MESSAGE, "made": moment(at), "state": WAITING} for at in self.mailings.of(person)),
            ],
            "known_browsers": [{"last_signed_in": moment(at)} for at in browsers],
        }

    # -- the thread ---------------------------------------------------------------------------------------------------

    def start(self) -> None:
        """Starts once; the reloads that follow change nothing."""
        if self._thread is not None or self._stop.is_set() or not self.store.usable:
            return
        self._thread = threading.Thread(target=self._run, name="lantern-bridge-mail", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        self._tick.set()
        if self._thread is not None:
            self._thread.join(timeout=2 * ways.TIMEOUT)
            self._thread = None
        with self._sending:
            self._again()
        self.store.close()

    def _run(self) -> None:
        with contextlib.suppress(*FAILS):
            self._resume()
        while not self._stop.is_set():
            self._tick.clear()
            try:
                wait = self.turn()
            except FAILS as error:  # a full disk, a key that cannot be read: nothing is lost, try later
                log.error("the messages cannot be sent for now: %s", type(error).__name__)
                wait = 30.0
            except Exception:
                log.exception("the messages cannot be sent for now")
                wait = 30.0
            self._tick.wait(wait)

    def _resume(self) -> None:
        """Those the bridge was sending when it stopped: Resend knows their id and does not send them twice; nobody can
        tell for the others."""
        for letter in self.store.interrupted():
            if letter.way == "resend":
                self.store.later(letter, time.time(), "network", counts=False)
            else:
                self.store.over(letter, FAILED, "unsure", time.time())

    def turn(self) -> float:
        """One step of the thread: looks up who asked for a password, sends one message at most, and says how long to
        wait."""
        now = time.time()
        with contextlib.suppress(queue.Empty):
            while True:
                self._reset(self._asked.get_nowait())
        if now - self._pruned > 3600:
            self._pruned = now
            self.store.prune(now)
        if late := self.store.expire(now):
            log.warning("%d messages were given up: they could not leave in time", late)
        if not self.on:
            return LOOK
        with self._sending:
            if self._until > now:
                return min(LOOK, self._until - now)
            spent = self.share_used
            letter = self.store.next(now, chosen=not spent, alerts=not self._spent(self.plan.chosen_a_day))
            if letter is not None and letter.next_at <= now:
                self._send(letter)
            else:
                wait = min(LOOK, letter.next_at - now) if letter is not None else LOOK
                letter = None
        if letter is None:  # nothing else is due: the turn of the messages to many
            return 0.0 if not spent and self._feed(now) else wait
        pace = PACE[self.plan.way] if self._pace is None else self._pace
        self._stop.wait(pace)
        return 0.0

    def _send(self, letter: Letter) -> None:
        way = self._open()
        if way is None:
            self._settle(letter, ways.Answer(ways.STOP, "secret", ways.HOLD))
            return
        mail = self._mail(letter)
        if mail is None and letter.kind == MESSAGE and self.mailings.withdrawn(letter.id):
            return
        if mail is None:
            self.store.over(letter, FAILED, "sealed", time.time())
            return
        if self.store.leaving(letter, self.plan.way, time.time()):
            answer = way.send(mail)
            self._settle(letter, answer)
            if letter.kind == MESSAGE and answer.what != ways.SENT:
                self.mailings.withdrawn(letter.id)  # stopped meanwhile: it does not try again
            if answer.gone:
                self._stopped(self.store.refused(letter, mail.to, time.time()), REFUSED)

    def _settle(self, letter: Letter, answer: ways.Answer) -> None:
        now, what = time.time(), f"message {letter.id[:8]} ({letter.kind})"
        if answer.what == ways.SENT:
            self.store.over(letter, SENT, "", now)
            self.trouble = ""
            self.noted(None)
            log.debug("%s left", what)
        elif answer.what == ways.STOP:
            self.store.later(letter, now, answer.why, counts=False)
            self._until = now + (answer.after or ways.HOLD)
            if answer.why != "rate":
                self.trouble = answer.why
                self.noted(ways.WHY[answer.why])
                log.error("the messages wait: %s", ways.WHY[answer.why])
        elif answer.what == ways.AGAIN:
            if letter.attempts >= len(self._steps):
                self.store.over(letter, FAILED, "tries", now)
                log.warning("%s was given up: every try failed", what)
            else:
                wait = max(self._steps[letter.attempts], answer.after or 0.0)
                self.store.later(letter, now + wait, answer.why, counts=True)
                log.info("%s goes again in %.0f s: %s", what, wait, ways.WHY[answer.why])
            if letter.attempts:
                self.trouble = answer.why
                self.noted(ways.WHY[answer.why])
        else:
            self.store.over(letter, FAILED, answer.why, now)
            log.warning("%s was given up: %s", what, ways.WHY[answer.why])


def _typed(person: Person, code: str) -> str:
    """A code short enough to be typed says whose it is: another's opens nothing here."""
    return f"{person.name} {person.created}:{code}"


def composed(content: dict[str, Any]) -> dict[str, Any]:
    """What `texts.write` takes of the content of a mailing, which holds its picture as text."""
    return {**content, "picture": base64.b64decode(content.get("picture", ""))}


def _way(plan: MailPlan, name: str, secret: str | None) -> ways.Way:
    return ways.Resend(plan, name, secret or "") if plan.way == "resend" else ways.Smtp(plan, name, secret)
