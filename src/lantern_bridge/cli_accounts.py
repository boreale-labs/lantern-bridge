# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""`lantern-bridge account ...` and `lantern-bridge device ...`: the accounts and the consoles from a terminal.

For an installation without a browser (or a script): the same store as the pages (``accounts.sqlite3``), the same
presets and the same journal, with the command line as the actor. The bridge may be running. Every command can
print JSON (``--json``, ``schema`` 1) instead of a table; nothing printed holds a token or its hash.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from lantern_bridge.passkeys import Keyring

#: What the journal shows as the actor of a line made here; an operator's name cannot look like it.
ACTOR = "(command line)"


def _suspension_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--reason", help="what the person suspended reads (512 bytes at most)")
    parser.add_argument("--language", help="the language of the reason (default: en)")
    parser.add_argument("--until", help="when it ends by itself, as 2027-01-07T18:00:00Z")
    parser.add_argument("--no-messages", action="store_true", help="close their messages meanwhile (open by default)")


def _suspension(args: argparse.Namespace) -> Any:
    """The suspension the options ask for; None for a plain one, which changes nothing of what was said before."""
    from lantern_bridge.suspending import LANGUAGE_OF_NONE, built

    if args.reason is None and args.until is None and not args.no_messages:
        return None
    reason = args.reason or ""
    return built(reason, args.until, not args.no_messages, args.language or LANGUAGE_OF_NONE)


def add_parsers(commands: Any, default_config: Path, config_help: str) -> list[argparse.ArgumentParser]:
    """Adds `account` and `device` to the command line; returns the parsers that take ``--config``."""
    from lantern_bridge.admin import presets

    leaves: list[argparse.ArgumentParser] = []

    def leaf(actions: Any, name: str, help_text: str, *, json_output: bool = False) -> argparse.ArgumentParser:
        parser: argparse.ArgumentParser = actions.add_parser(name, help=help_text)
        parser.add_argument("--config", type=Path, default=default_config, help=config_help)
        if json_output:
            parser.add_argument("--json", action="store_true", help="print JSON (schema 1) instead of a table")
        leaves.append(parser)
        return parser

    account = commands.add_parser(
        "account", help="list, add, freeze or delete the accounts, give one a role or get somebody back in"
    )
    actions = account.add_subparsers(dest="action", required=True)
    leaf(actions, "list", "the accounts, their rights and how many consoles each has", json_output=True)
    create = leaf(actions, "create", "add an account with a preset of rights", json_output=True)
    create.add_argument("name", help="letters, digits, - _ and . (64 at most)")
    create.add_argument("--preset", choices=sorted(presets.PRESETS), default="full", help="default: full")
    create.add_argument("--age", help=f"an age limit (a child's account takes {presets.CHILD_AGE} when left out)")
    create.add_argument("--hide-unrated", action="store_true", help="with an age limit: hide what has no rating")
    for action, text in (("freeze", "refuse every console of an account, for now"), ("unfreeze", "lift the freeze")):
        one = leaf(actions, action, text)
        one.add_argument("name")
        if action == "freeze":
            _suspension_options(one)
    leaf(
        actions,
        "reset-two-factor",
        "turn the two-factor sign-in of an account off and remove its passkeys, when they are lost",
    ).add_argument("name")
    role = leaf(
        actions,
        "role",
        "show the roles an account holds in the administration, or give it these and no other (the bridge may run)",
    )
    role.add_argument("name")
    role.add_argument("roles", nargs="*", metavar="role", help="owner, admin, manager, observer or a role you made")
    role.add_argument("--none", action="store_true", help="take every role away")
    leaf(
        actions,
        "password",
        "set the password of an account, typed twice (or one line on the standard input; the bridge may run)",
    ).add_argument("name")
    delete = leaf(actions, "delete", "delete an account with its consoles, invitations and what is kept for it")
    delete.add_argument("name")
    delete.add_argument("--yes", action="store_true", help="confirm: there is no undoing it")

    device = commands.add_parser("device", help="list, suspend or revoke the consoles")
    actions = device.add_subparsers(dest="action", required=True)
    listing = leaf(actions, "list", "the consoles (paired devices), with their ids", json_output=True)
    listing.add_argument("--account", help="only the consoles of this account")
    for action, text in (
        ("revoke", "take a console off: it has to pair again"),
        ("suspend", "refuse a console for now, kept paired"),
        ("resume", "lift the suspension of a console"),
    ):
        one = leaf(actions, action, text)
        one.add_argument("id", help="the console's id, as `device list` shows it")
        if action == "suspend":
            _suspension_options(one)
    return leaves


