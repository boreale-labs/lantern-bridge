# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the API reads: the library, the sources, the traffic, the tasks, the journal and the statistics.

**The library** is read from the catalogue the pages use, kept a moment here (`Shelves`): a big one takes seconds
to build, and a script reads it page after page. What a member may see is judged on every request.

**A member's token** gets what their console would: the files this server offers, never above the account's age limit,
and nothing of how the bridge is made (its sources, the names of its files, what waits). Everything else is the
bridge's own, and closed to members.

**What never leaves**: a path, the address of a source, what a shop answered, who downloads what. A source, a check or
a task says what is wrong in a word; a line of the journal gives its detail only for the kinds of `TOLD`.

**The statistics** are the counts of a day (fleet.py), of the consoles whose user agreed to be counted. They are totals,
without a filter: under `AT_LEAST` consoles there is nothing, and a value fewer than that have is not named.
"""

from __future__ import annotations

import logging
import threading
import time
from bisect import bisect_right
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from functools import cached_property
from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import Query, Request
from lantern.server.accounts import User, parse_time
from lantern.server.http import ProblemError, bad_request, not_found
from lantern.server.paging import SortKey
from lantern.text import caseless

from lantern_bridge import health, sheet_edits
from lantern_bridge.accounts import BridgeAccounts
from lantern_bridge.admin import words
from lantern_bridge.api.answers import (
    ArrivalLine,
    ArrivalList,
    FileLine,
    HomebrewLine,
    HomebrewList,
    IgnoredLine,
    IgnoredList,
    IssueLine,
    Issues,
    Journal,
    JournalLine,
    Newer,
    Share,
    Shares,
    SourceLine,
    Sources,
    States,
    Statistics,
    StatisticsDay,
    StatisticsDays,
    Task,
    TaskLine,
    Tasks,
    TitleLine,
    Titles,
    TitleSheet,
    TrafficDay,
    TrafficTotals,
)
from lantern_bridge.api.door import Caller
from lantern_bridge.api.paging import Pages
from lantern_bridge.api.rights import ACCOUNTS, BOTH
from lantern_bridge.api.routes import Routes, stamp
from lantern_bridge.catalog import KINDS as KINDS_OF_ISSUES
from lantern_bridge.catalog import TYPES, Catalog, FileInfo, TitleInfo, chooser, file_id
from lantern_bridge.compress import Job
from lantern_bridge.config import KINDS, FolderSource
from lantern_bridge.fleet import KEEP_DAYS as COUNTED_DAYS
from lantern_bridge.fleet import Census
from lantern_bridge.history import KEEP_DAYS as TRAFFIC_DAYS

if TYPE_CHECKING:
    from lantern_bridge.runtime import Runtime
from lantern_bridge.sight import Limit

log = logging.getLogger("lantern_bridge.api")

#: How old, in seconds, the library a list is cut from may be; and until when it is given while it is read again.
FRESH, STALE = 30.0, 120.0
#: The fewest consoles a figure of the statistics may speak of.
AT_LEAST = 5
#: The kinds of lines whose detail the bridge writes itself, or is the name of a console, a version or an account.
#: The others may quote a path, an address or an error: they are given without it, as is a kind added later.
TOLD = frozenset(kind for _, _, kinds in words.FAMILIES for kind in kinds) - {
    "source_down",
    "source_degraded",
    "index_rebuilt",
    "index_corrupt",
    "settings",
    "restored",
    "backup_failed",
    "connection_down",
}
_FAMILY = {kind: family for family, _, kinds in words.FAMILIES for kind in kinds}
_KIND = {kind: name for name, kind in KINDS.items()}

Size = Annotated[int | None, Query(ge=1, description="How many lines a page holds: 100, and 500 at most.")]
Cursor = Annotated[str | None, Query(description="The `next` of the page before. It lasts an hour.")]
Moment = Annotated[str | None, Query(description="A time, as `2026-12-24T12:00:00Z`.")]


# -- the library ---------------------------------------------------------------------------------------


def _by_name(title: TitleInfo) -> SortKey:
    return title.name.lower(), title.title_id


@dataclass(frozen=True, slots=True)
class Came:
    """A version, and when it could first be taken here."""

    title: TitleInfo
    file: FileInfo
    at: float

    @property
    def key(self) -> SortKey:
        return -int(self.at), self.file.app_id, self.file.version


class Shelf:
    """The titles of a catalogue in the order of their names, for one kind of reader."""

    def __init__(self, titles: Iterable[TitleInfo], dates: dict[tuple[str, int], float]) -> None:
        self.titles = sorted(titles, key=_by_name)
        self.dates = dates

    @cached_property
    def by_id(self) -> dict[str, TitleInfo]:
        return {t.title_id: t for t in self.titles}

    @cached_property
    def arrivals(self) -> list[Came]:
        """The versions that have a date, the last to come first; one held twice came once."""
        found = {
            (f.app_id, f.version): Came(t, f, at)
            for t in self.titles
            for f in t.files
            if (at := self.dates.get((f.app_id, f.version))) is not None
        }
        return sorted(found.values(), key=lambda c: c.key)

    def arrived(self, title: TitleInfo) -> float | None:
        dates = (self.dates.get((f.app_id, f.version)) for f in title.files)
        return max((at for at in dates if at is not None), default=None)


class Library:
    """A catalogue as the API reads it, whole for the bridge's tokens and as offered for the members'."""

    def __init__(self, catalog: Catalog, dates: dict[tuple[str, int], float]) -> None:
        self.catalog, self.dates = catalog, dates

    @cached_property
    def whole(self) -> Shelf:
        return Shelf(self.catalog.titles.values(), self.dates)

    @cached_property
    def offered(self) -> Shelf:
        cut = (replace(t, files=[f for f in t.files if f.served]) for t in self.catalog.titles.values())
        return Shelf((t for t in cut if t.files), self.dates)

    def within(self, sources: frozenset[str]) -> Library:
        """The library as if these sources were the only ones: no game, file or issue of the others."""
        if (kept := self._within.get(sources)) is None:
            cut = {
                ident: replace(t, files=files)
                for ident, t in self.catalog.titles.items()
                if (files := [f for f in t.files if f.source in sources])
            }
            kept = self._within[sources] = Library(replace(self.catalog, titles=cut), self.dates)
        return kept

    @cached_property
    def _within(self) -> dict[frozenset[str], Library]:
        return {}

    @cached_property
    def issues(self) -> list[tuple[SortKey, IssueLine]]:
        """What there is to check, each with its place: the order of the pages."""
        found: list[tuple[SortKey, IssueLine]] = []
        for i in self.catalog.issues():
            place = (KINDS_OF_ISSUES.index(i.kind), i.name.lower(), i.title_id, file_id(i.kind, i.detail))
            found.append((place, IssueLine(kind=i.kind, title_id=i.title_id, name=i.name)))
        return sorted(found, key=lambda pair: pair[0])

    @cached_property
    def files(self) -> dict[str, tuple[TitleInfo, FileInfo]]:
        """Each file by its id, with its title."""
        return {file_id(f.source, f.path): (t, f) for t in self.catalog.titles.values() for f in t.files}

    @cached_property
    def flagged(self) -> frozenset[str]:
        return frozenset(self.catalog.flagged())


class Shelves:
    """The library as it was a moment ago.

    Up to `FRESH` seconds it is given as it is. Up to `STALE` it is still given at once, and read again behind: who
    reads page after page never waits. After that, or once a file was changed by hand, it is read again first."""

    def __init__(self, runtime: Runtime) -> None:
        self.runtime = runtime
        self._reading, self._refreshing = threading.Lock(), threading.Lock()
        self._last: tuple[Library, float, int] | None = None  # when it was read, and what `forgotten` was

    def now(self) -> Library:
        if (kept := self._kept(FRESH)) is not None:
            return kept
        if (kept := self._kept(STALE)) is not None:
            if self._refreshing.acquire(blocking=False):
                threading.Thread(target=self._refresh, name="api-library", daemon=True).start()
            return kept
        with self._reading:
            return self._kept(FRESH) or self._read()

    def _kept(self, age: float) -> Library | None:
        if self._last is None:
            return None
        library, read, forgotten = self._last
        if forgotten != self.runtime.browser.forgotten or time.monotonic() - read > age:
            return None
        return library

    def _read(self) -> Library:
        began, forgotten = time.monotonic(), self.runtime.browser.forgotten
        library = Library(self.runtime.browser.catalog(), self.runtime.history.arrivals())
        self._last = library, began, forgotten
        return library

    def _refresh(self) -> None:
        try:
            with self._reading:
                was, now = self._last, self._read()
                for shelf in vars(was[0]) if was is not None else ():
                    getattr(now, shelf)  # what readers asked of the last one is made ready too
        except Exception:
            log.exception("the library could not be read again for the API")
        finally:
            self._refreshing.release()


def allows(runtime: Runtime, limit: Limit | None) -> Callable[[str], bool]:
    """Whether this reader may see a title now: the catalogue may be a moment old, what is hidden never is."""
    if limit is None:
        return lambda _: True
    return lambda title_id: runtime.projection.title(title_id) is not None and not limit.hides(title_id)


def _title(title: TitleInfo, shelf: Shelf, inside: bool) -> dict[str, Any]:
    known, arrived = title.known, shelf.arrived(title)
    return {
        "id": title.title_id,
        "name": title.name,
        "console": title.console,
        "genres": title.genres,
        "types": [kind for kind in TYPES if kind in title.types],
        "version": title.latest,
        "version_name": title.latest_name,
        "newer": Newer(version=known.version, released=known.day)
        if known is not None and title.update_exists
        else None,
        "size": title.size,
        "arrived": stamp(arrived) if arrived is not None else None,
        "sources": title.sources if inside else None,
        "pending": title.pending if inside else None,
    }


def _file(file: FileInfo, shelf: Shelf, inside: bool) -> FileLine:
    arrived = shelf.dates.get((file.app_id, file.version))
    line: dict[str, Any] = {
        "type": file.type,
        "app_id": file.app_id,
        "version": file.version,
        "version_name": file.version_name,
        "format": file.format,
        "size": file.size,
        "sha256": file.sha256,
        "system": file.system,
        "arrived": stamp(arrived) if arrived is not None else None,
    }
    if inside:
        line |= {
            "id": file_id(file.source, file.path),
            "source": file.source,
            "name": file.name,
            "served": file.served,
            "by_hand": file.by_hand,
            "conflict": bool(file.problem),
        }
    return FileLine(**line)


# -- the routes ----------------------------------------------------------------------------------------


def moment(text: str | None, name: str) -> float | None:
    if text is None:
        return None
    if (at := parse_time(text)) is None:
        raise bad_request(f"{name} is a time, as 2026-12-24T12:00:00Z.")
    return at.timestamp()


@dataclass(frozen=True, slots=True)
class Reader:
    """What the routes share."""

    runtime: Runtime
    pages: Callable[[], Pages]
    shelves: Shelves
    accounts: BridgeAccounts

    def library(self, request: Request) -> Library:
        """The library as the token of this request may know it."""
        caller: Caller = request.state.caller
        library = self.shelves.now()
        return library if caller.sources is None else library.within(caller.sources)

    def limit(self, account: User | None) -> Limit | None:
        """What is hidden from a member; None for the bridge's own token, from which nothing is."""
        return self.accounts.limit(account) if account is not None else None

    def cut[T](
        self,
        request: Request,
        rows: Sequence[T],
        key: Callable[[T], SortKey],
        cursor: str | None,
        size: int | None,
        *filters: str | None,
    ) -> tuple[list[T], dict[str, Any]]:
        """A page of these rows, which are in the order of `key`, and what a list says of itself. The cursor is for this
        address, these filters and, for a member, this account."""

        def read(after: SortKey | None, count: int) -> Sequence[T]:
            start = bisect_right(rows, after, key=key) if after is not None else 0
            return rows[start : start + count]

        items, following = self.pages().cut(
            read, key, cursor=cursor, size=text(size), listing=listing(request, *filters)
        )
        return items, {"total": len(rows), "next": following}


