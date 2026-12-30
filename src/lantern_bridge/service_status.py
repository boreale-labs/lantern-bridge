# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The status page: does each service of the bridge work, since when, and what went wrong lately.

What is wrong is decided by ``health.py`` alone, which the home page, MQTT and `/healthz` read too: here a check
becomes a service that a person knows by its name, in plain words. Nobody's name, no address, path, version or error is
in a `Service`; the id of a source is there for the operators only (`source`), the page of an account says "Source 2".

`Board` looks every 30 seconds, and at once when the journal says that something broke or came back, in one thread; the
pages read what it last saw: a thousand visitors ask nothing of the disk nor of a source. It writes each change of
state in ``status.sqlite3``, from which come "since when", the incidents and the last thirty days, kept 90 days.

A new kind of service is one more function in `_READERS`; a route of an API gives `Board.look()`.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from lantern_bridge import health
from lantern_bridge.config import RommSource

if TYPE_CHECKING:
    from lantern_bridge.history import Event
    from lantern_bridge.runtime import Runtime

log = logging.getLogger("lantern_bridge.status")

FILE = "status.sqlite3"
SCHEMA = 1
EVERY = 30.0  # seconds between two looks
KEEP = 90 * 86400.0
SHOWN = 30 * 86400.0  # the incidents a page goes back to
MOST = 10  # incidents on a page
DAYS = 30  # as many marks in the strip of a service, one for each last 24 hours
SHORT = 300.0  # a trouble that lasted less is not an incident, nor is a stop of the bridge (a restart, an update)

OK, PART, DOWN, WAIT, OFF = "ok", "part", "down", "wait", "off"
_TROUBLE = (PART, DOWN)
_STATE = {health.OK: OK, health.WARN: PART, health.FAIL: DOWN}
#: The bridge itself, in the incidents only: while it is stopped, nothing else can be said.
BRIDGE = "bridge"
#: The lines of the journal after which something here may have changed: it is looked at without waiting.
_TURNS = frozenset(
    (
        "scan",
        "source_down",
        "source_up",
        "source_degraded",
        "source_recovered",
        "index_corrupt",
        "index_rebuilt",
        "backup_done",
        "backup_sent",
        "backup_failed",
        "webhook_off",
        "connection_down",
        "connection_up",
        "mirror_down",
        "mirror_up",
        "maintenance_started",
        "maintenance_ended",
    )
)

#: The groups of the page, in its order (English, translated by the page).
GROUPS = ("What you use", "The games", "Behind the scenes")
_USED, _GAMES, _BEHIND = range(3)


@dataclass(frozen=True, slots=True)
class Service:
    key: str  # what the history is kept under
    group: int
    name: str  # English; may hold {n}, the number of a source
    state: str
    text: str = ""  # English: what it means for the reader
    n: int = 0
    source: str = ""  # the id of a source or the name of a mirror, for the operators only
    href: str = ""  # the page of the administration that has the details
    inside: bool = False  # when it is off, only the operators are told
    since: float | None = None


@dataclass(frozen=True, slots=True)
class Incident:
    key: str
    worst: str
    began: float
    ended: float | None  # None: it goes on


@dataclass(frozen=True, slots=True)
class Past:
    """The last thirty days of a service. A time nobody looked at is not counted, as working nor as failing."""

    days: tuple[str, ...]  # the worst of each last 24 hours, the oldest first; empty when nothing is known of them
    works: float  # the share of the time known without a trouble that lasted, never rounded up to 1


@dataclass(frozen=True, slots=True)
class Snapshot:
    at: float
    services: tuple[Service, ...]
    incidents: tuple[Incident, ...]
    followed: float  # the incidents are known from this moment on
    past: Mapping[str, Past] = field(default_factory=dict)  # by service; none for one that is new here

    @property
    def state(self) -> str:
        """The whole: `down` when what people come for is, `part` when anything else has a trouble."""
        states = {s.key: s.state for s in self.services}
        if DOWN in (states.get("library"), states.get("downloads")):
            return DOWN
        if any(state in _TROUBLE for state in states.values()):
            return PART
        return WAIT if WAIT in states.values() else OK

    def grouped(self) -> list[tuple[str, list[Service]]]:
        """The services that are on, by group."""
        on = [s for s in self.services if s.state != OFF]
        return [(name, found) for i, name in enumerate(GROUPS) if (found := [s for s in on if s.group == i])]

    def off(self, operator: bool) -> list[Service]:
        return [s for s in self.services if s.state == OFF and (operator or not s.inside)]

    def told(self) -> list[tuple[Incident, Service | None]]:
        """The incidents with their service; None for the bridge itself. Those of a source that was removed are left
        out: nothing on the page is called that any more."""
        known = {s.key: s for s in self.services}
        return [(i, known.get(i.key)) for i in self.incidents if i.key == BRIDGE or i.key in known][:MOST]


