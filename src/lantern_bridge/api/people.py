# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the API reads and does of the people: their accounts, their consoles, the ways in, the games they ask for and
the messages.

What changes calls what the pages call (lantern_bridge/people.py): the same rules, the same line in the journal, with
the name of the token.

**A token goes no further than a manager of the pages.** It gives neither `admin` nor `cheats.write`, and changes
nothing of an account that has one, its consoles and its ways in included.

**What the pages ask a password for** cannot be asked of a script. The ways in to a person's own pages (the first
link, the password, the second factor, the passkeys, the address for the e-mails) are therefore not here, not even to
be read. Deleting an account is, one at a time, its name repeated, and with a right of its own that the owner gives
under that very check.

**A code lets somebody in**: that of a pairing is never given, and has to be said to approve it; that of an invitation
is given once, when it is made.

**A member's token** has the requests of its account, and nothing else of all this.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from collections.abc import Collection, Sequence
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import Path as InPath
from fastapi import Query, Request, Response
from lantern import signatures as sig
from lantern.http import Headers
from lantern.models import RatingCap
from lantern.server import ServerRequest
from lantern.server import accounts as sdk
from lantern.server.accounts import UNSET, Suspension, parse_time, same_code, utc
from lantern.server.app_common import suspension_given
from lantern.server.http import ProblemError, bad_request, not_found
from lantern.server.library import Account as Speaker
from lantern.server.title_requests import StoredRequest

from lantern_bridge import people, views
from lantern_bridge.actions import Refused as RefusedError
from lantern_bridge.admin import presets
from lantern_bridge.api.door import Caller
from lantern_bridge.api.people_answers import (
    Account,
    AccountChange,
    AccountGone,
    AccountGroup,
    Accounts,
    AccountSheet,
    AgeLimit,
    Answered,
    AnswerLine,
    Answers,
    App,
    Approval,
    AskedLimit,
    AskedSuspension,
    Conversation,
    Conversations,
    Device,
    DeviceChange,
    DeviceGone,
    DeviceGroup,
    Devices,
    DeviceSheet,
    GameRequest,
    GameRequests,
    GameRequestSheet,
    Grouped,
    GroupLine,
    Invitation,
    InvitationGone,
    InvitationLine,
    Invitations,
    Invited,
    Last,
    Message,
    Messages,
    MessageSheet,
    NewAccount,
    NewInvitations,
    NewMessage,
    NewRequest,
    Paired,
    Pairing,
    Pairings,
    Receipt,
    Receipts,
    Refused,
    RequestGone,
    Settle,
    Settled,
)
from lantern_bridge.api.reading import Cursor, Moment, Reader, Size, account_of, allows, listing, moment, text
from lantern_bridge.api.rights import BOTH, SOURCES
from lantern_bridge.api.routes import Routes, stamp
from lantern_bridge.api.writing import Who, actor_of, refusals
from lantern_bridge.game_requests import OPEN, REASON_BYTES
from lantern_bridge.suspending import shown

if TYPE_CHECKING:
    from lantern.server.messages import StoredMessage

    from lantern_bridge.accounts import BridgeAccounts
    from lantern_bridge.admin import Admin
    from lantern_bridge.messages import BridgeMessages
    from lantern_bridge.runtime import Runtime
from lantern_bridge.sight import Limit

#: What a token may do to an account: as much as this role of the pages.
ROLE = "manager"
Named = Annotated[str, InPath(max_length=64)]
Search = Annotated[str, Query(max_length=100, description="Part of a name.")]


def add_routes(routes: Routes, reader: Reader, admin: Admin, accounts: BridgeAccounts) -> None:
    """Every route of this file."""
    _add_accounts(routes, reader, admin, accounts)
    _add_devices(routes, reader, admin, accounts)
    _add_pairings(routes, reader, admin, accounts)
    _add_invitations(routes, reader, admin, accounts)
    _add_requests(routes, reader, admin)
    _add_messages(routes, reader, admin, accounts)
    _add_conversations(routes, reader, accounts)


# -- what they share -------------------------------------------------------------------------------------


def _limit(cap: RatingCap | None) -> AgeLimit | None:
    return AgeLimit(age=cap.age, system=cap.system, rating=cap.rating, unrated=cap.unrated) if cap else None


def _cap(asked: AskedLimit | None) -> RatingCap | None:
    return RatingCap(age=asked.age, unrated=asked.unrated) if asked is not None else None


def _scopes(names: Collection[str]) -> tuple[str, ...]:
    """These rights in the usual order. 400 for one nobody knows; one that is not a token's to give is refused later."""
    if wrong := [name for name in names if name not in sdk.SCOPES]:
        raise bad_request(f"No such scope: {wrong[0][:32]}. There are: {', '.join(presets.BASIC_SCOPES)}.")
    return sdk.ordered_scopes(names)


def _app(app: Any) -> App | None:
    return App(name=app.name, version=app.version) if app is not None else None


def _said(at: datetime | None) -> str | None:
    return utc(at) if at is not None else None


def _seconds(time: str) -> int:
    at = parse_time(time)
    return int(at.timestamp()) if at is not None else 0


