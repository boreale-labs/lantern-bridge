# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the consoles downloaded here, for those whose user agreed to it: the use ``downloads`` of the telemetry (Lantern
spec § 5.10), which adds to being counted, to being written to and to the rankings (rankings.py
reads the activity by itself).

Nothing more is kept for it. It is the account's own activity (account/diary.py), read for the devices whose telemetry
has that use in effect and for no other (L-5.10-41), so it goes when its person erases it or when it is too old. The
pages do not show the list: they count, and they judge a condition such as "did not download 1.3.0 in the last 7 days".

**"Did not" is only said of a time that is known whole** (`Log`): not before the list began or was erased, nor before
the device was paired, nor of a console that has another app whose user did not agree.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from lantern.server.accounts import Accounts, parse_time
from lantern.server.telemetry import StoredTelemetry

from lantern_bridge.account.diary import Diary, Download, Downloaded
from lantern_bridge.arrivals import game_of
from lantern_bridge.conditions import Log

USE = "downloads"
_DAY = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class Taken:
    """What one console downloaded. `since`: from when on that is all of it; None when nobody can say."""

    lines: tuple[Download, ...]
    since: datetime | None

    def log(self, what: str, code: int | None = None) -> Log:
        """When it downloaded a title or a homebrew, any version of it or the one of this `code`."""
        at: list[datetime] = []
        maybe: list[tuple[datetime, datetime]] = []
        for line in self.lines:
            began = parse_time(line.time)
            if line.what != what or began is None:
                continue
            # The line began with one of its versions, nobody knows which, and goes on for a day at most
            ends = [(content, parse_time(last)) for content, last in line.went]
            whole = max((last for _, last in ends if last is not None), default=began)
            if code is None:
                at += [began, *(last for _, last in ends if last is not None)]
                maybe.append((began, whole))
                continue
            for content, last in ends:
                if last is None:
                    maybe.append((began, began + _DAY))
                elif not content.id:
                    maybe.append((began, last))
                elif content.code == code and (content.id == what or game_of(content.id) == what):
                    at.append(last)
                    maybe.append((began, last))
            if not ends:  # nothing of it was read to the end of a request
                maybe.append((began, began))
        return Log(tuple(at), tuple(maybe), self.since)


class Downloads:
    def __init__(self, diary: Diary, accounts: Accounts) -> None:
        self.diary = diary
        self._paired = {device.id: device.created for device in accounts.devices()}

    def of(self, entries: Sequence[StoredTelemetry]) -> Taken | None:
        """What a console downloaded, from what its apps said; None when its user did not agree to have it read."""
        return self.of_each([entries])[0]

    def of_each(self, consoles: Sequence[Sequence[StoredTelemetry]]) -> list[Taken | None]:
        """The same for many consoles, read at once."""
        if not self.diary.on:
            return [None] * len(consoles)
        agreed = [{e.device_id for e in entries if USE in e.uses} for entries in consoles]
        asked: dict[str, set[str]] = {}
        for entries, devices in zip(consoles, agreed, strict=True):
            if devices:
                asked.setdefault(entries[0].user, set()).update(devices)
        held = self.diary.downloads(asked) if asked else {}
        return [
            self._taken(entries, devices, held.get(entries[0].user)) if devices else None
            for entries, devices in zip(consoles, agreed, strict=True)
        ]

    def _taken(self, entries: Sequence[StoredTelemetry], agreed: set[str], held: Downloaded | None) -> Taken:
        if held is None:  # no such account any more
            return Taken((), None)
        lines = sorted((one for id_ in agreed for one in held.lines.get(id_, ())), key=lambda one: -one[0])
        starts = [parse_time(held.since), *(parse_time(self._paired.get(id_)) for id_ in agreed)]
        known = [start for start in starts if start is not None]
        complete = len(known) == len(starts) and agreed >= {e.device_id for e in entries}
        return Taken(tuple(line for _, line in lines), max(known) if complete else None)


def titles(taken: Iterable[Taken | None]) -> set[str]:
    """Every title and homebrew one of these consoles downloaded."""
    return {line.what for one in taken if one is not None for line in one.lines}
