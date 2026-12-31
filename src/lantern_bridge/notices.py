# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the bridge tells people: which subjects each one chose, where they go, and what was told.

A person (`Reader`) is the holder of an account or an operator. For each subject they choose where it goes: a list on
the bridge (`APP`), and the channels that registered (push, e-mail...). Everything is off until they turn it on. What
goes to a channel is also in the list, so that a notification that was swiped away can still be read.

`tell()` writes a line down and returns: a thread sends it. What happens again within `GATHER` seconds is one line
with a count, what falls in a person's quiet hours waits for their end, and several subjects that then leave together
are one notification.

A channel gets a `Notice` with little in it. What a locked screen may show is `words()`: a sentence that names nobody
and no game; the names are only in the list.

E-mail is chosen subject by subject, at once (`MAIL`) or in a summary (`DIGEST`): one message a day or a week, at the
hour the person gave, with what they have not seen in the list. Such a channel is a `Writer`: it gets the lines
themselves, for a mailbox is no locked screen.

What goes wrong on the bridge (``alerts.py``) is told when it begins and when it is over, under a subject that has the
words for both. Its lines hold the ids of the problems, not their words: whoever shows one says how they stand now.

`notices.sqlite3` (0600, `schema` 1 as `user_version`, sealed in the copies) holds the choices, quiet hours, when the
summaries leave, the lines of the last `KEEP_DAYS` days, what each person follows (``follows.py``), the wished games
whose release is waited for (``wish_releases.py``), who agreed to have their releases sent to the home automation
(``wish.released``, off until they say so), the language they
last asked for a game in (``console_notes.py``), whose consoles a maintenance stopped (``maintenance_notices.py``), and
what came to the library and is not told yet. A file of a newer schema is left alone and nobody is told anything.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol, runtime_checkable
from zoneinfo import ZoneInfo

from lantern.server.about import in_language, language_of

from lantern_bridge.follows import Follow

log = logging.getLogger("lantern_bridge.notices")

FILE = "notices.sqlite3"
SCHEMA = 1
KEEP_DAYS = 30
MAX_LINES = 200  # kept for one person
GATHER = 60.0
GATHER_URGENT = 5.0
#: Seconds a browser that did not come back is still known, and an operator a provider vouched for still told.
KNOWN = 90 * 86400.0
VOUCHED = 30 * 86400.0
_TIDY = 3600.0
#: Summaries written in one go: everybody's may be due at the same minute.
DIGESTS = 200

ACCOUNT, OPERATOR = "account", "operator"
#: The list on the bridge, which is no channel: it is always there.
APP = "app"
#: E-mail, one message each time or in the summary. Both go through the channel of the first key.
MAIL, DIGEST = "mail", "digest"
#: The Lantern apps of a person's consoles (console_notes.py).
CONSOLE = "console"
#: What a channel is given when several subjects leave together.
SEVERAL = "several"


@dataclass(frozen=True, slots=True)
class Reader:
    """Who is told. `created` tells an account from another one made later under the same name; for an operator a
    provider vouches for, it is where they come from (`proxy`, `oidc`)."""

    kind: str
    name: str
    created: str


@dataclass(frozen=True, slots=True)
class Subject:
    key: str
    kind: str  # ACCOUNT or OPERATOR
    label: str  # as the page of the choices names it
    one: str  # as a notification says it, once
    many: str  # and several times
    page: str  # where it leads
    urgent: bool = False
    first: bool = False  # chosen for whoever turns their first device on, who sees it and can change it
    channels: tuple[str, ...] | None = None  # the only ones that may carry it; None: all of them, and the list
    over_one: str = ""  # of what goes wrong, once it is over; such a subject is an alert
    over_many: str = ""
    alone: bool = False  # it says when: it is never counted with others in one notification

    @property
    def alert(self) -> bool:
        return bool(self.over_one)