def _off(what: str) -> ProblemError:
    return ProblemError(409, "turned_off", f"The settings turn the {what} off.")


# -- a suspension ----------------------------------------------------------------------------------------


def _suspension(found: sdk.User | sdk.Device) -> dict[str, Any] | None:
    kept = shown(found)
    if kept is None or found.suspension is None:
        return None
    return {"reason": kept.reason, "language": kept.language, "until": kept.until, "messages": kept.messages}


def _asked_suspension(asked: AskedSuspension | None, goes: bool, state: str) -> Suspension | None:
    """The suspension a change asks for; 400 when it cannot be kept, or comes without the state it goes with."""
    if asked is None:
        return None
    if not goes:
        raise bad_request(f"suspension comes with state: {state} (SPEC.md § 5.11).")
    return suspension_given(asked.model_dump(exclude_none=True))


# -- the accounts ----------------------------------------------------------------------------------------


def _account(runtime: Runtime, user: sdk.User, devices: Sequence[sdk.Device]) -> dict[str, Any]:
    return {
        "name": user.name,
        "state": "frozen" if user.frozen else "active",
        "suspension": _suspension(user),
        "scopes": list(user.scopes),
        "rating_cap": _limit(user.rating_cap),
        "devices": len(devices),
        "looked_after_by": [name for name, _ in care.parents] if (care := runtime.family.care(user)) else [],
        "created": user.created,
        "last_used": _said(
            max((at for d in devices if (at := people.last_used(runtime, d)) is not None), default=None)
        ),
        "protected": not people.may_change(runtime, user, ROLE),
    }


