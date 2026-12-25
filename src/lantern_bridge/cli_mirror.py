# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""`lantern-bridge mirror`: runs a machine that is a mirror of a bridge, and nothing else (lone_mirror.py).

Each option may come from a variable of the environment instead, for a container: ``LANTERN_MIRROR_`` and its name."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from lantern.client import invitation_link
from lantern.http import plain_http_allowed

from lantern_bridge.config import ConfigError, mirror_address, parse_spki

_OPTIONS: tuple[tuple[str, str, type], ...] = (
    ("bridge", "the address of the bridge to mirror, https://…, or the link of an invitation it made", str),
    ("url", "where the consoles reach this machine, https://… (http://… to an address of a private network)", str),
    ("invitation", "the code of an invitation of the bridge; without one, a code to approve there is in the logs", str),
    ("name", "what the bridge calls this machine (default: Mirror)", str),
    ("state", "where the access and the list of the copies are kept (default: ./mirror)", str),
    ("folder", "where the copies go (default: in the state folder)", str),
    ("gib", "the most the copies may take, in GiB (default: the whole disk but a tenth)", int),
    ("rate", "the most read at the bridge, in MiB a second (default: no limit)", float),
    ("line", "what the line of this machine can send, in Mb/s: the bridge then knows when it is busy", int),
    ("bridge-spki", "the SHA-256 of the key of the bridge's certificate, when no authority vouches for it", str),
    ("spki", "the same of the certificate of this machine", str),
)


def add_parser(commands: Any) -> None:
    mirror = commands.add_parser(
        "mirror",
        help="keep copies of what a bridge gives the most, and give them to its consoles",
        epilog="Each option may be a variable of the environment too: LANTERN_MIRROR_URL, LANTERN_MIRROR_GIB…",
    )
    for name, says, kind in _OPTIONS:
        mirror.add_argument(f"--{name}", type=kind, default=None, help=says)
    mirror.add_argument("--host", default="127.0.0.1")
    mirror.add_argument("--port", type=int, default=8080)
    mirror.add_argument("--json-logs", action="store_true", help="write the logs as JSON lines (for a container)")


def _read(args: argparse.Namespace) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for name, _, kind in _OPTIONS:
        key = name.replace("-", "_")
        value = getattr(args, key)
        if value is None and (said := os.environ.get(f"LANTERN_MIRROR_{key.upper()}", "").strip()):
            try:
                value = kind(said)
            except ValueError:
                raise ConfigError(f"LANTERN_MIRROR_{key.upper()}: {said!r} is no number") from None
        found[key] = value
    return found


def run(args: argparse.Namespace) -> int:
    from lantern_bridge.logs import LogRing, install
    from lantern_bridge.lone_mirror import Plan, make_mirror

    try:
        said = _read(args)
        bridge, invitation, spki = said["bridge"] or "", said["invitation"] or "", said["bridge_spki"]
        if "invitation=" in bridge:
            try:
                link = invitation_link(bridge)
            except ValueError:
                raise ConfigError("this is not the link of an invitation") from None
            bridge, invitation, spki = link.url, link.code, spki or link.spki
        if not bridge or not said["url"]:
            raise ConfigError("say which bridge (--bridge https://…) and where the consoles reach this machine (--url)")
        parts = urlsplit(bridge if "://" in bridge else f"https://{bridge}")
        bridge = f"{parts.scheme}://{parts.netloc}/"
        if not parts.hostname or not plain_http_allowed(bridge):
            raise ConfigError("a bridge is reached over https")
        for key in ("gib", "rate", "line"):
            if (said[key] or 0) < 0:
                raise ConfigError(f"--{key} is not negative")
        plan = Plan(
            bridge,
            mirror_address(said["url"]),
            said["name"] or "Mirror",
            invitation,
            parse_spki(spki, "--bridge-spki") if spki else None,
            parse_spki(said["spki"], "--spki") if said["spki"] else None,
            gib=said["gib"] or 0,
            folder=str(Path(said["folder"]).resolve()) if said["folder"] else None,
            rate=said["rate"] or 0.0,
            line_mbps=said["line"] or 0,
        )
    except ConfigError as error:
        print(f"lantern-bridge: {error}", file=sys.stderr)
        return 1
    import uvicorn

    from lantern_bridge.dated import Dated

    install(LogRing(), json_lines=args.json_logs)
    uvicorn.run(
        Dated(make_mirror(plan, Path(said["state"] or "mirror").resolve())),
        host=args.host,
        port=args.port,
        access_log=False,  # who takes what is nothing to keep here (SPEC.md § 19.7)
        timeout_graceful_shutdown=7,
        date_header=False,
    )
    return 0
