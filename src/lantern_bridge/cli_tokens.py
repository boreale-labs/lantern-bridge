# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""`lantern-bridge token create|list|narrow|revoke`: the tokens of the API from a terminal, for a bridge in a container.

The bridge may be running: a token serves, or stops, at once. The token itself is printed once, alone on the standard
output, so that a script can keep it; everything else goes to the standard error.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from lantern.server.accounts import User

from lantern_bridge.api.rights import RIGHTS, TEMPLATES
from lantern_bridge.api.tokens import DEFAULT_DAYS, FILE, LIFETIMES, Token, TokenError, TokensOff, TokenStore
from lantern_bridge.cli_accounts import ACTOR
from lantern_bridge.config import Config, ConfigError, load


def add_parsers(commands: Any, default_config: Path, config_help: str) -> None:
    token = commands.add_parser("token", help="make, list or revoke the tokens of the API")
    actions = token.add_subparsers(dest="action", required=True)
    create = actions.add_parser("create", help="make a token; it is printed once and not kept")
    create.add_argument("name", help="what it is for, as the journal will show it")
    rights = create.add_mutually_exclusive_group()
    rights.add_argument("--template", choices=sorted(TEMPLATES), default="read", help="default: read")
    rights.add_argument(
        "--right", action="append", choices=RIGHTS, metavar="RIGHT", help=f"one right, repeated: {', '.join(RIGHTS)}"
    )
    create.add_argument(
        "--days",
        choices=[str(days or "never") for days in LIFETIMES],
        default=str(DEFAULT_DAYS),
        help=f"how long it lives (default: {DEFAULT_DAYS})",
    )
    create.add_argument("--account", help="make it a member's: the settings must let members have tokens")
    create.add_argument(
        "--from",
        dest="networks",
        action="append",
        metavar="ADDRESS",
        help="an address or network it is taken from, repeated; default: any the API answers to",
    )
    create.add_argument(
        "--source",
        dest="sources",
        action="append",
        metavar="ID",
        help="a source it is limited to, repeated; default: every source",
    )
    create.add_argument(
        "--only-account",
        dest="only",
        action="append",
        metavar="NAME",
        help="an account it is limited to, repeated; default: every account",
    )
    narrow = actions.add_parser("narrow", help="take rights from a token, or limit it further, at once")
    narrow.add_argument("id", help="the token's id, as `token list` shows it")
    narrow.add_argument(
        "--from",
        dest="networks",
        action="append",
        metavar="ADDRESS",
        help="the list it keeps, repeated: inside the one it has, if it has one",
    )
    narrow.add_argument(
        "--source", dest="sources", action="append", metavar="ID", help="the sources it keeps, repeated"
    )
    narrow.add_argument(
        "--only-account", dest="only", action="append", metavar="NAME", help="the accounts it keeps, repeated"
    )
    narrow.add_argument("--drop", action="append", choices=RIGHTS, metavar="RIGHT", help="a right it loses, repeated")
    listing = actions.add_parser("list", help="the tokens, their rights and when they were last used")
    listing.add_argument("--account", help="only those of this account")
    revoke = actions.add_parser("revoke", help="end a token at once")
    revoke.add_argument("id", help="the token's id, as `token list` shows it")
    for parser in (create, listing, narrow, revoke):
        parser.add_argument("--config", type=Path, default=default_config, help=config_help)
    for parser in (create, listing):
        parser.add_argument("--json", action="store_true", help="print JSON (schema 1)")


def _day(seconds: int | None) -> str | None:
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%d") if seconds is not None else None


def _doc(token: Token) -> dict[str, Any]:
    return {
        "id": token.id,
        "name": token.name,
        "account": token.account or None,
        "rights": list(token.rights),
        "made_by": token.made_by,
        "created": _day(token.created),
        "expires": _day(token.expires),
        "expired": token.expired(),
        "last_used": _day(token.used),
        "address": token.address or None,
        "networks": list(token.networks),
        "sources": list(token.sources),
        "accounts": list(token.account_names),
    }


def _note(state: Path, kind: str, token: Token) -> None:
    from lantern_bridge.history import History

    history = History(state / "activity.sqlite3")
    history.event(kind, token.name, token.account, actor=ACTOR)
    history.close()