def _add_accounts(routes: Routes, reader: Reader, admin: Admin, accounts: BridgeAccounts) -> None:
    runtime, lantern = reader.runtime, admin.lantern

    def known(name: str) -> sdk.User:
        user = accounts.user(name)
        if user is None:
            raise not_found("No such account.")
        return user

    def mine(request: Request, name: str) -> sdk.User:
        """An account the token may know of."""
        if not request.state.caller.sees(name):
            raise not_found("No such account.")
        return known(name)

    def shown(request: Request, user: sdk.User, devices: Sequence[sdk.Device]) -> dict[str, Any]:
        found = _account(runtime, user, devices)
        found["looked_after_by"] = [name for name in found["looked_after_by"] if request.state.caller.sees(name)]
        return found

    def sheet(request: Request, name: str) -> AccountSheet:
        return AccountSheet(**shown(request, known(name), accounts.devices(name)))

    @routes.add("GET", "/accounts", "people.read", Accounts, keeps=BOTH)
    def list_accounts(
        request: Request,
        q: Search = "",
        state: Annotated[Literal["active", "frozen"] | None, Query()] = None,
        cursor: Cursor = None,
        page_size: Size = None,
    ) -> Accounts:
        """The accounts, by name.

        Nothing is said of how a person signs in to their own pages, nor of their address for the e-mails.
        """
        found = [
            u
            for u in accounts.users()
            if request.state.caller.sees(u.name)
            and q.lower() in u.name.lower()
            and (state is None or u.frozen == (state == "frozen"))
        ]
        items, said = reader.cut(request, found, lambda u: (u.name,), cursor, page_size, q, state)
        held: dict[str, list[sdk.Device]] = {u.name: [] for u in items}
        for device in accounts.devices():
            if device.user in held:
                held[device.user].append(device)
        return Accounts(items=[Account(**shown(request, u, held[u.name])) for u in items], **said)

    @routes.add("GET", "/accounts/{name}", "people.read", AccountSheet, keeps=BOTH)
    def get_account(request: Request, name: Named) -> AccountSheet:
        """An account."""
        mine(request, name)
        return sheet(request, name)

    @routes.add("POST", "/accounts", "accounts.write", AccountSheet, status=201, keeps=(SOURCES,))
    def create_account(request: Request, asked: NewAccount) -> AccountSheet:
        """Creates an account.

        Then invite its consoles. A name that is taken answers 409.
        """
        if (asked.preset is None) == (asked.scopes is None):
            raise bad_request("Give a preset, or scopes, and not both.")
        cap = _cap(asked.rating_cap)
        if asked.preset == "child" and cap is None:
            cap = presets.cap_from("child", "", hide_unrated=False)[0]
        scopes = presets.PRESETS[asked.preset] if asked.preset is not None else _scopes(asked.scopes or ())
        with refusals():
            people.add_account(
                accounts, runtime, asked.name, scopes, cap, state=asked.state, role=ROLE, actor=actor_of(request)
            )
        return sheet(request, asked.name)

    @routes.add("PATCH", "/accounts/{name}", "accounts.write", AccountSheet, keeps=BOTH)
    def change_account(request: Request, name: Named, asked: AccountChange) -> AccountSheet:
        """Changes the rights of an account, its age limit, or freezes it.

        Its consoles lose the rights it loses, and it stays signed in to none while it is frozen. The same again
        changes nothing.
        """
        user = mine(request, name)
        scopes = _scopes(asked.scopes) if asked.scopes is not None else None
        cap = _cap(asked.rating_cap) if "rating_cap" in asked.model_fields_set else UNSET
        said = _asked_suspension(asked.suspension, asked.state == "frozen", "frozen")
        with refusals():
            people.change_account(
                accounts, runtime, user, scopes=scopes, rating_cap=cap, role=ROLE, actor=actor_of(request)
            )
            if asked.state is not None:
                people.set_accounts_state(
                    lantern, runtime, [name], asked.state, suspension=said, actor=actor_of(request)
                )
        return sheet(request, name)

    @routes.add("POST", "/accounts/group", "accounts.write", Grouped, heavy=True, keeps=BOTH)
    def change_accounts(request: Request, asked: AccountGroup) -> Grouped:
        """Freezes, thaws or changes the rights of up to 500 accounts.

        Each line has its result: one that is not found stops none of the others.
        """
        by, names = actor_of(request), list(dict.fromkeys(asked.accounts))
        users = {u.name: u for u in accounts.users() if request.state.caller.sees(u.name)}
        add, remove = _scopes(asked.add), _scopes(asked.remove)
        if (asked.do == "scopes") != bool(add or remove):
            raise bad_request("add and remove go with scopes, and scopes with one of them.")
        if any(s not in presets.grantable(ROLE) for s in add):
            raise ProblemError(403, "protected", "Only an administrator may give this right.")
        state, lines, todo = {"freeze": "frozen", "thaw": "active"}.get(asked.do), dict[str, str](), list[str]()
        wanted: dict[str, tuple[str, ...]] = {}
        for name in names:
            if (user := users.get(name)) is None:
                lines[name] = "not_found"
                continue
            wanted[name] = sdk.ordered_scopes({*user.scopes, *add} - {*remove})
            same = user.frozen == (state == "frozen") if state is not None else wanted[name] == user.scopes
            lines[name] = (
                "protected"
                if not people.may_change(runtime, user, ROLE) or people.copied(runtime, name)
                else "refused"
                if state is None and not wanted[name]
                else "unchanged"
                if same
                else "changed"
            )
            todo += [name] if lines[name] == "changed" else []
        if not asked.dry_run and state is not None:
            done = set(people.set_accounts_state(lantern, runtime, todo, state, actor=by))
            lines |= {name: "not_found" for name in todo if name not in done}  # deleted meanwhile
        elif not asked.dry_run:
            for name in todo:
                try:
                    people.change_account(accounts, runtime, users[name], scopes=wanted[name], role=ROLE, actor=by)
                except RefusedError:
                    lines[name] = "not_found"
        return _grouped(lines, asked.dry_run)

    # In the server's own loop: it may change the settings, as the pages do (`Admin.drop_login`).

    @routes.add("DELETE", "/accounts/{name}", "people.delete", AccountGone, keeps=BOTH)
    async def delete_account(
        request: Request,
        name: Named,
        confirm: Annotated[str, Query(max_length=64, description="The name of the account.")],
    ) -> AccountGone:
        """Deletes an account and everything kept of it, for good.

        Its consoles, its saves and those of its apps, its requests, its messages, its own tokens. One at a time.
        """
        user = await asyncio.to_thread(mine, request, name)
        if confirm != name:
            raise bad_request("confirm is the name of the account.")
        with refusals():
            await asyncio.to_thread(
                partial(people.delete_account, lantern, runtime, user, role=ROLE, actor=actor_of(request))
            )
        await admin.drop_login(Who(actor_of(request), "token", admin.client(request)), name)
        return AccountGone(name=name)


def _grouped(lines: dict[str, str], dry_run: bool) -> Grouped:
    items = [GroupLine(id=ident, result=result) for ident, result in lines.items()]  # type: ignore[arg-type]
    return Grouped(items=items, changed=Counter(lines.values())["changed"], dry_run=dry_run)


# -- the consoles ----------------------------------------------------------------------------------------


def _device(runtime: Runtime, found: sdk.Device, held: Collection[str] = ()) -> dict[str, Any]:
    return {
        "held": found.id in held,
        "id": found.id,
        "name": found.device,
        "account": found.user,
        "state": "suspended" if found.frozen else "active",
        "suspension": _suspension(found),
        "scopes": list(found.scopes),
        "rating_cap": _limit(found.rating_cap),
        "app": _app(found.app),
        "created": found.created,
        "last_used": _said(people.last_used(runtime, found)),
        "expires": found.expires,
        "invitation": found.invitation,
    }


def _by_owner(device: sdk.Device) -> tuple[str, str, str]:
    return device.user, device.created, device.id