# -- what each service says ---------------------------------------------------------------------------------------

Checks = Mapping[str, str]  # the name of a check -> its status


def _web(runtime: Runtime, checks: Checks) -> list[Service]:
    """Whoever reads this has them: these two have no check of their own, the answer is the check."""
    ready = OK if runtime.listed else WAIT
    return [
        Service("web", _USED, "Web pages", OK, "These pages answer."),
        Service(
            "consoles",
            _USED,
            "Console access",
            ready,
            "Consoles can connect." if ready == OK else "The bridge is starting.",
            href="/admin/devices",
        ),
    ]


def _source_state(runtime: Runtime, checks: Checks, source: str) -> str:
    seen = runtime.stats.sources.get(source)
    status = checks.get(f"source:{source}", health.OK)
    if status == health.WARN and (seen is None or seen.reachable is None) and not (seen and seen.degraded):
        return WAIT  # not read yet: nothing is wrong
    return PART if status == health.OK and f"scan:{source}" in checks else _STATE[status]


def _chosen(runtime: Runtime) -> bool:
    """Whether a homebrew of a source is offered."""
    service = runtime.homebrew_sources
    return service is not None and any(service.served[key] for key in service.shelves)


def _library(runtime: Runtime, checks: Checks) -> list[Service]:
    # A friend's bridge is no part of what this one promises: what it does is on the page of the linked bridges
    sources = [s for s in runtime.config.sources if s.id not in runtime.friends]
    states = {s.id: _source_state(runtime, checks, s.id) for s in sources}
    index = checks.get("index", health.OK)
    # A RomM read for its sheets alone has no file to give
    giving = [states[s.id] for s in sources if not (isinstance(s, RommSource) and not s.files)]
    href = "/admin/library"
    if index == health.FAIL:
        library = Service("library", _GAMES, "Library", DOWN, "The list of games cannot be read.", href=href)
    elif not sources and not runtime.config.homebrew and not _chosen(runtime):
        library = Service("library", _GAMES, "Library", OFF, href=href)
    elif not runtime.listed:
        library = Service("library", _GAMES, "Library", WAIT, "The games are being read.", href=href)
    else:
        library = Service("library", _GAMES, "Library", OK, "The list of games is up to date.", href=href)
        if any(state in (PART, DOWN) for state in states.values()):
            library = replace(library, state=PART, text="The newest games may be missing.")

    downloads = Service("downloads", _USED, "Downloads", OFF, href="/admin/activity")
    if giving:
        bad = [state for state in giving if state in _TROUBLE]
        if index == health.FAIL or all(state == DOWN for state in giving):
            downloads = replace(downloads, state=DOWN, text="No game can be downloaded for now.")
        elif bad:
            downloads = replace(downloads, state=PART, text="Some games may not download, or only slowly.")
        elif all(state == WAIT for state in giving):
            downloads = replace(downloads, state=WAIT, text="The games are being read.")
        else:
            downloads = replace(downloads, state=OK, text="Games can be downloaded.")

    said = {
        OK: "It answers.",
        PART: "It is slow, or does not always answer.",
        DOWN: "It does not answer: its games are not available for now.",
        WAIT: "It is being read.",
    }
    each = [
        Service(
            f"source:{s.id}",
            _GAMES,
            "Source {n}" if len(sources) > 1 else "Source of the games",
            states[s.id],
            said[states[s.id]],
            n=n,
            source=s.id,
            href="/admin/sources",
        )
        for n, s in enumerate(sources, 1)
    ]
    return [downloads, library, *each]


