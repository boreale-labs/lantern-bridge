# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the API does to the library: read, hash, convert, delete, name a file's game, follow a homebrew.

Each route calls what the page calls (actions.py): the same rules, the same line in the journal, with the name of the
token. What a page asks a person to confirm, a caller says again: the name of the file it deletes, the id of the source
it hashes again. Asking twice does it once, or answers that there is nothing left to do.

None is open to a member's token.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, NoReturn

from fastapi import Path as InPath
from fastapi import Query, Request, Response
from lantern.server.http import ProblemError, bad_request, not_found
from lantern.server.pairing import slow_down

from lantern_bridge import actions, associations, releases
from lantern_bridge.actions import Refused
from lantern_bridge.api import BASE
from lantern_bridge.api.answers import (
    Chosen,
    Conversion,
    Deleted,
    Follow,
    Forgotten,
    Game,
    HomebrewSourceLine,
    HomebrewSources,
    Offer,
    OfferedHomebrew,
    Queued,
    Rehash,
    Rehashed,
    RehashLine,
    RehashSource,
    Repositories,
    Repository,
    RepositoryLine,
    SourceCatalog,
    SourceHomebrew,
    Task,
    Trial,
    Unfollowed,
)
from lantern_bridge.api.door import Caller, LacksRight
from lantern_bridge.api.reading import Cursor, Reader, Size, task, within
from lantern_bridge.api.rights import ACCOUNTS, BOTH
from lantern_bridge.api.routes import Routes, stamp
from lantern_bridge.catalog import FileInfo, TitleInfo, file_id
from lantern_bridge.config import Config, ConfigError, HomebrewRepo, Source
from lantern_bridge.homebrew_sources import App, Shelf
from lantern_bridge.homebrew_sources import HomebrewSources as Service
from lantern_bridge.open_source import SourceError

if TYPE_CHECKING:
    from lantern_bridge.admin import Admin
    from lantern_bridge.runtime import Runtime

#: The most lines one request may give.
MOST = 500
_STATUS = {
    "read_only": (403, "read_only"),
    "gone": (404, "not_found"),
    "failed": (500, "not_done"),
    "not_ready": (409, "not_ready"),
    "full": (409, "not_ready"),
    "unsupported": (400, "bad_request"),
    "name": (400, "bad_request"),
    "empty": (400, "bad_request"),
    "protected": (403, "protected"),
}


@contextmanager
def refusals() -> Iterator[None]:
    """A refusal of what the pages call too, as the API answers it."""
    try:
        yield
    except Refused as error:
        status, code = _STATUS.get(error.code, (409, "conflict"))
        raise ProblemError(status, code, str(error)) from None


def actor_of(request: Request) -> str:
    caller: Caller = request.state.caller
    return caller.actor


def _source(request: Request, runtime: Runtime, ident: str) -> Source:
    found = next((s for s in runtime.config.sources if s.id == ident and within(request, ident)), None)
    if found is None:
        raise not_found("No such source.")
    return found


def _file(request: Request, reader: Reader, ident: str) -> tuple[TitleInfo, FileInfo]:
    found = reader.library(request).files.get(ident)
    if found is None:
        raise not_found("No such file.")
    return found


def add_routes(routes: Routes, reader: Reader, admin: Admin) -> None:
    """Every route of this file."""
    _add_sources(routes, reader)
    _add_files(routes, reader)
    _add_tasks(routes, reader)
    _add_games(routes, reader)
    _add_homebrew(routes, reader, admin)
    _add_homebrew_sources(routes, reader)


# -- the sources -----------------------------------------------------------------------------------------