def _add_devices(routes: Routes, reader: Reader, admin: Admin, accounts: BridgeAccounts) -> None:
    runtime, lantern = reader.runtime, admin.lantern

    def known(request: Request, device_id: str) -> sdk.Device:
        found = accounts.device(device_id)
        if found is None or not request.state.caller.sees(found.user):
            raise not_found("No such console.")
        return found

    def sheet(found: sdk.Device) -> dict[str, Any]:
        return _device(runtime, found, {d.id for d in lantern.held_devices(found.user)})

    def mine(request: Request, device_id: str) -> sdk.Device:
        """A console a token may change."""
        found = known(request, device_id)
        owner = accounts.user(found.user)
        if owner is not None and not people.may_change(runtime, owner, ROLE):
            raise ProblemError(403, "protected", people.HELD)
        return found

    @routes.add("GET", "/devices", "people.read", Devices, keeps=BOTH)
    def list_devices(  # noqa: PLR0917 (they are the filters of the address)
        request: Request,
        q: Annotated[str, Query(max_length=100, description="Part of its name or of its account's.")] = "",
        account: Annotated[str | None, Query(max_length=64)] = None,
        state: Annotated[Literal["active", "suspended"] | None, Query()] = None,
        idle_since: Annotated[
            str | None, Query(description="Only those that did not come since this time, as `2026-12-24T12:00:00Z`.")
        ] = None,
        cursor: Cursor = None,
        page_size: Size = None,
    ) -> Devices:
        """The consoles that are paired, by account.

        What a console says of itself (its games, its system, how long it is played) is not here: its user agreed to
        show it to who runs the server, not to a program that sends it elsewhere.
        """
        start, asked = moment(idle_since, "idle_since"), q.lower()

        def idle(device: sdk.Device) -> bool:
            last = people.last_used(runtime, device) or parse_time(device.created)
            return start is None or last is None or last.timestamp() < start

        found = [
            d
            for d in accounts.devices(account)
            if request.state.caller.sees(d.user)
            and (asked in d.device.lower() or asked in d.user.lower())
            and (state is None or d.frozen == (state == "suspended"))
            and idle(d)
        ]
        items, said = reader.cut(request, found, _by_owner, cursor, page_size, q, account, state, idle_since)
        held = {d.id for d in lantern.held_devices(account)}
        return Devices(items=[Device(**_device(runtime, d, held)) for d in items], **said)

    @routes.add("GET", "/devices/{device_id}", "people.read", DeviceSheet, keeps=BOTH)
    def get_device(request: Request, device_id: Named) -> DeviceSheet:
        """A console."""
        return DeviceSheet(**sheet(known(request, device_id)))

    @routes.add("PATCH", "/devices/{device_id}", "devices.write", DeviceSheet, keeps=BOTH)
    def change_device(request: Request, device_id: Named, asked: DeviceChange) -> DeviceSheet:
        """Renames a console, takes rights away from it, sets its age limit, or suspends it.

        A suspended console stays paired and is answered nothing. The same again changes nothing.
        """
        found, by = mine(request, device_id), actor_of(request)
        scopes = _scopes(asked.scopes) if asked.scopes is not None else None
        if scopes is not None and (more := [s for s in scopes if s not in found.scopes]):
            raise ProblemError(409, "conflict", f"This console lacks {more[0]}: a right comes back by a new pairing.")
        cap = _cap(asked.rating_cap) if "rating_cap" in asked.model_fields_set else UNSET
        said = _asked_suspension(asked.suspension, asked.state == "suspended", "suspended")
        with refusals():
            if asked.name is not None:
                found = people.rename_device(accounts, runtime, found, asked.name, actor=by)
            people.limit_device(accounts, runtime, found, scopes=scopes, rating_cap=cap, actor=by)
            if asked.state is not None:
                people.suspend_devices(
                    lantern, runtime, [device_id], asked.state == "suspended", suspension=said, actor=by
                )
        return DeviceSheet(**sheet(known(request, device_id)))

    @routes.add("DELETE", "/devices/{device_id}", "devices.write", DeviceGone, keeps=BOTH)
    def revoke_device(request: Request, device_id: Named) -> DeviceGone:
        """Signs a console out.

        Its saves stay with its account. To come back, it is paired again.
        """
        found = mine(request, device_id)
        if not people.revoke_devices(lantern, runtime, [found.id], actor=actor_of(request)):
            raise not_found("No such console.")
        return DeviceGone(id=found.id)

    @routes.add("POST", "/devices/group", "devices.write", Grouped, heavy=True, keeps=BOTH)
    def change_devices(request: Request, asked: DeviceGroup) -> Grouped:
        """Suspends, resumes, revokes or takes rights away from up to 500 consoles.

        Each line has its result: one that is not found stops none of the others.
        """
        by, remove = actor_of(request), _scopes(asked.remove)
        if (asked.do == "scopes") != bool(remove):
            raise bad_request("remove goes with scopes, and scopes with it.")
        held = {u.name for u in accounts.users() if not people.may_change(runtime, u, ROLE)}
        every = {d.id: d for d in accounts.devices() if request.state.caller.sees(d.user)}
        lines, todo = dict[str, str](), list[str]()
        for ident in dict.fromkeys(asked.devices):
            if (found := every.get(ident)) is None:
                lines[ident] = "not_found"
                continue
            left = [s for s in found.scopes if s not in remove]
            same = {
                "suspend": found.frozen,
                "resume": not found.frozen,
                "revoke": False,
                "scopes": len(left) == len(found.scopes),
            }[asked.do]
            lines[ident] = (
                "protected" if found.user in held else "unchanged" if same else "changed" if left else "refused"
            )
            if asked.do != "scopes" and lines[ident] == "refused":  # it had no right already
                lines[ident] = "changed"
            todo += [ident] if lines[ident] == "changed" else []
        if not asked.dry_run and asked.do != "scopes":
            done = (
                people.revoke_devices(lantern, runtime, todo, actor=by)
                if asked.do == "revoke"
                else people.suspend_devices(lantern, runtime, todo, asked.do == "suspend", actor=by)
            )
            lines |= dict.fromkeys(set(todo) - set(done), "not_found")  # revoked meanwhile
        elif not asked.dry_run:
            for ident in todo:
                kept = [s for s in every[ident].scopes if s not in remove]
                try:
                    people.limit_device(accounts, runtime, every[ident], scopes=kept, actor=by)
                except RefusedError:
                    lines[ident] = "not_found"
        return _grouped(lines, asked.dry_run)


