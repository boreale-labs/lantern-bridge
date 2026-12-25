# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the devices of an account did, for that account and nobody else's: signed in and out, downloaded a title,
sent a save backup, asked for a game.

It is the SDK's ``ActivityStore`` (Lantern spec § 5.8): the SDK writes each line as it happens, and gives them to the
account's apps. The bridge adds what the protocol does not carry, for the account's own page: which parts of a title
went (the game, its update, a DLC) and how many bytes, for how long; and, for each version that went, when it last did.
The page does not list the versions but says that they are kept. All of it hangs on the download's line and goes with
it.

Beside the lines, `took` adds up by hour what each device took, for how long, and for how many minutes something of the
server held it back (network.py): the network activity of the same page (own_network.py). No game is in it.

It is kept for a number of days (`[account_pages] activity_days`, 30 by default; 0 keeps nothing and erases what was
there), its person can erase it, and it goes with the account. No address is in it.

The administration pages do not show it. They read what a console downloaded (`downloads`) when its user agreed to it
with the telemetry, the use ``downloads`` (spec § 5.10, L-5.10-41), to count it and to choose consoles by it: see
fleet.py. With the use ``rankings`` too, it counts in the most downloaded games: see rankings.py. For anybody else they
read nothing. Whoever runs the machine can open the file (``diary.sqlite3``).

So that "did not download" is never said of a time nothing is known of, the file holds from when on it is whole: for
everybody (`whole`, an empty account), and for an account since it was last erased or cut to `MAX_LINES`.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lantern.server.accounts import utc
from lantern.server.activity import StoredActivity

from lantern_bridge.history import drop_tables
from lantern_bridge.network import Took

log = logging.getLogger("lantern_bridge.account")

SCHEMA = 3
MAX_LINES = 2000  # for one account
FLUSH = 15.0  # seconds between two writes of the bytes going out
HOUR, DAY = 3600, 86400
LEAST_SECONDS, LEAST_BYTES = 5.0, 8 << 20  # a download under these says nothing of the speed
PAUSE = 10.0  # seconds between two pieces of a game after which its download stood still