def _add_sources(routes: Routes, reader: Reader) -> None:
    runtime = reader.runtime
    trying: set[str] = set()
    lock = threading.Lock()

    @routes.add("POST", "/sources/read", "sources.scan", Queued, status=202, keeps=BOTH)
    def read_sources(request: Request) -> Queued:
        """Reads every source again now.

        Asked for again within ten seconds, it is the same reading.
        """
        caller: Caller = request.state.caller
        if caller.sources is None:
            actions.read_again(runtime, actor=actor_of(request))
        else:
            for source in runtime.config.sources:
                if source.id in caller.sources:
                    actions.read_again(runtime, source.id, actor=actor_of(request))
        return Queued()

    @routes.add("POST", "/sources/{source_id}/read", "sources.scan", Queued, status=202, keeps=BOTH)
    def read_source(request: Request, source_id: str) -> Queued:
        """Reads a source again now.

        Asked for again within ten seconds, it is the same reading.
        """
        source = _source(request, runtime, source_id)
        actions.read_again(runtime, source.id, actor=actor_of(request))
        return Queued(source=source.id)

    @routes.add("POST", "/sources/{source_id}/test", "sources.scan", Trial, heavy=True, keeps=BOTH)
    def test_source(request: Request, source_id: str) -> Trial:
        """Tries whether a source can be read.

        A folder is looked at; a shop is asked for its files, which may take a while. Nothing is changed. One trial of
        a source at a time.
        """
        source = _source(request, runtime, source_id)
        with lock:
            if source.id in trying:
                raise slow_down(5, "This source is being tried.")
            trying.add(source.id)
        try:
            found = actions.try_source(runtime, source)
        finally:
            with lock:
                trying.discard(source.id)
        lists = {"files": True, "empty": False}.get(found.code) if source.id in runtime.shops else None
        return Trial(source=source.id, ok=found.ok, problem=None if found.ok else found.code, lists=lists)

    @routes.add("POST", "/sources/{source_id}/rehash", "sources.hash", Queued, heavy=True, status=202, keeps=BOTH)
    def rehash_source(request: Request, source_id: str, asked: RehashSource) -> Queued:
        """Hashes every file of a source again.

        They leave the library until it is done, which takes hours for a big one: `confirm` is the id of the source.
        """
        source = _source(request, runtime, source_id)
        if asked.confirm != source.id:
            raise bad_request("confirm is the id of the source.")
        return Queued(source=source.id, files=actions.rehash_source(runtime, source.id, actor=actor_of(request)))


# -- the files ---------------------------------------------------------------------------------------------


def _add_files(routes: Routes, reader: Reader) -> None:
    runtime = reader.runtime

    @routes.add("POST", "/library/rehash", "sources.hash", Rehashed, heavy=True, status=202, keeps=BOTH)
    def rehash_files(request: Request, asked: Rehash) -> Rehashed:
        """Hashes files again, first in line.

        Up to 500 titles and files at once. They leave the library until they are hashed. Each line has its result:
        one that is not found stops none of the others.
        """
        given = len(asked.titles) + len(asked.files)
        if not 1 <= given <= MOST:
            raise bad_request(f"Give from 1 to {MOST} titles and files.")
        library = reader.library(request)
        lines, files, titles = [], set(), set()
        for ident in asked.titles:
            title = library.catalog.titles.get(ident.upper())
            mine = {(f.source, f.path) for f in title.files} if title is not None else set()
            lines.append(RehashLine(id=ident, result="queued" if mine else "not_found", files=len(mine)))
            files |= mine
            if title is not None:
                titles.add(title.title_id)
        for ident in asked.files:
            held = library.files.get(ident)
            lines.append(RehashLine(id=ident, result="queued" if held else "not_found", files=1 if held else 0))
            if held is not None:
                files.add((held[1].source, held[1].path))
                titles.add(held[0].title_id)
        if not asked.dry_run:
            subject = next(iter(titles)) if len(titles) == 1 else ""
            actions.rehash_files(runtime, files, subject, actor=actor_of(request))
        return Rehashed(items=lines, files=len(files), dry_run=asked.dry_run)

    @routes.add("DELETE", "/library/files/{file_id}", "files.delete", Deleted, keeps=BOTH)
    def delete_file(
        request: Request,
        file_id: str,
        confirm: Annotated[str, Query(max_length=1000, description="The name of the file, as its title gives it.")],
    ) -> Deleted:
        """Deletes a file from the disk, for good.

        Only in a folder the settings open to changes. Asked for again, there is no such file.
        """
        title, file = _file(request, reader, file_id)
        if confirm != file.name:
            raise bad_request("confirm is the name of the file.")
        with refusals():
            actions.delete_file(runtime, title.title_id, file.source, file.path, actor=actor_of(request))
        return Deleted(id=file_id, title_id=title.title_id)

    @routes.add("POST", "/library/files/{file_id}/convert", "library.convert", Task, status=202, keeps=BOTH)
    def convert_file(request: Request, response: Response, file_id: str, asked: Conversion) -> Task:
        """Compresses a file, or decompresses it.

        NSP to NSZ and XCI to XCZ, or back, in a folder the settings open to changes. The answer is the task, and
        `Location` its address. Asked for again before it is done, it is the same task.
        """
        caller: Caller = request.state.caller
        if asked.delete_original and "files.delete" not in caller.rights:
            raise LacksRight("This token lacks the right files.delete.", "files.delete")
        title, file = _file(request, reader, file_id)
        with refusals():
            job = actions.convert_file(
                runtime,
                title.title_id,
                file.source,
                file.path,
                level=asked.level,
                block=asked.mode == "block",
                delete_original=asked.delete_original,
                actor=caller.actor,
            )
        response.headers["Location"] = f"{BASE}/tasks/{job.id}"
        return Task(**task(job))