# -- the consoles that wait --------------------------------------------------------------------------------


def _add_pairings(routes: Routes, reader: Reader, admin: Admin, accounts: BridgeAccounts) -> None:
    runtime, lantern = reader.runtime, admin.lantern
    desk = lantern.desk
    assert desk is not None  # noqa: S101 (the bridge always keeps accounts)

    @routes.add("GET", "/pairings", "people.read", Pairings, keeps=(SOURCES,))
    def list_pairings(request: Request, cursor: Cursor = None, page_size: Size = None) -> Pairings:
        """The consoles that wait to be let in, the first to come first.

        Each waits ten minutes. Its code is on its screen, and not here: whoever has it could let it in elsewhere.
        """
        found = sorted(desk.waiting(), key=lambda e: (e.created, e.id))
        items, said = reader.cut(request, found, lambda e: (e.created, e.id), cursor, page_size)
        return Pairings(
            items=[
                Pairing(
                    id=e.id,
                    device=e.device,
                    scopes=list(e.scopes),
                    key=sig.short_fingerprint(e.key) if e.key is not None else None,
                    app=_app(e.app),
                    created=e.created,
                    expires=e.expires,
                    state="seen" if e.seen else "waiting",
                    left=desk.left(e),
                    agreed=list(e.agreed),
                    agreed_services=list(e.agreed_services),
                )
                for e in items
            ],
            **said,
        )

    @routes.add("POST", "/pairings/{pairing_id}/approve", "pairings.approve", Paired, keeps=(SOURCES,))
    def approve_pairing(request: Request, pairing_id: Named, asked: Approval) -> Paired:
        """Lets a console in, for an account.

        `code` is what the console shows: it says that it is the one you mean.
        """
        entry, user = desk.by_id(pairing_id), accounts.user(asked.account)
        if entry is None:
            raise not_found("No such console waits: it was let in, refused, or it is too late.")
        if user is None:
            raise not_found("No such account.")
        if not same_code(asked.code, entry.code):
            raise bad_request("code is the one the console shows.")
        scopes = _scopes(asked.scopes) if asked.scopes is not None else None
        with refusals():
            granted = people.approve_pairing(
                lantern,
                runtime,
                entry,
                user,
                scopes=scopes,
                rating_cap=_cap(asked.rating_cap),
                role=ROLE,
                actor=actor_of(request),
            )
        return Paired(id=entry.id, account=user.name, scopes=list(granted))

    @routes.add("POST", "/pairings/{pairing_id}/refuse", "pairings.approve", Refused, keeps=(SOURCES,))
    def refuse_pairing(request: Request, pairing_id: Named) -> Refused:
        """Refuses a console that waits."""
        entry = desk.by_id(pairing_id)
        if entry is None:
            raise not_found("No such console waits: it was let in, refused, or it is too late.")
        people.refuse_pairing(lantern, runtime, entry, actor=actor_of(request))
        return Refused(id=entry.id)


# -- the invitations ---------------------------------------------------------------------------------------


