# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""*Library > Arrivals*: the arrival folder (inbox.py) as a person follows it: what waits and why, what was set aside
with what can be done about it, what was filed, and the way back.

The pages name files and the places they have under the two folders, never a whole path.
"""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
from collections.abc import Awaitable, Callable, Iterable, Mapping
from pathlib import Path, PurePosixPath
from typing import Any

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from lantern_bridge import associations, content, inbox
from lantern_bridge.identify import build

PATH = "/admin/library/arrivals"
#: The moves of the journal the page shows, at most.
MOST = 200
#: What can be done with what was set aside, by the reason: the words of the button.
DEEDS = {
    "damaged": "File it anyway",
    "same_version": "Keep both",
    "name_taken": "File under another name",
    "incomplete": "Look at it again",
    "not_a_package": "",
    "duplicate": "",
    "undone": "File it again",
}
#: What a unit that waits is told as, by the decision of the last pass.
_WAITS = {"copying": "Still being copied", "incomplete": "Not whole yet", "damaged": "The content does not match yet"}
DONE = {
    "undone": "The filing is undone: the file is with what is set aside.",
    "retried": "The file is back in the arrival folder: it is looked at in a moment.",
    "approved": "It moves in a moment.",
}


def _under(path: str, root: Path) -> str:
    """A place as it is said: relative to its folder, else by its name alone."""
    with contextlib.suppress(ValueError):
        return Path(path).relative_to(root).as_posix()
    return PurePosixPath(path).name


def looked(admin: Any) -> dict[str, Any]:
    """Everything the page shows; it reads the disk."""
    runtime = admin.runtime
    engine: inbox.Inbox | None = runtime.inbox
    if engine is None:
        return {"on": False, "problem": "", "waiting": [], "aside": [], "history": []}
    problem = engine.check() or engine.problem
    ask = engine.plan.mode == "ask"
    waiting = []
    if not engine.check():
        seen = engine.looked
        for unit in inbox.units(engine.plan.path):
            decision = seen.get(unit.key)
            if decision is not None and decision.unit != unit:
                decision = None
            row: dict[str, Any] = {
                "key": unit.key,
                "name": PurePosixPath(unit.key).name,
                "size": unit.size,
                "seen": inbox.signature(unit),
                "parts": len(unit.files) if unit.cut else 0,
                "state": "Being checked",
                "tone": "wait",
                "to": "",
                "ask": False,
                "deed": "",
            }
            if decision is not None and decision.action == "wait":
                row["state"] = _WAITS.get(decision.reason, "Being checked")
            elif decision is not None:
                filed = decision.action == "file"
                row["state"] = "Ready to be filed" if filed else inbox.REASONS[decision.reason]
                row["tone"] = "ok" if filed else "bad"
                row["to"] = _under(str(decision.targets[0]), engine.library) if filed else ""
                if ask and not engine.approved(unit):
                    row["ask"], row["deed"] = True, "File it" if filed else "Set it aside"
            waiting.append(row)
    journal = inbox.Journal(engine.state / inbox.JOURNAL, write=False)
    try:
        lines = journal.lines(MOST)
        if journal.newer:
            problem = "the journal is of a newer version: nothing is moved"
    except sqlite3.Error as error:
        lines, problem = [], str(error)
    finally:
        journal.close()

    def row_of(line: inbox.Filed) -> dict[str, Any]:
        relative, where = line.files[0]
        game = runtime.game_name(line.title_id) if line.title_id else None
        reason = line.reason or ("undone" if line.state == "undone" else "")
        return {
            "id": line.id,
            "at": line.at,
            "file": PurePosixPath(relative).name,
            "name": line.name or game or "",
            "title_id": line.title_id,
            "why": inbox.REASONS.get(reason, reason),
            "reason": reason,
            "state": line.state,
            "detail": line.detail if line.state == "failed" else "",
            "other": _under(line.detail, engine.library)
            if reason in ("duplicate", "same_version", "name_taken") and line.detail
            else "",
            "place": _under(where, engine.library),
            "structure": line.checked == content.STRUCTURE,
            "deed": DEEDS.get(reason, "Look at it again"),
        }

    aside = [row_of(line) for line in inbox.held(lines)]
    held = {row["id"] for row in aside}
    return {
        "on": True,
        "problem": problem,
        "ask": ask,
        "waiting": waiting,
        "aside": aside,
        "history": [row_of(line) for line in lines if line.id not in held],
    }


def routes(
    router: APIRouter,
    admin: Any,
    *,
    authed: Callable[[Request], Awaitable[tuple[Any, dict[str, str], Response | None]]],
    redirect: Callable[..., Response],
    game_names: Callable[[], Iterable[tuple[str, str]]],
) -> None:
    async def shown(request: Request, session: Any, status: int = 200, error: str | None = None) -> Response:
        said = request.query_params.get("m", "")
        page: Response = admin.page(
            request,
            "_arrivals.html" if request.query_params.get("fragment") else "arrivals.html",
            session,
            status,
            active="inbox",
            **await run_in_threadpool(looked, admin),
            message=admin.tr(request)(DONE[said]) if said in DONE else None,
            error=error,
        )
        return page

    async def deed(request: Request, done: str, act: Callable[[inbox.Inbox, Mapping[str, str], str], None]) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        engine = admin.runtime.inbox
        if engine is None:
            return redirect("/library/arrivals", request)
        try:
            await run_in_threadpool(act, engine, fields, session.name)
        except (inbox.InboxError, OSError, sqlite3.Error) as error:
            why = admin.tr(request)("That could not be done: {why}", why=str(error))
            return await shown(request, session, 409, why)
        return redirect(f"/library/arrivals?m={done}", request)

    @router.get("/library/arrivals")
    async def arrivals(request: Request) -> Response:
        session, _, refused = await authed(request)
        return refused if refused is not None else await shown(request, session)

    @router.post("/library/arrivals/approve")
    async def approve(request: Request) -> Response:
        return await deed(request, "approved", lambda engine, f, _: engine.approve(f.get("key", ""), f.get("seen", "")))

    @router.post("/library/arrivals/{number}/undo")
    async def undo(number: int, request: Request) -> Response:
        def act(engine: inbox.Inbox, _: Mapping[str, str], actor: str) -> None:
            engine.undo(number, actor)

        return await deed(request, "undone", act)

    @router.post("/library/arrivals/{number}/retry")
    async def retry(number: int, request: Request) -> Response:
        def act(engine: inbox.Inbox, _: Mapping[str, str], actor: str) -> None:
            engine.retry(number, actor)

        return await deed(request, "retried", act)

    def line_of(number: int) -> inbox.Filed | None:
        engine = admin.runtime.inbox
        if engine is None:
            return None
        journal = inbox.Journal(engine.state / inbox.JOURNAL, write=False)
        try:
            found = journal.get(number)
        finally:
            journal.close()
        return found if found is not None and inbox.set_aside(found) else None

    async def choosing(
        request: Request, session: Any, line: inbox.Filed, fields: Mapping[str, str], error: str | None = None
    ) -> Response:
        """The page that asks which game a file set aside is."""
        runtime = admin.runtime
        file = PurePosixPath(line.files[0][0]).name
        typed = fields.get("q")
        query = (typed if typed is not None else associations.query_of(file))[:100]
        found = await asyncio.to_thread(lambda: associations.candidates(query, game_names()))
        library = runtime.browser.catalog().titles
        shown_page: Response = admin.page(
            request,
            "arrival_game.html",
            session,
            400 if error else 200,
            active="inbox",
            number=line.id,
            file_name=file,
            query=query,
            games=[{"id": c.title_id, "name": c.name, "listed": c.title_id in library} for c in found],
            f={
                k: fields.get(k, v)
                for k, v in {"game": "", "kind": "base", "version": "", "dlc": "", "other": ""}.items()
            },
            atlas=runtime.atlas is not None and len(runtime.atlas) > 0,
            error=error,
        )
        return shown_page

    @router.get("/library/arrivals/{number}/game")
    async def game_page(number: int, request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        line = await run_in_threadpool(line_of, number)
        if line is None:
            return redirect("/library/arrivals", request)
        return await choosing(request, session, line, request.query_params)

    @router.post("/library/arrivals/{number}/game")
    async def game_save(number: int, request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        line = await run_in_threadpool(line_of, number)
        engine = admin.runtime.inbox
        if line is None or engine is None:
            return redirect("/library/arrivals", request)
        t = admin.tr(request)
        try:
            app_id, version = associations.choice(
                fields.get("kind", ""),
                fields.get("other", "").strip() or fields.get("game", ""),
                fields.get("version", "") if fields.get("kind") != "base" else "",
                fields.get("dlc", ""),
            )
        except associations.ChoiceError as error:
            return await choosing(request, session, line, fields, t(str(error)))
        name = admin.runtime.game_name(build(app_id, version, "", "nsp").title_id) or ""
        try:
            await run_in_threadpool(lambda: engine.retry(number, session.name, game=(app_id, version, name)))
        except (inbox.InboxError, OSError, sqlite3.Error) as error:
            return await choosing(request, session, line, fields, t("That could not be done: {why}", why=str(error)))
        return redirect("/library/arrivals?m=retried", request)