def run(args: argparse.Namespace) -> int:
    state = args.config.resolve().parent
    try:
        config = load(args.config)
        store = TokenStore(state / FILE)
        try:
            if args.action == "create":
                return _create(args, store, state, config)
            if args.action == "narrow":
                return _narrow(args, store, state, config)
            return _list(args, store) if args.action == "list" else _revoke(args, store, state)
        finally:
            store.close()
    except (ConfigError, TokenError, TokensOff, OSError, sqlite3.Error) as error:
        print(f"lantern-bridge: {error}", file=sys.stderr)
        return 1


def _accounts(state: Path, names: list[str] | None) -> list[User]:
    from lantern.server import SqliteAccounts

    found = []
    if names:
        with SqliteAccounts(state / "accounts.sqlite3") as accounts:
            for name in names:
                if (user := accounts.user(name)) is None:
                    raise TokenError("No such account.")
                found.append(user)
    return found


def _sources(config: Config, ids: list[str] | None) -> list[str]:
    if set(ids or ()) - {source.id for source in config.sources}:
        raise TokenError("No such source.")
    return ids or []


def _create(args: argparse.Namespace, store: TokenStore, state: Path, config: Config) -> int:
    enabled, member_rights = config.api.enabled, config.api.member_rights
    owner = _accounts(state, [args.account])[0] if args.account is not None else None
    secret, made = store.create(
        args.name,
        args.right or TEMPLATES[args.template],
        made_by=ACTOR,
        days=None if args.days == "never" else int(args.days),
        owner=owner,
        member_rights=member_rights,
        networks=args.networks or (),
        sources=_sources(config, args.sources),
        accounts=_accounts(state, args.only),
    )
    _note(state, "token_created", made)
    if args.json:
        print(json.dumps({"schema": 1, "secret": secret, "token": _doc(made)}, indent=2, ensure_ascii=False))
    else:
        print(secret)
        end = f"until {_day(made.expires)}" if made.expires is not None else "with no end: revoke it when it is done"
        print(f"{made.id}, {end}. Keep it now: it is not shown again.", file=sys.stderr)
    if not enabled:
        print("The API is off: turn it on with `enabled = true` under `[api]` in the settings.", file=sys.stderr)
    return 0


def _list(args: argparse.Namespace, store: TokenStore) -> int:
    docs, after = [], None
    while rows := store.page(args.account, after=after, limit=500):
        docs += [_doc(token) for token in rows]
        after = (rows[-1].account, rows[-1].id)
    if args.json:
        print(json.dumps({"schema": 1, "tokens": docs}, indent=2, ensure_ascii=False))
        return 0
    for doc in docs:
        end = "expired" if doc["expired"] else doc["expires"] or "no end"
        rights = " ".join(doc["rights"])
        where = " ".join(doc["networks"]) or "-"
        only = [" ".join(doc["sources"]) or "-", " ".join(doc["accounts"]) or "-"]
        print(
            "\t".join(
                (doc["id"], doc["name"], doc["account"] or "-", end, doc["last_used"] or "-", rights, where, *only)
            )
        )
    return 0


def _narrow(args: argparse.Namespace, store: TokenStore, state: Path, config: Config) -> int:
    if not (args.networks or args.drop or args.sources or args.only):
        raise TokenError("Say what it loses: --drop a right, or --from, --source or --only-account with what it keeps.")
    held = store.get(args.id)
    if held is None:
        raise TokenError("No such token.")
    changed = store.narrow(
        args.id,
        rights=[right for right in held.rights if right not in args.drop] if args.drop else None,
        networks=args.networks,
        sources=_sources(config, args.sources) if args.sources else None,
        accounts=_narrowing(state, held, args.only) if args.only else None,
    )
    if changed is None:
        raise TokenError("No such token.")
    _note(state, "token_narrowed", changed[1])
    print(f"The token {held.name} is narrowed.")
    return 0


def _narrowing(state: Path, held: Token, names: list[str]) -> list[User | str]:
    """The accounts a token is to keep: those it has by name, and new ones as they are now."""
    known = set(held.account_names)
    return [*(n for n in names if n in known), *_accounts(state, [n for n in names if n not in known])]


def _revoke(args: argparse.Namespace, store: TokenStore, state: Path) -> int:
    found = store.revoke(args.id)
    if found is None:
        raise TokenError("No such token.")
    _note(state, "token_revoked", found)
    print(f"The token {found.name} is revoked.")
    return 0
