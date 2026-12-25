# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The games people ask for (Lantern spec § 11): who asked for which, when, and what was answered.

`GameRequests` is the SDK's store (``requests.sqlite3``), for every kind of source. Nothing else is kept about a
request, the journal does not say which game it is about, and an account's requests go with it. The SDK does the
protocol's part: one open request per account and title, and one that closes by itself when the game arrives.

With an AeroFoil source, a request is made there too, so that CyberFoil and the AeroFoil's own pages show it, and the
answer given there comes back.
"""

from __future__ import annotations

import dataclasses
import logging
import sqlite3
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from lantern.server.accounts import parse_time
from lantern.server.sqlite_requests import RequestsSchemaError, SqliteRequests
from lantern.server.title_requests import StoredRequest

from lantern_bridge.sources.tinfoil import UpstreamError
from lantern_bridge.upstream import Ledger, Logins

log = logging.getLogger("lantern_bridge.requests")

FILE = "requests.sqlite3"
#: The statuses of a request, as § 11 names them.
OPEN, DONE, DECLINED = "open", "done", "declined"
#: What § 11 lets an administrator say to whoever asked, in bytes of UTF-8.
REASON_BYTES = 512
#: Somebody who asks for several games in a row is told of once.
BURST = timedelta(minutes=10)
_TAKEN = "id, user, platform, title_id, name, status, created, updated, reason"


class GameRequests(SqliteRequests):
    """`named` gives the name of a game the library does not have; `asked` is told that somebody asks for games."""

    def __init__(
        self, path: Path, named: Callable[[str], str | None], logins: Logins | None = None, ledger: Ledger | None = None
    ) -> None:
        super().__init__(path)
        self.named, self.logins = named, logins
        self.asked: Callable[[str], None] | None = None
        #: Whether an account's age limit hides a game, and the name it may be told then (spec § 11: never the sheet's).
        self.hides: Callable[[str, str], bool] = lambda _user, _title_id: False
        self.outside: Callable[[str], str | None] = lambda _title_id: None
        self.changed: Callable[[], None] = lambda: None  # what the pages show of them did
        if ledger is not None:
            self._take_over(ledger)

    def _take_over(self, ledger: Ledger) -> None:
        """Only an AeroFoil's requests used to be kept, in its ledger: they come here, once, and their table goes.
        To be removed before the first release, as no released bridge wrote that table."""
        if not ledger.run("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'ask'"):
            return
        for row in ledger.run(f"SELECT {_TAKEN} FROM ask ORDER BY created"):  # noqa: S608 (a constant list of columns)
            said = [x if isinstance(x, str) else None for x in row]
            super().add(
                StoredRequest(
                    id=str(row[0]),
                    user=str(row[1]),
                    platform=str(row[2]),
                    title_id=str(row[3]),
                    name=said[4],
                    status=str(row[5]),
                    created=str(row[6]),
                    updated=said[7],
                    reason=said[8],
                )
            )
        ledger.run("DROP TABLE ask")

    def add(self, request: StoredRequest) -> None:
        if request.platform == "switch" and self.hides(request.user, request.title_id):
            request = dataclasses.replace(request, name=self.outside(request.title_id))
        elif request.name is None and request.platform == "switch":  # usual: the library does not have it
            request = dataclasses.replace(request, name=self.named(request.title_id))
        burst = self._burst(request)
        super().add(request)
        shop = self.logins.of(request.user) if self.logins is not None else None
        if shop is not None:
            try:
                shop.ask(request.title_id.upper(), request.name)
            except UpstreamError as error:
                log.warning("the request for %s is kept here only: %s", request.title_id, error)
        self.changed()
        if self.asked is not None and not burst:
            self.asked(request.user)

    def set_status(
        self, request_id: str, status: str, *, reason: str | None = None, updated: str | None = None
    ) -> StoredRequest | None:
        done = super().set_status(request_id, status, reason=reason, updated=updated)
        self.changed()
        return done

    def decide(
        self, request_ids: Iterable[str], status: str, *, reason: str | None = None, updated: str | None = None
    ) -> tuple[list[StoredRequest], list[StoredRequest]]:
        decided, final = super().decide(request_ids, status, reason=reason, updated=updated)
        if decided:
            self.changed()
        return decided, final

    def remove(self, user: str, request_id: str) -> StoredRequest | None:
        gone = super().remove(user, request_id)
        self.changed()
        return gone

    def _burst(self, request: StoredRequest) -> bool:
        now = parse_time(request.created)
        before = (parse_time(r.created) for r in self.requests(request.user))
        return now is not None and any(at is not None and now - at < BURST for at in before)

    def pull(self, answer: Callable[[str, str, str | None], object]) -> None:
        """Hands `answer(id, "done"|"declined", reason)` the open requests the AeroFoil has decided
        (``closed``: the title came; ``denied``)."""
        if self.logins is None:
            return
        for user in sorted({r.user for r in self.requests() if r.status == OPEN}):
            shop = self.logins.of(user)
            if shop is None:
                continue
            try:
                decided = {u.title_id: u.status for u in shop.requests()}
            except UpstreamError as error:
                log.warning("the requests of %s cannot be read from the AeroFoil: %s", user, error)
                continue
            for r in self.requests(user):
                verdict = {"closed": DONE, "denied": DECLINED}.get(decided.get(r.title_id.upper(), ""))
                if r.status == OPEN and verdict is not None:
                    answer(r.id, verdict, "Declined on the AeroFoil." if verdict == DECLINED else None)


def open_requests(
    state_dir: Path, named: Callable[[str], str | None], logins: Logins | None = None, ledger: Ledger | None = None
) -> GameRequests | None:
    """The store; None, and the file left alone, when a newer bridge wrote it or it cannot be read."""
    try:
        return GameRequests(state_dir / FILE, named, logins, ledger)
    except RequestsSchemaError as error:
        log.warning("requests are off: %s", error)
    except (OSError, sqlite3.Error) as error:
        log.warning("requests are off: %s cannot be used (%s)", FILE, type(error).__name__)
    return None


@dataclass(frozen=True, slots=True)
class Ask:
    """A game people ask for, or one answer that was given to them: the requests a line of the pages stands for."""

    requests: tuple[StoredRequest, ...]  # never empty, the oldest first

    @property
    def title_id(self) -> str:
        return self.requests[0].title_id

    @property
    def platform(self) -> str:
        return self.requests[0].platform

    @property
    def status(self) -> str:
        return self.requests[0].status

    @property
    def reason(self) -> str | None:
        return self.requests[0].reason

    @property
    def name(self) -> str | None:
        """The name it was asked by."""
        return next((r.name for r in self.requests if r.name), None)

    @property
    def ids(self) -> list[str]:
        return [r.id for r in self.requests]

    @property
    def people(self) -> list[str]:
        """Who asked, the first one first."""
        return list(dict.fromkeys(r.user for r in self.requests))

    @property
    def first(self) -> str:
        return self.requests[0].created

    @property
    def last(self) -> str:
        """When the latest thing happened: somebody asked, or it was answered."""
        return max(r.created if r.status == OPEN else r.updated or r.created for r in self.requests)


def gather(requests: Iterable[StoredRequest], bridges: Collection[str] = ()) -> list[Ask]:
    """The same game asked for by several people is one line, and so is one answer given to several. The latest
    comes first. Those of the accounts of `bridges`, which are other bridges, are each a line of their own."""
    found: dict[tuple[str, ...], list[StoredRequest]] = {}
    for r in sorted(requests, key=lambda r: (r.created, r.id)):
        answer = () if r.status == OPEN else (r.reason or "", (r.updated or r.created)[:10])
        apart = r.user if r.user in bridges else ""
        found.setdefault((r.platform, r.title_id, r.status, apart, *answer), []).append(r)
    return sorted((Ask(tuple(rows)) for rows in found.values()), key=lambda a: a.last, reverse=True)
