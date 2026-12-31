# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""`lantern-bridge inbox`: the arrival folder from a terminal.

Without a word, what waits in it and what was done with what came; `--dry-run`, what would be done with what is there
now; `undo <number>`, a filing taken back. The bridge may be running."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

from lantern_bridge.cli_accounts import ACTOR


def add_parsers(commands: Any, default_config: Path, config_help: str) -> None:
    group = commands.add_parser(
        "inbox", help="the arrival folder: what waits, what was filed, undo (the bridge may run)"
    )
    group.add_argument(
        "--dry-run", action="store_true", help="say what would be done with what is there, and move nothing"
    )
    group.add_argument("--json", action="store_true", help="print JSON (schema 1)")
    group.add_argument("--config", type=Path, default=default_config, help=config_help)
    actions = group.add_subparsers(dest="action")
    undo = actions.add_parser("undo", help="put a filed file aside again (_a-voir)")
    undo.add_argument("number", type=int, help="the number of the filing, as `lantern-bridge inbox` shows it")
    undo.add_argument("--config", type=Path, default=argparse.SUPPRESS, help=config_help)


def _shown(text: str) -> str:
    """A path as a terminal may print it: a name holds what somebody else typed."""
    return "".join(c if c.isprintable() else "?" for c in text)


def run(args: argparse.Namespace) -> int:
    from lantern.server.file_index import SqliteIndex

    from lantern_bridge import associations, inbox, package_facts
    from lantern_bridge.atlas import Atlas
    from lantern_bridge.config import ConfigError, FolderSource, load
    from lantern_bridge.history import History
    from lantern_bridge.maintenance import Keeper

    state = args.config.resolve().parent
    try:
        config = load(args.config)
    except ConfigError as error:
        print(f"lantern-bridge: {error}", file=sys.stderr)
        return 1
    if config.inbox is None:
        print("lantern-bridge: there is no arrival folder: add an [inbox] table to the settings", file=sys.stderr)
        return 1
    if not (state / "index.sqlite3").exists():
        print("No index yet: start the server first.", file=sys.stderr)
        return 1
    package_facts.STORE = None  # nothing is written by a look
    associations.STORE = associations.Store(state / "associations.json")
    roots = {s.id: s.path for s in config.sources if isinstance(s, FolderSource)}
    atlas = Atlas(state / "atlas.json") if config.atlas and (state / "atlas.json").exists() else None

    def name_of(title_id: str) -> str | None:
        known = atlas.get(title_id) if atlas is not None else None
        return known.name if known is not None else None

    history = keeper = None
    try:
        with SqliteIndex(state / "index.sqlite3") as index:
            engine = inbox.Inbox(
                config.inbox,
                inbox.library_of(config),
                state,
                known=lambda: inbox.known_in(index, roots),
                others=tuple(roots.values()),
                name_of=name_of,
            )
            try:
                if args.action == "undo":
                    history, keeper = History(state / "activity.sqlite3"), Keeper(state)
                    engine.paused = lambda: keeper.covers(time.time())
                    engine.tell = lambda kind, title_id, detail, actor: history.event(
                        kind, title_id, detail, actor=actor
                    )
                    done = engine.undo(args.number, ACTOR)
                    for _, place in done.files:
                        print(f"now in {_shown(place)}")
                    return 0
                if args.dry_run:
                    return _preview(engine, as_json=args.json)
                return _status(engine, as_json=args.json)
            finally:
                engine.close()
    except (inbox.InboxError, OSError, sqlite3.Error) as error:
        print(f"lantern-bridge: {error}", file=sys.stderr)
        return 1
    finally:
        if history is not None:
            history.close()
        if keeper is not None:
            keeper.close()
        if atlas is not None:
            atlas.close()


def _preview(engine: Any, *, as_json: bool) -> int:
    from lantern_bridge.content import STRUCTURE
    from lantern_bridge.inbox import ASIDE, REASONS

    found = engine.preview()
    if as_json:
        rows = [
            {
                "files": [f[0] for f in d.unit.files],
                "action": d.action,
                "reason": d.reason,
                "to": [str(t) for t in d.targets],
                "checked": d.checked,
            }
            for d in found
        ]
        print(json.dumps({"schema": 1, "files": rows}, indent=2, ensure_ascii=False))
        return 0
    if not found:
        print("Nothing waits in the arrival folder.")
    for decision in found:
        name = _shown(decision.unit.key)
        if decision.action == "file":
            unread = " (structure only: content not verified)" if decision.checked == STRUCTURE else ""
            print(f"{name}\n  would go to {_shown(str(decision.targets[0]))}{unread}")
        elif decision.action == "aside":
            more = f" ({_shown(decision.detail)})" if decision.detail else ""
            print(f"{name}\n  would be set aside in {ASIDE}: {REASONS[decision.reason]}{more}")
        else:
            more = f": {_shown(decision.detail)}" if decision.detail else ""
            why = {"copying": "still being copied", "damaged": "content does not match yet"}
            print(f"{name}\n  would wait: {why.get(decision.reason, 'not whole')}{more}")
    return 0


def _status(engine: Any, *, as_json: bool) -> int:
    from lantern_bridge.content import STRUCTURE
    from lantern_bridge.inbox import ASIDE, JOURNAL, REASONS, Journal, units

    if why := engine.check():
        print(f"lantern-bridge: {why}", file=sys.stderr)
        return 1
    journal = engine.journal = Journal(engine.state / JOURNAL, write=False)
    if journal.newer:
        print("lantern-bridge: the journal is of a newer version: update lantern-bridge", file=sys.stderr)
        return 1
    waiting = units(engine.plan.path)
    lines = journal.lines(30)
    if as_json:
        doc = {
            "schema": 1,
            "path": str(engine.plan.path),
            "to": engine.plan.to,
            "waiting": [u.key for u in waiting],
            "moves": [
                {
                    "number": x.id,
                    "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(x.at)),
                    "kind": x.kind,
                    "state": x.state,
                    "reason": x.reason,
                    "detail": x.detail,
                    "checked": x.checked,
                    "files": [{"from": a, "to": b} for a, b in x.files],
                }
                for x in lines
            ],
        }
        print(json.dumps(doc, indent=2, ensure_ascii=False))
        return 0
    print(f"Arrival folder {_shown(str(engine.plan.path))}, filed in the source {engine.plan.to!r}.")
    print(f"{len(waiting)} waiting." if waiting else "Nothing waits.")
    for unit in waiting:
        print(f"  {_shown(unit.key)}")
    for line in lines:
        what = "filed" if line.kind == "filed" else f"set aside in {ASIDE}: {REASONS.get(line.reason, line.reason)}"
        if line.kind == "filed" and line.checked == STRUCTURE:
            what = f"{what}, structure only"
        if line.state != "done":
            what = f"{what} ({line.state}{f': {line.detail}' if line.state == 'failed' else ''})"
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(line.at))
        print(f"#{line.id}  {when}  {_shown(what)}\n      {_shown(line.files[0][0])} -> {_shown(line.files[0][1])}")
    return 0