def text(size: int | None) -> str | None:
    return str(size) if size is not None else None


def listing(request: Request, *filters: str | None) -> tuple[str | None, ...]:
    account = account_of(request)
    return (request.url.path, *((account.name, account.created) if account is not None else ("", "")), *filters)


def account_of(request: Request) -> User | None:
    caller: Caller = request.state.caller
    return caller.account


def add_routes(routes: Routes, runtime: Runtime, accounts: BridgeAccounts, pages: Callable[[], Pages]) -> Reader:
    """Every route of this file; what they share, for the routes that act. `pages` is asked for on each request: the
    tokens' file, which has the key of the cursors, may not be readable when the bridge starts."""
    reader = Reader(runtime, pages, Shelves(runtime), accounts)
    _add_library(routes, reader)
    _add_files_to_settle(routes, reader)
    _add_state(routes, reader)
    _add_journal(routes, reader)
    _add_statistics(routes, runtime)
    return reader


def _add_library(routes: Routes, reader: Reader) -> None:
    runtime = reader.runtime

    @routes.add("GET", "/library/titles", "library.read", Titles, members=True, keeps=BOTH)
    def list_titles(  # noqa: PLR0917 (they are the filters of the address)
        request: Request,
        q: Annotated[str, Query(max_length=100, description="Part of a name or of an id.")] = "",
        type: Annotated[Literal["base", "update", "dlc"] | None, Query()] = None,
        genre: Annotated[str, Query(max_length=100)] = "",
        console: Annotated[Literal["switch1", "switch2"] | None, Query()] = None,
        source: Annotated[str, Query(max_length=100, description="Not for a member.")] = "",
        state: Annotated[
            Literal["pending", "hashed", "check", "unmirrored"] | None,
            Query(
                description="`check`: something is to be looked at, see the issues. `unmirrored`: no mirror has the "
                "game. Not for a member."
            ),
        ] = None,
        sheet: Annotated[
            Literal[
                "edited",
                "incomplete",
                "no_icon",
                "no_banner",
                "no_screenshots",
                "no_description",
                "no_publisher",
                "no_release",
                "no_genres",
                "no_age",
            ]
            | None,
            Query(
                description="By the sheet of the game: `edited`, something of it was written by hand; `incomplete`, "
                "it lacks an icon, screenshots, a description, a publisher, a release date, a genre or an age rating; "
                "`no_…`, it lacks that one. Not for a member."
            ),
        ] = None,
        cursor: Cursor = None,
        page_size: Size = None,
    ) -> Titles:
        """The titles, by name.

        The library as it was two minutes ago at most; a file changed in the pages shows at once. A member gets those
        their console would show.
        """
        account = account_of(request)
        inside = account is None
        if not inside and (source or state or sheet):
            raise ProblemError(403, "forbidden", "A member's token does not narrow by source, state nor sheet.")
        library, limit = reader.library(request), reader.limit(account)
        allowed = allows(runtime, limit)
        shelf = library.whole if inside else library.offered
        mirrors = runtime.mirrors if state == "unmirrored" else None
        left = mirrors.coverage() if mirrors is not None and mirrors.any() else None
        among = None
        if sheet:
            ids = [t.title_id for t in shelf.titles]
            among = sheet_edits.narrowed(sheet, ids, runtime.sheet_edits, runtime.projection.title)
        wanted = chooser(
            q=q,
            kind=type or "",
            source=source,
            state=state or "",
            genre=genre,
            console=console or "",
            flagged=library.flagged if state == "check" else (),
            alone=left.alone if left is not None else (),
            among=among,
        )
        titles: Iterable[TitleInfo] = shelf.titles
        if limit is not None and limit.sight is not None:  # a filter sees no more than the reader does
            titles = (limit.trim(t) for t in titles if allowed(t.title_id))
        found = [t for t in titles if wanted(t) and allowed(t.title_id)]
        items, said = reader.cut(
            request, found, _by_name, cursor, page_size, q, type, genre, console, source, state, sheet
        )
        return Titles(
            items=[TitleLine(**_title(t, shelf, inside), files=len(t.files) if inside else None) for t in items], **said
        )

    @routes.add("GET", "/library/titles/{title_id}", "library.read", TitleSheet, members=True, keeps=BOTH)
    def get_title(request: Request, title_id: str) -> TitleSheet:
        """A title and its files.

        A member gets the files this server gives out, without where they are.
        """
        account = account_of(request)
        library = reader.library(request)
        shelf = library.whole if account is None else library.offered
        title = shelf.by_id.get(title_id.upper())
        limit = reader.limit(account)
        if title is None or not allows(runtime, limit)(title.title_id):
            raise not_found("No such title.")
        title = limit.trim(title) if limit is not None else title
        sheet = runtime.projection.title(title.title_id)
        about = {k: getattr(sheet, k) for k in ("publisher", "developer", "release", "languages", "summary")}
        files = [_file(f, shelf, account is None) for f in title.files]
        return TitleSheet(**_title(title, shelf, account is None), **about if sheet is not None else {}, files=files)

    @routes.add("GET", "/library/arrivals", "library.read", ArrivalList, members=True, keeps=BOTH)
    def list_arrivals(
        request: Request, since: Moment = None, cursor: Cursor = None, page_size: Size = None
    ) -> ArrivalList:
        """The versions by the date they came, the last first.

        Those that were there before the bridge noted dates have none, and are not listed. Ask again with `since` to
        read only what came meanwhile.
        """
        account, library, start = account_of(request), reader.library(request), moment(since, "since")
        shelf, limit = library.whole if account is None else library.offered, reader.limit(account)
        allowed = allows(runtime, limit)
        found = [
            c
            for c in shelf.arrivals
            if (start is None or c.at >= start) and allowed(c.title.title_id) and (limit is None or limit.shows(c.file))
        ]
        items, said = reader.cut(request, found, lambda c: c.key, cursor, page_size, since)
        return ArrivalList(
            items=[
                ArrivalLine(
                    title_id=c.title.title_id,
                    name=c.title.name,
                    type=c.file.type,  # type: ignore[arg-type]
                    app_id=c.file.app_id,
                    version=c.file.version,
                    version_name=c.file.version_name,
                    size=c.file.size,
                    arrived=stamp(c.at),
                )
                for c in items
            ],
            **said,
        )

    @routes.add("GET", "/library/homebrew", "library.read", HomebrewList, members=True, keeps=(ACCOUNTS,))
    def list_homebrew(request: Request, cursor: Cursor = None, page_size: Size = None) -> HomebrewList:
        """The homebrew this server follows, by name.

        A member gets those their console would show.
        """
        limit = reader.limit(account_of(request))
        found = [e for e in runtime.projection.library.homebrew(()) if limit is None or not limit.hides_homebrew(e)]
        found.sort(key=lambda e: (caseless(e.name), e.id))
        items, said = reader.cut(request, found, lambda e: (caseless(e.name), e.id), cursor, page_size)
        return HomebrewList(
            items=[
                HomebrewLine(
                    id=e.id,
                    name=e.name,
                    kind=e.effective_kind,
                    author=e.author,
                    version=e.version,
                    build=e.build,
                    summary=e.summary,
                    updated=e.updated,
                )
                for e in items
            ],
            **said,
        )