def run(args: argparse.Namespace) -> int:
    from lantern.server.accounts import AccountError

    from lantern_bridge.accounts import opened
    from lantern_bridge.actions import Refused

    state = args.config.resolve().parent
    try:
        with opened(state, args.config) as accounts:
            if args.command == "account":
                return _account(args, accounts, state)
            return _device(args, accounts, state)
    except Refused as error:
        print(f"lantern-bridge: {error.text}", file=sys.stderr)
        return 1
    except AccountError as error:
        print(f"lantern-bridge: {error.detail}", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"lantern-bridge: {error}", file=sys.stderr)
        return 1


def _note(state: Path, kind: str, subject: str = "", detail: str = "") -> None:
    from lantern_bridge.history import History

    history = History(state / "activity.sqlite3")
    history.event(kind, subject, detail, actor=ACTOR)
    history.close()


def reset_second(store: Keyring[Any], who: Any, name: str, state: Path) -> int:
    """Takes the second factor and the passkeys of an account away. Its person is told at the top of their pages."""
    second, passkeys = store.reset(who, "")
    if not second and not passkeys:
        print(f"lantern-bridge: {name} has no two-factor sign-in and no passkey", file=sys.stderr)
        return 1
    if second:
        print(f"The two-factor sign-in of {name} is off: the password alone opens the pages.")
    if passkeys:
        print(f"The passkeys of {name} are removed ({passkeys}).")
    if getattr(store, "roles_of", lambda _: ())(who):  # somebody who runs the bridge: the journal says it as it does
        for kind in (*(("second_reset",) if second else ()), *(("passkey_removed",) if passkeys else ())):
            _note(state, kind, name)
    else:
        what = " and ".join((*(("two-factor",) if second else ()), *(("passkeys",) if passkeys else ())))
        _note(state, "account_changed", name, f"own pages: {what} reset")
    return 0


def _typed_password() -> str | None:
    """The new password: typed twice on a terminal (never shown), or one line on the standard input."""
    import getpass

    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\r\n")
    first = getpass.getpass("New password: ")
    if first != getpass.getpass("Again: "):
        print("lantern-bridge: the two passwords differ", file=sys.stderr)
        return None
    return first


def _people(state: Path) -> Any:
    from lantern_bridge.account.store import PeopleStore
    from lantern_bridge.admin.roles import RoleStore

    return PeopleStore(state / "people.json", RoleStore(state / "roles.json"))


def _access(args: argparse.Namespace, accounts: Any, state: Path) -> int:
    """`account role` and `account password`: the way back in for an owner who lost theirs, from the machine itself,
    which no role limits. The pages' own rules still hold: a role only for an account that may hold one, and an
    owner who can sign in always stays."""
    from lantern_bridge import takeover
    from lantern_bridge.account.errors import PeopleSchemaError
    from lantern_bridge.actions import Refused
    from lantern_bridge.config import load
    from lantern_bridge.runtime import Runtime
    from lantern_bridge.upstream import BridgeLibrary

    if takeover.due(state):  # the operators of an older version are not accounts yet
        print("lantern-bridge: start the bridge once first: it makes the operators accounts", file=sys.stderr)
        return 1
    user, people = accounts.user(args.name), _people(state)
    try:
        if args.action == "role" and not args.roles and not args.none:
            print("\t".join(people.roles_of(user)) or "(no role)")
            return 0
        runtime = Runtime(load(args.config), state, BridgeLibrary(base="/api/lantern"))
        runtime.people = people
        try:
            if args.action == "role":
                from lantern_bridge import people as rules

                held = rules.set_roles(accounts, runtime, user, () if args.none else args.roles, role=None, actor=ACTOR)
                print(f"The account {args.name} holds: {', '.join(held) or 'no role'}.")
                if held and not people.opens(user):
                    print(f"It has no password yet: lantern-bridge account password {args.name}")
                return 0
            if (typed := _typed_password()) is None:
                return 1
            from lantern_bridge import people as rules

            rules.set_password_for(runtime, user, typed, role=None, actor=ACTOR)
        finally:
            runtime.close()
    except Refused as error:
        print(f"lantern-bridge: {error.text}", file=sys.stderr)
        return 1
    except PeopleSchemaError as error:
        print(f"lantern-bridge: {error}", file=sys.stderr)
        return 1
    print(f"The password of {args.name} is set, and its sessions are closed.")
    return 0


def _print_json(document: dict[str, Any]) -> None:
    print(json.dumps({"schema": 1, **document}, indent=2, ensure_ascii=False))


def _cap_text(cap: Any) -> str:
    if cap is None:
        return "-"
    return f"{cap.age}+" + (" hide unrated" if cap.unrated == "hide" else "") if cap.age is not None else "set"


