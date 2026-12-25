# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the bridge is connected to beside its sources, and how the last exchange with each went.

One `Connections` lives as long as the process: a change of the settings builds a new server, which would otherwise
forget that the broker was down, and say it again. What talks to a connection calls `note` after each exchange, with why
it failed or None; the first failure and the first success after one are lines of the journal, nothing in between is.
``health.py`` reads the troubles from here, so that the page *Connections*, the page *Health*, the home page and
`/healthz` say the same. Only times and reasons are held, in memory: no address, no secret.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace

MQTT, METRICS, NTFY, MAIL, SIGNIN = "mqtt", "metrics", "ntfy", "mail", "signin"
#: What the journal calls each; the same in every language.
NAMES: Mapping[str, str] = {MQTT: "MQTT", METRICS: "Prometheus", NTFY: "ntfy", MAIL: "E-mail", SIGNIN: "OpenID"}
DOWN, UP = "connection_down", "connection_up"


@dataclass(frozen=True, slots=True)
class Link:
    aim: str  # what it leads to: another one starts from nothing
    at: float | None = None  # the last exchange that went well
    error: str | None = None  # why the last one did not (English, short); None when it did
    since: float | None = None  # when it stopped going well


def _nothing(_kind: str, _subject: str, _detail: str) -> None:
    """Before a server has a journal."""


class Connections:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.tell: Callable[[str, str, str], None] = _nothing  # writes in the journal; set with each server
        self._clock = clock
        self._links: dict[str, Link] = {}
        self._lock = threading.Lock()

    def aim(self, aims: Mapping[str, object]) -> None:
        """What each connection leads to with the settings of now; None or absent when it is off."""
        with self._lock:
            held = self._links
            # hash(): an address may hold a secret (a topic of ntfy is one), which has no reason to be here
            wanted = {key: str(hash(repr(aim))) for key, aim in aims.items() if aim is not None}
            self._links = {
                key: held[key] if key in held and held[key].aim == aim else Link(aim) for key, aim in wanted.items()
            }

    def note(self, key: str, error: str | None) -> None:
        """How the exchange that just ended went. One that is not aimed at (being turned off) is not noted."""
        now = self._clock()
        with self._lock:
            was = self._links.get(key)
            if was is None:
                return
            if error is None:
                self._links[key] = Link(was.aim, at=now)
            else:
                since = was.since if was.since is not None else now
                self._links[key] = replace(was, error=error, since=since)
            turned = (error is None) != (was.error is None)
        if turned:
            self.tell(UP if error is None else DOWN, NAMES[key], error or "")

    def of(self, key: str) -> Link | None:
        with self._lock:
            return self._links.get(key)

    def error(self, key: str) -> str | None:
        """Why its last exchange failed; None when it went well, or when there was none."""
        link = self.of(key)
        return link.error if link is not None else None