def _add_files_to_settle(routes: Routes, reader: Reader) -> None:
    @routes.add("GET", "/library/issues", "library.read", Issues, keeps=BOTH)
    def list_issues(request: Request, cursor: Cursor = None, page_size: Size = None) -> Issues:
        """What there is to look at in the library.

        The same file twice, two files for one version, an add-on without its game, a name that says another game than
        its content. The files are in the sheet of the title.
        """
        items, said = reader.cut(request, reader.library(request).issues, lambda i: i[0], cursor, page_size)
        return Issues(items=[line for _, line in items], **said)

    @routes.add("GET", "/library/ignored", "library.read", IgnoredList, keeps=BOTH)
    def list_ignored(request: Request, cursor: Cursor = None, page_size: Size = None) -> IgnoredList:
        """The files the library leaves out, and why."""
        lines = [
            IgnoredLine(
                id=file_id(source, key or path),
                source=source,
                name=path.rsplit("#", 1)[-1].rsplit("/", 1)[-1],
                size=size,
                reason=why,
                assignable=bool(key),
            )
            for source, path, size, why, _, key in reader.runtime.left_out()
            if within(request, source)
        ]
        lines.sort(key=_ignored)
        items, said = reader.cut(request, lines, _ignored, cursor, page_size)
        return IgnoredList(items=items, **said)


