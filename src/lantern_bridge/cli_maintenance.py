# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""`lantern-bridge maintenance on|off|status`: the maintenance from a terminal, without the pages.

The bridge may be running: it follows the file within two seconds. It may be stopped too: it is in maintenance when it
starts. Times are those of this machine."""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from lantern_bridge.cli_accounts import ACTOR

NEVER = -1
_LENGTH = re.compile(r"(?:(\d{1,3})d)?(?:(\d{1,4})h)?(?:(\d{1,5})m?)?")


def _length(text: str) -> int:
    """`90`, `90m`, `2h`, `1h30` or `1d`, in seconds."""
    found = _LENGTH.fullmatch(text.strip().lower())
    days, hours, minutes = (int(part or 0) for part in found.groups()) if found else (0, 0, 0)
    if not (seconds := ((days * 24 + hours) * 60 + minutes) * 60):
        raise argparse.ArgumentTypeError(f"{text!r} is no length: 90m, 2h, 1h30 or 1d")
    return seconds


def _grace(text: str) -> int:
    return 0 if text.strip() == "0" else _length(text)


def _warn(text: str) -> int:
    """How long before the start; NEVER for `never`."""
    return NEVER if text.strip().lower() == "never" else _grace(text)


def _moment(text: str) -> float:
    """`21:00`, the next one, or `2026-12-28 21:00`; with a zone (`…Z`, `…+01:00`) when it is not this machine's."""
    if re.fullmatch(r"\d{1,2}:\d\d", text):
        now = datetime.now().astimezone()
        try:
            at = datetime.strptime(text, "%H:%M").time()
        except ValueError:
            raise argparse.ArgumentTypeError(f"{text!r} is no hour") from None
        # the calendar's next day, not 24 hours: the clocks may change in between
        today = datetime.combine(now.date(), at)
        soon = today if today.timestamp() > now.timestamp() else today + timedelta(days=1)
        return soon.timestamp()
    try:
        return datetime.fromisoformat(text).timestamp()
    except (ValueError, OverflowError, OSError):
        raise argparse.ArgumentTypeError(f'{text!r} is no time: 21:00 or "2026-12-28 21:00"') from None


def _words(text: str) -> tuple[str, str]:
    code, mark, said = text.partition("=")
    if not mark:
        raise argparse.ArgumentTypeError('write the language and the text: fr="Retour ce soir"')
    return code, said


def add_parsers(commands: Any, default_config: Path, config_help: str) -> None:
    group = commands.add_parser(
        "maintenance", help="let the consoles wait while you work on the server (the bridge may run)"
    )
    actions = group.add_subparsers(dest="action", required=True)
    on = actions.add_parser("on", help="put the bridge in maintenance, now or later, or change the maintenance")
    on.add_argument("--at", type=_moment, metavar="TIME", help='21:00 or "2026-12-28 21:00" (default: now)')
    end = on.add_mutually_exclusive_group()
    end.add_argument("--until", type=_moment, metavar="TIME", help="when it should be over")
    end.add_argument(
        "--for", type=_length, dest="lasts", metavar="LENGTH", help="how long it lasts: 90m, 2h, 1h30 or 1d"
    )
    on.add_argument(
        "--stay", action="store_true", help="do not end by itself at that hour (it does a day later all the same)"
    )
    on.add_argument("--text", help="a few words the consoles show")
    on.add_argument(
        "--text-in",
        type=_words,
        action="append",
        default=[],
        metavar="LANGUAGE=TEXT",
        help="the same in a language, repeated for each",
    )
    on.add_argument(
        "--grace",
        type=_grace,
        default=None,
        metavar="LENGTH",
        help="how long the downloads under way go on for (default: 15m; 0 stops them)",
    )
    on.add_argument(
        "--warn",
        type=_warn,
        default=None,
        metavar="LENGTH",
        help="how long before the start the people who chose to hear of it are told (default: 1d), or never",
    )
    off = actions.add_parser("off", help="end the maintenance, or call off the one planned")
    status = actions.add_parser("status", help="whether there is one, and until when")
    status.add_argument("--json", action="store_true", help="print JSON (schema 1)")
    for parser in (on, off, status):
        parser.add_argument("--config", type=Path, default=default_config, help=config_help)


def _hour(at: float) -> str:
    return datetime.fromtimestamp(at).astimezone().strftime("%Y-%m-%d %H:%M (UTC%z)")


def run(args: argparse.Namespace) -> int:
    from lantern_bridge.history import History
    from lantern_bridge.maintenance import GRACE, WARN, Keeper, MaintenanceError, MaintenanceOff

    state = args.config.resolve().parent
    if not state.is_dir():
        print(f"lantern-bridge: {state} is not there", file=sys.stderr)
        return 1
    history = History(state / "activity.sqlite3")
    keeper = Keeper(state)
    keeper.tell = history.event
    try:
        if args.action == "status":
            return _status(keeper, as_json=args.json)
        if args.action == "off":
            window = keeper.stop(ACTOR)
            print("There is no maintenance." if window is None else "The maintenance is over.")
            return 0
        if args.text is not None and args.text_in:
            raise MaintenanceError("give --text, or --text-in for each language, not both")
        keeper.plan(
            args.at,
            args.until,
            lasts=args.lasts,
            resume=not args.stay,
            grace=GRACE if args.grace is None else args.grace,
            text=dict(args.text_in) or args.text,
            warn=WARN if args.warn is None else None if args.warn == NEVER else args.warn,
            by=ACTOR,
        )
        return _status(keeper, as_json=False)
    except (MaintenanceError, MaintenanceOff, sqlite3.Error) as error:
        print(f"lantern-bridge: {error}", file=sys.stderr)
        return 1
    finally:
        keeper.close()
        history.close()


def _status(keeper: Any, *, as_json: bool) -> int:
    now = time.time()
    window = keeper.store.current()
    if window is not None and now >= window.over:
        window = None
    if as_json:

        def utc(at: float | None) -> str | None:
            return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at)) if at is not None else None

        doc: dict[str, Any] = {"schema": 1, "state": "none"}
        if window is not None:
            doc |= {
                "state": "active" if window.active(now) else "planned",
                "start": utc(window.start),
                "end": utc(window.end),
                "resume": window.resume,
                "over": utc(window.over),
                "grace_minutes": window.grace // 60,
                "text": window.text,
                "warn_minutes": window.warn // 60 if window.warn is not None else None,
            }
        print(json.dumps(doc, indent=2, ensure_ascii=False))
        return 0
    if window is None:
        print("There is no maintenance.")
        return 0
    print(f"In maintenance since {_hour(window.start)}." if window.active(now) else f"Planned: {_hour(window.start)}.")
    if window.end is not None:
        print(f"{'It ends by itself' if window.resume else 'It should be over'} at {_hour(window.end)}.")
    if window.end is None or not window.resume:
        print(f"End it with `lantern-bridge maintenance off`; it is over in any case at {_hour(window.over)}.")
    return 0