def _why(found: Any) -> dict[str, Any]:
    """What was said of a suspension that holds; nothing otherwise."""
    kept = found.suspension if found.frozen else None
    if kept is None:
        return {}
    said = {"reason": kept.reason, "language": kept.language, "until": kept.until, "messages": kept.messages}
    return {"suspension": {k: v for k, v in said.items() if v is not None}}


def _account_doc(user: Any, devices: int) -> dict[str, Any]:
    from lantern_bridge.admin import presets

    return {
        "name": user.name,
        "state": "frozen" if user.frozen else "active",
        **_why(user),
        "preset": presets.preset_of(user.scopes),
        "scopes": list(user.scopes),
        "rating_cap": user.rating_cap.to_json() if user.rating_cap is not None else None,
        "devices": devices,
        "created": user.created,
    }


def _account(args: argparse.Namespace, accounts: Any, state: Path) -> int:
    from lantern.server.accounts import AccountError

    from lantern_bridge.admin import presets

    if args.action == "list":
        counts: dict[str, int] = {}
        for found in accounts.devices():
            counts[found.user] = counts.get(found.user, 0) + 1
        people = _people(state)
        docs = [{**_account_doc(u, counts.get(u.name, 0)), "roles": list(people.roles_of(u))} for u in accounts.users()]
        if args.json:
            _print_json({"accounts": docs})
        else:
            for doc in docs:
                limit = _cap_text(accounts.user(doc["name"]).rating_cap)
                print(
                    "\t".join(
                        (doc["name"], doc["state"], doc["preset"], limit, f"{doc['devices']} console(s)", *doc["roles"])
                    )
                )
        return 0
    if args.action == "create":
        cap, problem = presets.cap_from(args.preset, args.age or "", args.hide_unrated)
        if problem is not None:
            print("lantern-bridge: an age is a number from 0 to 99", file=sys.stderr)
            return 1
        user = accounts.create_user(args.name, presets.PRESETS[args.preset])
        if cap is not None:
            user = accounts.update_user(args.name, rating_cap=cap)
        _note(state, "account_added", user.name)
        if args.json:
            _print_json({"account": _account_doc(user, 0)})
        else:
            print(f"The account {user.name} is added ({args.preset}).")
        return 0
    if accounts.user(args.name) is None:
        raise AccountError(404, "not_found", "No such account.")
    if args.action == "reset-two-factor":
        return reset_second(_people(state), accounts.user(args.name), args.name, state)
    if args.action in ("role", "password"):
        return _access(args, accounts, state)
    from lantern_bridge.copied import Copied

    if (main := Copied(state).holds(args.name)) is not None:
        print(f"lantern-bridge: {args.name} is an account of {main}: it is changed there", file=sys.stderr)
        return 1
    if args.action in ("freeze", "unfreeze"):
        new = "frozen" if args.action == "freeze" else "active"
        said = _suspension(args) if new == "frozen" else None
        accounts.update_user(args.name, state=new, **({} if said is None else {"suspension": said}))
        _note(state, "account_changed", args.name, new)
        print(f"The account {args.name} is {new}.")
        return 0
    if not args.yes:
        print(
            "lantern-bridge: this deletes the account with its consoles, invitations and what is kept for it; "
            "add --yes to confirm",
            file=sys.stderr,
        )
        return 1
    _delete(args, state)
    return 0


