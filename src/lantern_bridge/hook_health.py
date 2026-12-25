# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""How a webhook does, in one word, for all that say it: the pages, the home page, the list of the problems, the API.

A failure is nobody's business before it has lasted `LASTING` seconds: a receiver that restarts is called again by
itself. What turns a webhook off is in `webhooks.py` and `hook_store.py`.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from lantern_bridge import addresses
from lantern_bridge.hook_store import DONE, Destination, Store, Tally

LASTING = 3600.0
#: The fewest lost calls, over the days that are kept, that are worth a word when other calls get through.
FEW = 5

OK, IDLE, FAILING, LOSING, BLOCKED, PAUSED, OFF = "ok", "idle", "failing", "losing", "blocked", "paused", "off"


@dataclass(frozen=True, slots=True)
class Health:
    state: str  # one of the words above
    tally: Tally
    since: float | None = None  # when it began to fail, or was turned off
    why: str | None = None  # why the last call was not taken: a word of `webhooks.py`, and the code of its answer
    code: int | None = None
    trouble: bool = False  # somebody is to look at it


def look(store: Store, one: Destination, now: float | None = None) -> Health:
    now = time.time() if now is None else now
    tally = store.tally(one.id, one.since, now)
    if one.off_because is not None:
        return Health(OFF, tally, one.off_at, one.off_why, one.off_code, True)
    if not one.enabled:
        return Health(PAUSED, tally)
    last, losing = store.last(one.id), tally.losing and tally.lost >= FEW
    if one.failures and last is not None:
        since = one.failing_since if one.failing_since is not None else now
        if last.why == addresses.NOT_AGREED:
            return Health(BLOCKED, tally, since, last.why, None, True)
        return Health(FAILING, tally, since, last.why, last.code, losing or now - since >= LASTING)
    if losing:
        return Health(LOSING, tally, trouble=True)
    return Health(OK if last is not None and last.state == DONE else IDLE, tally)
