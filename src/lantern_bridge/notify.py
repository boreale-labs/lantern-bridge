# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A short text to an address of the administrator's when something needs a person.

Only a few journal lines are worth a phone buzzing: a source that stopped answering (urgent), a source that is
back, a newer release. The call is a POST of plain text with an ntfy-style `Title`, `Priority` and `Tags`, which
ntfy, Gotify (through its ntfy-compatible route) and most home-grown receivers read. No path and no title of the
library is in it. A call that fails is logged and dropped; nothing is queued for later, but for a source that stops
answering during a maintenance (`maintenance.py`): it is told after, if it still does not.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

import httpx

from lantern_bridge.history import Event

log = logging.getLogger("lantern_bridge.notify")

TIMEOUT = 5.0
#: kind -> (title, priority 1-5, tag)
KINDS = {
    "source_down": ("Source down", "high", "warning"),
    "source_up": ("Source back", "default", "white_check_mark"),
    "mirror_down": ("Mirror down", "default", "warning"),
    "mirror_up": ("Mirror back", "default", "white_check_mark"),
    "message": ("New message", "default", "speech_balloon"),
    "requested": ("New game request", "default", "video_game"),
    "message_answered": ("New answer", "default", "speech_balloon"),
    "message_missed": ("Message that did not leave", "default", "warning"),
    "update": ("Newer version out", "low", "package"),
    "backup_failed": ("Backup failed", "high", "warning"),
    "webhook_off": ("Webhook turned off", "default", "warning"),
    "index_corrupt": ("Index damaged", "high", "warning"),
    "index_rebuilt": ("Index rebuilt", "default", "wrench"),
}


class Notifier:
    def __init__(self, url: str, name: str, client: httpx.Client | None = None) -> None:
        self.url, self.name = url, name
        self._client = client or httpx.Client(timeout=TIMEOUT, follow_redirects=False)
        self.error: str | None = None
        self.noted: Callable[[str | None], None] = lambda error: None  # told how each call went; set by the runtime
        self.waits: Callable[[], bool] = lambda: False  # whether the bridge is in maintenance; set by the application
        self._held: dict[str, Event] = {}  # source -> that it is down
        self._lock = threading.Lock()

    def text(self, event: Event) -> str:
        what = KINDS[event.kind][0]
        parts = [f"{self.name}: {what.lower()}"]
        if event.subject:
            parts.append(event.subject)
        if event.detail:
            parts.append(event.detail)
        if event.actor:
            parts.append(f"by {event.actor}")
        return " - ".join(parts)

    def on_event(self, event: Event) -> None:
        if event.kind not in KINDS:
            return
        with self._lock:
            if event.kind == "source_down" and self.waits():
                self._held[event.subject] = event
                return
            if event.kind == "source_up" and self._held.pop(event.subject, None) is not None:
                return  # nobody was told that it was down
        title, priority, tag = KINDS[event.kind]
        self._send(self.text(event), title, priority, tag)

    def turn(self) -> None:
        """What each pass does: once the maintenance is over, the sources that did not come back are told."""
        if self.waits():
            return
        with self._lock:
            held, self._held = list(self._held.values()), {}
        for event in held:
            self.on_event(event)

    def test(self) -> None:
        """A text an operator asked for, to see that the address takes them; `error` says why it did not."""
        self._send(f"{self.name}: the notifications work", "Test", "default", "bell")

    def _send(self, text: str, title: str, priority: str, tag: str) -> None:
        try:
            reply = self._client.post(
                self.url,
                content=text.encode(),
                headers={
                    "Title": title,
                    "Priority": priority,
                    "Tags": tag,
                    "Content-Type": "text/plain; charset=utf-8",
                },
            )
            reply.raise_for_status()
        except httpx.HTTPError as error:
            self.error = (
                type(error).__name__
                if not isinstance(error, httpx.HTTPStatusError)
                else str(error.response.status_code)
            )
            log.warning("the notification was not taken: %s", self.error)
            self.noted(self.error)
            return
        self.error = None
        self.noted(None)

    def close(self) -> None:
        self._client.close()