def _delete(args: argparse.Namespace, state: Path) -> None:
    """Deletes through the server's own code, so that the saves, requests and sync data of the account go too."""
    import dataclasses

    from lantern.server import LanternApp

    from lantern_bridge.account.store import PeopleStore
    from lantern_bridge.accounts import BridgeAccounts
    from lantern_bridge.api.tokens import FILE, TokenStore
    from lantern_bridge.app_backups import open_app_backups
    from lantern_bridge.config import AerofoilSource, load, save
    from lantern_bridge.feeds.store import FILE as FEEDS_FILE
    from lantern_bridge.feeds.store import FeedStore
    from lantern_bridge.kept_lists import open_lists
    from lantern_bridge.line import FILE as LINE
    from lantern_bridge.line import Store
    from lantern_bridge.mail import Mail
    from lantern_bridge.messages import open_messages
    from lantern_bridge.network import Network
    from lantern_bridge.notices import FILE as NOTICES
    from lantern_bridge.notices import NoticeStore
    from lantern_bridge.passes import FILE as OFFLINE
    from lantern_bridge.passes import open_offline
    from lantern_bridge.pickups import FILE as SENDS
    from lantern_bridge.pickups import open_pickups
    from lantern_bridge.push import FILE as DEVICES
    from lantern_bridge.push import DeviceStore
    from lantern_bridge.runtime import Runtime
    from lantern_bridge.sealing import Sealer
    from lantern_bridge.shared_time import open_groups
    from lantern_bridge.telemetry import open_telemetry
    from lantern_bridge.upstream import BridgeLibrary
    from lantern_bridge.webhooks import Webhooks
    from lantern_bridge.wish_list import open_sync

    config = load(args.config)
    library = BridgeLibrary(base="/api/lantern")
    runtime = Runtime(config, state, library)
    notices, push = NoticeStore(state / NOTICES), DeviceStore(state / DEVICES, Sealer(state))
    mail, network, webhooks = Mail(state), Network(state), Webhooks(state)
    line = Store(state / LINE)
    webhooks.attach(runtime)
    try:
        accounts = BridgeAccounts(
            state / "accounts.sqlite3",
            PeopleStore(state / "people.json"),
            runtime.diary,
            open_messages(state),
            open_app_backups(state),
            telemetry=open_telemetry(state),
            tokens=TokenStore(state / FILE),
            feeds=FeedStore(state / FEEDS_FILE),
            requests=runtime.requests,
            notices=notices,
            push=push,
            sync=open_sync(state),
            lists=open_lists(state),
        )
        with accounts:
            accounts.mail, accounts.network, accounts.webhooks = mail, network, webhooks
            accounts.line = line
            accounts.pickups = open_pickups(state) if (state / SENDS).exists() else None
            accounts.offline = open_offline(state) if (state / OFFLINE).exists() else None
            mail.configure(config.mail, config.name, accounts)
            lantern = LanternApp(
                library,
                uid=config.uid,
                name=config.name,
                accounts=accounts,
                public=config.public,
                saves=runtime.saves,
                encrypted_saves=True,
                groups=open_groups(state, create=False),
            )
            lantern.delete_account(args.name)
            runtime.traffic.forget(args.name)
    finally:
        mail.close()
        network.close()
        line.close()
        webhooks.close()  # writes down that it is deleted: the bridge sends it
        runtime.close()
        notices.close()
        push.close()
    aero = next((s for s in config.sources if isinstance(s, AerofoilSource)), None)
    if aero is not None and any(x.account == args.name for x in aero.logins):
        kept = tuple(x for x in aero.logins if x.account != args.name)
        config.sources[config.sources.index(aero)] = dataclasses.replace(aero, logins=kept)
        save(args.config, config)  # the bridge reads it again when its settings are saved or it restarts
    _note(state, "account_deleted", args.name)
    print(f"The account {args.name} is deleted with its consoles and invitations.")


def _device_doc(found: Any) -> dict[str, Any]:
    return {
        "id": found.id,
        "account": found.user,
        "name": found.device,
        "scopes": list(found.scopes),
        "rating_cap": found.rating_cap.to_json() if found.rating_cap is not None else None,
        "paired": found.created,
        "last_used": found.last_used,
        "expires": found.expires,
        "bound": found.bound,
        "suspended": found.frozen,
        **_why(found),
    }


def _hold_doc(found: Any) -> dict[str, Any]:
    """A console that signed out while suspended: `device resume` lifts it."""
    return {"id": found.id, "account": found.user, "name": found.device, "signed_out": found.created}


def _device(args: argparse.Namespace, accounts: Any, state: Path) -> int:
    from lantern.server.accounts import AccountError

    if args.action == "list":
        docs = [_device_doc(d) for d in accounts.devices(args.account)]
        holds = [_hold_doc(h) for h in accounts.holds() if args.account in (None, h.user)]
        if args.json:
            _print_json({"devices": docs, "signed_out_suspended": holds})
        else:
            for doc in docs:
                state_text = "suspended" if doc["suspended"] else "active"
                print("\t".join((doc["id"], doc["account"], doc["name"], state_text, doc["last_used"] or "-")))
            for doc in holds:
                print("\t".join((doc["id"], doc["account"], doc["name"], "suspended, signed out", "-")))
        return 0
    found = next((d for d in accounts.devices() if d.id == args.id), None)
    if found is None and args.action == "resume":
        held = next((h for h in accounts.holds() if h.id == args.id), None)
        if held is not None and accounts.release_hold(held.id):
            _note(state, "device_changed", held.user, f"{held.device[:48]}: active")
            print(f"The console {held.device} of {held.user} can be paired again.")
            return 0
    if found is None:
        raise AccountError(404, "not_found", "No such console.")
    if args.action == "revoke":
        accounts.sign_out(found)
        _note(state, "revoked", found.user, found.device[:64])
        print(f"The console {found.device} of {found.user} is revoked.")
        return 0
    suspended = args.action == "suspend"
    said = _suspension(args) if suspended else None
    accounts.update_device(found.id, suspended=suspended, **({} if said is None else {"suspension": said}))
    _note(state, "device_changed", found.user, f"{found.device[:48]}: {'suspended' if suspended else 'active'}")
    print(f"The console {found.device} of {found.user} is {'suspended' if suspended else 'active again'}.")
    return 0
