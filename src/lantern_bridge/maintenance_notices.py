# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Tells people of a maintenance (``maintenance.py``), where each of them chose (``notices.py``), and other programs
(``webhooks.py``). The consoles need none of this: the server answers them itself.

A maintenance is one notice, not a string of them:

- those who chose to hear of it are told once, as long before its start as the operator chose, or at its start when it
  was not planned that early;
- they are told again when its time really changes (`EARLIER`, `LONGER`) or when it is called off, in the place of what
  they were told before. What changes before anybody was told tells nobody anything;
- once it is over, only those whose console had to wait are told.

Nothing is told before a maintenance stood as it is for `SETTLED` seconds: an operator who corrects an hour, or who
opens the server again at once, tells of it once or not at all.

An operator is told ten minutes before the end, for they may want more time, and an hour before the longest a
maintenance lasts when nothing else ends it.

What was told is kept beside the maintenance (`Kept.state`), so that a restart tells nothing twice. The command line
plans one from another process: everything here is read from the file, never from what the pages do.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections.abc import Callable, Iterable
from typing import Any

from lantern.server.accounts import User

from lantern_bridge.hook_events import Item
from lantern_bridge.maintenance import Keeper, Kept, Window
from lantern_bridge.notices import (
    ACCOUNT,
    BACK,
    BEGUN,
    DUE,
    ENDING,
    LIMIT,
    MOVED,
    OFF,
    OPERATOR,
    PLANNED,
    Notices,
    Reader,
)

log = logging.getLogger("lantern_bridge.maintenance")

SUBJECT = "maintenance"
SETTLED = 60.0
#: Seconds by which a start or an end has to move for people to be told again.
EARLIER, LONGER = 300.0, 900.0
#: Before the end, for an operator; and the length under which that is no use.
REMIND, SHORT = 600.0, 1200.0
#: Before the longest a maintenance lasts.
LIMITS = 3600.0
#: What was over for longer when the bridge came back is told to nobody.
STALE = 86400.0