def _add_tasks(routes: Routes, reader: Reader) -> None:
    runtime = reader.runtime

    @routes.add("POST", "/tasks/{task_id}/cancel", "library.convert", Task, status=202, keeps=BOTH)
    def cancel_task(request: Request, task_id: str) -> Task:
        """Stops a task.

        The folder is left as it was. One that runs takes a moment to stop: read it again. Stopped already, nothing
        happens; finished, it is too late (409).
        """
        jobs = runtime.compressor.jobs() if runtime.compressor is not None else []
        job = next((j for j in jobs if str(j.id) == task_id and within(request, j.source)), None)
        if job is None:
            raise not_found("No such task: it is too old, or the bridge restarted.")
        if not actions.cancel_conversion(runtime, job.id, actor=actor_of(request)) and not job.cancel:
            raise ProblemError(409, "conflict", f"The task is over: {job.state}.")
        return Task(**task(job))


# -- the game of an ignored file ------------------------------------------------------------------------------


def _add_games(routes: Routes, reader: Reader) -> None:
    runtime = reader.runtime

    def place(request: Request, ident: str) -> tuple[str, str] | None:
        """Where a file stands that a person may say the game of, or did."""
        chosen = ((one.source, one.path) for one in runtime.associations.all())
        ignored = ((source, key) for source, *_, key in runtime.left_out() if key)
        known = (x for some in (chosen, ignored) for x in some if within(request, x[0]))
        return next((x for x in known if file_id(*x) == ident), None)

    @routes.add("PUT", "/library/files/{ident}/game", "library.match", Chosen, keeps=BOTH)
    def choose_game(request: Request, ident: str, asked: Game) -> Chosen:
        """Says which game an ignored file is.

        For a file the list of the ignored ones calls `assignable`, or one whose game was said before. It joins the
        library once it is hashed. What the file says itself wins: a game its header contradicts is refused (409).
        """
        where = place(request, ident)
        file = runtime.ignored_file(*where) if where is not None else None
        if file is None:
            raise not_found("No such file to say the game of.")
        if file.size != asked.size:
            raise ProblemError(409, "conflict", "The file is not the one that was listed: look at it again.")
        try:
            app_id, version = associations.choice(
                asked.kind, asked.game, str(asked.version) if asked.version else "", asked.dlc
            )
        except associations.ChoiceError as error:
            raise bad_request(str(error)) from None
        with refusals():
            actions.choose_game(runtime, file, app_id, version, actor=actor_of(request))
        said = associations.Association(file.source, file.path, file.size, file.mtime_ns, app_id, version).identity
        return Chosen(id=ident, title_id=said.title_id, type=said.type, app_id=app_id, version=version)  # type: ignore[arg-type]

    @routes.add("DELETE", "/library/files/{ident}/game", "library.match", Forgotten, keeps=BOTH)
    def forget_game(request: Request, ident: str) -> Forgotten:
        """Forgets which game a file was said to be.

        It goes back to the ignored files. Asked for again, there is nothing to forget (404).
        """
        where = place(request, ident)
        with refusals():
            known = where is not None and actions.forget_game(runtime, *where, actor=actor_of(request))
        if not known:
            raise not_found("Nobody said the game of this file.")
        return Forgotten(id=ident)