def _add_invitations(routes: Routes, reader: Reader, admin: Admin, accounts: BridgeAccounts) -> None:
    runtime = reader.runtime

    @routes.add("GET", "/invitations", "people.read", Invitations, keeps=BOTH)
    def list_invitations(
        request: Request,
        account: Annotated[str | None, Query(max_length=64)] = None,
        cursor: Cursor = None,
        page_size: Size = None,
    ) -> Invitations:
        """The invitations that still work, the oldest first.

        One that is used up, revoked or over is forgotten; its consoles keep its id.
        """
        found = [i for i in accounts.invitations() if account in (None, i.user) and request.state.caller.sees(i.user)]
        items, said = reader.cut(request, found, lambda i: (i.created, i.id), cursor, page_size, account)
        return Invitations(
            items=[
                Invitation(
                    id=i.id,
                    account=i.user,
                    scopes=list(i.scopes),
                    devices=i.devices,
                    used=i.used,
                    created=i.created,
                    expires=i.expires,
                    note=i.note,
                )
                for i in items
            ],
            **said,
        )

    @routes.add("POST", "/invitations", "invitations.write", Invited, heavy=True, keeps=BOTH)
    def invite(request: Request, response: Response, asked: NewInvitations) -> Invited:
        """Makes an invitation for each of up to 200 accounts.

        A console that gives the code is let in at once, with the rights of the account: the code is given this once,
        and is a secret. Asked for again, it makes others.
        """
        note = " ".join(asked.note.split())
        if not note.isprintable():
            raise bad_request("note is a plain text.")
        users = {u.name: u for u in accounts.users() if request.state.caller.sees(u.name)}
        lines = list[InvitationLine]()
        room, base = people.MOST_INVITATIONS - len(accounts.invitations()), admin.address(request)
        for name in dict.fromkeys(asked.accounts):
            user = users.get(name)
            if user is None or not people.may_change(runtime, user, ROLE):
                lines.append(InvitationLine(account=name, result="not_found" if user is None else "protected"))
                continue
            if room <= 0:
                lines.append(InvitationLine(account=name, result="full"))
                continue
            room -= 1
            line = InvitationLine(account=name, result="made")
            if not asked.dry_run:
                made = people.invite(
                    accounts,
                    runtime,
                    user,
                    devices=asked.devices,
                    days=asked.days,
                    note=note,
                    role=ROLE,
                    actor=actor_of(request),
                )
                line.id, line.code, line.expires = made.id, made.code, made.expires
                line.link = f"{base}/pair?{admin.asked_of(made)}" if base else None
            lines.append(line)
        response.headers["Cache-Control"] = "no-store"
        return Invited(items=lines, dry_run=asked.dry_run)

    @routes.add("DELETE", "/invitations/{invitation_id}", "invitations.write", InvitationGone, keeps=BOTH)
    def revoke_invitation(request: Request, invitation_id: Named) -> InvitationGone:
        """Ends an invitation. The consoles that came by it stay."""
        caller: Caller = request.state.caller
        found = next((i for i in accounts.invitations() if i.id == invitation_id and caller.sees(i.user)), None)
        owner = accounts.user(found.user) if found is not None else None
        if owner is not None and not people.may_change(runtime, owner, ROLE):
            raise ProblemError(403, "protected", people.HELD)
        if found is None or not people.uninvite(accounts, runtime, found, actor=actor_of(request)):
            raise not_found("No such invitation.")
        return InvitationGone(id=found.id)


# -- the games they ask for ----------------------------------------------------------------------------------


def _request(
    runtime: Runtime, found: StoredRequest, member: sdk.User | None, limit: Limit | None = None
) -> dict[str, Any]:
    """`member`: who reads it, None for the bridge's own token, and what is hidden from them. Under an age limit, a
    game has its name only when the library shows it to them: one that is hidden is told as one that is not there."""
    ours = found.platform == "switch"  # what the library and Atlas know of
    named = member is None or member.rating_cap is None or (ours and allows(runtime, limit)(found.title_id.upper()))
    return {
        "id": found.id,
        "account": found.user if member is None else None,
        "platform": found.platform,
        "title_id": found.title_id,
        "name": ((runtime.game_name(found.title_id.upper()) if ours else None) or found.name) if named else None,
        "status": found.status,
        "created": found.created,
        "updated": found.updated,
        "reason": found.reason,
    }


