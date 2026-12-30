# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What an age limit hid and hides, so that a console learns of a change with the next thing it asks.

`/v1/changes` and `/v1/titles/changes` say what the library gained and lost. An age limit adds changes of its own
that the library does not know of: the age of a game is raised or lowered (a source, Atlas, an administrator), or the
limit of an account or a device is. Nothing is read again for that: what was the age of each game, and the limit of
each device, when a `since` token was given is kept here, and the answer lists what the console lost as removed and
what it may see now as added.

Both are kept in memory, as the journal of the library is: a restart makes every token too old, and a console then
reads the library again anyway.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Hashable, Mapping

from lantern import ratings
from lantern.models import Rating, RatingCap

log = logging.getLogger("lantern_bridge.reaging")

#: The ratings of a game; None: nobody can say its age yet, which hides it from every limit.
Age = tuple[Rating, ...] | None


def hidden(age: Age, cap: RatingCap | None, *, lent: bool = False) -> bool:
    """Whether a limit hides a game of this age. `lent`: only friends' bridges have it, where a limit also hides a
    game with no rating (`sight.Sight.sees`)."""
    if cap is None:
        return False
    return age is None or (lent and not age) or ratings.hidden(age, cap)


class _Kept[K: Hashable, T]:
    """Values that change, each with what it was before each change, by the journal position of that change."""

    def __init__(self) -> None:
        self.now: dict[K, T] = {}
        self.before: dict[K, list[tuple[int, T]]] = {}

    def note(self, values: Mapping[K, T], mark: Callable[[], int]) -> list[K]:
        """Keeps these values; returns those that are not what they were. `mark` is asked once, when one is."""
        moved = [key for key, value in values.items() if key in self.now and self.now[key] != value]
        if moved:
            position = mark()
            for key in moved:
                self.before.setdefault(key, []).append((position, self.now[key]))
        self.now.update(values)
        return moved

    def then(self, key: K, after: int) -> T:
        """The value when the token of this position was given."""
        return next((value for position, value in self.before.get(key, ()) if position > after), self.now[key])

    def since(self, after: int) -> list[K]:
        return [key for key, changes in self.before.items() if changes[-1][0] > after]

    def forget(self, floor: int) -> None:
        """Drops what no token the journal still answers can ask for."""
        for key, changes in list(self.before.items()):
            if kept := [change for change in changes if change[0] > floor]:
                self.before[key] = kept
            else:
                del self.before[key]


class History:
    """The ages of the games and the limits of the devices, as they are and as they were."""

    def __init__(self, mark: Callable[[], int], floor: Callable[[], int]) -> None:
        """`mark` writes a line in the journal of the library and gives its position; `floor` is the oldest position
        it still answers from."""
        self._mark, self._floor = mark, floor
        self._lock = threading.Lock()
        self._ages: _Kept[tuple[str, str], Age] = _Kept()  # by ("app", id) or ("title", id)
        self._caps: _Kept[str, RatingCap | None] = _Kept()  # by device

    def aged(self, ages: Mapping[tuple[str, str], Age]) -> int:
        """Keeps the ages of now; returns how many of those already known are not what they were."""
        with self._lock:
            self._ages.forget(self._floor())
            moved = self._ages.note(dict(ages), self._mark)
        for key in moved:
            log.debug("the age of the %s %s changed", *key)
        return len(moved)

    def saw(self, device: str, cap: RatingCap | None) -> None:
        """A device asked something under this limit."""
        with self._lock:
            if self._caps.note({device: cap}, self._mark):
                self._caps.forget(self._floor())  # only then: this is asked with every request
                log.info("the age limit of the device %s changed; it is told what that shows and hides", device)

    def limits(self, device: str | None, after: int, cap: RatingCap | None) -> tuple[RatingCap | None, bool]:
        """The limit a device had when its token was given, and whether it is another now."""
        with self._lock:
            if device is None or device not in self._caps.now:
                return cap, False
            before = self._caps.then(device, after)
        return before, before != cap

    def changed(self, kind: str, after: int) -> list[str]:
        """The apps or titles whose age changed since the token of this position."""
        with self._lock:
            return [key[1] for key in self._ages.since(after) if key[0] == kind]

    def ages(self, kind: str, ident: str, after: int) -> tuple[Age, Age] | None:
        """The age then and now of an app or a title; None when it was never listed."""
        with self._lock:
            if (kind, ident) not in self._ages.now:
                return None
            return self._ages.then((kind, ident), after), self._ages.now[(kind, ident)]