class Herald:
    """One for each server that is built. `turn()` is called with the keeper's lock held."""

    def __init__(
        self,
        keeper: Keeper,
        notices: Notices,
        *,
        account: Callable[[str], User | None],
        hook: Callable[..., object],
    ) -> None:
        self.keeper, self.notices = keeper, notices
        self.account = account  # an account by its name
        self.hook = hook  # `Webhooks.tell`
        self._since: dict[int, tuple[tuple[float, float | None], float]] = {}  # how each one stands, and since when

    def turn(self) -> None:
        now, store = self.keeper.clock(), self.keeper.store
        kept = store.told(now - 2 * STALE)
        going = next((one for one in kept if one.ended is None), None)
        try:
            self._note_waiting(now)
            for one in kept:
                state = dict(one.state)
                if state.get("closed"):
                    continue
                self._hooks(one, state)
                if self.notices.usable:
                    if one.ended is None:
                        self._going(one.window, state, now)
                    else:
                        self._over(one, state, now, again=going is not None and going.window.active(now))
                elif one.ended is not None:
                    state["closed"] = True
                if state != one.state:
                    store.note(one.window.id, state)
        except sqlite3.Error as error:  # tried again at the next turn
            log.error("people could not be told of the maintenance: %s", type(error).__name__)

    # -- other programs ----------------------------------------------------------------------------------------------

    def _hooks(self, one: Kept, state: dict[str, Any]) -> None:
        window, was = one.window, state.get("hooks")
        times = [window.start, window.end]
        item: Item = {"start": _utc(window.start), "end": _utc(window.end)}
        if one.ended is not None:
            if was is not None and not state.get("hooked"):
                self.hook("maintenance.ended" if window.begun else "maintenance.cancelled", item)
                state["hooked"] = True
            return
        if was is None:
            self.hook("maintenance.started" if window.begun else "maintenance.planned", item)
        else:
            if was[:2] != times:
                self.hook("maintenance.changed", item)
            if window.begun and not was[2]:
                self.hook("maintenance.started", item)
        state["hooks"] = [*times, window.begun]

    # -- people --------------------------------------------------------------------------------------------------------

    def _note_waiting(self, now: float) -> None:
        """Whose consoles were just told to wait."""
        if not self.keeper.waited or not self.notices.usable:
            return
        names, self.keeper.waited = self.keeper.waited, set()
        users = [user for name in names if (user := self.account(name)) is not None]
        self.notices.store.wait([Reader(ACCOUNT, user.name, user.created) for user in users], now)

    def _settled(self, window: Window, now: float) -> bool:
        times = (window.start, window.end)
        known = self._since.get(window.id)
        if known is None or known[0] != times:
            self._since = {window.id: (times, now)}
            return False
        return now - known[1] >= SETTLED

    def _going(self, window: Window, state: dict[str, Any], now: float) -> None:
        settled, active = self._settled(window, now), window.active(now)
        if active:
            self._remind(window, state, now)
            if state.get("people") and not state.get("begun"):
                self.notices.store.reword(ACCOUNT, SUBJECT, str(window.id), BEGUN)  # those it did not reach yet
                state["begun"] = True
        was = state.get("people")
        if not settled:
            return
        first = BEGUN if active else PLANNED
        if was is None:
            if window.warn is None or (not active and now < window.start - window.warn):
                return
            state.update(at=now, begun=active)
            what = first
        elif _moved(was, window, active):
            what = MOVED
        else:
            return
        self._tell(what, first, window, state, self.notices.store.readers(ACCOUNT, SUBJECT))
        state.update(people=[window.start, window.end], changed=now)

    def _over(self, one: Kept, state: dict[str, Any], now: float, *, again: bool) -> None:
        """It ended, or was called off. `again`: another one is under way already, and the consoles still wait."""
        window, store, ended = one.window, self.notices.store, one.ended or now
        if window.begun and not again and now - ended < SETTLED:
            return
        told = state.get("people") is not None and now - ended < STALE
        if told and not window.begun:
            self._tell(OFF, "", window, state, store.readers(ACCOUNT, SUBJECT))
        else:
            store.reword(ACCOUNT, SUBJECT, str(window.id), "")
        store.reword(OPERATOR, SUBJECT, str(window.id), "")
        if window.begun and not again:
            if told:
                self._tell(BACK, BACK, window, state, store.waited())
            store.wait_over()
        state.update(closed=True, changed=ended)

    def _tell(
        self,
        what: str,
        first: str,
        window: Window,
        state: dict[str, Any],
        readers: Iterable[Reader],
        *,
        note: bool = True,
    ) -> None:
        facts = {"what": what}
        if what != BACK:
            facts["start"] = str(window.start)
            if window.end is not None:
                facts["end"] = str(window.end)
            if note and window.text and what != OFF:
                facts["text"] = json.dumps(window.text, ensure_ascii=False)
        turn = state["turn"] = state.get("turn", 0) + 1
        count = self.notices.retell(SUBJECT, readers, (str(window.id), turn), facts, first=first)
        log.info("%d told of the maintenance: %s", count, what)

    # -- the operators -----------------------------------------------------------------------------------------------

    def _remind(self, window: Window, state: dict[str, Any], now: float) -> None:
        end, readers = window.end, self.notices.store.readers(OPERATOR, SUBJECT)
        if end is not None and end - window.start > SHORT and end - REMIND <= now < end and state.get("ending") != end:
            what = ENDING if window.resume else DUE
        elif window.over != end and now >= window.over - LIMITS and state.get("limit") != window.over:
            what = LIMIT
        else:
            return
        self._tell(what, what, window, state, readers, note=False)
        state["limit" if what == LIMIT else "ending"] = window.over if what == LIMIT else end


def _moved(was: list[float | None], window: Window, active: bool) -> bool:
    """Whether its time is another one than people were told."""
    start, end = was
    if not active and start is not None and abs(window.start - start) >= EARLIER:
        return True
    if end is None or window.end is None:
        return end is not window.end
    return abs(window.end - end) >= LONGER


def _utc(at: float | None) -> str | None:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at)) if at is not None else None