SUBJECTS: tuple[Subject, ...] = (
    Subject(
        "message",
        ACCOUNT,
        "Messages from this server",
        "You have a message.",
        "You have {count} messages.",
        "/account/messages",
        first=True,
    ),
    Subject(
        "request_answered",
        ACCOUNT,
        "Answers to your game requests",
        "A game request was answered.",
        "{count} game requests were answered.",
        "/account/requests",
        first=True,
    ),
    Subject(
        "child_asked",
        ACCOUNT,
        "Games asked for by those you look after",
        "Somebody you look after asked for a game.",
        "{count} games were asked for by those you look after.",
        "/account/family",
        first=True,
    ),
    Subject(
        "sent_game",
        ACCOUNT,
        "What becomes of the games you send to your consoles",
        "There is news of a game you sent to a console.",
        "There is news of the games you sent to your consoles.",
        "/account/sent",
        first=True,
    ),
    Subject(
        "games",
        ACCOUNT,
        "New games in the library",
        "A new game is in the library.",
        "{count} new games are in the library.",
        "/account/notifications",
    ),
    Subject(
        "followed",
        ACCOUNT,
        "What you follow, and wished games that arrive",
        "There is something new for a game you follow.",
        "There is something new for {count} games you follow.",
        "/account/notifications",
        first=True,
    ),
    Subject(
        "wish_out",
        ACCOUNT,
        "A wished game is out",
        "A game you wished for is out.",
        "{count} games you wished for are out.",
        "/account/wishes",
        first=True,
    ),
    Subject(
        "maintenance",
        ACCOUNT,
        "A maintenance of this server",
        "The server will be in maintenance.",
        "The server will be in maintenance.",
        "/account/notifications",
        first=True,
        alone=True,
    ),
    Subject(
        "security",
        ACCOUNT,
        "A new device or browser on your account, or a change to how you sign in",
        "Something new uses your account.",
        "{count} new things use your account.",
        "/account/notifications",
        urgent=True,
        first=True,
    ),
    Subject(
        "source_down",
        OPERATOR,
        "A source stops answering",
        "A source does not answer.",
        "{count} sources do not answer.",
        "/admin",
        urgent=True,
        first=True,
        over_one="The trouble with a source is over.",
        over_many="The trouble with {count} sources is over.",
    ),
    Subject(
        "disk_full",
        OPERATOR,
        "The disk is nearly full",
        "The disk is nearly full.",
        "The disk is nearly full.",
        "/admin",
        urgent=True,
        first=True,
        over_one="The disk has room again.",
        over_many="The disk has room again.",
    ),
    Subject(
        "backup_failed",
        OPERATOR,
        "The backups fail",
        "The backups fail.",
        "The backups fail.",
        "/admin",
        urgent=True,
        first=True,
        over_one="The trouble with the backups is over.",
        over_many="The trouble with the backups is over.",
    ),
    Subject(
        "index_corrupt",
        OPERATOR,
        "The index is damaged",
        "The index is damaged.",
        "The index is damaged.",
        "/admin",
        urgent=True,
        first=True,
        over_one="The trouble with the index is over.",
        over_many="The trouble with the index is over.",
    ),
    Subject(
        "trouble",
        OPERATOR,
        "Anything else that needs attention",
        "Something on the bridge needs attention.",
        "{count} things on the bridge need attention.",
        "/admin",
        first=True,
        over_one="A problem of the bridge is over.",
        over_many="{count} problems of the bridge are over.",
    ),
    Subject(
        "maintenance",
        OPERATOR,
        "A maintenance that is about to end",
        "The maintenance ends by itself soon.",
        "The maintenance ends by itself soon.",
        "/admin/maintenance",
        urgent=True,
        first=True,
        alone=True,
    ),
    Subject(
        "signin_blocked",
        OPERATOR,
        "Sign-ins blocked after too many wrong passwords",
        "Sign-ins were blocked.",
        "Sign-ins were blocked {count} times.",
        "/admin/activity",
        urgent=True,
    ),
    Subject(
        "security",
        OPERATOR,
        "A new browser that opens the administration, or a change to how you sign in",
        "Something new uses your account.",
        "{count} new things use your account.",
        "/admin/notifications",
        urgent=True,
        first=True,
    ),
    Subject(
        "pairing",
        OPERATOR,
        "A device waits to pair",
        "A device is waiting to pair.",
        "{count} devices are waiting to pair.",
        "/admin/pairings",
        urgent=True,
    ),
    Subject(
        "requested",
        OPERATOR,
        "Game requests",
        "Somebody asked for a game.",
        "{count} games were asked for.",
        "/admin/requests",
        first=True,
    ),
    Subject(
        "message",
        OPERATOR,
        "Messages from people",
        "A person wrote to you.",
        "People wrote to you {count} times.",
        "/admin/messages",
        first=True,
    ),
    Subject(
        "message_answered",
        OPERATOR,
        "Answers to your messages",
        "A message was answered.",
        "{count} messages were answered.",
        "/admin/messages/sent",
    ),
    Subject(
        "message_missed",
        OPERATOR,
        "A planned message that did not leave",
        "A message did not leave.",
        "{count} messages did not leave.",
        "/admin/messages/outbox",
        first=True,
    ),
    Subject(
        "converted",
        OPERATOR,
        "Conversions that end",
        "A conversion ended.",
        "{count} conversions ended.",
        "/admin/tasks",
    ),
    Subject(
        "inbox_filed",
        OPERATOR,
        "Arrivals that are filed",
        "A file was filed in the library.",
        "{count} files were filed in the library.",
        "/admin/library",
    ),
    Subject(
        "inbox_aside",
        OPERATOR,
        "Arrivals that are set aside",
        "A file of the arrival folder was set aside.",
        "{count} files of the arrival folder were set aside.",
        "/admin/library/cleanup",
        first=True,
    ),
    Subject(
        "homebrew_version",
        OPERATOR,
        "New versions of the homebrew",
        "A new version of a homebrew is here.",
        "New versions of {count} homebrew are here.",
        "/admin/homebrew",
        first=True,
    ),
    Subject(
        "homebrew_waiting",
        OPERATOR,
        "Homebrew to approve",
        "A new version of a homebrew waits for your approval.",
        "New versions of {count} homebrew wait for your approval.",
        "/admin/homebrew",
        first=True,
    ),
    Subject(
        "update",
        OPERATOR,
        "A newer version of the bridge",
        "A newer version of the bridge is out.",
        "A newer version of the bridge is out.",
        "/admin/status",
    ),
)
_SEVERAL = ("There is something new.", "{count} things are new.")
#: Where each kind of person reads their list.
HOME = {ACCOUNT: "/account/notifications", OPERATOR: "/admin/notifications"}


def subject(kind: str, key: str) -> Subject | None:
    return next((s for s in SUBJECTS if s.kind == kind and s.key == key), None)


@dataclass(frozen=True, slots=True)
class Words:
    """A notification, as anybody who sees the screen may read it."""

    body: str
    page: str
    urgent: bool
    span: str = ""  # from when to when, for what is about a time


def words(who: Reader, key: str, facts: Mapping[str, str], count: Callable[..., str]) -> Words:
    """What a channel says of a notice. `count` is the counter of the language (`i18n.counter`)."""
    many = int(facts.get("count", "1"))
    found = subject(who.kind, key)
    if found is None:
        return Words(count(*_SEVERAL, many), HOME[who.kind], False)
    if found.alert:
        began, over, past = (len(_values(facts, one)) for one in (BEGAN, OVER, PAST))
        said = [count(found.one, found.many, began or past)] if began or not over else []
        said += [count(found.over_one, found.over_many, over)] if over else []
        return Words(" ".join(said), found.page, found.urgent)
    if key == "security" and not {*facts.get("what", "").split("\n")}.isdisjoint(WAY_IN):
        return Words(count(_WAY_IN, _WAY_IN, many), _WAY_IN_PAGES[who.kind], True)
    if key == "maintenance" and (told := _WORKS.get(facts.get("what", ""))) is not None:
        return Words(count(told, told, 1), found.page, found.urgent, span(facts))
    return Words(count(found.one, found.many, many), found.page, found.urgent)


#: What is told of a maintenance (maintenance_notices.py), as `facts["what"]` names it; the last three to an operator.
PLANNED, MOVED, BEGUN, OFF, BACK, ENDING, DUE, LIMIT = (
    "planned",
    "moved",
    "begun",
    "off",
    "back",
    "ending",
    "due",
    "limit",
)
_WORKS = {
    PLANNED: "The server will be in maintenance.",
    MOVED: "The time of the maintenance changed.",
    BEGUN: "The server is in maintenance now.",
    OFF: "The maintenance is called off.",
    BACK: "The maintenance is over: the server is back.",
    ENDING: "The maintenance ends by itself soon.",
    DUE: "The maintenance should be over soon. You end it yourself.",
    LIMIT: "The maintenance has lasted long: it ends by itself soon.",
}


def span(facts: Mapping[str, str]) -> str:
    """From when to when a maintenance lasts, on the clock of its reader, whose zone is said."""
    if not facts.get("start"):
        return ""
    where = zone(facts.get("zone", "UTC"))
    start = datetime.fromtimestamp(float(facts["start"]), where)
    text = f"{start:%Y-%m-%d %H:%M}"
    if facts.get("end"):
        end = datetime.fromtimestamp(float(facts["end"]), where)
        text += f" \N{EN DASH} {end:%H:%M}" if end.date() == start.date() else f" \N{EN DASH} {end:%Y-%m-%d %H:%M}"
    return f"{text} ({where.key})"


def passed(facts: Mapping[str, str]) -> bool:
    """Whether the maintenance a line tells of is over by now, as far as the line knows."""
    until = facts.get("end") or facts.get("start")
    return bool(until) and float(until or 0) + (0 if facts.get("end") else 86400) < time.time()


def told_text(facts: Mapping[str, str], lang: str) -> str:
    """The operator's words about a maintenance, in this language or the nearest there is."""
    text = json.loads(facts["text"]) if facts.get("text") else ""
    return in_language(text, language_of(text, [lang], "en")) if text else ""


