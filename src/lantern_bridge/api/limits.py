# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""How much the API may be asked, so that a script gone wild takes nothing from the consoles.

**In a minute**: so many requests for a token, for all the tokens of an account together, and for an address; far fewer
for what makes the bridge work long after the answer, or for many people at once (`HEAVY`). A request that is refused
counts for nothing. Every answer says what is left, in the `RateLimit` and `RateLimit-Policy` fields of the IETF's draft
(draft-ietf-httpapi-ratelimit-headers-12).

**At once**: the API works in the threads the consoles are answered from. A token has few of them and the whole API less
than half; a request beyond that waits for its turn, holding no thread, and is sent away after `PATIENCE` seconds.

The consoles speak Lantern, not this API: nothing here counts them.

One `Limits` lives as long as the bridge: a change of the settings, which a token may make, starts no count again.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass

from lantern.server.http import ProblemError
from lantern.server.pairing import Limiter, slow_down

#: Requests in so many seconds.
TOKEN = (120, 60.0)
HEAVY = (10, 60.0)
ACCOUNT = (240, 60.0)
ADDRESS = (600, 60.0)
#: Wrong tokens from one address.
WRONG = (10, 300.0)
#: The description of the API, which needs no token, from one address.
DESCRIPTION = (30, 60.0)
#: Requests that work at once, for a token and in all: the server has 40 threads for everybody.
AT_ONCE, AT_ONCE_IN_ALL = 4, 16
#: Seconds a request may wait for its turn.
PATIENCE = 10.0


class Quota(Limiter):
    """A limiter that says what is left."""

    def __init__(self, name: str, count: int, window: float) -> None:
        super().__init__(count, window)
        self.name = name

    def left(self, key: str) -> tuple[int, int]:
        """How many more may come, and the seconds before that number grows."""
        now = self.clock()
        with self._lock:
            hits = [t for t in self._hits.get(key, ()) if t > now - self.window]
        until = hits[0] + self.window - now if hits else self.window
        return max(0, self.count - len(hits)), max(1, int(until + 0.999))


@dataclass(frozen=True, slots=True)
class Counted:
    """The counts a request is in."""

    counts: Sequence[tuple[Quota, str]]

    def headers(self) -> dict[str, str]:
        left = [(quota, *quota.left(key)) for quota, key in self.counts]
        return {
            "RateLimit-Policy": ", ".join(f'"{q.name}";q={q.count};w={int(q.window)}' for q, _, _ in left),
            "RateLimit": ", ".join(f'"{q.name}";a={available};w={wait}' for q, available, wait in left),
        }


class Turns:
    """Who works now. It is used from the server's loop alone."""

    def __init__(self) -> None:
        self._all = asyncio.Semaphore(AT_ONCE_IN_ALL)
        self._own: dict[str, tuple[asyncio.Semaphore, int]] = {}  # and how many hold it or wait for it

    @asynccontextmanager
    async def turn(self, token: str) -> AsyncIterator[None]:
        own, users = self._own.get(token) or (asyncio.Semaphore(AT_ONCE), 0)
        self._own[token] = own, users + 1
        held: list[asyncio.Semaphore] = []
        try:
            try:
                async with asyncio.timeout(PATIENCE):
                    for one in (own, self._all):  # its own first: a token that waits for itself is in nobody's way
                        await one.acquire()
                        held.append(one)
            except TimeoutError:
                if held:
                    raise ProblemError(
                        503, "unavailable", "The bridge has too much to do.", headers={"Retry-After": "5"}
                    ) from None
                raise slow_down(5, f"A token has {AT_ONCE} requests at work at most.") from None
            yield
        finally:
            for one in held:
                one.release()
            own, users = self._own.pop(token)
            if users > 1:
                self._own[token] = own, users - 1


class Limits:
    def __init__(self) -> None:
        self.token, self.heavy = Quota("token", *TOKEN), Quota("heavy", *HEAVY)
        self.account, self.address = Quota("account", *ACCOUNT), Quota("address", *ADDRESS)
        self.wrong, self.description = Limiter(*WRONG), Quota("description", *DESCRIPTION)
        self._told = Limiter(1, 86400.0)
        self._refusals = Limiter(1, 86400.0)
        self._lock = threading.Lock()
        self.turns = Turns()

    def count(self, token: str, account: str, address: str, *, heavy: bool) -> Counted:
        """Counts a request, or refuses it (429) and counts nothing."""
        counts = [(self.token, token), (self.address, address)]
        if account:
            counts.insert(1, (self.account, account))
        if heavy:
            counts.insert(0, (self.heavy, token))
        return self._pass(counts)

    def turned_away(self, address: str) -> None:
        """Counts a request refused for where it comes from, against that address only (429 past its share)."""
        self._pass([(self.address, address)])

    def first_refusal(self, token: str, kind: str) -> bool:
        """Whether this is the first refusal of this kind for this token in a day: one line of the journal."""
        return not self._refusals.hit(f"{token} {kind}")

    def describe(self, address: str) -> Counted:
        return self._pass([(self.description, address)])

    def _pass(self, counts: Sequence[tuple[Quota, str]]) -> Counted:
        counted = Counted(counts)
        with self._lock:
            wait, full = max(((quota.wait(key), quota) for quota, key in counts), key=lambda pair: pair[0])
            if not wait:
                for quota, key in counts:
                    quota.record(key)
        if wait:
            whom = {"account": "The tokens of an account make", "address": "An address makes"}.get(
                full.name, "A token makes"
            )
            what = "requests of this kind" if full.name == "heavy" else "requests"
            error = slow_down(wait, f"{whom} {full.count} {what} a minute at most.")
            error.headers.update(counted.headers())
            raise error
        return counted

    def missed(self, address: str) -> tuple[float, bool]:
        """A wrong token came from there: the seconds it has to wait if there were too many, and whether to tell the
        operators that this one shut the door. A script left with a revoked token does it all day: once is enough."""
        if wait := self.wrong.hit(address):
            return wait, False
        return 0.0, bool(self.wrong.wait(address)) and not self._told.hit(address)
