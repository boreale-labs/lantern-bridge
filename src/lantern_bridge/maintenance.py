# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The maintenance of the bridge (Lantern spec § 4.4): the consoles are told that the server is being worked on, keep
their library, let their downloads wait and go on by themselves afterwards.

What the consoles are answered is the SDK's work (`lantern.server.maintenance`). Here is what an operator plans, kept in
``maintenance.sqlite3`` so that a restart neither ends it nor makes it longer, and what makes it begin and end at its
time. Only the consoles wait: the administration, the accounts' own pages, the status page, `/healthz` and the bridge's
own API never close, so an operator can always end it.

The file is looked at every `EVERY` seconds: `lantern-bridge maintenance` writes it from another process, and works
without the pages. `Keeper` outlives a settings reload, as the addresses of the files do: a console that was
downloading when the settings change goes on, within its time.

A maintenance ends at its `end` when it `resume`s by itself, else when somebody ends it; `LONGEST` after that hour (or
after its start, without one) it is over in any case: nobody forgets a closed server for a week.
"""

from __future__ import annotations

import json
import logging
import math
import os
import sqlite3
import threading
import time
import weakref
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol

from lantern.limits import NAME, printable
from lantern.server import Maintenance

from lantern_bridge.admin.i18n import LANGUAGES

log = logging.getLogger("lantern_bridge.maintenance")

FILE = "maintenance.sqlite3"
SCHEMA = 1
EVERY = 2.0  # seconds between two looks at the file and the clock
MARGIN = 5.0  # seconds before an hour at which what comes next is prepared
LONGEST = 86400.0  # how long one lasts without an end, or past the one it does not resume at
FURTHEST = 366 * 86400.0  # how far ahead one is planned
WIDEST = 7 * 86400.0  # the longest one with an end
GRACE, MOST_GRACE = 15 * 60, 24 * 3600  # seconds the downloads begun before go on for
KEEP = 90 * 86400.0  # those that are over
WARN = 86400  # how long before its start the people who want to hear of it are told
#: Consoles that come back in a minute; each ten more take a second more.
CROWD = 600

#: The words of the operator: one text for everybody, or one for each language.
Text = str | dict[str, str]

PLANNED, CHANGED, STARTED, ENDED, CANCELLED = (
    "maintenance_planned",
    "maintenance_changed",
    "maintenance_started",
    "maintenance_ended",
    "maintenance_cancelled",
)


class MaintenanceError(ValueError):
    """What was asked cannot be planned; the text says why."""


class MaintenanceMoved(MaintenanceError):
    """The maintenance is not the one that was looked at any more."""


class MaintenanceOff(RuntimeError):
    """The file cannot be used: written by a newer version, or not readable."""


class Tell(Protocol):
    """Writes a line of the journal (`History.event`)."""

    def __call__(self, kind: str, subject: str = "", detail: str = "", *, actor: str = "") -> object: ...


@dataclass(frozen=True, slots=True)
class Window:
    """A maintenance, planned or under way, times in Unix seconds."""

    id: int
    start: float
    end: float | None  # when the operator expects to be done
    resume: bool  # it is over at `end` by itself
    grace: int
    text: Text | None
    begun: bool = False
    warn: int | None = WARN  # seconds before its start at which people are told (maintenance_notices.py); None: never

    @property
    def over(self) -> float:
        """When it ends in any case."""
        if self.end is None:
            return self.start + LONGEST
        return self.end if self.resume else self.end + LONGEST

    def active(self, now: float) -> bool:
        return self.start <= now < self.over


@dataclass(frozen=True, slots=True)
class Kept:
    """A maintenance as the file has it, with what was told of it."""

    window: Window
    ended: float | None
    state: dict[str, Any]


def said(text: Text | None) -> Text | None:
    """The words as they are kept; None when there are none."""
    if text is None or isinstance(text, str):
        words = {"": text or ""}
    else:
        if unknown := sorted(set(text) - set(LANGUAGES)):
            raise MaintenanceError(f"text: no language {unknown[0][:16]!a}; there are {', '.join(LANGUAGES)}")
        words = dict(text)
    words = {code: " ".join(told.split()) for code, told in words.items()}
    words = {code: told for code, told in words.items() if told}
    for told in words.values():
        if printable(told, NAME) != told:
            raise MaintenanceError(f"text: {NAME} bytes at most in each language, without control characters")
    return words.get("") or words or None


def spread(consoles: int) -> int:
    """Over how many seconds this many consoles come back: about ten a second."""
    return min(3600, 60 + max(0, math.ceil((consoles - CROWD) / 10)))


# -- the file ------------------------------------------------------------------------------------------------------


class Store:
    """The maintenances, one line each; `ended` is empty for the one planned or under way."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._db: sqlite3.Connection | None = None
        self.locked: str | None = None  # why the file cannot be used
        try:
            self._db = self._open()
        except (OSError, sqlite3.Error, MaintenanceOff) as error:
            self.locked = str(error) if isinstance(error, MaintenanceOff) else f"{path.name}: {type(error).__name__}"
            log.warning("no maintenance can be planned: %s", self.locked)

    def _open(self) -> sqlite3.Connection:
        os.close(os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600))  # SQLite gives its journal the same mode
        db = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
        try:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA:
                raise MaintenanceOff(f"{self.path.name} is of schema {version}, this version reads up to {SCHEMA}")
            if version < SCHEMA:
                with db:
                    db.execute(
                        "CREATE TABLE IF NOT EXISTS windows (id INTEGER PRIMARY KEY, start REAL NOT NULL, stop REAL, "
                        "resume INTEGER NOT NULL, grace INTEGER NOT NULL, text TEXT, begun INTEGER NOT NULL, "
                        "ended REAL, warn INTEGER, state TEXT)"
                    )
                    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS one ON windows (ended IS NULL) WHERE ended IS NULL")
                    db.execute(f"PRAGMA user_version = {SCHEMA}")
            elif len(self._columns(db)) < 2:
                # To be removed before the first release: no released bridge wrote a file without them.
                with db:
                    db.execute("BEGIN IMMEDIATE")  # the command line may open it at the same time
                    if len(self._columns(db)) < 2:
                        db.execute(f"ALTER TABLE windows ADD COLUMN warn INTEGER DEFAULT {WARN}")
                        db.execute("ALTER TABLE windows ADD COLUMN state TEXT")
        except BaseException:
            db.close()
            raise
        return db

    @staticmethod
    def _columns(db: sqlite3.Connection) -> set[str]:
        return {str(row[1]) for row in db.execute("PRAGMA table_info(windows)")} & {"warn", "state"}

    @property
    def ready(self) -> sqlite3.Connection:
        if self._db is None:
            raise MaintenanceOff(self.locked or f"{self.path.name} is closed")
        return self._db

    def current(self) -> Window | None:
        """The one planned or under way, or whose hour has just passed."""
        row = self.ready.execute(f"SELECT {_COLUMNS} FROM windows WHERE ended IS NULL").fetchone()  # noqa: S608
        return _window(row) if row is not None else None

    def told(self, since: float) -> list[Kept]:
        """The one there is, and those that ended since then of which something was told; the latest first."""
        rows = self.ready.execute(
            f"SELECT {_COLUMNS}, ended, state FROM windows "  # noqa: S608
            "WHERE ended IS NULL OR (ended >= ? AND state IS NOT NULL) ORDER BY id DESC",
            (since,),
        )
        return [Kept(_window(row[:8]), row[8], json.loads(row[9]) if row[9] else {}) for row in rows]

    def note(self, ident: int, state: dict[str, Any]) -> None:
        """What was told of it."""
        with self.ready as db:
            db.execute("UPDATE windows SET state=? WHERE id=?", (json.dumps(state), ident))

    def write(self, window: Window, now: float) -> None:
        """Adds it (id 0), or changes it."""
        text = json.dumps(window.text, ensure_ascii=False) if window.text else None
        values = (window.start, window.end, window.resume, window.grace, text, window.begun, window.warn)
        with self.ready as db:
            if window.id:
                db.execute(
                    "UPDATE windows SET start=?, stop=?, resume=?, grace=?, text=?, begun=?, warn=? WHERE id=?",
                    (*values, window.id),
                )
            else:
                db.execute(
                    "INSERT INTO windows (start, stop, resume, grace, text, begun, warn) VALUES (?,?,?,?,?,?,?)", values
                )
                db.execute("DELETE FROM windows WHERE ended < ?", (now - KEEP,))

    def begin(self, ident: int) -> bool:
        """Whether this is what notes that it began: one process does, once."""
        with self.ready as db:
            return db.execute("UPDATE windows SET begun=1 WHERE id=? AND begun=0", (ident,)).rowcount == 1

    def finish(self, ident: int, at: float) -> bool:
        with self.ready as db:
            return db.execute("UPDATE windows SET ended=? WHERE id=? AND ended IS NULL", (at, ident)).rowcount == 1

    def last(self) -> tuple[float, float] | None:
        """The last one that took place and is over: from when to when."""
        row = self.ready.execute(
            "SELECT start, ended FROM windows WHERE begun=1 AND ended IS NOT NULL ORDER BY ended DESC LIMIT 1"
        ).fetchone()
        return (row[0], row[1]) if row is not None else None

    def close(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None


_COLUMNS = "id, start, stop, resume, grace, text, begun, warn"


def _window(row: tuple[Any, ...]) -> Window:
    ident, start, end, resume, grace, text, begun, warn = row
    return Window(ident, start, end, bool(resume), grace, json.loads(text) if text else None, bool(begun), warn)


# -- the bridge's side -----------------------------------------------------------------------------------------------


class Door(Maintenance):
    """The SDK's maintenance, one for the life of the bridge. A server built anew with other settings listens to it in
    turn; one that is gone is forgotten."""

    def __init__(self, *, clock: Callable[[], float] = time.time) -> None:
        super().__init__(clock=clock)
        self._servers: list[weakref.WeakMethod[Callable[[bool, int], object]]] = []
        super().listen(self._relay)

    def listen(self, told: Callable[[bool, int], object]) -> None:
        self._servers = [one for one in self._servers if one() is not None] + [weakref.WeakMethod(told)]

    def _relay(self, active: bool, over: int) -> None:
        for one in self._servers:
            if (told := one()) is not None:
                told(active, over)


class Keeper:
    """What the bridge does of the maintenances; the command line has one too, without a server behind it."""

    def __init__(self, state_dir: Path, *, clock: Callable[[], float] = time.time) -> None:
        self.store = Store(state_dir / FILE)
        self.clock = clock
        self.door = Door(clock=clock)
        self.tell: Tell = lambda *_, **__: None  # the journal
        self.consoles: Callable[[], int] = lambda: 0  # how many are paired
        self.herald: Callable[[], object] = lambda: None  # tells people; called at each look at the clock
        self.waited: set[str] = set()  # the accounts a console of which was just told to wait
        self._lock = threading.RLock()
        self._now: Window | None = None  # as of the last look
        self._last: tuple[float, float] | None = None
        #: Whether consoles are sent to a mirror: those go on, and the grants that open them; the application sets it.
        self.mirrored: Callable[[], bool] = lambda: False
        self._given: tuple[Window, bool, bool, bool] | None = None  # what the door was last given
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- what there is ---------------------------------------------------------------------------------------------

    @property
    def window(self) -> Window | None:
        """The one planned or under way, as of the last look."""
        window = self._now
        return window if window is not None and self.clock() < window.over else None

    @property
    def last(self) -> tuple[float, float] | None:
        """The last one that took place and is over: from when to when."""
        return self._last

    @property
    def active(self) -> bool:
        return (window := self.window) is not None and window.active(self.clock())

    def covers(self, at: float) -> bool:
        """Whether a maintenance was under way then: this one, or the last."""
        window, last = self._now, self._last
        return (window is not None and window.active(at)) or (last is not None and last[0] <= at < last[1])

    @property
    def opened(self) -> float:
        """Since when the bridge is out of maintenance; infinity during one. What goes wrong meanwhile is likely the
        work itself: whoever tells people of it counts from here."""
        window, now = self._now, self.clock()
        if window is not None and window.start <= now:
            return math.inf if now < window.over else window.over
        return self._last[1] if self._last is not None else 0.0

    # -- what an operator does ---------------------------------------------------------------------------------------

    def plan(
        self,
        start: float | None = None,
        end: float | None = None,
        *,
        lasts: float | None = None,
        resume: bool = True,
        grace: int = GRACE,
        text: Text | None = None,
        warn: int | None = WARN,
        by: str = "",
        seen: int | None = None,
    ) -> Window:
        """Plans a maintenance, or changes the one there is. Without a `start`: now, or since when it is under way.
        `lasts` stands for an `end`, from the start, or from now when it is under way. `warn`: how long before its
        start those who want to hear of it are told, None for never. `seen`: the id of the one that
        was looked at, 0 for none; nothing is changed when there is another by now."""
        with self._lock:
            now = self.clock()
            was = self._read(now)
            self._same(was, seen)
            going = was if was is not None and was.active(now) else None
            if going is not None:
                if start is not None and abs(start - going.start) >= 1:
                    raise MaintenanceError("the maintenance is under way: its start no longer changes")
                start = going.start
            elif start is None or now - 60 <= start < now:  # the minute that was just typed
                start = now
            if start < now and going is None:
                raise MaintenanceError("the start is past")
            if lasts is not None:
                end = max(start, now) + lasts
            if start > now + FURTHEST:
                raise MaintenanceError("a maintenance is planned a year ahead at most")
            if end is None and start + LONGEST <= now:
                raise MaintenanceError("without an end it lasts a day at most, and that day is over: give one")
            if end is not None and end <= max(start, now):
                raise MaintenanceError("the end comes after the start, and is still to come")
            if end is not None and end - start > WIDEST:
                raise MaintenanceError("a maintenance lasts seven days at most")
            if not 0 <= grace <= MOST_GRACE:
                raise MaintenanceError("the downloads go on for 24 hours at most")
            if warn is not None and not 0 <= warn <= FURTHEST:
                raise MaintenanceError("people are told a year ahead at most")
            window = Window(was.id if was else 0, start, end, resume, grace, said(text), start <= now, warn)
            if window == was:
                return window
            self.store.write(window, now)
            when = time.strftime("for %Y-%m-%d %H:%M UTC", time.gmtime(start))
            if window.begun and going is None:
                self.tell(STARTED, actor=by)
            else:
                self.tell(CHANGED if was is not None else PLANNED, detail="" if window.begun else when, actor=by)
            self._look(now)
            return self._now or window

    @staticmethod
    def _same(window: Window | None, seen: int | None) -> None:
        if seen is not None and seen != (window.id if window is not None else 0):
            raise MaintenanceMoved("the maintenance is not the one that was looked at any more")

    def extend(self, seconds: float, by: str = "", *, seen: int | None = None) -> Window:
        """The one under way ends that much later: later than its end, or than now once that is past."""
        with self._lock:
            now = self.clock()
            window = self._read(now)
            self._same(window, seen)
            if window is None or window.end is None or not window.active(now):
                raise MaintenanceMoved("no maintenance with an end is under way")
            end = max(window.end, now) + seconds
            return self.plan(
                end=end, resume=window.resume, grace=window.grace, text=window.text, warn=window.warn, by=by
            )

    def stop(self, by: str = "", *, seen: int | None = None) -> Window | None:
        """Ends the one under way, or calls off the one planned; gives it back, None when there was none."""
        with self._lock:
            now = self.clock()
            window = self._read(now)
            if window is not None:
                self._same(window, seen)
            if window is None or not self.store.finish(window.id, now):
                self._look(now)
                return None
            self.tell(ENDED if window.active(now) else CANCELLED, actor=by)
            self._look(now)
            return window

    # -- the time that passes ----------------------------------------------------------------------------------------

    def _read(self, now: float) -> Window | None:
        """The one planned or under way, once the one whose time is up was closed."""
        window = self.store.current()
        if window is None or now < window.over:
            return window
        if self.store.finish(window.id, window.over) and window.begun:
            self.tell(ENDED)
        return None

    def turn(self) -> None:
        """Follows the file and the clock."""
        with self._lock:
            try:
                self._look(self.clock())
                self._told()
            except MaintenanceOff:
                pass  # said once, when the file was opened
            except (sqlite3.Error, ValueError, TypeError) as error:  # what is known stands
                log.error("the maintenance could not be followed: %s", type(error).__name__)

    def _told(self) -> None:
        try:
            self.herald()
        except Exception:  # the maintenance begins and ends all the same
            log.exception("people could not be told of the maintenance")

    def _look(self, now: float) -> None:
        window = self._read(now)
        if window is not None and window.start <= now and self.store.begin(window.id):
            self.tell(STARTED)
        self._now, self._last = window, self.store.last()
        if window is None:
            if self._given is not None:
                self._given = None
                self.door.stop()
            return
        # Given again just before it starts, for the consoles there are by then, and just before an end that is not
        # one: the door would open by itself at the hour it was given.
        soon = now >= window.start - MARGIN
        late = window.end is not None and not window.resume and now >= window.end - MARGIN
        mirrored = self.mirrored()
        given = (replace(window, begun=False), soon, late, mirrored)
        if given == self._given:
            self.door.follow()  # it began: the streams are told
            return
        self.door.plan(
            window.start,
            None if late else window.end,
            window.text,
            grace=window.grace,
            spread=spread(self.consoles()),
            longest=window.over - window.start,
            open=("events", "peers", "offline") if mirrored else ("events",),
        )
        self._given = given

    def start(self) -> None:
        """Follows them in a thread of its own; once for the life of the bridge."""
        if self._thread is None and self.store.locked is None:
            self._thread = threading.Thread(target=self._run, name="lantern-bridge-maintenance", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(EVERY):
            self.turn()

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
        with self._lock:
            self.store.close()