#: The facts of an alert, each the ids of problems: those that began, those that are over, and those that were over
#: before anybody was told that they began.
BEGAN, OVER, PAST = "began", "over", "past"


def _values(facts: Mapping[str, str], key: str) -> list[str]:
    return [value for value in facts.get(key, "").split("\n") if value]


def problems_of(facts: Mapping[str, str]) -> list[str]:
    """The ids of the problems a line tells of."""
    return list(dict.fromkeys(value for key in (BEGAN, OVER, PAST) for value in _values(facts, key)))


#: What `facts["what"]` says when the way in to an account changed, under the subject `security`; its own sentence.
WAY_IN = ("second_on", "second_off", "second_reset", "passkey_added", "passkey_removed", "tied", "untied")
_WAY_IN = "How you sign in to your account changed."
_WAY_IN_PAGES = {ACCOUNT: "/account/security", OPERATOR: "/admin/me"}


class Channel(Protocol):
    key: str  # "push", "mail"
    label: str  # the title of its column, an English text of the catalogs

    def ready(self, who: Reader) -> bool:
        """Whether something sent now would reach them: a device is there, an address is confirmed."""

    def send(self, who: Reader, subject: str, facts: Mapping[str, str], key: str) -> None:
        """Takes a notice to carry; never blocks. `subject` may be `SEVERAL`; `facts["count"]` says how many times it
        happened; `key` is this notice's own."""


@runtime_checkable
class Writer(Protocol):
    """A channel that says more than a locked screen may: it is given the lines, and takes some subjects only."""

    key: str
    label: str

    def offers(self, subject: Subject) -> bool:
        """Whether this subject may go there."""

    def ready(self, who: Reader) -> bool: ...

    @property
    def stuck(self) -> bool:
        """Whether an alert given now would not leave soon."""

    def write(self, who: Reader, lines: list[Line], summary: str) -> None:
        """Takes the lines to carry in one message; never blocks. `summary`: "day" or "week" for a summary, else
        empty."""