def _add_requests(routes: Routes, reader: Reader, admin: Admin) -> None:
    runtime, lantern = reader.runtime, admin.lantern

    def speaker(request: Request) -> Speaker:
        """The member who asks, as the Lantern protocol's own routes know them."""
        caller: Caller = request.state.caller
        user = caller.account
        if user is None:
            raise ProblemError(403, "forbidden", "Only a member's token asks for a game: it is for its account.")
        if runtime.asks is None:
            raise _off("requests")
        return Speaker(scopes=frozenset(user.scopes), name=user.name, rating_cap=user.rating_cap)

    @routes.add("GET", "/requests", "requests.read", GameRequests, members=True, keeps=BOTH)
    def list_requests(  # noqa: PLR0917 (they are the filters of the address)
        request: Request,
        status: Annotated[Literal["open", "done", "declined"] | None, Query()] = None,
        account: Annotated[str | None, Query(max_length=64, description="Not for a member.")] = None,
        since: Annotated[
            str | None, Query(description="Only those made or answered since, as `2026-12-24T12:00:00Z`.")
        ] = None,
        cursor: Cursor = None,
        page_size: Size = None,
    ) -> GameRequests:
        """The games people ask for, the last asked first.

        A member gets their own.
        """
        store, member, start = runtime.asks, account_of(request), moment(since, "since")
        if member is not None and account is not None:
            raise ProblemError(403, "forbidden", "A member's token sees its own requests only.")
        if store is None:
            raise _off("requests")
        rows = [
            (-_seconds(r.created), r.id, r)
            for r in store.requests(member.name if member is not None else account)
            if request.state.caller.sees(r.user)
            and status in (None, r.status)
            and (start is None or _seconds(r.updated or r.created) >= start)
        ]
        rows.sort(key=lambda row: row[:2])
        items, said = reader.cut(request, rows, lambda row: row[:2], cursor, page_size, status, account, since)
        limit = reader.limit(member)
        return GameRequests(items=[GameRequest(**_request(runtime, r, member, limit)) for *_, r in items], **said)

    @routes.add("POST", "/requests", "requests.ask", GameRequestSheet, members=True, status=201)
    def ask_for_game(request: Request, response: Response, asked: NewRequest) -> GameRequestSheet:
        """Asks for a game.

        For a member's token alone, in the name of its account. The same game asked for again is the same request (200).
        """
        body = json.dumps({"schema": 1, "platform": asked.platform, "title_id": asked.title_id}).encode()
        who = speaker(request)
        headers = Headers({"Content-Type": "application/json"})
        answer = lantern.h_requests(ServerRequest("POST", "/", headers=headers, body=body), who, ())
        made, store = json.loads(b"".join(answer.iter_body())), runtime.asks
        response.status_code = answer.status
        kept = next((r for r in store.requests(who.name) if r.id == made["id"]), None) if store is not None else None
        if kept is None:
            raise not_found("The request was withdrawn.")
        member = account_of(request)
        return GameRequestSheet(**_request(runtime, kept, member, reader.limit(member)))

    @routes.add("DELETE", "/requests/{request_id}", "requests.ask", RequestGone, members=True)
    def withdraw_request(request: Request, request_id: Named) -> RequestGone:
        """Withdraws a request.

        For a member's token alone: one of its account.
        """
        lantern.h_request_delete(ServerRequest("DELETE", "/"), speaker(request), (request_id,))
        return RequestGone(id=request_id)

    @routes.add("POST", "/requests/answers", "requests.answer", Answered, heavy=True, keeps=BOTH)
    def answer_requests(request: Request, asked: Answers) -> Answered:
        """Answers up to 1,000 requests: the game was added, or no.

        Who asked is told. An answer is final. A game that comes to the library answers its requests by itself.
        """
        store, word = runtime.asks, " ".join(asked.reason.split())
        if store is None:
            raise _off("requests")
        if len(word.encode()) > REASON_BYTES or (word and asked.answer != "declined"):
            raise bad_request(f"reason goes with declined, and is {REASON_BYTES} bytes at most.")
        status = {r.id: r.status for r in store.requests() if request.state.caller.sees(r.user)}
        lines = {
            ident: "not_found" if ident not in status else "answered" if status[ident] == OPEN else "not_open"
            for ident in dict.fromkeys(asked.requests)
        }
        if not asked.dry_run:
            todo = [ident for ident, result in lines.items() if result == "answered"]
            done = people.answer_requests(lantern, runtime, todo, asked.answer, word, actor=actor_of(request))
            lines |= dict.fromkeys(set(todo) - set(done), "not_open")  # answered meanwhile
        return Answered(
            items=[AnswerLine(id=ident, result=result) for ident, result in lines.items()],  # type: ignore[arg-type]
            dry_run=asked.dry_run,
        )


# -- the messages --------------------------------------------------------------------------------------------


def _message(found: StoredMessage, listed: bool = True) -> dict[str, Any]:
    """`listed`: whether what it answers is a message the API tells of."""
    return {
        "id": found.id,
        "from": found.sender,
        "account": found.user,
        "announcement": found.user is None,
        "created": found.created,
        "body": found.body,
        "device": found.device,
        "level": (found.level or "info") if found.sender == "server" else None,
        "author": found.author,
        "language": found.language,
        "reply_to": found.reply_to if listed else None,
        "expires": found.expires,
    }


def _store(runtime: Runtime) -> BridgeMessages:
    if runtime.messages is None:
        raise _off("messages")
    return runtime.messages