def _mirrors(runtime: Runtime, checks: Checks) -> list[Service]:
    """The machines that give games in the place of this one. Without them games still come, from here."""
    said = {
        OK: "It gives games in the place of the bridge.",
        PART: "It does not work for now: the bridge gives the games itself.",
        WAIT: "It is getting ready.",
        OFF: "",
    }
    found = runtime.mirrors.accepted() if runtime.mirrors is not None else []
    out = []
    for n, one in enumerate(found, 1):
        checked = checks.get(f"mirror:{one.device}")
        state = OFF if checked is None else PART if checked != health.OK else OK if one.reached else WAIT
        name = "Mirror {n}" if len(found) > 1 else "Mirror"
        key = f"mirror:{one.device}"
        out.append(Service(key, _GAMES, name, state, said[state], n, one.name, "/admin/mirrors", inside=True))
    return out


def _checked(  # noqa: PLR0917 (a line of a table, in the order of the page)
    key: str, group: int, name: str, status: str | None, good: str, bad: str, href: str, *, inside: bool = False
) -> Service:
    """A service that one check speaks for; `status` None: it is off."""
    state = OFF if status is None else _STATE[status]
    return Service(key, group, name, state, "" if state == OFF else good if state == OK else bad, 0, "", href, inside)


def _extras(runtime: Runtime, checks: Checks) -> list[Service]:
    """What the bridge adds to the games."""
    return [
        _checked(
            "atlas",
            _GAMES,
            "Game details",
            checks.get("atlas"),
            "Covers and descriptions are up to date.",
            "Covers and descriptions may be missing or old.",
            "/admin/config/atlas",
        ),
        _checked(
            "homebrew",
            _GAMES,
            "Homebrew",
            checks.get("homebrew"),
            "New versions come in by themselves.",
            "New versions may come late.",
            "/admin/homebrew",
        ),
    ]


def _people(runtime: Runtime, checks: Checks) -> list[Service]:
    config = runtime.config
    out = []
    for key, name, on, good, href in (
        ("messages", "Messages", config.messages.enabled, "Messages go through.", "/admin/messages"),
        ("requests", "Game requests", config.requests.enabled, "You can ask for a game.", "/admin/requests"),
        (
            "pickups",
            "Games sent to a console",
            config.pickups.enabled,
            "You can send a game to your consoles.",
            "/admin/config/pickups",
        ),
        (
            "app-backups",
            "App backups",
            config.app_backups.enabled,
            "Your apps can keep their backups here.",
            "/admin/app-backups",
        ),
    ):
        state = OFF if not on else DOWN if f"store-{key}" in checks else OK
        text = {OFF: "", OK: good, DOWN: "This does not work for now."}[state]
        out.append(Service(key, _USED, name, state, text, href=href if on else f"/admin/config/{key}"))
    return out


def _behind(runtime: Runtime, checks: Checks) -> list[Service]:
    config = runtime.config
    index = _checked(
        "database",
        _BEHIND,
        "Database",
        checks.get("index"),
        "It reads well.",
        "It is damaged, or was just repaired.",
        "/admin/logs",
    )
    mqtt = _checked(
        "mqtt",
        _BEHIND,
        "Home Assistant (MQTT)",
        checks.get("mqtt") if config.mqtt is not None else None,
        "The link is up.",
        "The link is cut.",
        "/admin/config/integrations",
        inside=True,
    )
    if config.mqtt is not None and "mqtt" not in checks:
        mqtt = replace(mqtt, state=WAIT, text="The link is being made.")
    elif mqtt.state == PART:  # it is up or it is not
        mqtt = replace(mqtt, state=DOWN)
    return [
        index,
        _checked(
            "storage",
            _BEHIND,
            "Storage",
            checks.get("disk"),
            "There is enough room.",
            "There is little room left.",
            "/admin/config/speed",
        ),
        _checked(
            "backup",
            _BEHIND,
            "Backup",
            checks.get("backup"),
            "The last one went well.",
            "The last one is late, or did not go well.",
            "/admin/config/backup",
            inside=True,
        ),
        mqtt,
        _checked(
            "alerts",
            _BEHIND,
            "Alerts",
            checks.get("alerts"),
            "The last one left.",
            "The last one did not leave.",
            "/admin/config/notifications",
            inside=True,
        ),
        _checked(
            "webhooks",
            _BEHIND,
            "Webhooks",
            checks.get("webhooks"),
            "The calls are taken.",
            "Some calls are not taken.",
            "/admin/config/webhooks",
            inside=True,
        ),
        _checked(
            "mail",
            _BEHIND,
            "E-mail",
            checks.get("mail"),
            "The messages leave.",
            "The messages wait: the service does not take them.",
            "/admin/config/mail",
            inside=True,
        ),
        _checked(
            "signin",
            _USED,
            "Sign-in with your usual account",
            checks.get("signin"),
            "The provider answers.",
            "The provider does not answer: sign in with your password.",
            "/admin/connections",
            inside=True,
        ),
    ]