def within(request: Request, source: str) -> bool:
    """Whether a source is one the token of this request may know of."""
    caller: Caller = request.state.caller
    return caller.sources is None or source in caller.sources


def _ignored(line: IgnoredLine) -> SortKey:
    return line.source, line.name.lower(), line.id


# -- the state of the bridge ------------------------------------------------------------------------


def task(job: Job) -> dict[str, Any]:
    """A conversion. Neither the file nor what the tool said: both may tell a path."""
    return {
        "id": str(job.id),
        "kind": job.action,
        "state": job.state,
        "title_id": job.title_id,
        "source": job.source,
        "format": job.target,
        "progress": 1.0 if job.state == "done" else round(job.progress, 3),
        "size": job.size_in,
        "result": job.size_out if job.state == "done" else None,
        "created": stamp(job.created),
        "started": stamp(job.started) if job.started else None,
        "finished": stamp(job.finished) if job.finished else None,
    }


def _sources(runtime: Runtime) -> list[SourceLine]:
    counts, stats = runtime.index.counts_by_source(), runtime.stats
    worst: dict[str, health.Check] = {}
    for check in health.run(runtime):
        kind, _, source = check.name.partition(":")
        if kind in ("source", "scan") and (source not in worst or worst[source].status == health.OK):
            worst[source] = check
    lines = []
    for one in runtime.config.sources:
        seen, check, held = stats.sources[one.id], worst[one.id], counts.get(one.id, {})
        lines.append(
            SourceLine(
                id=one.id,
                kind=_KIND[type(one)],
                status=check.status,  # type: ignore[arg-type]
                problem=check.code or None,
                read=stamp(seen.scanned) if seen.scanned is not None else None,
                seconds=round(seen.latency, 1) if seen.latency is not None else None,
                free=seen.free,
                slow=isinstance(one, FolderSource) and one.slow,
                hashed=held.get("hashed", 0),
                pending=held.get("pending", 0),
                ignored=len(stats.ignored.get(one.id, ())) + len(stats.left_out.get(one.id, ())),
            )
        )
    return lines