_TABLES = (
    """CREATE TABLE activity (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL, account TEXT NOT NULL,
        born TEXT NOT NULL, kind TEXT NOT NULL, time TEXT NOT NULL, device TEXT NOT NULL, device_id TEXT NOT NULL,
        platform TEXT, title_id TEXT, homebrew TEXT, name TEXT)""",
    "CREATE INDEX activity_account ON activity (account, seq)",
    "CREATE INDEX activity_time ON activity (time)",
    # `content` and `code` as in `Content`; `last`: when the latest request that read it ended.
    """CREATE TABLE sent (seq INTEGER NOT NULL REFERENCES activity (seq) ON DELETE CASCADE, part TEXT NOT NULL,
        content TEXT NOT NULL, code INTEGER NOT NULL, version TEXT, sent INTEGER NOT NULL, last TEXT,
        PRIMARY KEY (seq, part, content, code)) WITHOUT ROWID""",
)
#: Beside them since it was first needed, without a new schema: nothing else reads it.
_BESIDE = (
    "CREATE TABLE IF NOT EXISTS whole (account TEXT PRIMARY KEY, since TEXT NOT NULL) WITHOUT ROWID",
    # How long the download of a line went on, in seconds.
    """CREATE TABLE IF NOT EXISTS lasted (seq INTEGER PRIMARY KEY REFERENCES activity (seq) ON DELETE CASCADE,
        seconds REAL NOT NULL)""",
    # `at`: when the hour began; `held`: minutes by what `network.yours` said, as JSON.
    """CREATE TABLE IF NOT EXISTS hours (account TEXT NOT NULL, born TEXT NOT NULL, device_id TEXT NOT NULL,
        at INTEGER NOT NULL, device TEXT NOT NULL, sent INTEGER NOT NULL, busy REAL NOT NULL, held TEXT NOT NULL,
        PRIMARY KEY (account, born, device_id, at)) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS hours_at ON hours (at)",
)
_COLUMNS = "id, account, kind, time, device, device_id, platform, title_id, homebrew, name"


@dataclass(frozen=True, slots=True)
class Content:
    """A version of something a file holds."""

    id: str = ""  # the application id (a game, its update, a DLC) or the homebrew's id; empty: not known
    code: int = -1  # its version code, or the homebrew's build; -1: not known
    version: str | None = None  # as it is shown, when the file says it


@dataclass(frozen=True, slots=True)
class Download:
    """A line of what a device downloaded: a title or a homebrew, within a day."""

    what: str  # the title's id, or the homebrew's
    time: str  # when it began
    went: tuple[tuple[Content, str | None], ...]  # the versions, and when each was last read; None: not known


@dataclass(frozen=True, slots=True)
class Downloaded:
    """What the devices of an account downloaded."""

    lines: dict[str, list[tuple[int, Download]]]  # by device, each with its number, the newest first
    since: str | None  # from when on that is all of it


@dataclass(frozen=True, slots=True)
class Line:
    """A line of the account's own page."""

    kind: str
    time: str
    device: str  # its name then, or empty
    title_id: str | None
    homebrew: str | None
    name: str | None
    parts: tuple[str, ...]  # among base, update, dlc, homebrew
    sent: int
    seconds: float = 0.0  # how long it was downloading; 0: not known

    @property
    def rate(self) -> float:
        """Bytes a second; 0 when it was too short to say."""
        return self.sent / self.seconds if self.seconds >= LEAST_SECONDS and self.sent >= LEAST_BYTES else 0.0


@dataclass(frozen=True, slots=True)
class Hour:
    """What a device took in an hour."""

    at: int
    device_id: str
    device: str  # its name then
    sent: int
    busy: float  # seconds it was downloading
    held: Mapping[str, int]  # minutes by what held it back, one of network.OWN, or `free`


def _at(seconds: float) -> str:
    return utc(datetime.fromtimestamp(seconds, UTC))


class Diary:
    def __init__(self, path: Path, days: int, *, limit: int = MAX_LINES) -> None:
        self.days, self.limit = days, limit
        #: When the account of this name was made, None when there is none. An account made again under the same name
        #: does not find the lines of the one before.
        self.born: Callable[[str], str | None] = lambda _: ""
        self._lock = threading.RLock()
        #: account, device id, title, part, version -> bytes, when the last ones went
        self._going: dict[tuple[str, str, str, str, Content], tuple[int, str]] = {}
        #: account, device id, title -> when the pieces that follow each other began and ended (monotonic)
        self._runs: dict[tuple[str, str, str], tuple[float, float]] = {}
        self._lasted: dict[tuple[str, str, str], float] = {}  # seconds not written yet
        self._flushed = time.monotonic()
        self._db: sqlite3.Connection | None = None
        db: sqlite3.Connection | None = None
        try:
            if not path.exists():
                os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))
            db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
            if self._ready(db):
                self._db = db
                self._begin()
                self.purge(_at(time.time() - days * DAY))
                return
            log.warning("%s is of a newer version: the accounts' activity is off", path.name)
        except (OSError, sqlite3.Error) as error:
            log.warning("the accounts' activity is off: %s", error)
            self._db = None
        if db is not None:
            db.close()

    @staticmethod
    def _ready(db: sqlite3.Connection) -> bool:
        """Makes the tables, in place of those of an older schema; False for a file of a newer version, left alone."""
        if db.execute("PRAGMA user_version").fetchone()[0] > SCHEMA:
            return False
        with _writing(db):
            found = db.execute("PRAGMA user_version").fetchone()[0]  # again: another process may have been faster
            if found < SCHEMA:
                drop_tables(db)
                for statement in _TABLES:
                    db.execute(statement)
                db.execute(f"PRAGMA user_version = {SCHEMA}")
            for statement in _BESIDE:
                db.execute(statement)
        db.execute("PRAGMA foreign_keys = ON")
        return True

    def _begin(self) -> None:
        """The list is whole from now on, unless it already was; one that keeps nothing never is."""
        if self._db is None:
            return
        if self.days > 0:
            self._db.execute("INSERT OR IGNORE INTO whole VALUES ('', ?)", (_at(time.time()),))
        else:
            self._db.execute("DELETE FROM whole")

    @staticmethod
    def _whole_from(db: sqlite3.Connection, account: str, since: str) -> None:
        """What was before `since` is gone, for one account or for all of them (an empty name)."""
        db.execute(
            "INSERT INTO whole VALUES (?, ?) ON CONFLICT (account) DO UPDATE SET since = MAX(since, excluded.since)",
            (account, since),
        )

    @property
    def on(self) -> bool:
        return self._db is not None and self.days > 0

    @property
    def kept_days(self) -> int:
        """For how many days a line is kept; 0 when none is."""
        return self.days if self.on else 0

    # -- the SDK's ActivityStore. A line is not worth an error to the device: what cannot be written is only logged.

    def add(self, item: StoredActivity, since: str) -> bool:
        born = self.born(item.user)
        with self._lock:
            if not self.on or self._db is None or born is None:
                return False
            try:
                with _writing(self._db) as db:
                    if (
                        item.kind == "download"
                        and db.execute(
                            "SELECT 1 FROM activity WHERE account = ? AND born = ? AND kind = 'download' AND time > ? "
                            "AND device_id = ? AND platform IS ? AND title_id IS ? AND homebrew IS ?",
                            (item.user, born, since, item.device_id, item.platform, item.title_id, item.homebrew),
                        ).fetchone()
                    ):
                        return False
                    _insert(db, item, born)
                    cut = db.execute(
                        "SELECT seq, time FROM activity WHERE account = ? ORDER BY seq DESC LIMIT 1 OFFSET ?",
                        (item.user, self.limit),
                    ).fetchone()
                    if cut is not None:
                        db.execute("DELETE FROM activity WHERE account = ? AND seq <= ?", (item.user, cut[0]))
                        # Its line may have gone on for a day
                        self._whole_from(db, item.user, _at(datetime.fromisoformat(cut[1]).timestamp() + DAY))
            except sqlite3.Error as error:
                log.warning("an account's activity could not be written: %s", error)
                return False
        return True

    def activity(self, user: str, since: str) -> list[StoredActivity]:
        born = self.born(user)
        with self._lock:
            if not self.on or self._db is None or born is None:
                return []
            try:
                rows = self._db.execute(
                    f"SELECT {_COLUMNS}, seq FROM activity WHERE account = ? AND born = ? AND time > ? "  # noqa: S608
                    "ORDER BY seq DESC",
                    (user, born, since),
                ).fetchall()
            except sqlite3.Error as error:
                log.warning("an account's activity could not be read: %s", error)
                return []
        return [StoredActivity(*r) for r in rows]

    def purge(self, until: str) -> None:
        with self._lock:
            if self._db is None:
                return
            try:
                with _writing(self._db) as db:
                    db.execute("DELETE FROM activity WHERE time <= ?", (until,))
                    # An hour goes once all of it is too old, and at once when nothing is kept
                    whole = datetime.fromisoformat(until).timestamp() - (HOUR if self.days > 0 else 0)
                    db.execute("DELETE FROM hours WHERE at <= ?", (whole,))
                    if self.days > 0:
                        # To within a day: a line goes by when it began, and may have held a later download
                        self._whole_from(db, "", until)
            except sqlite3.Error as error:
                log.warning("the accounts' old activity could not be erased: %s", error)

    def forget(self, user: str) -> None:
        """Erases what is kept for an account. This one does fail aloud: nobody is told of an erasure not done."""
        with self._lock:
            self._going = {k: v for k, v in self._going.items() if k[0] != user}
            self._lasted = {k: v for k, v in self._lasted.items() if k[0] != user}
            if self._db is not None:
                with _writing(self._db) as db:
                    db.execute("DELETE FROM activity WHERE account = ?", (user,))
                    db.execute("DELETE FROM hours WHERE account = ?", (user,))
                    if self.days > 0 and self.born(user) is not None:
                        self._whole_from(db, user, _at(time.time()))
                    else:
                        db.execute("DELETE FROM whole WHERE account = ? AND account != ''", (user,))

    # -- what the bridge adds ---------------------------------------------------------

    def sent(
        self,
        user: str,
        device_id: str,
        what: str,
        part: str,
        size: int,
        *,
        held: Sequence[Content] = (Content(),),
        began: float | None = None,
    ) -> None:
        """Bytes of a title (or a homebrew) that just went to a device: they count on its latest download of it.
        `held`: the versions in the file, its own first; the bytes are counted on that one. `began`: when they began
        to go (monotonic). Pieces may go several at once: their time is counted once."""
        now = _at(time.time())
        with self._lock:
            if not self.on:
                return
            for n, content in enumerate(held):
                key = (user, device_id, what, part, content)
                self._going[key] = (self._going.get(key, (0, ""))[0] + (0 if n else size), now)
            if began is not None:
                run, ended = (user, device_id, what), time.monotonic()
                first, last = self._runs.get(run, (began, began))
                if began - last > PAUSE:
                    first = last = began
                here = min(first, began), max(last, ended)
                self._runs[run] = here
                self._lasted[run] = self._lasted.get(run, 0.0) + (here[1] - here[0]) - (last - first)
            if time.monotonic() - self._flushed >= FLUSH:
                self.flush()

    def flush(self) -> None:
        """Writes the bytes gone out since the last time."""
        with self._lock:
            going, self._going, self._flushed = self._going, {}, time.monotonic()
            lasted, self._lasted = self._lasted, {}
            self._runs = {run: at for run, at in self._runs.items() if self._flushed - at[1] <= PAUSE}
            if self._db is None or not going:
                return
            try:
                with _writing(self._db) as db:
                    for (user, device_id, what, part, content), (size, last) in going.items():
                        db.execute(
                            "INSERT INTO sent (seq, part, content, code, version, sent, last) "
                            "SELECT seq, ?, ?, ?, ?, ?, ? FROM activity WHERE account = ? "
                            "AND kind = 'download' AND device_id = ? AND COALESCE(title_id, homebrew) = ? "
                            "ORDER BY seq DESC LIMIT 1 "
                            "ON CONFLICT (seq, part, content, code) DO UPDATE "
                            "SET sent = sent + excluded.sent, version = excluded.version, last = excluded.last",
                            (part, content.id, content.code, content.version, size, last, user, device_id, what),
                        )
                    for (user, device_id, what), seconds in lasted.items():
                        db.execute(
                            "INSERT INTO lasted (seq, seconds) SELECT seq, ? FROM activity WHERE account = ? "
                            "AND kind = 'download' AND device_id = ? AND COALESCE(title_id, homebrew) = ? "
                            "ORDER BY seq DESC LIMIT 1 "
                            "ON CONFLICT (seq) DO UPDATE SET seconds = seconds + excluded.seconds",
                            (seconds, user, device_id, what),
                        )
            except sqlite3.Error as error:
                log.warning("an account's activity could not be written: %s", error)

    def took(self, at: int, rows: Iterable[tuple[str, str, str, Took]]) -> None:
        """What devices took in the minute that began at `at`: account, device id, its name, and how much."""
        hour = at // HOUR * HOUR
        with self._lock:
            if not self.on or self._db is None:
                return
            try:
                with _writing(self._db) as db:
                    for user, device_id, device, one in rows:
                        if (born := self.born(user)) is None:
                            continue
                        key = (user, born, device_id, hour)
                        found = db.execute(
                            "SELECT sent, busy, held FROM hours WHERE account = ? AND born = ? AND device_id = ? "
                            "AND at = ?",
                            key,
                        ).fetchone()
                        sent, busy, held = found or (0, 0.0, "{}")
                        minutes = json.loads(held)
                        if one.held:
                            minutes[one.held] = minutes.get(one.held, 0) + 1
                        what = (device, sent + one.sent, round(busy + one.busy, 1), json.dumps(minutes))
                        db.execute("INSERT OR REPLACE INTO hours VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (*key, *what))
            except sqlite3.Error as error:
                log.warning("an account's activity could not be written: %s", error)

    def hours(self, user: str, born: str, since: float) -> list[Hour]:
        """What the devices of the account made at `born` took, by hour, the oldest first."""
        with self._lock:
            if not self.on or self._db is None:
                return []
            rows = self._db.execute(
                "SELECT at, device_id, device, sent, busy, held FROM hours WHERE account = ? AND born = ? AND at >= ? "
                "ORDER BY at, device_id",
                (user, born, max(since, time.time() - self.days * DAY - HOUR)),
            ).fetchall()
        return [Hour(at, id_, name, sent, busy, json.loads(held)) for at, id_, name, sent, busy, held in rows]

    def lines(self, user: str, born: str) -> list[Line]:
        """What is kept for the account made at `born`, newest first, for its own page."""
        with self._lock:
            if not self.on or self._db is None:
                return []
            self.flush()
            rows = self._db.execute(
                "SELECT kind, time, device, title_id, homebrew, name, "
                "(SELECT GROUP_CONCAT(DISTINCT part) FROM sent WHERE sent.seq = activity.seq), "
                "(SELECT COALESCE(SUM(sent), 0) FROM sent WHERE sent.seq = activity.seq), "
                "COALESCE((SELECT seconds FROM lasted WHERE lasted.seq = activity.seq), 0) "
                "FROM activity WHERE account = ? AND born = ? AND time > ? ORDER BY seq DESC",
                (user, born, _at(time.time() - self.days * DAY)),
            ).fetchall()
        return [
            Line(kind, at, device, title_id, homebrew, name, tuple(parts.split(",")) if parts else (), sent, seconds)
            for kind, at, device, title_id, homebrew, name, parts, sent, seconds in rows
        ]

    def downloads(self, asked: Mapping[str, Collection[str]]) -> dict[str, Downloaded]:
        """What devices downloaded, by account; an account that is not there, or while nothing is kept, is left out.
        `asked`: the devices of each account. The caller asks only for those whose user agreed to it."""
        born = {user: at for user in asked if (at := self.born(user)) is not None}
        with self._lock:
            if not self.on or self._db is None:
                return {}
            self.flush()
            devices = json.dumps(sorted({id_ for user in born for id_ in asked[user]}))
            went: dict[int, list[tuple[Content, str | None]]] = {}
            for seq, content, code, version, last in self._db.execute(
                "SELECT seq, content, code, version, last FROM sent WHERE seq IN (SELECT seq FROM activity "
                "WHERE kind = 'download' AND device_id IN (SELECT value FROM json_each(?)))",
                (devices,),
            ):
                went.setdefault(seq, []).append((Content(content, code, version), last))
            out = {user: Downloaded({}, self.whole_since(user)) for user in born}
            for seq, user, made, device, what, at in self._db.execute(
                "SELECT seq, account, born, device_id, COALESCE(title_id, homebrew), time FROM activity "
                "WHERE kind = 'download' AND time > ? AND device_id IN (SELECT value FROM json_each(?)) "
                "ORDER BY seq DESC",
                (_at(time.time() - self.days * DAY), devices),
            ):
                if what and made == born.get(user) and device in asked[user]:
                    out[user].lines.setdefault(device, []).append((seq, Download(what, at, tuple(went.get(seq, ())))))
        return out

    def whole_since(self, user: str = "") -> str | None:
        """From when on the list is whole, for everybody or for an account."""
        with self._lock:
            if not self.on or self._db is None:
                return None
            row = self._db.execute("SELECT MAX(since) FROM whole WHERE account IN ('', ?)", (user,)).fetchone()
        return str(row[0]) if row[0] else None

    def whole(self, user: str, born: str) -> list[tuple[StoredActivity, list[dict[str, Any]]]]:
        """Everything kept for the account made at `born`, newest first, for the copy its person takes: each line, and
        for a download what went of each version (`part`, `id`, `version_code`, `version`, `sent`, `last`; None: not
        known)."""
        with self._lock:
            if not self.on or self._db is None:
                return []
            self.flush()
            rows = self._db.execute(
                f"SELECT seq, {_COLUMNS} FROM activity WHERE account = ? AND born = ? AND time > ? ORDER BY seq DESC",  # noqa: S608
                (user, born, _at(time.time() - self.days * DAY)),
            ).fetchall()
            went: dict[int, list[dict[str, Any]]] = {}
            for seq, part, content, code, version, sent, last in self._db.execute(
                "SELECT seq, part, content, code, version, sent, last FROM sent "
                "WHERE seq IN (SELECT seq FROM activity WHERE account = ? AND born = ?) "
                "ORDER BY seq, part, content, code",
                (user, born),
            ):
                known = {"id": content or None, "version_code": code if code >= 0 else None, "version": version}
                went.setdefault(seq, []).append({"part": part, **known, "sent": sent, "last": last})
        return [(StoredActivity(*row[1:]), went.get(row[0], [])) for row in rows]

    def lasted(self, user: str, born: str) -> dict[str, float]:
        """How many seconds the downloads of the account made at `born` took, by the id of their line."""
        with self._lock:
            if not self.on or self._db is None:
                return {}
            self.flush()
            return dict(
                self._db.execute(
                    "SELECT id, seconds FROM activity JOIN lasted USING (seq) WHERE account = ? AND born = ?",
                    (user, born),
                ).fetchall()
            )

    def keep(self, accounts: Iterable[tuple[str, str]]) -> None:
        """Erases what is kept for accounts that are no longer there."""
        there = set(accounts)
        with self._lock:
            if self._db is None:
                return
            for name, born in self._db.execute(
                "SELECT account, born FROM activity UNION SELECT account, born FROM hours"
            ).fetchall():
                if (name, born) not in there:
                    self._db.execute("DELETE FROM activity WHERE account = ? AND born = ?", (name, born))
                    self._db.execute("DELETE FROM hours WHERE account = ? AND born = ?", (name, born))
            names = {name for name, _ in there} | {""}
            for (name,) in self._db.execute("SELECT account FROM whole").fetchall():
                if name not in names:
                    self._db.execute("DELETE FROM whole WHERE account = ?", (name,))

    def close(self) -> None:
        with self._lock:
            self.flush()
            if self._db is not None:
                self._db.close()
                self._db = None


@contextlib.contextmanager
def _writing(db: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Everything it does, or nothing."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")


def _insert(db: sqlite3.Connection, item: StoredActivity, born: str) -> int:
    row = (item.id, item.user, item.kind, item.time, item.device, item.device_id)
    what = (item.platform, item.title_id, item.homebrew, item.name)
    done = db.execute(
        f"INSERT INTO activity ({_COLUMNS}, born) VALUES (?,?,?,?,?,?,?,?,?,?,?)",  # noqa: S608
        (*row, *what, born),
    )
    return int(done.lastrowid or 0)
