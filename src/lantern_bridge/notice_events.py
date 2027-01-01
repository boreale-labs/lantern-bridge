# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Where the notices come from: what happens on the bridge, given to `notices.py` under the subject people chose.

`wire()` is called for each server that is built: a settings reload changes who listens, not what people chose. The
facts of a notice name a console, a source or an account, or hold the ids of games (one per line). The names of games
are read when a list is shown, so that an account's age limit holds there as everywhere.
"""

from __future__ import annotations

import ipaddress
import logging
import sqlite3
import time
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from itertools import islice

from lantern.server import LanternApp
from lantern.server.accounts import Device, User
from lantern.server.events import NewEvent
from lantern.server.messages import StoredMessage
from lantern.server.pairing import Pending
from lantern.server.title_requests import StoredRequest

from lantern_bridge import wish_releases
from lantern_bridge.account.errors import PeopleSchemaError
from lantern_bridge.accounts import BridgeAccounts
from lantern_bridge.admin.auth import Office, Session
from lantern_bridge.admin.i18n import counter, pick
from lantern_bridge.admin.permissions import may
from lantern_bridge.alerts import ALERTS, TROUBLE, Alerts
from lantern_bridge.console_notes import ConsoleChannel
from lantern_bridge.feeds.store import WATCH
from lantern_bridge.follows import BASE, GAME, SERIES, Shelf, came, part_of
from lantern_bridge.game_requests import OPEN
from lantern_bridge.group_mail import GroupMail
from lantern_bridge.history import Event
from lantern_bridge.hook_events import Item
from lantern_bridge.mail import Mail
from lantern_bridge.mail import person_of as mail_person
from lantern_bridge.mail.store import Person
from lantern_bridge.maintenance_notices import Herald
from lantern_bridge.notice_mail import MailChannel
from lantern_bridge.notices import ACCOUNT, DIGEST, MAIL, OPERATOR, Digest, Notices, Reader, subject, zone
from lantern_bridge.problems import Problem
from lantern_bridge.push import Push
from lantern_bridge.runtime import Runtime
from lantern_bridge.sight import Limit
from lantern_bridge.wish_list import Wish, wishes

log = logging.getLogger("lantern_bridge.notices")

#: The lines of the journal the operators may be told of, each under the subject of its name. What goes wrong is not
#: one of them: alerts.py follows it from its beginning to its end.
JOURNAL = (
    "signin_blocked",
    "requested",
    "message",
    "message_answered",
    "message_missed",
    "converted",
    "update",
    "homebrew_version",
    "homebrew_waiting",
)
#: Those whose line is about a game; the others name a source or an account.
_GAMES = ("converted",)
MAX_GAMES = 200  # named in one notice
#: The lines of the arrival folder: many files may come together, so they are told in one go (`Events.arrivals`).
_ARRIVALS = ("inbox_filed", "inbox_aside")
#: Seconds without another file, over the wait of a copy, after which what was filed or set aside is told; after
#: `ARRIVING` at the latest.
ARRIVED = 60.0
ARRIVING = 600.0
#: The platforms of a wish whose releases Atlas dates.
_CONSOLES = ("switch", "switch-2")
#: Seconds after which what came is told although files still wait to be read: since the last thing that came (a file
#: that cannot be read waits for ever), and since the first.
SETTLED = 600.0
HELD = 6 * 3600.0
#: Seconds between two looks at the wished games that may have come out.
WISHES_EVERY = 600.0


def reader_of(user: User) -> Reader:
    return Reader(ACCOUNT, user.name, user.created)


def network(address: str) -> str:
    """The part of an address that stays the same for a browser: a phone changes the rest of it every day."""
    try:
        found = ipaddress.ip_address(address.partition("%")[0])
    except ValueError:
        return ""
    if isinstance(found, ipaddress.IPv6Address) and found.ipv4_mapped is not None:
        found = found.ipv4_mapped
    if found.is_private or found.is_loopback:
        return "home"
    return str(ipaddress.ip_network((found, 16 if found.version == 4 else 32), strict=False))


class Events:
    """What tells the notices, for one server."""

    def __init__(
        self,
        notices: Notices,
        push: Push,
        mail: Mail,
        *,
        runtime: Runtime,
        lantern: LanternApp,
        accounts: BridgeAccounts,
        operators: Office,
    ) -> None:
        self.notices, self.push, self.runtime = notices, push, runtime
        self.lantern, self.accounts, self.operators = lantern, accounts, operators
        self.mail = mail
        self.letters = MailChannel(mail, user=self.account, game=self.game, wished=self.wished_name, counter=counter)
        self.consoles = ConsoleChannel(
            lantern, user=self.account, reads=self.reads, game=self.asked_for, lang=self.tongue, counter=counter
        )
        self.group = GroupMail(mail, notices.store, lantern=lantern, accounts=accounts, may=self.reads)
        self.alerts = self.letters.alerts = Alerts(runtime.problems, notices, self.sees)
        self.shelf = Shelf(runtime)
        if runtime.maintenance is not None:
            maintenance = runtime.maintenance
            self.alerts.opened = lambda: maintenance.opened
        self._swept = self._wished_at = 0.0
        #: Files filed or set aside and not told yet, by kind: (title id, why), with when the first and last came.
        self._arrivals: dict[str, list[tuple[str, str]]] = {}
        self._first_arrival = self._last_arrival = 0.0

    # -- who ------------------------------------------------------------------------------------------------------

    def operator(self, session: Session) -> Reader:
        """The person of a session of the administration. A name given from outside is not the operator of that name."""
        if session.source != "local":
            return Reader(OPERATOR, session.name, session.source)
        return Reader(OPERATOR, session.name, session.user.created if session.user is not None else "")

    def operator_of(self, user: User) -> Reader:
        """An account of the bridge as the administration tells it things: what it chose there is its own."""
        return Reader(OPERATOR, user.name, user.created)

    def role(self, who: Reader) -> str | None:
        if who.created in ("proxy", "oidc"):
            return self.operators.roles.resolve(self.notices.store.vouched(who.name, who.created, time.time()))
        if (locked := self.operators.people.locked) is not None:
            raise PeopleSchemaError(locked)
        user = self.accounts.user(who.name)
        if user is None or user.created != who.created or user.frozen:
            return None
        return self.operators.people.standing(user)

    def may(self, who: Reader, key: str | None) -> bool:
        """Whether they may know of it now: a right taken back silences it at once. None: whether they are there."""
        if who.kind == OPERATOR:
            try:
                role = self.role(who)
            except PeopleSchemaError:  # the accounts cannot be read: nobody is told, and nothing is erased
                return key is None
            found = subject(OPERATOR, key) if key is not None else None
            return role is not None and (key is None or (found is not None and may(role, "GET", found.page)))
        user = self.accounts.user(who.name)
        if user is None or user.created != who.created:
            return False
        if key is None:
            return True
        if key == "message":
            return self.reads(user)
        if not self.runtime.config.account_pages.enabled or user.frozen:
            return False
        if key == "request_answered":
            return self.runtime.asks is not None and "requests" in user.scopes
        if key == "child_asked":
            asks = self.runtime.asks is not None and self.runtime.family_on
            return asks and bool(self.runtime.family.children(user))
        if key == "sent_game":
            return self.lantern.pickups_on and self.accounts.pickups is not None and "pickups" in user.scopes
        if key == "wish_out":
            there = self.runtime.wishes_on and self.accounts.sync is not None and self.runtime.atlas is not None
            return there and "sync.write" in user.scopes
        if key == "followed" and not self.runtime.wishes_on:
            return False
        return key not in ("games", "followed") or (self.runtime.games_on and "library" in user.scopes)

    def sees(self, who: Reader, problem: Problem) -> bool:
        """Whether an operator may know of a problem, as the home page and their feed tell it."""
        try:
            return not problem.seen.private or may(self.role(who), "GET", problem.seen.page)
        except PeopleSchemaError:
            return False

    def reads(self, user: User) -> bool:
        """Whether an account may read the messages of the server on its pages."""
        there = self.runtime.config.account_pages.enabled and self.runtime.messages is not None
        return there and not user.frozen and "messages" in user.scopes

    def account(self, who: Reader) -> User | None:
        """The account of a reader; None once it is gone, or another one of its name."""
        user = self.accounts.user(who.name) if who.kind == ACCOUNT else None
        return user if user is not None and user.created == who.created else None

    def limit(self, user: User) -> Limit:
        """What stays out of the notices of an account. They are read away from the consoles, on a screen that is not
        known: the strictest age limit among the account and its consoles holds."""
        return self.accounts.limit(user, strictest=True)

    def game(self, user: User, title_id: str) -> str | None:
        """The name of a game a notice may give an account."""
        return None if self.limit(user).hides(title_id) else self.runtime.game_name(title_id)

    def wished_name(self, user: User, title_id: str, name: str) -> str | None:
        """The name of a wished game that came out: the library may not have it, so `name` is Atlas's."""
        if self.limit(user).hides(title_id):
            return None
        return self.runtime.game_name(title_id) or name

    def asked_for(self, user: User, request: StoredRequest) -> tuple[str, bool] | None:
        """The name of a game an account asked for, and whether its apps can open its sheet; None for a game an age
        limit hides."""
        ident = request.title_id
        if request.platform != "switch":
            return request.name or ident, False
        if self.limit(user).hides(ident):
            return None
        here = "library" in user.scopes and self.runtime.projection.title(ident) is not None
        return self.runtime.game_name(ident) or request.name or ident, here

    def tongue(self, who: Reader, user: User) -> str:
        """The language to write to an account in: the one it last asked for a game in, else that of its address or of
        the browser that takes its notifications."""
        if (known := self.notices.store.tongue(who)) is not None:
            return known
        if (box := self.mail.mailbox(user)) is not None:
            return box.lang
        return next((d.lang for d in self.push.store.of(who)), "en")

    def stop_mail(self, user: User | Person) -> None:
        """No e-mail this account, or this operator, chose leaves any more, those that wait included."""
        who = Reader(OPERATOR, user.shown, user.created) if isinstance(user, Person) else reader_of(user)
        self.notices.store.mute(who, (MAIL, DIGEST))
        self.mail.store.drop_chosen(mail_person(user))

    def begin_mail(self, who: Reader) -> None:
        """An operator confirmed an address, and chose nothing for it yet: what is wrong and urgent comes at once, the
        rest of what is wrong in a summary each day. Their page shows it, and changes it."""
        choices = self.notices.choices(who)
        if any(on for (_, where), on in choices.items() if where in (MAIL, DIGEST)):
            return
        for key in ALERTS:
            where = DIGEST if key == TROUBLE else MAIL
            if (key, where) in choices:
                self.notices.set(who, key, where, True)
        self.notices.store.set_digest(who, Digest("day"), time.time())
        self.notices.wake()

    # -- what happens ---------------------------------------------------------------------------------------------

    def on_line(self, event: Event) -> None:
        """A line of the journal."""
        if event.kind in _ARRIVALS:
            now = time.monotonic()
            if not self._arrivals:
                self._first_arrival = now
            self._last_arrival = now
            self._arrivals.setdefault(event.kind, []).append((event.subject, event.detail))
            return
        if event.kind not in JOURNAL:
            return
        name = event.subject or (event.detail if event.kind == "update" else "")
        if event.kind in ("homebrew_version", "homebrew_waiting"):  # its name rather than its id, and the version
            names = (h.name for h in self.lantern.library.homebrew(()) if h.id == event.subject)
            name = f"{next(names, event.subject)} {event.detail}".strip()
        facts = {"games" if event.kind in _GAMES else "name": name} if name else {}
        key = event.detail if event.kind == "update" else f"{event.ts}:{event.subject}"
        self.notices.tell(event.kind, facts, key=key)

    def arrivals(self) -> None:
        """What the arrival folder filed and set aside, one notice for each of the two however many files: once no
        other file came for a while (those copied together are ready a little apart), or after `ARRIVING`."""
        if not self._arrivals:
            return
        inbox, now = self.runtime.config.inbox, time.monotonic()
        quiet = (inbox.wait if inbox is not None else 0) + ARRIVED
        if now - self._last_arrival < quiet and now - self._first_arrival < ARRIVING:
            return
        arrived, self._arrivals = self._arrivals, {}
        for kind, files in arrived.items():
            games = dict.fromkeys(title for title, _ in files if title)
            why = dict.fromkeys(reason for _, reason in files if reason)
            facts = {"games": "\n".join(islice(games, MAX_GAMES)), "why": "\n".join(why)}
            self.notices.tell(kind, {k: v for k, v in facts.items() if v}, key=f"{time.time()}", count=len(files))

    def asked(self, name: str, wish: str | None) -> None:
        """An account asked for a game, on a console or on its page; `wish`: the languages it asked in. The first time,
        it is to be told of the answer."""
        user, asks = self.accounts.user(name), self.runtime.asks
        if user is None or asks is None or not self.notices.usable:
            return
        try:
            if wish:
                self.notices.store.set_tongue(reader_of(user), pick(None, wish))
            mine = asks.requests(name)
            if len(mine) == 1:
                self.notices.welcome(reader_of(user), "request_answered")
        except sqlite3.Error as error:
            log.warning("what an account wants to be told of could not be kept: %s", type(error).__name__)
            return
        self._tell_family(user, mine)

    def _tell_family(self, child: User, requests: Sequence[StoredRequest]) -> None:
        """The game a child just asked for, to those who look after its account."""
        care = self.runtime.family.care(child) if self.runtime.family_on else None
        waiting = sorted((r for r in requests if r.status == OPEN), key=lambda r: r.created)
        if care is None or not waiting:
            return
        new = waiting[-1]
        facts = {"name": child.name, "games": new.title_id}
        self.notices.tell_each(
            "child_asked", [(Reader(ACCOUNT, *who), facts, f"{new.id}:{new.created}", 1) for who in care.parents]
        )

    def looks_after(self, parent: User) -> None:
        """Somebody was named to look after an account: they are to be told of the games it asks for, the first time."""
        if self.notices.usable:
            try:
                self.notices.welcome(reader_of(parent), "child_asked")
            except sqlite3.Error as error:
                log.warning("what an account wants to be told of could not be kept: %s", type(error).__name__)

    def answered(self, requests: Sequence[StoredRequest]) -> None:
        users = {name: self.accounts.user(name) for name in {r.user for r in requests}}
        self.notices.tell_each(
            "request_answered",
            [
                (reader_of(user), {"games": r.title_id}, f"{r.id}:{r.status}:{r.updated}", 1)
                for r in requests
                if (user := users[r.user]) is not None
            ],
        )

    def moved(self, events: Sequence[NewEvent]) -> None:
        """What became of the games people sent to their consoles, once nothing more comes of them."""
        users = {name: self.accounts.user(name) for name in {e.user for e in events if e.user is not None}}
        self.notices.tell_each(
            "sent_game",
            [
                (reader_of(user), {"games": e.title_id or ""}, f"{e.data['id']}:{e.data['state']}", 1)
                for e in events
                if e.user is not None and (user := users[e.user]) is not None
            ],
        )

    def sent(self, message: StoredMessage) -> None:
        """The operators sent a message: told to whoever sees it, but for one sent quietly."""
        if message.level == "quiet" and self.lantern.message_parts.quiet:
            return
        facts = {"mailed": message.id} if self.group.covers(message) else {}
        for who in self.notices.store.readers(ACCOUNT, "message"):
            if message.user in (None, who.name) and any(m.id == message.id for m in self.lantern.messages_of(who.name)):
                self.notices.tell("message", facts, to=who, key=message.id)

    def paired(self, device: Device) -> None:
        user = self.accounts.user(device.user)
        if user is not None:
            self.notices.tell(
                "security", {"what": "device", "name": device.device}, to=reader_of(user), key=f"device:{device.id}"
            )

    def way_in(self, who: Reader, what: str) -> None:
        """The second factor or a passkey of a person changed, by their hand or another's (`notices.WAY_IN`)."""
        self.notices.tell("security", {"what": what}, to=who, key=f"{what}:{time.time()}")

    def signed_in(self, session: Session) -> None:
        """An operator opened a session. What a provider says of them is kept: they are told of nothing without it."""
        who = self.operator(session)
        if session.source != "local" and self.notices.usable:
            try:
                self.notices.store.vouch(session.name, session.source, session.role, time.time())
            except sqlite3.Error as error:
                log.warning("the role of an operator could not be kept: %s", type(error).__name__)
        self.notices.signed_in(who, session.agent, network(session.address))

    def games(self) -> None:
        """What came to the library, in one notice for each person: the new games to who wants them all, and what came
        for the games and the series they follow. A big arrival takes many passes: it is told once nothing more waits
        to be read, or once nothing came for `SETTLED`; after `HELD` at the latest."""
        store, now = self.notices.store, time.time()
        arrived, self.runtime.came = self.runtime.came, {}
        if not self.notices.usable:
            return
        try:
            if new := [part for app_id, first in arrived.items() if (part := part_of(app_id, first)) is not None]:
                store.keep_came(new, now)
            parts, began, last = store.came()
            if not parts or (self.runtime.index.pending(1) and now - last < SETTLED and now - began < HELD):
                return
            here = {title: mine for title, mine in parts.items() if self.runtime.projection.title(title) is not None}
            self._tell_came(here, f"came:{began}:{last}")
            store.came_told()
        except sqlite3.Error as error:
            log.error("what came to the library could not be told: %s", type(error).__name__)

    def _tell_came(self, parts: Mapping[str, Collection[str]], key: str) -> None:
        store = self.notices.store
        everything, waiting = (set(store.readers(ACCOUNT, s)) if parts else set() for s in ("games", "followed"))
        if not self.runtime.wishes_on:  # what is followed stays kept, and tells nothing
            waiting = set()
        followed = store.followers() if waiting else {}
        fresh = [title for title, mine in parts.items() if BASE in mine]
        same = {title: self.shelf.same(title) for title in parts}
        atlas = self.runtime.atlas
        series = {title: {i for i, _ in atlas.series(title)} for title in fresh} if atlas is not None else {}
        shown: dict[str, dict[str, Collection[str]]] = {}  # a limit -> what it lets through: many accounts share one
        news: list[tuple[Reader, Mapping[str, str], str, int]] = []
        found: list[tuple[Reader, Mapping[str, str], str, int]] = []
        for who in everything | waiting:
            if (user := self.account(who)) is None:
                continue
            hiding = self.limit(user)
            if (limit := hiding.key) not in shown:
                seen = {i: [p for p in mine if hiding.shows_part(i, p)] for i, mine in parts.items()}
                shown[limit] = {title: mine for title, mine in seen.items() if mine and not hiding.hides(title)}
            mine: dict[str, Collection[str]] = {}
            if who in waiting:
                asked = followed.get(who, [])
                games = {self.shelf.same(i) for what, i in asked if what == GAME}
                kinds = {i for what, i in asked if what == SERIES}
                wished = self._wished(user) if fresh else set()
                for title, came_there in shown[limit].items():
                    if same[title] in games:
                        mine[title] = came_there
                    elif BASE in came_there and (same[title] in wished or series.get(title, set()) & kinds):
                        mine[title] = (BASE,)
            if mine:
                some = dict(islice(mine.items(), MAX_GAMES))
                found.append((who, {"games": "\n".join(some), "came": came(some)}, key, len(mine)))
            if who in everything:
                # a game is told once: under what they follow, if that goes wherever the new games go
                on = store.choices(who)
                twice = {c for s, c in on if s == "games"} <= {c for s, c in on if s == "followed"}
                new = [i for i, there in shown[limit].items() if BASE in there and not (twice and i in mine)]
                if new:
                    news.append((who, {"games": "\n".join(new[:MAX_GAMES])}, key, len(new)))
        self.notices.tell_each("games", news)
        self.notices.tell_each("followed", found)

    def _wished(self, user: User) -> set[str]:
        """The games of this console an account wishes for."""
        try:
            listed = wishes(self.accounts.sync, user.name) if self.accounts.sync is not None else []
        except sqlite3.Error:
            return set()
        return {self.shelf.same(w.title_id) for w in listed if w.platform == "switch"}

    def releases(self) -> None:
        """The wished games that came out, told once to each account. A game that is out when it is first seen wished
        is never told of, so that the first look sends nothing about the past."""
        sync, atlas = self.accounts.sync, self.runtime.atlas
        if not self.notices.usable or not self.runtime.wishes_on or sync is None or atlas is None:
            return
        try:
            for user in self.accounts.users():
                self._releases(user, wishes(sync, user.name))
        except sqlite3.Error as error:
            log.error("the releases of the wished games could not be told: %s", type(error).__name__)

    def _releases(self, user: User, wished: Sequence[Wish]) -> None:
        store, who, atlas = self.notices.store, reader_of(user), self.runtime.atlas
        kept = store.awaited(who)
        ids = {w.title_id.upper(): w for w in wished if w.platform in _CONSOLES}
        if atlas is None or not (ids or kept):
            return
        now = time.time()
        today = datetime.fromtimestamp(now, zone(store.quiet(who).zone)).date().isoformat()
        rows: dict[str, tuple[str, bool]] = {}
        out: list[tuple[Reader, Mapping[str, str], str, int]] = []
        home: list[Item] = []  # the same releases, for the webhooks of an account that agreed
        # the row of no game says that this account was offered the subject: once, at its first wish
        if ids and "" not in kept and self.may(who, "wish_out"):
            self.notices.welcome(who, "wish_out")
            rows[""] = (today, True)
        lang = self.tongue(who, user) if ids else ""
        for title_id, wish in ids.items():
            raw = atlas.dates(title_id)
            found = wish_releases.release(raw, lang)
            day = found.day if found is not None else None
            if title_id not in kept:
                rows[title_id] = (today, day is not None and day <= today)
                continue
            since, told = kept[title_id]
            if told or found is None or day is None or day > today:
                continue
            if day < since:  # it was out before anybody here wished for it
                rows[title_id] = (since, True)
            elif not self.limit(user).hides(title_id):  # an age not known yet: told once it is, if it may be
                name = str(raw["name"]) if raw else wish.name or title_id
                facts = {"out": wish_releases.line(title_id, day, found.url, name)}
                out.append((who, facts, title_id, 1))
                shown = self.runtime.game_name(title_id) or name
                home.append({"account": user.name, "title_id": title_id, "name": shown, "day": day, "url": found.url})
                rows[title_id] = (since, True)
        self.notices.tell_each("wish_out", out)
        store.await_releases(who, rows, [title for title in kept if title and title not in ids])
        # after the rows are kept, so that a release is never sent twice
        if home and self.runtime.webhooks is not None and store.at_home(who) and self.may(who, "wish_out"):
            self.runtime.webhooks.tell("wish.released", *home)

    def offers_home(self, who: Reader) -> bool:
        """Whether their page asks if a release may go to the home automation: only when something would hear it."""
        hooks = self.runtime.webhooks
        return who.kind == ACCOUNT and hooks is not None and hooks.wanted("wish.released") and self.may(who, "wish_out")

    def tidy(self) -> None:
        """At each pass: what no line of the journal says, and what is left of people who are gone."""
        self.games()
        now = time.time()
        if now - self._wished_at >= WISHES_EVERY:
            self._wished_at = now
            self.releases()
        if now - self._swept < 3600:
            return
        self._swept = now
        self.notices.tidy()
        self.sweep()

    def sweep(self) -> None:
        """What is left of who no longer runs the bridge goes: their devices, their address and their feed. At once
        when a role or an account goes (people.py), and every hour for the rest."""
        for who in self.push.store.everyone():
            if not self.may(who, None):
                self.push.store.forget(who)
        for person in self.mail.store.operators():
            if not self.may(Reader(OPERATOR, person.shown, person.created), None):
                self.mail.store.forget(person.name)
        for feed in self.accounts.feeds.everyone() if self.accounts.feeds.locked is None else ():
            if feed.kind == WATCH and not self.may(Reader(OPERATOR, feed.account, feed.account_created), None):
                self.accounts.feeds.remove(feed.id)


def wire(events: Events) -> None:
    """Puts a server's events in the place of those of the one before."""
    notices, runtime, accounts = events.notices, events.runtime, events.accounts
    notices.may = events.may
    notices.register(events.push)
    notices.register(events.letters)
    notices.register(events.consoles)
    events.push.name = runtime.config.name
    runtime.notices, runtime.group_mail = notices, events.group
    events.mail.still = events.group.still
    runtime.history.listeners.append(events.on_line)
    runtime.tidy.append(events.tidy)
    runtime.inbox_said = events.arrivals
    runtime.desk_left = events.sweep
    accounts.paired = events.paired
    events.operators.opened = events.signed_in
    if runtime.maintenance is not None and runtime.webhooks is not None:
        herald = Herald(runtime.maintenance, notices, account=accounts.user, hook=runtime.webhooks.tell)
        runtime.maintenance.herald = herald.turn
    if runtime.messages is not None:
        runtime.messages.sent = events.sent
    if (desk := events.lantern.desk) is not None:
        before = desk.announce

        def waiting(entry: Pending) -> None:
            if before is not None:
                before(entry)
            notices.tell("pairing", {"name": entry.device}, key=entry.id)

        desk.announce = waiting