def _jobs(runtime: Runtime) -> list[Job]:
    return runtime.compressor.jobs() if runtime.compressor is not None else []


def _add_state(routes: Routes, reader: Reader) -> None:
    runtime = reader.runtime

    @routes.add("GET", "/sources", "status.read", Sources, keeps=BOTH)
    def list_sources(request: Request) -> Sources:
        """The sources, in the order of the settings.

        How each is and what it holds. It names no path and no address.
        """
        lines = [line for line in _sources(runtime) if within(request, line.id)]
        return Sources(items=lines, total=len(lines))

    @routes.add("GET", "/traffic", "status.read", TrafficTotals)
    def get_traffic(
        days: Annotated[int, Query(ge=1, le=TRAFFIC_DAYS, description="How many days.")] = 14,
    ) -> TrafficTotals:
        """What the bridge gives out, all machines together.

        The day under way is up to a few seconds late.
        """
        rates = runtime.traffic.rates()
        return TrafficTotals(
            transfers=runtime.traffic.sending(),
            requests_per_second=rates["requests"],
            bytes_per_second=rates["bytes"],
            days=[
                TrafficDay(day=d.day, requests=d.requests, sent=d.sent, errors=d.errors)
                for d in runtime.history.days(days)
            ],
        )

    @routes.add("GET", "/tasks", "status.read", Tasks, keeps=BOTH)
    def list_tasks(request: Request) -> Tasks:
        """The conversions, the last asked for first.

        The fifty last ones since the bridge started. The hashing still to do is in the status and the sources.
        """
        jobs = [j for j in _jobs(runtime) if within(request, j.source)]
        return Tasks(items=[TaskLine(**task(job)) for job in jobs], total=len(jobs))

    @routes.add("GET", "/tasks/{task_id}", "status.read", Task, keeps=BOTH)
    def get_task(request: Request, task_id: str) -> Task:
        """A task."""
        job = next((j for j in _jobs(runtime) if str(j.id) == task_id and within(request, j.source)), None)
        if job is None:
            raise not_found("No such task: it is too old, or the bridge restarted.")
        return Task(**task(job))