# -- the homebrew --------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Who:
    """Who changes the settings, as the journal of the pages writes it."""

    name: str
    role: str
    address: str


def not_written(error: Exception) -> NoReturn:
    text = "The settings cannot be written." if isinstance(error, OSError) else "The settings refuse it."
    raise ProblemError(500 if isinstance(error, OSError) else 409, "not_done", text) from None


def settings_file(admin: Admin) -> Config:
    """The settings as their file has them."""
    try:
        return admin.file()
    except (ConfigError, OSError) as error:
        not_written(error)


def _repository(repo: HomebrewRepo, runtime: Runtime) -> dict[str, object]:
    rows = runtime.releases.status() if runtime.releases is not None else []
    row = next((r for r in rows if r["repo"] == repo.repo), {})
    error = row.get("error")
    return {
        "repository": repo.repo,
        "asset": repo.asset,
        "kind": repo.kind,
        "prerelease": repo.prerelease,
        "release": row.get("tag") or None,
        "served": bool(row.get("served")),
        "renamed": row.get("moved") or None,
        "archived": bool(row.get("archived")),
        "held": bool(row.get("pending") or row.get("held")),
        "risks": [risk["kind"] for risk in row.get("risks", [])],
        "checked": stamp(row["checked"]) if row.get("checked") else None,
        # the others may quote what was answered, or a path
        "problem": (error if error in releases.FIXED else "It cannot be read or served: the pages say why.")
        if error
        else None,
    }


Owner = Annotated[str, InPath(max_length=39)]
Name = Annotated[str, InPath(max_length=104)]