_READERS: tuple[Callable[[Runtime, Checks], list[Service]], ...] = (_web, _library, _mirrors, _people, _extras, _behind)


def services(runtime: Runtime, now: float | None = None) -> list[Service]:
    """Every service as it is now, without the history."""
    checks = {check.name: check.status for check in health.run(runtime, now)}
    return [service for read in _READERS for service in read(runtime, checks)]


# -- what is remembered ---------------------------------------------------------------------------------------------


class Book:
    """The states each service went through: one line each, `ended` empty for the one it is in."""

    def __init__(self, path: Path, now: float) -> None:
        self._db: sqlite3.Connection | None = None
        try:
            db = sqlite3.connect(path, check_same_thread=False)
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA:  # written by a newer bridge: left alone, nothing is read or written
                log.warning("%s is of a newer version: the history of the services is off", path.name)
                db.close()
                return
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS spells (service TEXT, state TEXT, began REAL, ended REAL)")
                db.execute("CREATE TABLE IF NOT EXISTS beat (at REAL, followed REAL)")
                if db.execute("SELECT 1 FROM beat").fetchone() is None:
                    db.execute("INSERT INTO beat VALUES (?, ?)", (now, now))
                db.execute(f"PRAGMA user_version = {SCHEMA}")
            self._db = db
        except sqlite3.Error as error:
            log.warning("the history of the services is off: %s", error)

    def write(self, found: Iterable[Service], now: float, planned: Callable[[float], bool] = lambda _at: False) -> None:
        """Notes what changed since the last look. A long time without one is a stop of the bridge. A trouble that
        comes while the bridge is in maintenance (`planned`) is no incident: it is one if it is still there after."""
        if self._db is None:
            return
        # What is still being read keeps the state it had: a restart is not a change
        work = planned(now)
        states = {s.key: WAIT if work and s.state in _TROUBLE else s.state for s in found}
        with self._db as db:
            (beat,) = db.execute("SELECT at FROM beat").fetchone()
            if now - beat > SHORT:
                db.execute("UPDATE spells SET ended = ? WHERE ended IS NULL", (beat,))
                if not planned(beat):
                    db.execute("INSERT INTO spells VALUES (?, ?, ?, ?)", (BRIDGE, DOWN, beat, now))
            was = dict(db.execute("SELECT service, state FROM spells WHERE ended IS NULL").fetchall())
            for key in was.keys() | states.keys():
                state = states.get(key, OFF)
                if state == WAIT or state == was.get(key, OFF):
                    continue
                db.execute("UPDATE spells SET ended = ? WHERE service = ? AND ended IS NULL", (now, key))
                if state != OFF:
                    db.execute("INSERT INTO spells VALUES (?, ?, ?, NULL)", (key, state, now))
            db.execute("DELETE FROM spells WHERE ended < ?", (now - KEEP,))
            db.execute("UPDATE beat SET at = ?", (now,))

    def since(self) -> dict[str, tuple[str, float]]:
        """The state each service is in, and from when."""
        if self._db is None:
            return {}
        rows = self._db.execute("SELECT service, state, began FROM spells WHERE ended IS NULL")
        return {key: (state, began) for key, state, began in rows}

    def followed(self, now: float) -> float:
        row = self._db.execute("SELECT followed FROM beat").fetchone() if self._db is not None else None
        return max(row[0] if row is not None else now, now - SHOWN)

    def incidents(self, now: float) -> list[Incident]:
        """The troubles that lasted, the newest first. A service that was slow, then down, had one."""
        if self._db is None:
            return []
        lasted = (i for i in self._troubles() if (i.ended or now) - i.began >= SHORT and (i.ended or now) > now - SHOWN)
        return sorted(lasted, key=lambda i: (i.ended is not None, -i.began))

    def _troubles(self) -> list[Incident]:
        """Every trouble, however short, service by service."""
        if self._db is None:
            return []
        rows = self._db.execute(
            "SELECT service, state, began, ended FROM spells WHERE state IN (?, ?) ORDER BY service, began", _TROUBLE
        )
        out: list[Incident] = []
        for key, state, began, ended in rows:
            last = out[-1] if out else None
            if last is not None and last.key == key and last.ended == began:
                out[-1] = replace(last, worst=DOWN if DOWN in (state, last.worst) else PART, ended=ended)
            else:
                out.append(Incident(key, state, began, ended))
        return out

    def past(self, now: float) -> dict[str, Past]:
        """The last thirty days of each service: what the incidents say, day by day."""
        if self._db is None:
            return {}
        first = now - SHOWN
        known: dict[str, list[tuple[float, float]]] = {}
        rows = self._db.execute(
            "SELECT service, began, COALESCE(ended, ?) FROM spells WHERE COALESCE(ended, ?) > ? AND service != ?",
            (now, now, first, BRIDGE),
        )
        for key, began, ended in rows:
            known.setdefault(key, []).append((max(began, first), ended))
        wrong: dict[str, list[Incident]] = {}
        for one in self.incidents(now):
            wrong.setdefault(one.key, []).append(one)
        return {key: _past(spans, wrong.get(key, ()), first, now) for key, spans in known.items()}

    def close(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None


def _past(known: Sequence[tuple[float, float]], wrong: Sequence[Incident], first: float, now: float) -> Past:
    days = []
    for n in range(DAYS):
        start, end = first + n * 86400.0, first + (n + 1) * 86400.0
        worst = {one.worst for one in wrong if one.began < end and (one.ended or now) > start}
        seen = any(began < end and ended > start for began, ended in known)
        days.append(DOWN if DOWN in worst else PART if worst else OK if seen else "")
    lost = sum((one.ended or now) - max(one.began, first) for one in wrong)
    # A stop of the bridge in the middle of a trouble is in neither: what was looked at is never less than what failed
    total = max(sum(ended - began for began, ended in known), lost)
    share = 1 - lost / total if total > 0 else 1.0
    return Past(tuple(days), int(share * 1000) / 1000)


class Board:
    def __init__(self, runtime: Runtime) -> None:
        self._runtime = runtime
        self._lock = threading.Lock()
        self._book = Book(runtime.state_dir / FILE, time.time())
        self._last: Snapshot | None = None
        self._turn = threading.Event()  # something changed since the last look
        runtime.history.listeners.append(self._heard)

    def _heard(self, event: Event) -> None:
        if event.kind in _TURNS:
            self._turn.set()

    def look(self) -> Snapshot:
        """What the last look saw, unless something turned since. Only a bridge whose thread does not run (or not yet)
        looks for the asker otherwise."""
        last = self._last
        if last is None or self._turn.is_set() or time.time() - last.at > 2 * EVERY:
            with self._lock:
                last = self._last
                if last is None or self._turn.is_set() or time.time() - last.at > 2 * EVERY:
                    last = self._see(time.time())
        return last

    def refresh(self, now: float | None = None) -> Snapshot:
        with self._lock:
            return self._see(time.time() if now is None else now)

    def _see(self, now: float) -> Snapshot:
        self._turn.clear()  # first: a turn during the look asks for another
        found = services(self._runtime, now)
        since: dict[str, tuple[str, float]] = {}
        incidents: list[Incident] = []
        followed = now
        past: dict[str, Past] = {}
        try:
            maintenance = self._runtime.maintenance
            self._book.write(found, now, *([maintenance.covers] if maintenance is not None else []))
            since, incidents, followed = self._book.since(), self._book.incidents(now), self._book.followed(now)
            past = self._book.past(now)
        except sqlite3.Error as error:  # what is now is still said, without its past
            log.warning("the history of the services could not be kept: %s", error)
        dated = (
            replace(s, since=since[s.key][1]) if s.key in since and since[s.key][0] == s.state else s for s in found
        )
        self._last = Snapshot(now, tuple(dated), tuple(incidents), followed, past)
        return self._last

    def run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self.refresh()
            except Exception:
                log.exception("the state of the services could not be read")
            self._turn.wait(EVERY)

    def wake(self) -> None:
        """Ends the wait of the thread: something turned, or the bridge stops."""
        self._turn.set()

    def close(self) -> None:
        with self._lock:
            self._book.close()