# -- the journal ---------------------------------------------------------------------------------------


def _add_journal(routes: Routes, reader: Reader) -> None:
    history = reader.runtime.history

    @routes.add("GET", "/journal", "journal.read", Journal)
    def list_journal(  # noqa: PLR0917 (they are the filters of the address)
        request: Request,
        family: Annotated[
            Literal["files", "consoles", "accounts", "messages", "sign-ins", "bridge"] | None, Query()
        ] = None,
        kind: Annotated[str | None, Query(max_length=32)] = None,
        subject: Annotated[str, Query(max_length=64, description="A source, an account or a title, whole.")] = "",
        since: Moment = None,
        until: Moment = None,
        cursor: Cursor = None,
        page_size: Size = None,
    ) -> Journal:
        """What happened, the last first.

        It names accounts, consoles and operators, never a file: 90 days or 50 000 lines are kept.
        """
        kinds = None if family is None else {k for k, own in _FAMILY.items() if own == family}
        if kind is not None:
            kinds = {kind} if kinds is None else kinds & {kind}
        asked: dict[str, Any] = {
            "kinds": kinds,
            "subject": subject,
            "since": moment(since, "since"),
            "until": moment(until, "until"),
        }
        items, following = reader.pages().cut(
            lambda after, count: history.lines(**asked, before=-int(after[0]) if after else None, limit=count),
            lambda line: (-line[0],),
            cursor=cursor,
            size=text(page_size),
            listing=listing(request, family, kind, subject, since, until),
        )
        return Journal(
            items=[
                JournalLine(
                    time=stamp(e.ts),
                    kind=e.kind,
                    family=_FAMILY.get(e.kind),
                    subject=(e.subject if e.kind in _FAMILY else "") or None,
                    detail=(e.detail if e.kind in TOLD else "") or None,
                    actor=e.actor or None,
                )
                for _, e in items
            ],
            total=history.count_events(**asked),
            next=following,
        )