def _add_homebrew(routes: Routes, reader: Reader, admin: Admin) -> None:
    runtime = reader.runtime

    def named(owner: str, name: str) -> str:
        try:
            return releases.parse_repo(f"{owner}/{name}")
        except releases.ReleaseError as error:
            raise bad_request(str(error)) from None

    def find(config: Config, repo: str) -> HomebrewRepo | None:
        return next((r for r in config.homebrew if r.repo.lower() == repo.lower()), None)

    def who(request: Request) -> Who:
        return Who(actor_of(request), "token", admin.client(request))

    @routes.add("GET", "/library/homebrew/repositories", "library.read", Repositories, keeps=(ACCOUNTS,))
    def list_repositories(request: Request, cursor: Cursor = None, page_size: Size = None) -> Repositories:
        """The repositories of GitHub whose releases are served as homebrew, by name."""
        rows = sorted(runtime.config.homebrew, key=lambda r: r.repo.lower())
        items, said = reader.cut(request, rows, lambda r: (r.repo.lower(),), cursor, page_size)
        return Repositories(items=[RepositoryLine(**_repository(r, runtime)) for r in items], **said)  # type: ignore[arg-type]

    # These two change the settings, so they run in the server's own loop, as the pages do (`Admin.change`).

    @routes.add(
        "PUT",
        "/library/homebrew/repositories/{owner}/{name}",
        "homebrew.write",
        Repository,
        heavy=True,
        keeps=(ACCOUNTS,),
    )
    async def follow_repository(request: Request, owner: Owner, name: Name, asked: Follow) -> Repository:
        """Follows a repository of GitHub.

        Its last release is served as homebrew once it is read. Followed already in the same way, nothing happens; in
        another way, stop following it first (409). It is a change of the settings: the streams of events start again.
        """
        repo = named(owner, name)
        wanted = HomebrewRepo(repo, (asked.asset or "").strip() or None, asked.kind, asked.prerelease)
        before = find(settings_file(admin), repo)
        if before is not None:
            if (before.asset, before.kind, before.prerelease) != (wanted.asset, wanted.kind, wanted.prerelease):
                raise ProblemError(409, "conflict", "This repository is followed in another way.")
            return Repository(**_repository(before, runtime))  # type: ignore[arg-type]
        try:
            await admin.change(lambda config: config.homebrew.append(wanted), who(request), "homebrew_added")
        except (ConfigError, OSError) as error:
            not_written(error)
        return Repository(**_repository(wanted, runtime))  # type: ignore[arg-type]

    @routes.add(
        "DELETE",
        "/library/homebrew/repositories/{owner}/{name}",
        "homebrew.write",
        Unfollowed,
        heavy=True,
        keeps=(ACCOUNTS,),
    )
    async def unfollow_repository(request: Request, owner: Owner, name: Name) -> Unfollowed:
        """Stops following a repository of GitHub.

        Its homebrew leaves the library. Asked for again, it is not there (404).
        """
        before = find(settings_file(admin), named(owner, name))
        if before is None:
            raise not_found("This repository is not followed.")
        try:
            await admin.change(lambda config: config.homebrew.remove(before), who(request), "homebrew_removed")
        except (ConfigError, OSError) as error:
            not_written(error)
        return Unfollowed(repository=before.repo)

    @routes.add("POST", "/library/homebrew/check", "sources.scan", Queued, status=202, keeps=(ACCOUNTS,))
    def check_homebrew(request: Request) -> Queued:
        """Asks GitHub again for the last releases, and reads the homebrew sources again.

        Asked for again within ten seconds, it is the same check. Without a token of GitHub in the settings, GitHub
        answers 60 times an hour.
        """
        actions.check_homebrew(runtime, actor=actor_of(request))
        return Queued()


SourceId = Annotated[str, InPath(pattern=r"^[0-9a-f]{16}$")]
AppId = Annotated[str, InPath(pattern=r"^[a-z0-9][a-z0-9-]*$", max_length=64)]