@dataclass(frozen=True, slots=True)
class Quiet:
    """The hours nothing buzzes, in minutes of the day of `zone`. Off when both are the same."""

    start: int = 0
    end: int = 0
    zone: str = "UTC"
    urgent: bool = True  # what is urgent comes through all the same

    @property
    def on(self) -> bool:
        return self.start != self.end

    def until(self, now: float) -> float | None:
        """When the quiet hours that hold `now` end; None outside of them."""
        if not self.on:
            return None
        here = datetime.fromtimestamp(now, zone(self.zone))
        minute = here.hour * 60 + here.minute
        inside = self.start <= minute < self.end if self.start < self.end else minute >= self.start or minute < self.end
        if not inside:
            return None
        day = here.date() + timedelta(days=1 if self.end <= minute else 0)
        # built from the clock on the wall, so that a night when the clocks change ends at the hour that was asked
        end = datetime(day.year, day.month, day.day, self.end // 60, self.end % 60, tzinfo=here.tzinfo)
        return max(end.timestamp(), now + 1)


@dataclass(frozen=True, slots=True)
class Digest:
    """When the summary of a person leaves: every day, or every Monday, at a minute of the day in their zone."""

    every: str = "week"  # or "day"
    minute: int = 8 * 60

    def after(self, now: float, name: str) -> float:
        """The next time it leaves, by the clock on the wall of the zone `name`."""
        here = datetime.fromtimestamp(now, zone(name))
        for n in range(9):
            day = here.date() + timedelta(days=n)
            if self.every == "week" and day.weekday():
                continue
            at = datetime(day.year, day.month, day.day, self.minute // 60, self.minute % 60, tzinfo=here.tzinfo)
            if at.timestamp() > now:
                return at.timestamp()
        return now + 86400.0  # never: nine days hold a Monday to come


def zone(name: str) -> ZoneInfo:
    """The zone of that name, UTC when there is none."""
    try:
        return ZoneInfo(name)
    except (KeyError, OSError, ValueError):  # not found is a KeyError
        return ZoneInfo("UTC")


@dataclass(frozen=True, slots=True)
class Line:
    """One thing a person was told, or is about to be."""

    id: int
    subject: str
    count: int
    facts: Mapping[str, str]
    at: float  # when it last happened
    seen: bool


_TABLES = """
CREATE TABLE IF NOT EXISTS choices (kind TEXT, name TEXT, created TEXT, subject TEXT, channel TEXT,
    PRIMARY KEY (kind, name, created, subject, channel)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS choices_subject ON choices (kind, subject);
CREATE TABLE IF NOT EXISTS quiet (kind TEXT, name TEXT, created TEXT, start INTEGER NOT NULL, end INTEGER NOT NULL,
    zone TEXT NOT NULL, urgent INTEGER NOT NULL, PRIMARY KEY (kind, name, created)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS digests (kind TEXT, name TEXT, created TEXT, every TEXT NOT NULL, minute INTEGER NOT NULL,
    since REAL NOT NULL, due REAL NOT NULL, PRIMARY KEY (kind, name, created)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS digests_due ON digests (due);
CREATE TABLE IF NOT EXISTS lines (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, name TEXT NOT NULL,
    created TEXT NOT NULL, subject TEXT NOT NULL, count INTEGER NOT NULL, facts TEXT NOT NULL, at REAL NOT NULL,
    due REAL NOT NULL, sent INTEGER NOT NULL DEFAULT 0, seen INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS lines_reader ON lines (kind, name, created, id);
CREATE INDEX IF NOT EXISTS lines_due ON lines (sent, due);
CREATE TABLE IF NOT EXISTS told (kind TEXT, name TEXT, created TEXT, subject TEXT, key TEXT, at REAL NOT NULL,
    PRIMARY KEY (kind, name, created, subject, key)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS browsers (kind TEXT, name TEXT, created TEXT, mark TEXT, at REAL NOT NULL,
    PRIMARY KEY (kind, name, created, mark)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS follows (kind TEXT, name TEXT, created TEXT, what TEXT, id TEXT, title TEXT NOT NULL,
    at REAL NOT NULL, PRIMARY KEY (kind, name, created, what, id)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS came (title TEXT, part TEXT, at REAL NOT NULL, PRIMARY KEY (title, part)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS waited (kind TEXT, name TEXT, created TEXT, at REAL NOT NULL,
    PRIMARY KEY (kind, name, created)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS tongues (kind TEXT, name TEXT, created TEXT, lang TEXT NOT NULL,
    PRIMARY KEY (kind, name, created)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS awaited (kind TEXT, name TEXT, created TEXT, title TEXT, since TEXT NOT NULL,
    told INTEGER NOT NULL, PRIMARY KEY (kind, name, created, title)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS at_home (kind TEXT, name TEXT, created TEXT,
    PRIMARY KEY (kind, name, created)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS vouched (name TEXT, source TEXT, role TEXT NOT NULL, at REAL NOT NULL,
    PRIMARY KEY (name, source)) WITHOUT ROWID;
"""
_OWNED = (
    "choices",
    "quiet",
    "digests",
    "lines",
    "told",
    "browsers",
    "follows",
    "waited",
    "tongues",
    "awaited",
    "at_home",
)
_WHO = "kind = ? AND name = ? AND created = ?"


class NoticeStore:
    """Safe from several threads, and beside another process (the command line). When the disk fails, a write raises
    `sqlite3.Error` and nothing is half done."""

    def __init__(self, path: Path) -> None:
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        db: sqlite3.Connection | None = None
        try:
            os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
            db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
            if db.execute("PRAGMA user_version").fetchone()[0] > SCHEMA:
                log.warning("notifications are off: %s was written by a newer version", path.name)
                db.close()
                return
            db.execute("PRAGMA secure_delete = ON")  # what is erased of a person is erased
            db.executescript(_TABLES)
            db.execute(f"PRAGMA user_version = {SCHEMA}")
        except (OSError, sqlite3.Error) as error:
            log.warning("notifications are off: %s cannot be used (%s)", path.name, type(error).__name__)
            if db is not None:
                db.close()
            return
        self._db = db

    @property
    def usable(self) -> bool:
        return self._db is not None

    @contextlib.contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """Everything it does, or nothing. Inside another one of this thread, it is a part of it."""
        with self._lock:
            if self._db is None:
                raise sqlite3.OperationalError("the file is not usable")
            if self._db.in_transaction:
                yield self._db
                return
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    @contextlib.contextmanager
    def together(self) -> Iterator[None]:
        """What is written meanwhile is one write to the disk, all of it or nothing."""
        with self._write():
            yield

    def _read(self, sql: str, values: tuple[object, ...] = ()) -> list[tuple[object, ...]]:
        with self._lock:
            return self._db.execute(sql, values).fetchall() if self._db is not None else []

    # -- what a person chose ---------------------------------------------------------------------------------------

    def choices(self, who: Reader) -> set[tuple[str, str]]:
        """The (subject, channel) pairs that are on."""
        rows = self._read(f"SELECT subject, channel FROM choices WHERE {_WHO}", _key(who))  # noqa: S608
        return {(str(s), str(c)) for s, c in rows}

    def set(self, who: Reader, subject: str, channel: str, on: bool) -> None:
        with self._write() as db:
            if on:
                db.execute("INSERT OR IGNORE INTO choices VALUES (?,?,?,?,?)", (*_key(who), subject, channel))
            else:
                db.execute(
                    f"DELETE FROM choices WHERE {_WHO} AND subject = ? AND channel = ?",  # noqa: S608
                    (*_key(who), subject, channel),
                )

    def readers(self, kind: str, subject: str, channel: str | None = None) -> list[Reader]:
        """Who wants to be told of it: there, or wherever that is."""
        rows = self._read(
            "SELECT DISTINCT name, created FROM choices WHERE kind = ? AND subject = ? AND (? IS NULL OR channel = ?)",
            (kind, subject, channel, channel),
        )
        return [Reader(kind, str(name), str(created)) for name, created in rows]

    def everyone(self) -> list[Reader]:
        """Everybody something is kept of."""
        sql = " UNION ".join(f"SELECT kind, name, created FROM {table}" for table in _OWNED)  # noqa: S608
        return [Reader(str(k), str(n), str(c)) for k, n, c in self._read(sql)]

    def quiet(self, who: Reader) -> Quiet:
        rows = self._read(f"SELECT start, end, zone, urgent FROM quiet WHERE {_WHO}", _key(who))  # noqa: S608
        return Quiet(_int(rows[0][0]), _int(rows[0][1]), str(rows[0][2]), bool(rows[0][3])) if rows else Quiet()

    def set_quiet(self, who: Reader, quiet: Quiet) -> None:
        with self._write() as db:
            db.execute(
                "INSERT OR REPLACE INTO quiet VALUES (?,?,?,?,?,?,?)",
                (*_key(who), quiet.start, quiet.end, quiet.zone, int(quiet.urgent)),
            )

    def tongue(self, who: Reader) -> str | None:
        """The language they last asked for a game in."""
        rows = self._read(f"SELECT lang FROM tongues WHERE {_WHO}", _key(who))  # noqa: S608
        return str(rows[0][0]) if rows else None

    def at_home(self, who: Reader) -> bool:
        """Whether they agreed to have the releases of their wishes sent to the webhooks of the server."""
        return bool(self._read(f"SELECT 1 FROM at_home WHERE {_WHO}", _key(who)))  # noqa: S608

    def set_at_home(self, who: Reader, on: bool) -> None:
        with self._write() as db:
            if on:
                db.execute("INSERT OR IGNORE INTO at_home VALUES (?,?,?)", _key(who))
            else:
                db.execute(f"DELETE FROM at_home WHERE {_WHO}", _key(who))  # noqa: S608

    def set_tongue(self, who: Reader, lang: str) -> None:
        if self.tongue(who) != lang:
            with self._write() as db:
                db.execute("INSERT OR REPLACE INTO tongues VALUES (?,?,?,?)", (*_key(who), lang))

    def digest(self, who: Reader) -> Digest | None:
        """When their summary leaves; None for who has none."""
        rows = self._read(f"SELECT every, minute FROM digests WHERE {_WHO}", _key(who))  # noqa: S608
        return Digest(str(rows[0][0]), _int(rows[0][1])) if rows else None

    def set_digest(self, who: Reader, digest: Digest | None, now: float) -> None:
        """What was not told yet stays for the next one; the first one tells what happens from now on."""
        with self._write() as db:
            if digest is None:
                db.execute(f"DELETE FROM digests WHERE {_WHO}", _key(who))  # noqa: S608
                return
            due = digest.after(now, self.quiet(who).zone)
            db.execute(
                "INSERT INTO digests VALUES (?,?,?,?,?,?,?) ON CONFLICT DO UPDATE SET every = excluded.every, "
                "minute = excluded.minute, due = excluded.due",
                (*_key(who), digest.every, digest.minute, now, due),
            )

    def digests_due(self, now: float) -> list[tuple[Reader, Digest, float]]:
        """The summaries to write now, each with the moment since which it tells."""
        rows = self._read(
            "SELECT kind, name, created, every, minute, since FROM digests WHERE due <= ? ORDER BY due LIMIT ?",
            (now, DIGESTS),
        )
        return [
            (Reader(str(k), str(n), str(c)), Digest(str(every), _int(minute)), float(str(since)))
            for k, n, c, every, minute, since in rows
        ]

    def digest_left(self, who: Reader, digest: Digest, now: float) -> None:
        with self._write() as db:
            db.execute(
                f"UPDATE digests SET since = ?, due = ? WHERE {_WHO}",  # noqa: S608
                (now, digest.after(now, self.quiet(who).zone), *_key(who)),
            )

    def mute(self, who: Reader, channels: tuple[str, ...]) -> None:
        """Takes away every choice of these channels, and the summary."""
        with self._write() as db:
            for channel in channels:
                db.execute(f"DELETE FROM choices WHERE {_WHO} AND channel = ?", (*_key(who), channel))  # noqa: S608
            if DIGEST in channels:
                db.execute(f"DELETE FROM digests WHERE {_WHO}", _key(who))  # noqa: S608

    # -- what a person follows, and what came to the library ---------------------------------------------------------

    def follows(self, who: Reader) -> list[Follow]:
        """The latest first."""
        rows = self._read(f"SELECT what, id, title, at FROM follows WHERE {_WHO} ORDER BY at DESC, id", _key(who))  # noqa: S608
        return [Follow(str(what), str(ident), str(label), float(str(at))) for what, ident, label, at in rows]

    def follow(self, who: Reader, one: Follow, most: int) -> bool:
        """False when they follow `most` things already."""
        with self._write() as db:
            (held,) = db.execute(
                f"SELECT COUNT(*) FROM follows WHERE {_WHO} AND NOT (what = ? AND id = ?)",  # noqa: S608
                (*_key(who), one.what, one.id),
            ).fetchone()
            if held >= most:
                return False
            db.execute(
                "INSERT OR IGNORE INTO follows VALUES (?,?,?,?,?,?,?)",
                (*_key(who), one.what, one.id, one.label, one.at),
            )
        return True

    def unfollow(self, who: Reader, what: str, ident: str) -> None:
        with self._write() as db:
            db.execute(f"DELETE FROM follows WHERE {_WHO} AND what = ? AND id = ?", (*_key(who), what, ident))  # noqa: S608

    def followers(self) -> dict[Reader, list[tuple[str, str]]]:
        """Everybody who follows something: the kinds and ids."""
        found: dict[Reader, list[tuple[str, str]]] = {}
        for kind, name, created, what, ident in self._read("SELECT kind, name, created, what, id FROM follows"):
            found.setdefault(Reader(str(kind), str(name), str(created)), []).append((str(what), str(ident)))
        return found

    # -- the wished games whose release is waited for ----------------------------------------------------------------

    def awaited(self, who: Reader) -> dict[str, tuple[str, bool]]:
        """By game: the day it was first seen wished, and whether its release needs no telling any more."""
        rows = self._read(f"SELECT title, since, told FROM awaited WHERE {_WHO}", _key(who))  # noqa: S608
        return {str(title): (str(since), bool(told)) for title, since, told in rows}

    def await_releases(self, who: Reader, rows: Mapping[str, tuple[str, bool]], gone: Iterable[str]) -> None:
        """Keeps these games as `awaited` gives them, and forgets those of `gone`."""
        with self._write() as db:
            db.executemany(
                "INSERT OR REPLACE INTO awaited VALUES (?,?,?,?,?,?)",
                [(*_key(who), title, since, int(told)) for title, (since, told) in rows.items()],
            )
            db.executemany(
                f"DELETE FROM awaited WHERE {_WHO} AND title = ?",  # noqa: S608
                [(*_key(who), title) for title in gone],
            )

    def keep_came(self, parts: Iterable[tuple[str, str]], now: float) -> None:
        """Games, and what came for each, to tell of once no more is on its way."""
        with self._write() as db:
            db.executemany("INSERT OR IGNORE INTO came VALUES (?,?,?)", [(title, part, now) for title, part in parts])

    def came(self) -> tuple[dict[str, list[str]], float, float]:
        """What came and is not told yet, by game, with when the first and the last of it did."""
        parts: dict[str, list[str]] = {}
        times = [0.0]
        for title, part, at in self._read("SELECT title, part, at FROM came ORDER BY at, title"):
            parts.setdefault(str(title), []).append(str(part))
            times.append(float(str(at)))
        return parts, min(times[1:], default=0.0), max(times)

    def came_told(self) -> None:
        with self._write() as db:
            db.execute("DELETE FROM came")

    # -- the lines -------------------------------------------------------------------------------------------------

    def add(
        self, who: Reader, subject: str, facts: Mapping[str, str], key: str, *, count: int, when: tuple[float, float]
    ) -> bool:
        """Writes a line down, or adds to the one of that subject that has not left yet. False when `key` was told
        already. `when`: now, and when it is to leave."""
        now, due = when
        with self._write() as db:
            fresh = db.execute("INSERT OR IGNORE INTO told VALUES (?,?,?,?,?,?)", (*_key(who), subject, key, now))
            if not fresh.rowcount:
                return False
            waiting = db.execute(
                f"SELECT id, facts FROM lines WHERE {_WHO} AND subject = ? AND sent = 0",  # noqa: S608
                (*_key(who), subject),
            ).fetchone()
            if waiting is not None:
                before = json.loads(waiting[1])
                if "came" in facts:  # counted by game: one that comes with its update a moment later is still one
                    known = _values(before, "games")
                    count -= sum(game in known for game in _values(facts, "games"))
                facts = _gathered(before, facts)
            text = json.dumps(dict(facts), ensure_ascii=False)
            if waiting is not None:
                db.execute(
                    "UPDATE lines SET count = count + ?, facts = ?, at = ?, seen = 0 WHERE id = ?",
                    (count, text, now, waiting[0]),
                )
            else:
                db.execute(
                    "INSERT INTO lines (kind, name, created, subject, count, facts, at, due) VALUES (?,?,?,?,?,?,?,?)",
                    (*_key(who), subject, count, text, now, due),
                )
        return True

    def retell(
        self,
        who: Reader,
        subject: str,
        event: tuple[str, int],
        facts: Mapping[str, str],
        *,
        when: tuple[float, float],
        first: str,
    ) -> bool:
        """Tells of something whose words change with time, in the place of what was told of it before: the list has
        one line of it. `event`: which one it is, and how many times something was told of it. `first`: what it is
        for who was told nothing yet, or whose notice has not left; nothing at all when it is empty."""
        (ident, turn), (now, due) = event, when
        with self._write() as db:
            known = db.execute(
                f"SELECT 1 FROM told WHERE {_WHO} AND subject = ? AND key GLOB ?",  # noqa: S608
                (*_key(who), subject, f"{ident}:*"),
            ).fetchone()
            fresh = db.execute(
                "INSERT OR IGNORE INTO told VALUES (?,?,?,?,?,?)", (*_key(who), subject, f"{ident}:{turn}", now)
            )
            if not fresh.rowcount:
                return False
            waits = self._drop(db, who, subject, ident)
            if waits or known is None:
                if not first:
                    return False
                facts = {**facts, "what": first}
            db.execute(
                "INSERT INTO lines (kind, name, created, subject, count, facts, at, due) VALUES (?,?,?,?,1,?,?,?)",
                (*_key(who), subject, json.dumps({**facts, "id": ident}, ensure_ascii=False), now, due),
            )
        return True

    @staticmethod
    def _drop(db: sqlite3.Connection, who: Reader, subject: str, ident: str) -> bool:
        """Takes the line of it out of the list; whether it had yet to leave."""
        rows = db.execute(
            f"SELECT id, facts, sent FROM lines WHERE {_WHO} AND subject = ?",  # noqa: S608
            (*_key(who), subject),
        ).fetchall()
        mine = [(row[0], row[2]) for row in rows if json.loads(row[1]).get("id") == ident]
        db.executemany("DELETE FROM lines WHERE id = ?", [(line,) for line, _ in mine])
        return any(not sent for _, sent in mine)

    def reword(self, kind: str, subject: str, ident: str, what: str) -> None:
        """What has not left yet of it says this instead; nothing leaves when `what` is empty."""
        with self._write() as db:
            rows = db.execute(
                "SELECT id, facts FROM lines WHERE kind = ? AND subject = ? AND sent = 0", (kind, subject)
            ).fetchall()
            for line, text in rows:
                facts = json.loads(text)
                if facts.get("id") != ident:
                    continue
                if what:
                    new = json.dumps({**facts, "what": what}, ensure_ascii=False)
                    db.execute("UPDATE lines SET facts = ? WHERE id = ?", (new, line))
                else:
                    db.execute("DELETE FROM lines WHERE id = ?", (line,))

    # -- whose consoles a maintenance stopped --------------------------------------------------------------------------

    def wait(self, readers: Iterable[Reader], now: float) -> None:
        with self._write() as db:
            db.executemany("INSERT OR IGNORE INTO waited VALUES (?,?,?,?)", [(*_key(who), now) for who in readers])

    def waited(self) -> list[Reader]:
        return [Reader(str(k), str(n), str(c)) for k, n, c in self._read("SELECT kind, name, created FROM waited")]

    def wait_over(self) -> None:
        with self._write() as db:
            db.execute("DELETE FROM waited")

    def withdraw(self, who: Reader, subject: str, was: str, ident: str) -> bool:
        """Takes a problem out of a line that has not left yet, for it is not so any more. False when there is none:
        they were told, or never chose it. One that began (`was`) stays in the list as a thing of the past."""
        with self._write() as db:
            row = db.execute(
                f"SELECT id, facts, count FROM lines WHERE {_WHO} AND subject = ? AND sent = 0",  # noqa: S608
                (*_key(who), subject),
            ).fetchone()
            facts: dict[str, str] = json.loads(row[1]) if row is not None else {}
            if ident not in (held := _values(facts, was)):
                return False
            facts[was] = "\n".join(x for x in held if x != ident)
            if was == BEGAN:
                facts[PAST] = "\n".join([ident, *_values(facts, PAST)])
            facts = {key: value for key, value in facts.items() if value}
            if not facts:
                db.execute("DELETE FROM lines WHERE id = ?", (row[0],))
                return True
            leaves = BEGAN in facts or OVER in facts
            db.execute(
                "UPDATE lines SET facts = ?, count = ?, sent = ? WHERE id = ?",
                (json.dumps(facts, ensure_ascii=False), max(row[2] - 1, 1), int(not leaves), row[0]),
            )
        return True

    def lines(self, who: Reader) -> list[Line]:
        """The newest first."""
        rows = self._read(
            f"SELECT id, subject, count, facts, at, seen FROM lines WHERE {_WHO} ORDER BY at DESC, id DESC LIMIT ?",  # noqa: S608
            (*_key(who), MAX_LINES),
        )
        return [_line(row) for row in rows]

    def unseen(self, who: Reader) -> int:
        rows = self._read(f"SELECT COUNT(*) FROM lines WHERE {_WHO} AND seen = 0", _key(who))  # noqa: S608
        return _int(rows[0][0]) if rows else 0

    def see(self, who: Reader, up_to: int) -> None:
        with self._write() as db:
            db.execute(
                f"UPDATE lines SET seen = 1 WHERE {_WHO} AND id <= ? AND seen = 0",  # noqa: S608
                (*_key(who), up_to),
            )

    def clear(self, who: Reader) -> None:
        """Empties the list; what is still to leave does not leave."""
        with self._write() as db:
            db.execute(f"DELETE FROM lines WHERE {_WHO}", _key(who))  # noqa: S608

    def due(self, now: float) -> dict[Reader, list[Line]]:
        """What is to leave now, by person."""
        rows = self._read(
            "SELECT kind, name, created, id, subject, count, facts, at, seen FROM lines "
            "WHERE sent = 0 AND due <= ? ORDER BY id LIMIT 5000",
            (now,),
        )
        found: dict[Reader, list[Line]] = {}
        for row in rows:
            found.setdefault(Reader(str(row[0]), str(row[1]), str(row[2])), []).append(_line(row[3:]))
        return found

    def next_due(self) -> float | None:
        rows = self._read(
            "SELECT MIN(due) FROM (SELECT MIN(due) AS due FROM lines WHERE sent = 0 "
            "UNION ALL SELECT MIN(due) FROM digests)"
        )
        return float(str(rows[0][0])) if rows and rows[0][0] is not None else None

    def left(self, lines: list[Line]) -> None:
        with self._write() as db:
            db.executemany("UPDATE lines SET sent = 1 WHERE id = ?", [(line.id,) for line in lines])

    def later(self, lines: list[Line], due: float) -> None:
        with self._write() as db:
            db.executemany("UPDATE lines SET due = ? WHERE id = ?", [(due, line.id) for line in lines])

    # -- the browsers a person signs in with, and the operators a provider vouches for -----------------------------

    def met(self, who: Reader, mark: str, now: float) -> bool:
        """Notes a browser; whether it is a new one for somebody who has others."""
        with self._write() as db:
            db.execute("DELETE FROM browsers WHERE at < ?", (now - KNOWN,))
            known = [
                r[0]
                for r in db.execute(f"SELECT mark FROM browsers WHERE {_WHO}", _key(who))  # noqa: S608
            ]
            db.execute("INSERT OR REPLACE INTO browsers VALUES (?,?,?,?,?)", (*_key(who), mark, now))
        return bool(known) and mark not in known

    def vouch(self, name: str, source: str, role: str, now: float) -> None:
        with self._write() as db:
            db.execute("INSERT OR REPLACE INTO vouched VALUES (?,?,?,?)", (name, source, role, now))

    def unvouch(self, name: str, source: str) -> None:
        """Forgets what a provider said of somebody who has an account now: their roles are read there."""
        with self._write() as db:
            db.execute("DELETE FROM vouched WHERE name = ? AND source = ?", (name, source))

    def vouched(self, name: str, source: str, now: float) -> str | None:
        """The role a provider gave at the last sign-in; None when that is too long ago to hold."""
        rows = self._read(
            "SELECT role FROM vouched WHERE name = ? AND source = ? AND at >= ?", (name, source, now - VOUCHED)
        )
        return str(rows[0][0]) if rows else None

    # -- what goes -------------------------------------------------------------------------------------------------

    def forget(self, who: Reader) -> None:
        with self._write() as db:
            for table in _OWNED:
                db.execute(f"DELETE FROM {table} WHERE {_WHO}", _key(who))  # noqa: S608

    def forget_name(self, kind: str, name: str) -> None:
        """Everything of whoever has this name, and had it before."""
        with self._write() as db:
            for table in _OWNED:
                db.execute(f"DELETE FROM {table} WHERE kind = ? AND name = ?", (kind, name))  # noqa: S608

    def prune(self, now: float) -> None:
        old = now - KEEP_DAYS * 86400
        with self._write() as db:
            db.execute("DELETE FROM lines WHERE sent = 1 AND at < ?", (old,))
            db.execute("DELETE FROM told WHERE at < ?", (old,))
            db.execute("DELETE FROM vouched WHERE at < ?", (now - VOUCHED,))
            kept = [f"{s.kind} {s.key}" for s in SUBJECTS]  # a choice of a subject that is no more serves nothing
            marks = ", ".join("?" * len(kept))
            db.execute(f"DELETE FROM choices WHERE kind || ' ' || subject NOT IN ({marks})", kept)  # noqa: S608
            db.execute(
                "DELETE FROM lines WHERE id IN (SELECT id FROM (SELECT id, ROW_NUMBER() OVER "
                "(PARTITION BY kind, name, created ORDER BY id DESC) AS place FROM lines) WHERE place > ?)",
                (MAX_LINES,),
            )

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None


def _key(who: Reader) -> tuple[str, str, str]:
    return who.kind, who.name, who.created


def _int(value: object) -> int:
    return int(str(value))


def _gathered(before: Mapping[str, str], now: Mapping[str, str]) -> dict[str, str]:
    """The facts of what happened again: a value may have several lines, one for each time, the newest first."""
    out = dict(before)
    for key, value in now.items():
        known = [*value.split("\n"), *before.get(key, "").split("\n")]
        out[key] = "\n".join([v for v in dict.fromkeys(known) if v][:MAX_LINES])
    return out


def _line(row: tuple[object, ...]) -> Line:
    facts = json.loads(str(row[3]))
    return Line(_int(row[0]), str(row[1]), _int(row[2]), facts, float(str(row[4])), bool(row[5]))


def browser_mark(agent: str, network: str) -> str:
    """What tells a browser from another: its make (a new version is no new browser) and the network it is on. Only a
    hash is kept."""
    return hashlib.sha256(f"{re.sub(r'[0-9._]+', '', agent)}|{network}".encode()).hexdigest()[:24]


class Notices:
    """One for the life of the bridge: a settings reload registers its channels and its rules again."""

    def __init__(self, store: NoticeStore, *, gather: float = GATHER, urgent: float = GATHER_URGENT) -> None:
        self.store = store
        self.gather, self.gather_urgent = gather, urgent
        self.channels: dict[str, Channel | Writer] = {}
        #: Whether this person is still there and may know of this subject (None: whether they are
        #: still there); the application gives it.
        self.may: Callable[[Reader, str | None], bool] = lambda _who, _subject: True
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._tidied = 0.0

    @property
    def usable(self) -> bool:
        return self.store.usable

    # -- the choices -----------------------------------------------------------------------------------------------

    def register(self, channel: Channel | Writer) -> None:
        """Adds a channel, or puts it in the place of the one of its key."""
        self.channels[channel.key] = channel

    def subjects(self, who: Reader) -> list[Subject]:
        """What this person may be told of."""
        return [s for s in SUBJECTS if s.kind == who.kind and self.may(who, s.key)]

    @property
    def places(self) -> tuple[str, ...]:
        """Where a subject may go: the list, the channels, and the summary where there is e-mail."""
        return (APP, *self.channels, *((DIGEST,) if MAIL in self.channels else ()))

    def carries(self, subject: Subject, channel: str) -> bool:
        if subject.channels is not None and channel not in subject.channels:
            return False
        found = self.channels.get(MAIL if channel == DIGEST else channel)
        return not isinstance(found, Writer) or found.offers(subject)

    def writes(self, who: Reader) -> bool:
        """Whether e-mail would reach them now."""
        found = self.channels.get(MAIL)
        return found is not None and found.ready(who)

    def choices(self, who: Reader) -> dict[tuple[str, str], bool]:
        on = self.store.choices(who)
        return {
            (s.key, channel): (s.key, channel) in on
            for s in self.subjects(who)
            for channel in self.places
            if self.carries(s, channel)
        }

    def set(self, who: Reader, subject: str, channel: str, on: bool) -> None:
        """Turning off always works, for what a channel offers from outside the pages (the link of an e-mail)."""
        found = next((s for s in SUBJECTS if s.kind == who.kind and s.key == subject), None)
        if on and (found is None or channel not in self.places or not self.carries(found, channel)):
            raise ValueError("this subject does not go there")
        self.store.set(who, subject, channel, on)

    def begin(self, who: Reader, channel: str) -> None:
        """Somebody just turned a channel on for the first time: what most people want of it is chosen for them."""
        if any(on for (_, where), on in self.choices(who).items() if where == channel):
            return
        for s in self.subjects(who):
            if s.first and self.carries(s, channel):
                self.store.set(who, s.key, channel, True)

    def wait_for(self, who: Reader, one: Follow, most: int) -> bool:
        """Somebody follows something. The first time, they are told of it here and on their devices, unless they chose
        otherwise; their page shows it, and changes it. False when they follow too much already."""
        first = not self.store.follows(who)
        if not self.store.follow(who, one, most):
            return False
        if first:
            self.welcome(who, "followed")
        return True

    def welcome(self, who: Reader, key: str) -> None:
        """Somebody did for the first time what this subject is about: they are told of it here, in the apps of their
        consoles when it goes there, and on their devices, unless they chose something for it. Never by e-mail."""
        found = subject(who.kind, key)
        if found is None or any(s == key for s, _ in self.store.choices(who)):
            return
        for where in self.places:
            if where in (MAIL, DIGEST) or not self.carries(found, where):
                continue
            if where in (APP, CONSOLE) or self.channels[where].ready(who):
                self.set(who, key, where, True)

    # -- telling ---------------------------------------------------------------------------------------------------

    def tell(
        self,
        subject: str,
        facts: Mapping[str, str],
        *,
        to: Reader | None = None,
        kind: str = OPERATOR,
        key: str,
        count: int = 1,
    ) -> None:
        """Something happened. `to` is who it is for, None for everyone of `kind` who chose it. `key` names what
        happened: the same one is told once. Never raises: it is called from requests and from the scan."""
        try:
            for who in self.store.readers(kind, subject) if to is None else [to]:
                self._note(who, subject, facts, key, count)
        except sqlite3.Error as error:
            log.error("a notice could not be written down: %s", type(error).__name__)

    def tell_each(self, subject: str, things: Iterable[tuple[Reader, Mapping[str, str], str, int]]) -> None:
        """Many things happened at once, each for one person: who it is for, the facts, the key and the count, as
        `tell()` takes them. One write to the disk, whatever their number."""
        try:
            # who may know is asked before the write: the accounts have a lock of their own
            things = list(things)
            wants = {who: self._wants(who, subject) for who in {who for who, *_ in things}}
            kept = [t for t in things if wants[t[0]]]
            with self.store.together():
                for who, facts, key, count in kept:
                    self._write_down(who, subject, facts, key, count)
        except sqlite3.Error as error:
            log.error("notices could not be written down: %s", type(error).__name__)

    def retell(
        self, subject: str, readers: Iterable[Reader], event: tuple[str, int], facts: Mapping[str, str], *, first: str
    ) -> int:
        """Tells of a maintenance, as `NoticeStore.retell` does, those of `readers` who want to hear of it; how many
        were told. Raises `sqlite3.Error`: whoever calls it tries again."""
        wants = [who for who in readers if self._wants(who, subject)]
        now, told = time.time(), 0
        with self.store.together():
            for who in wants:
                mine = {**facts, "zone": self.store.quiet(who).zone}
                when = (now, now + self.gather_urgent)
                told += self.store.retell(who, subject, event, mine, when=when, first=first)
        if told:
            self._wake.set()
        return told

    def _note(self, who: Reader, key: str, facts: Mapping[str, str], event: str, count: int) -> None:
        if self._wants(who, key):
            self._write_down(who, key, facts, event, count)

    def _wants(self, who: Reader, key: str) -> bool:
        return (
            subject(who.kind, key) is not None
            and any(s == key for s, _ in self.store.choices(who))
            and self.may(who, key)
        )

    def _write_down(self, who: Reader, key: str, facts: Mapping[str, str], event: str, count: int) -> None:
        found, now = subject(who.kind, key), time.time()
        due = now + (self.gather_urgent if found is not None and found.urgent else self.gather)
        if self.store.add(who, key, facts, event, count=count, when=(now, due)):
            self._wake.set()

    def signed_in(self, who: Reader, agent: str, network: str) -> None:
        """Somebody opened a session; they are told when the browser is one they never used."""
        try:
            now = time.time()
            if self.store.usable and self.store.met(who, browser_mark(agent, network), now):
                self.tell("security", {"what": "browser", "agent": agent[:160]}, to=who, key=f"browser:{now}")
        except sqlite3.Error as error:
            log.error("a browser could not be noted: %s", type(error).__name__)

    # -- sending ---------------------------------------------------------------------------------------------------

    def turn(self, now: float | None = None) -> None:
        """Sends what is due."""
        now = time.time() if now is None else now
        for who, lines in self.store.due(now).items():
            quiet = self.store.quiet(who)
            until = quiet.until(now)
            ready = lines
            if until is not None:
                ready = [x for x in lines if quiet.urgent and _urgent(who, x.subject)]
                if held := [x for x in lines if x not in ready]:
                    self.store.later(held, until)
            if ready:
                self.store.left(
                    ready
                )  # first: a crash loses a notification, which is still in the list, and sends none twice
                self._carry(who, ready)
        for who, digest, since in self.store.digests_due(now):
            self.store.digest_left(who, digest, now)  # first, as above
            self._sum_up(who, digest, since)

    def _sum_up(self, who: Reader, digest: Digest, since: float) -> None:
        """What a person chose for their summary, happened since the last one, and they have not seen in the list."""
        writer, on = self.channels.get(MAIL), self.store.choices(who)
        if not isinstance(writer, Writer):
            return
        lines = [
            x
            for x in self.store.lines(who)
            if x.at >= since and not x.seen and (x.subject, DIGEST) in on and self.may(who, x.subject)
        ]
        try:
            if lines and writer.ready(who):
                writer.write(who, lines, digest.every)
        except Exception:
            log.exception("a summary could not be written")

    def _carry(self, who: Reader, lines: list[Line]) -> None:
        on = self.store.choices(who)
        for channel in list(self.channels.values()):
            mine = [x for x in lines if (x.subject, channel.key) in on or self._instead(who, x, channel, on)]
            mine = [x for x in mine if self.may(who, x.subject)]
            if not mine:
                continue
            try:
                if not channel.ready(who):
                    continue
                if isinstance(channel, Writer):
                    channel.write(who, mine, "")
                    continue
                # what is wrong and urgent says so by itself, whatever leaves with it
                alone = [x for x in mine if _alone(who, x.subject)]
                rest = [x for x in mine if x not in alone]
                for line in [*alone, *(rest if len(rest) == 1 else ())]:
                    channel.send(who, line.subject, {**line.facts, "count": str(line.count)}, f"line:{line.id}")
                if len(rest) > 1:
                    total = str(sum(x.count for x in rest))
                    channel.send(who, SEVERAL, {"count": total}, f"line:{rest[-1].id}")
            except Exception:
                log.exception("a notice could not be given to %s", channel.key)

    def _instead(self, who: Reader, line: Line, channel: Channel | Writer, on: Collection[tuple[str, str]]) -> bool:
        """Whether an alert somebody wanted by e-mail goes to this channel, since no e-mail would reach them."""
        writer = self.channels.get(MAIL)
        if isinstance(channel, Writer) or not isinstance(writer, Writer) or not _alert(who, line.subject):
            return False
        wanted = (line.subject, MAIL) in on or (line.subject, DIGEST) in on
        return wanted and (writer.stuck or not writer.ready(who))

    def tidy(self) -> None:
        """Erases what is old, and what is left of people who are gone. Once an hour at most."""
        now = time.time()
        if not self.usable or now - self._tidied < _TIDY:
            return
        self._tidied = now
        try:
            self.store.prune(now)
            for who in self.store.everyone():
                if not self.may(who, None):
                    self.store.forget(who)
        except sqlite3.Error as error:
            log.error("the old notices are still kept: %s", type(error).__name__)

    def start(self) -> None:
        """Starts once; the reloads that follow change nothing."""
        if self._thread is None and self.usable and not self._stop.is_set():
            self._thread = threading.Thread(target=self._run, name="lantern-bridge-notices", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            try:
                self.turn()
                due = self.store.next_due()
            except Exception:
                log.exception("the notices could not be sent")
                due = time.time() + 60
            self._wake.wait(None if due is None else min(max(due - time.time(), 0.1), 3600.0))

    def wake(self) -> None:
        """A summary may be due sooner than what the thread waits for."""
        self._wake.set()

    def close(self) -> None:
        """Ends; what was not sent leaves at the next start."""
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self.store.close()


def _urgent(who: Reader, key: str) -> bool:
    found = subject(who.kind, key)
    return found is not None and found.urgent


def _alone(who: Reader, key: str) -> bool:
    found = subject(who.kind, key)
    return found is not None and (found.alone or (found.alert and found.urgent))


def _alert(who: Reader, key: str) -> bool:
    found = subject(who.kind, key)
    return found is not None and found.alert


def iso(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