def _add_messages(routes: Routes, reader: Reader, admin: Admin, accounts: BridgeAccounts) -> None:
    runtime, lantern = reader.runtime, admin.lantern
    days = runtime.config.messages.days

    @routes.add("GET", "/messages", "messages.read", Messages, keeps=BOTH)
    def list_messages(  # noqa: PLR0917 (they are the filters of the address)
        request: Request,
        account: Annotated[str | None, Query(max_length=64, description="A conversation.")] = None,
        sender: Annotated[Literal["account", "server"] | None, Query(alias="from")] = None,
        since: Moment = None,
        cursor: Cursor = None,
        page_size: Size = None,
    ) -> Messages:
        """The messages, the newest first: the conversations and the announcements.

        Those sent to consoles chosen by what they say of themselves are left out: to have received one tells what a
        console has.
        """
        store, start = _store(runtime), moment(since, "since")
        asked: dict[str, Any] = {
            "among": request.state.caller.accounts,
            "user": account,
            "sender": sender,
            "since": stamp(start) if start is not None else None,
            "days": days,
        }
        items, following = reader.pages().cut(
            lambda after, count: store.lines(**asked, before=-int(after[0]) if after else None, limit=count),
            lambda m: (-m.seq,),
            cursor=cursor,
            size=text(page_size),
            listing=listing(request, account, sender, since),
        )
        hidden = store.targets() if any(m.reply_to for m in items) else {}
        return Messages(
            items=[Message(**_message(m, m.reply_to not in hidden)) for m in items],
            total=store.count_lines(**asked),
            next=following,
        )

    @routes.add("POST", "/messages", "messages.send", MessageSheet, status=201, keeps=BOTH)
    def send_message(request: Request, response: Response, asked: NewMessage) -> MessageSheet:
        """Writes to an account, or to everyone.

        It leaves at once. The same `client_id` with the same text is the same message (200), and with another text a
        conflict (409).
        """
        store = _store(runtime)
        if (asked.account is None) != (asked.everyone is True):
            raise bad_request("Give account, or everyone: true, and not both.")
        caller: Caller = request.state.caller
        if caller.accounts is not None and asked.account is None:
            raise ProblemError(403, "forbidden", "This token is limited to some accounts: it writes to one of them.")
        if asked.account is not None and (accounts.user(asked.account) is None or not caller.sees(asked.account)):
            raise not_found("No such account.")
        before = store.find("server", "", asked.client_id)
        if caller.accounts is not None:
            if before is not None and not caller.sees(before.user):
                raise ProblemError(409, "conflict", "This client_id is taken.")
            answered = store.line(asked.reply_to, days=days) if asked.reply_to else None
            if answered is not None and answered.user != asked.account:
                raise bad_request("reply_to is a message of this conversation.")
        kept = lantern.write_message(
            asked.body,
            user=asked.account,
            everyone=asked.everyone is True,
            client_id=asked.client_id,
            language=asked.language,
            reply_to=asked.reply_to,
            level=asked.level,
            expires=asked.expires,
            author=asked.author,
        )
        if before is not None:
            response.status_code = 200
        else:
            detail = "to everyone" if asked.account is None else ""
            runtime.history.event("message_sent", asked.account or "", detail, actor=actor_of(request))
        return MessageSheet(**_message(kept))

    @routes.add("GET", "/messages/{message_id}/recipients", "messages.read", Receipts, keeps=BOTH)
    def list_recipients(request: Request, message_id: Named, cursor: Cursor = None, page_size: Size = None) -> Receipts:
        """Whom a message of the server was sent to, by name: who saw it, and who answered what.

        A person who does not say what they saw is `unknown`, never `not_seen`.
        """
        store = _store(runtime)
        caller: Caller = request.state.caller
        found = store.line(message_id, days=days, among=caller.accounts)
        if found is None or found.sender != "server":
            raise not_found("No such message of the server.")
        users = {u.name: u for u in accounts.users()}
        sent = views.follow(store, found, users)
        answered = {r.user: r.answered for r in store.recipients(found.id)}
        readers = sorted((r for r in sent.readers if caller.sees(r.user)), key=lambda r: r.user)
        items, said = reader.cut(request, readers, lambda r: (r.user,), cursor, page_size)
        shared = runtime.config.messages.views
        seen = {views.SEEN: "seen", views.NOT_YET: "not_seen"} if shared else {}
        return Receipts(
            items=[
                Receipt(
                    account=r.user,
                    view=seen.get(r.state, "unknown"),  # type: ignore[arg-type]
                    seen=r.seen if shared else None,
                    answer=r.answer,
                    answered=answered.get(r.user) if r.answer is not None else None,
                )
                for r in items
            ],
            **said,
        )


def _add_conversations(routes: Routes, reader: Reader, accounts: BridgeAccounts) -> None:
    runtime = reader.runtime

    @routes.add("GET", "/conversations", "messages.read", Conversations, keeps=BOTH)
    def list_conversations(
        request: Request,
        waiting: Annotated[bool | None, Query(description="`true`: only those that wait for an answer.")] = None,
        cursor: Cursor = None,
        page_size: Size = None,
    ) -> Conversations:
        """The accounts that wrote or were written to: those that wait for an answer first, then the last."""
        found = [
            c
            for c in _store(runtime).conversations()
            if waiting in (None, c.waiting) and request.state.caller.sees(c.user)
        ]
        items, said = reader.cut(
            request, found, lambda c: (int(not c.waiting), -c.last.seq), cursor, page_size, str(waiting)
        )
        return Conversations(
            items=[
                Conversation(
                    account=c.user,
                    waiting=c.waiting,
                    messages=c.count,
                    last=Last(**{"id": c.last.id, "from": c.last.sender, "created": c.last.created}),  # type: ignore[arg-type]
                )
                for c in items
            ],
            **said,
        )

    @routes.add("POST", "/conversations/{account}/settle", "messages.send", Settled, keeps=BOTH)
    def settle_conversation(request: Request, account: Named, asked: Settle) -> Settled:
        """Says that a conversation needs no answer, up to a message.

        It waits again when the person writes.
        """
        store = _store(runtime)
        caller: Caller = request.state.caller
        found = next((c for c in store.conversations() if c.user == account and caller.sees(account)), None)
        if found is None or accounts.user(account) is None:
            raise not_found("No such conversation.")
        if found.waiting and found.last.id == asked.up_to:
            store.settle(account, asked.up_to)
            return Settled(account=account, waiting=False)
        if all(m.id != asked.up_to for m in store.every(account)):
            raise bad_request("up_to is a message of this conversation.")
        return Settled(account=account, waiting=found.waiting)