def _add_homebrew_sources(routes: Routes, reader: Reader) -> None:
    """The homebrew of the sources in Bivouac's open format. A source is added on the pages, where a person reads who
    publishes it."""
    runtime = reader.runtime

    def found(source: str) -> tuple[Service, Shelf]:
        service = runtime.homebrew_sources
        try:
            if service is not None:
                return service, service.shelf(source)
        except SourceError:
            pass
        raise not_found("This source is not in the settings, or it is turned off.")

    def line(service: Service, shelf: Shelf, app: App) -> dict[str, object]:
        row = app.row
        return {
            "id": row.id,
            "homebrew": service.identity(shelf, row.id),
            "name": row.name,
            "summary": row.summary or None,
            "author": row.author,
            "version": row.version or None,
            "category": row.category,
            "level": row.level,
            "risk": row.risk,
            "upkeep": row.upkeep,
            "consoles": list(app.consoles),
            "installs": app.installs,
            "state": app.state,
            "problem": app.why or None,
        }

    def one(service: Service, shelf: Shelf, ident: str) -> App:
        app = service.app(shelf, ident)
        if app is None:
            raise not_found("This source has no such homebrew.")
        return app

    @routes.add("GET", "/library/homebrew/sources", "library.read", HomebrewSources, keeps=(ACCOUNTS,))
    def list_homebrew_sources(request: Request, cursor: Cursor = None, page_size: Size = None) -> HomebrewSources:
        """The sources of homebrew of this server, Bivouac first, and how each is."""
        rows: list[tuple[int, HomebrewSourceLine]] = []
        service = runtime.homebrew_sources
        for key, shelf in service.shelves.items() if service is not None else ():
            if service is None:
                break
            reading, counts = service.readings[key], service.counts(key)
            rows.append(
                (
                    len(rows),
                    HomebrewSourceLine(
                        id=key,
                        name=shelf.name,
                        host=shelf.host,
                        enabled=shelf.config.enabled,
                        mode=shelf.config.mode,  # type: ignore[arg-type]
                        homebrew=len(shelf.rows),
                        offered=counts["offered"],
                        withdrawn=counts["held"],
                        checked=stamp(reading.checked) if reading.checked else None,
                        problem=reading.error or None,
                    ),
                )
            )
        items, said = reader.cut(request, rows, lambda row: (row[0],), cursor, page_size)
        return HomebrewSources(items=[row[1] for row in items], **said)

    @routes.add("GET", "/library/homebrew/sources/{source}/homebrew", "library.read", SourceCatalog, keeps=(ACCOUNTS,))
    def list_source_homebrew(
        request: Request, source: SourceId, cursor: Cursor = None, page_size: Size = None
    ) -> SourceCatalog:
        """What a source lists for the Switch and the Switch 2, by id, offered here or not."""
        service, shelf = found(source)
        rows = sorted(service.apps(shelf, "en"), key=lambda app: app.row.id)
        items, said = reader.cut(request, rows, lambda app: (app.row.id,), cursor, page_size)
        return SourceCatalog(items=[SourceHomebrew(**line(service, shelf, app)) for app in items], **said)  # type: ignore[arg-type]

    @routes.add(
        "PUT",
        "/library/homebrew/sources/{source}/homebrew/{homebrew}",
        "homebrew.write",
        OfferedHomebrew,
        heavy=True,
        keeps=(ACCOUNTS,),
    )
    def offer_homebrew(request: Request, source: SourceId, homebrew: AppId, asked: Offer) -> OfferedHomebrew:
        """Offers a homebrew of a source to the consoles.

        The server takes its file once from its author, checks it, and serves it from then on (`coming`, then
        `offered`). One that may damage a console or open it to others is offered only when `accept` names each of
        these risks (409, which says them).
        """
        service, shelf = found(source)
        one(service, shelf, homebrew)
        try:
            missing = sorted(service.sheet(shelf, homebrew).grave - set(asked.accept))
            if missing:
                raise ProblemError(409, "conflict", f"Read its risks, then accept them: {', '.join(missing)}.")
            actions.choose_homebrew(runtime, source, homebrew, actor=actor_of(request))
        except SourceError as error:
            raise ProblemError(502, "not_done", str(error)) from None
        except OSError as error:
            not_written(error)
        return OfferedHomebrew(**line(service, shelf, one(service, shelf, homebrew)))  # type: ignore[arg-type]

    @routes.add(
        "DELETE",
        "/library/homebrew/sources/{source}/homebrew/{homebrew}",
        "homebrew.write",
        OfferedHomebrew,
        heavy=True,
        keeps=(ACCOUNTS,),
    )
    def leave_homebrew_out(request: Request, source: SourceId, homebrew: AppId) -> OfferedHomebrew:
        """Stops offering a homebrew of a source, now and when everything of the source is offered."""
        service, shelf = found(source)
        one(service, shelf, homebrew)
        try:
            actions.leave_homebrew_out(runtime, source, homebrew, actor=actor_of(request))
        except SourceError:
            raise not_found("This source is not in the settings, or it is turned off.") from None
        except OSError as error:
            not_written(error)
        return OfferedHomebrew(**line(service, shelf, one(service, shelf, homebrew)))  # type: ignore[arg-type]