# -- the statistics ------------------------------------------------------------------------------------


def _shares(counts: Census, what: str) -> Shares:
    """How many consoles have each value: those that fewer than `AT_LEAST` have are added up without their names."""
    found = [(n, name, version) for (field, name, version), n in counts.items() if field == what and n]
    named = sorted((x for x in found if x[0] >= AT_LEAST), key=lambda x: (-x[0], x[1], x[2]))
    return Shares(
        values=[Share(name=name or None, version=version or None, consoles=n) for n, name, version in named],
        others=sum(n for n, _, _ in found if n < AT_LEAST),
    )


def _states(counts: Census, what: str) -> States | None:
    """None for a day counted before the bridge looked at these."""
    if (what, "late", "") not in counts:
        return None
    return States(**{state: counts.get((what, state, ""), 0) for state in ("late", "current", "unknown")})


def _add_statistics(routes: Routes, runtime: Runtime) -> None:
    @routes.add("GET", "/statistics", "statistics.read", Statistics)
    def get_statistics(
        day: Annotated[date | None, Query(description="A day, UTC; without it, the last one counted.")] = None,
    ) -> Statistics:
        """The consoles added up, on one day.

        Those whose user agreed to be counted. Under five of them there is nothing, and a value fewer than five have is
        not named. The day under way is counted again every hour.
        """
        chosen = day or runtime.counts.last()
        counts = runtime.counts.read(chosen, chosen).get(chosen, {}) if chosen is not None else {}
        consoles = counts.get(("consoles", "", ""), 0)
        if chosen is None or consoles < AT_LEAST:
            return Statistics(minimum=AT_LEAST)
        return Statistics(
            minimum=AT_LEAST,
            day=chosen.isoformat(),
            consoles=consoles,
            stale=counts.get(("stale", "", ""), 0),
            firmware=_shares(counts, "firmware"),
            custom=_shares(counts, "custom"),
            models=_shares(counts, "model"),
            apps=_shares(counts, "app"),
            modules=_shares(counts, "module"),
            games=_states(counts, "games"),
            homebrew=_states(counts, "homebrew"),
        )

    @routes.add("GET", "/statistics/days", "statistics.read", StatisticsDays)
    def list_statistics_days(
        days: Annotated[int, Query(ge=1, le=COUNTED_DAYS, description="How far back.")] = 30,
    ) -> StatisticsDays:
        """The consoles added up, day by day."""
        today = datetime.now(UTC).date()
        lines = [
            StatisticsDay(
                day=day.isoformat(),
                consoles=counts[("consoles", "", "")],
                stale=counts.get(("stale", "", ""), 0),
                games=_states(counts, "games"),
                homebrew=_states(counts, "homebrew"),
            )
            for day, counts in sorted(
                runtime.counts.read(
                    today - timedelta(days=days - 1), today, ("consoles", "stale", "games", "homebrew")
                ).items()
            )
            if counts.get(("consoles", "", ""), 0) >= AT_LEAST
        ]
        return StatisticsDays(items=lines, total=len(lines), minimum=AT_LEAST)
