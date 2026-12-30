# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Tells the operators what goes wrong on the bridge, from the problems ``problems.py`` follows: one notice when a
problem begins, one when it is over (``notices.py`` carries them where each operator chose).

A flood is worse than silence, so:

- one that is not known by its first minutes waits `HOLD` seconds: a source that blinks tells nobody anything. A backup
  that failed, a full disk and a damaged index do not blink, and are told at once;
- each time a problem was told to be over within the last day, the next end waits longer (`CALM`): one that comes and
  goes for a week is a few notices a day, whatever its rhythm;
- during a maintenance (``maintenance.py``) a problem is likely the work itself: it is told if it still lasts `HOLD`
  seconds after, but for those that are true from the start;
- one that is over before its notice left (quiet hours) sends none, and stays in the list.

What waits for somebody (requests, messages, consoles) and a newer version have subjects of their own, and are not
told here. A problem that gets worse, a slow source that stops answering, is told again to those who want to know that.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from lantern_bridge.notices import BEGAN, OPERATOR, OVER, SUBJECTS, Notices, Reader, problems_of
from lantern_bridge.problems import Alert, Problem, ProblemsOff, Seen, Watch

log = logging.getLogger("lantern_bridge.alerts")

SOURCE, DISK, BACKUP, INDEX, TROUBLE = "source_down", "disk_full", "backup_failed", "index_corrupt", "trouble"
#: Seconds a problem lasts before anybody is told, but for those that are true from the start.
HOLD = 600.0
AT_ONCE = (DISK, BACKUP, INDEX)
#: Seconds one must be over for before that is told, by the number of times it was in the last day.
CALM = (0.0, 3600.0, 6 * 3600.0, 86400.0)
_DAY = 86400.0
#: The keys of the problems that are told under a subject of their own (notice_events.py).
ELSEWHERE = ("pairings", "requests", "messages", "missed", "update")
_BACKUP_FAILS = ("The scheduled backup failed", "The last backup is old", "The copy did not leave this machine")


def subject_of(seen: Seen) -> str:
    """Under which subject a problem is told."""
    kind = seen.key.partition(":")[0]
    if kind == "source" and seen.level == "bad":
        return SOURCE
    if kind == "disk":
        return DISK
    if kind == "index" and seen.level == "bad":
        return INDEX
    if kind == "backup" and seen.text in _BACKUP_FAILS:  # one that has not run yet did not fail
        return BACKUP
    return TROUBLE


@dataclass(frozen=True, slots=True)
class Told:
    """A problem as a line of the list or an e-mail says it."""

    text: str
    began: float
    ended: float | None
    key: str


class Alerts:
    """One for each server that is built; what was told is in ``problems.sqlite3``."""

    def __init__(self, watch: Watch, notices: Notices, sees: Callable[[Reader, Problem], bool]) -> None:
        self.watch, self.notices = watch, notices
        self.sees = sees  # whether an operator may know of a problem
        self.opened: Callable[[], float] = lambda: 0.0  # when the last maintenance ended; infinity during one
        self._since: dict[tuple[str, str], float] = {}  # (key, subject) -> since when it is one to tell

    def turn(self, now: float | None = None) -> None:
        """What each pass does, once the problems were looked at."""
        try:
            self._turn(time.time() if now is None else now)
        except ProblemsOff:
            pass  # said once, when the file was opened
        except sqlite3.Error as error:
            log.error("the operators could not be told what is wrong: %s", type(error).__name__)

    def _turn(self, now: float) -> None:
        if not self.notices.usable:
            return
        going, alerts = self.watch.going(), self.watch.alerts()
        keys = {problem.seen.key for problem, _ in going}
        self._since = {of: at for of, at in self._since.items() if of[0] in keys}
        for problem, met in going:
            if met and problem.seen.key not in ELSEWHERE:
                self._began(problem, alerts.get(problem.seen.key, Alert()), now)
        for key, alert in alerts.items():
            if key not in keys:
                self._over(key, alert, now)

    def _began(self, problem: Problem, alert: Alert, now: float) -> None:
        key, subject = problem.seen.key, subject_of(problem.seen)
        self._since.setdefault((key, TROUBLE), problem.changed)
        for of in [of for of in self._since if of[0] == key and of[1] not in (TROUBLE, subject)]:
            del self._since[of]
        since = self._since.setdefault((key, subject), problem.changed)
        if subject in alert.subjects or (subject == TROUBLE and alert.subjects):
            return
        if subject not in AT_ONCE and now - max(since, self.opened()) < HOLD:
            return
        # told first: a crash between the two tells it again under the same key, which the notices know
        stamp = alert.ends[-1] if alert.ends else 0
        for who in self._readers(subject, problem):
            if not self.notices.store.withdraw(who, subject, OVER, problem.id):  # they still think that it goes on
                self.notices.tell(subject, {BEGAN: problem.id}, to=who, key=f"{BEGAN}:{problem.id}:{stamp}")
        self.watch.note(key, Alert((*alert.subjects, subject), alert.ends))
        log.info("the operators are told of a problem: %s", subject)

    def _over(self, key: str, alert: Alert, now: float) -> None:
        ends = tuple(at for at in alert.ends if now - at < _DAY)
        problem = self.watch.last(key) if alert.subjects else None
        if problem is None or problem.ended is None:
            if alert.subjects or ends != alert.ends:
                self.watch.note(key, Alert((), ends))
            return
        if now - problem.ended < CALM[min(len(ends), len(CALM) - 1)]:
            return
        told: set[Reader] = set()  # who heard of it under two subjects hears its end once
        for subject in alert.subjects:
            for who in self._readers(subject, problem):
                quiet = self.notices.store.withdraw(who, subject, BEGAN, problem.id)
                if not quiet and who not in told:
                    self.notices.tell(subject, {OVER: problem.id}, to=who, key=f"{OVER}:{problem.id}:{problem.ended}")
                    told.add(who)
        self.watch.note(key, Alert((), (*ends, now)))
        log.info("the operators are told that a problem is over")

    def _readers(self, subject: str, problem: Problem) -> list[Reader]:
        return [who for who in self.notices.store.readers(OPERATOR, subject) if self.sees(who, problem)]

    # -- how they are said -----------------------------------------------------------------------------------------

    def _said(self, problem: Problem, tr: Callable[..., str]) -> Told:
        text = tr(problem.seen.text, name=problem.seen.name)
        if problem.ended is not None:
            text = tr("Over: {problem}", problem=text)
        return Told(text, problem.began, problem.ended, problem.seen.key)

    def said(self, who: Reader, facts: Mapping[str, str], tr: Callable[..., str]) -> list[Told]:
        """The problems of a line, as they stand now, in the language of `tr`."""
        try:
            found = [self.watch.find(ident) for ident in problems_of(facts)]
        except (ProblemsOff, sqlite3.Error):
            return []
        return [self._said(p, tr) for p in found if p is not None and self.sees(who, p)]

    def going(self, who: Reader, tr: Callable[..., str]) -> list[Told]:
        """What goes on, of what this operator chose to be told of, for their summary."""
        chosen = {subject for subject, _ in self.notices.store.choices(who)}
        try:
            found = [p for p, _ in self.watch.going() if p.seen.key not in ELSEWHERE]
        except (ProblemsOff, sqlite3.Error):
            return []
        return [self._said(p, tr) for p in found if subject_of(p.seen) in chosen and self.sees(who, p)]


#: The subjects told here.
ALERTS = tuple(s.key for s in SUBJECTS if s.alert)
