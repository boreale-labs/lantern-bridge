# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What an administrator does to the accounts and to their consoles, one or a thousand at once: the pages call these,
and whatever else changes them calls them too, so that a rule is written once. Each account and each console has its own
line in the journal, with who asked: its owner finds it in what they take away.

They read and write files, once per console: call them from a thread of their own, never from the loop.

A refusal is a `Refused` (actions.py). `role` is that of who asks: nobody gives a right they may not give, nor changes
an account that holds one. A token of the API asks as a manager does.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Sequence
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from lantern.server.accounts import ACCOUNT_NAME, UNSET, AccountError, ordered_scopes, parse_time, utc

from lantern_bridge.actions import Refused
from lantern_bridge.family import MOST
from lantern_bridge.game_requests import DECLINED, DONE
from lantern_bridge.line import Kind, LineOff, Rank

if TYPE_CHECKING:
    from lantern.models import RatingCap
    from lantern.server import LanternApp
    from lantern.server.accounts import Accounts, Device, Invitation, User
    from lantern.server.pairing import Pending

    from lantern_bridge.runtime import Runtime

log = logging.getLogger("lantern_bridge.people")

#: The most invitations there may be at once, as the Lantern protocol's own administration has it.
MOST_INVITATIONS = 1000
HELD = "This account holds a scope that only an administrator may change."
NO_PLACE = "This console is not in the line any more."
NO_MOVE = "Its turn came, or it cannot go before the others."
FAMILY_NOT_WRITTEN = "The bridge could not keep it: its logs say why."
COPIED = "This account is the one of the main bridge: it is changed there, and follows here."
NOT_WRITTEN = "The file of the waiting line cannot be written."


def may_change(user: User, role: str) -> bool:
    """Whether somebody of this role may change this account, its consoles and its ways in."""
    from lantern_bridge.admin import presets  # here: that package reads this module

    return not presets.holds_more_than(user.scopes, role)


def _guard(user: User, role: str) -> None:
    if not may_change(user, role):
        raise Refused("protected", HELD)


def copied(runtime: Runtime, name: str) -> bool:
    """Whether this account is the one of the main bridge, and changes there alone (`lantern_bridge.copied`)."""
    return runtime.copied is not None and runtime.copied.holds(name) is not None


def _ours(runtime: Runtime, name: str) -> None:
    if copied(runtime, name):
        raise Refused("copied", COPIED)


def last_used(runtime: Runtime, device: Device) -> datetime | None:
    """The last time a console came, from what its token says and from what the bridge saw since it started."""
    seen = runtime.traffic.clients.get(f"device:{device.id}")
    moments = [parse_time(device.last_used), datetime.fromtimestamp(seen.last, UTC) if seen is not None else None]
    return max((m for m in moments if m is not None), default=None)


# -- the consoles ------------------------------------------------------------------------------------


def device(accounts: Accounts | None, device_id: str) -> Device | None:
    """The console of this id, without reading the others when the store can."""
    from lantern_bridge.accounts import BridgeAccounts  # here: that module reads the pages, which read this one

    if accounts is None:
        return None
    if isinstance(accounts, BridgeAccounts):
        return accounts.device(device_id)
    return next((d for d in accounts.devices() if d.id == device_id), None)


def _named(accounts: Accounts, ids: Collection[str]) -> list[Device]:
    wanted = set(ids)
    return [d for d in accounts.devices() if d.id in wanted]


def suspend_devices(
    lantern: LanternApp, runtime: Runtime, ids: Collection[str], suspended: bool, *, actor: str = ""
) -> list[str]:
    """Suspends these consoles, or lifts their suspension; those that changed. One that is so already, or that is not
    there any more, is left out."""
    accounts, state = lantern.accounts, "suspended" if suspended else "active"
    done: list[str] = []
    if accounts is None:
        return done
    for found in _named(accounts, ids):
        if found.suspended == suspended:
            continue
        try:
            accounts.update_device(found.id, suspended=suspended)
        except AccountError:  # revoked since the list was read
            continue
        runtime.history.event("device_changed", found.user, f"{found.device[:48]}: {state}", actor=actor)
        done.append(found.id)
    log.info("%d console(s) are now %s", len(done), state)
    return done


def revoke_devices(lantern: LanternApp, runtime: Runtime, ids: Collection[str], *, actor: str = "") -> list[str]:
    """Revokes these consoles; those that were. As `LanternApp.revoke_device` for each of them, which reads every
    console to find one."""
    accounts = lantern.accounts
    done: list[str] = []
    if accounts is None:
        return done
    for found in _named(accounts, ids):
        if not accounts.revoke(found.id):
            continue
        lantern.note_activity(found.user, found.id, found.device, "signed_out")
        if lantern.telemetry is not None:
            lantern.telemetry.device_gone(found.user, found.id)
        runtime.history.event("revoked", found.user, found.device[:64], actor=actor)
        done.append(found.id)
    if done and lantern.hub is not None:
        lantern.hub.wake()  # their streams end now
    log.info("%d console(s) revoked", len(done))
    return done


def rename_device(accounts: Accounts, runtime: Runtime, found: Device, name: str, *, actor: str = "") -> Device:
    """Gives a console another name. Refused `name`."""
    name = " ".join(name.split())
    if not 1 <= len(name) <= 64 or not name.isprintable():
        raise Refused("name", "A device name is 1 to 64 characters.")
    if name == found.device:
        return found
    changed = _known(accounts, found.id, device=name)
    log.info("a console was renamed")
    runtime.history.event("device_changed", found.user, name, actor=actor)
    return changed


def limit_device(
    accounts: Accounts,
    runtime: Runtime,
    found: Device,
    *,
    scopes: Collection[str] | None = None,
    rating_cap: Any = UNSET,
    actor: str = "",
) -> Device:
    """Keeps only these of a console's rights, and sets its own age limit (None: none). It never gets a right back:
    that takes a new pairing. Refused `empty`."""
    kept = found.scopes if scopes is None else tuple(s for s in found.scopes if s in scopes)
    if not kept:
        raise Refused("empty", "Keep at least one scope.")
    if kept == found.scopes and (rating_cap is UNSET or rating_cap == found.rating_cap):
        return found
    changed = _known(accounts, found.id, scopes=kept, rating_cap=rating_cap)
    log.info("the rights of a console were changed")
    runtime.history.event("device_changed", found.user, found.device[:64], actor=actor)
    return changed


def _known(accounts: Accounts, device_id: str, **what: Any) -> Device:
    try:
        return accounts.update_device(device_id, **what)
    except AccountError:  # revoked since it was read
        raise Refused("gone", "No such device.") from None


# -- the accounts ------------------------------------------------------------------------------------


def twin(accounts: Accounts, name: str) -> str:
    """The account that has this name already, whatever its capitals: nobody would tell `Mia` from `mia`."""
    return next((u.name for u in accounts.users() if u.name.lower() == name.lower()), "")


def add_account(
    accounts: Accounts,
    runtime: Runtime,
    name: str,
    scopes: Sequence[str],
    rating_cap: RatingCap | None = None,
    *,
    state: str = "active",
    role: str,
    actor: str = "",
) -> User:
    """Creates an account. Refused `name`, `exists`, `empty` or `protected`."""
    from lantern_bridge.admin import presets

    if not ACCOUNT_NAME.match(name):
        raise Refused("name", "An account name is letters, digits, - _ and . (64 at most).")
    if twin(accounts, name):
        raise Refused("exists", "An account has that name already.")
    if not scopes:
        raise Refused("empty", "Tick at least one right.")
    if presets.holds_more_than(tuple(scopes), role):
        raise Refused("protected", "Only an administrator may give this right.")
    try:
        # held until its age limit is set: nothing gets in between
        user = accounts.create_user(name, scopes, "frozen" if rating_cap is not None else state)
        if rating_cap is not None:
            user = accounts.update_user(name, rating_cap=rating_cap, state=state)
    except AccountError as error:
        raise Refused("exists", error.detail) from None
    log.info("account %s added", name)
    runtime.history.event("account_added", name, actor=actor)
    return user


def change_account(
    accounts: Accounts,
    runtime: Runtime,
    user: User,
    *,
    scopes: Sequence[str] | None = None,
    rating_cap: Any = UNSET,
    role: str,
    actor: str = "",
    detail: str = "",
) -> User:
    """Gives an account these rights and this age limit; its consoles lose the rights it loses. Refused `empty`,
    `protected` or `gone`."""
    from lantern_bridge.admin import presets

    _guard(user, role)
    _ours(runtime, user.name)
    wanted = user.scopes if scopes is None else ordered_scopes(scopes)
    if not wanted:
        raise Refused("empty", "Tick at least one right.")
    if presets.holds_more_than(wanted, role):
        raise Refused("protected", "Only an administrator may give this right.")
    if wanted == user.scopes and (rating_cap is UNSET or rating_cap == user.rating_cap):
        return user
    try:
        changed = accounts.update_user(user.name, scopes=wanted, rating_cap=rating_cap)
    except AccountError:
        raise Refused("gone", "No such account.") from None
    log.info("the rights of account %s were changed", user.name)
    runtime.history.event("account_changed", user.name, detail, actor=actor)
    return changed


def set_accounts_state(
    lantern: LanternApp, runtime: Runtime, names: Collection[str], state: str, *, actor: str = "", detail: str = ""
) -> list[str]:
    """Freezes these accounts (`frozen`) or thaws them (`active`); those that changed. `detail`: what the journal says
    of it instead of the state. One that comes from the main bridge is left out; Refused `copied` when it is alone."""
    accounts, wanted = lantern.accounts, set(names)
    done: list[str] = []
    if accounts is None:
        return done
    if len(wanted) == 1:
        _ours(runtime, *wanted)
    for user in accounts.users():
        if user.name not in wanted or copied(runtime, user.name):
            continue
        # one its family paused is frozen already: from now on, only an operator thaws it
        if user.state == state and not (state != "active" and runtime.family.paused_by(user)):
            continue
        try:
            accounts.update_user(user.name, state=state)
        except AccountError:  # deleted since the list was read
            continue
        runtime.history.event("account_changed", user.name, detail or state, actor=actor)
        done.append(user.name)
    if done and lantern.hub is not None:
        lantern.hub.wake()  # a frozen account's streams end now
    log.info("%d account(s) are now %s", len(done), state)
    return done


# -- who looks after whom ----------------------------------------------------------------------------


def why_not_looked_after(runtime: Runtime, user: User) -> str:
    """Why nobody may look after this account, in a fixed text; empty when somebody may."""
    if runtime.shares.of(user.name) is not None:
        return "This account is that of a linked bridge."
    if copied(runtime, user.name):
        return COPIED
    if not may_change(user, "manager"):  # who looks after it would act on the rights of an administrator
        return HELD
    if runtime.family.children(user):
        return "This account looks after others: nobody can look after it."
    return ""


def look_after(runtime: Runtime, child: User, parent: User, *, role: str, actor: str = "") -> None:
    """`parent` looks after `child` from their own pages (family.py). Refused `protected`, `family` or `not_done`."""
    _guard(child, role)
    if why := why_not_looked_after(runtime, child):
        raise Refused("family", why)
    if parent.name == child.name or runtime.shares.of(parent.name) is not None:
        raise Refused("family", "This account cannot look after another one.")
    if runtime.family.care(parent) is not None:
        raise Refused("family", "Somebody looks after this account: it cannot look after another one.")
    if runtime.family.looks_after(parent, child):
        return
    held = runtime.family.care(child)
    if held is not None and len(held.parents) >= MOST:
        raise Refused("family", "Six accounts look after this one already: remove one first.")
    try:
        runtime.family.give(child, parent)
    except OSError as error:
        log.error("%s could not be written: %s", runtime.family.path.name, error)
        raise Refused("not_done", FAMILY_NOT_WRITTEN) from None
    runtime.history.event("account_changed", child.name, f"looked after by: {parent.name}", actor=actor)


def stop_looking_after(runtime: Runtime, child: User, name: str, *, role: str, actor: str = "") -> None:
    """Refused `protected` or `not_done`."""
    _guard(child, role)
    try:
        done = runtime.family.take(child, name)
    except OSError as error:
        log.error("%s could not be written: %s", runtime.family.path.name, error)
        raise Refused("not_done", FAMILY_NOT_WRITTEN) from None
    if done:
        runtime.history.event("account_changed", child.name, f"no longer looked after by: {name}", actor=actor)


def delete_account(lantern: LanternApp, runtime: Runtime, user: User, *, role: str, actor: str = "") -> None:
    """Deletes an account and all that is kept of it; waits for its requests under way. Refused `protected` or
    `gone`. Its login of an AeroFoil is a setting: `Admin.drop_login` comes after."""
    _guard(user, role)
    _ours(runtime, user.name)
    try:
        lantern.delete_account(user.name)
    except AccountError as error:
        raise Refused("gone" if error.status == 404 else "failed", error.detail) from None
    log.info("account %s was deleted", user.name)
    runtime.history.event("account_deleted", user.name, actor=actor)


# -- the ways in -------------------------------------------------------------------------------------


def approve_pairing(
    lantern: LanternApp,
    runtime: Runtime,
    entry: Pending,
    user: User,
    *,
    scopes: Sequence[str] | None = None,
    rating_cap: RatingCap | None = None,
    role: str,
    actor: str = "",
) -> tuple[str, ...]:
    """Lets the console that waits in, for this account; the rights it gets. Refused `protected`: it would hold a
    right that who approves may not give."""
    _guard(user, role)
    assert lantern.desk is not None  # noqa: S101
    granted = lantern.desk.approve(entry, user.name, scopes, rating_cap)
    log.info("a pairing was approved for %s: %s", user.name, ", ".join(granted) or "no scope")
    runtime.history.event("paired", user.name, entry.device[:64], actor=actor)
    return granted


def refuse_pairing(lantern: LanternApp, runtime: Runtime, entry: Pending, *, actor: str = "") -> None:
    assert lantern.desk is not None  # noqa: S101
    lantern.desk.refuse(entry)
    log.info("a pairing was refused")
    runtime.history.event("pairing_refused", detail=entry.device[:64], actor=actor)


def invite(
    accounts: Accounts, runtime: Runtime, user: User, *, devices: int, days: int, note: str, role: str, actor: str = ""
) -> Invitation:
    """An invitation for consoles of this account, with all its rights. Refused `protected`."""
    _guard(user, role)
    until = utc(datetime.now(UTC) + timedelta(days=days))
    made = accounts.create_invitation(user.name, user.scopes, until, devices, note=note[:200] or None)
    log.info("an invitation for %s was created", user.name)
    runtime.history.event("account_changed", user.name, "invitation made", actor=actor)
    return made


def uninvite(accounts: Accounts, runtime: Runtime, invitation: Invitation, *, actor: str = "") -> bool:
    """Ends an invitation; False when it was over already."""
    if not accounts.revoke_invitation(invitation.id):
        return False
    log.info("an invitation for %s was revoked", invitation.user)
    runtime.history.event("account_changed", invitation.user, "invitation revoked", actor=actor)
    return True


# -- the games they ask for --------------------------------------------------------------------------


# -- the waiting line --------------------------------------------------------------------------------


def change_place(runtime: Runtime, accounts: Accounts, key: str, deed: str, *, actor: str = "") -> None:
    """What an operator does of a place in the line: `pass`, `first`, `last` or `remove`."""
    line = runtime.line
    seat = line.seat(key) if line is not None else None
    if line is None or seat is None:
        raise Refused("gone", NO_PLACE)
    device_id, user = seat
    if deed == "pass":
        event, done, detail = "queue_pass", line.give_pass(key), ""
    elif deed == "remove":
        event, done, detail = "queue_removed", line.remove(key), ""
    else:
        to: Literal["first", "last"] = "first" if deed == "first" else "last"
        event, done, detail = "queue_moved", line.move(key, to), to
    if not done:
        raise Refused("conflict", NO_MOVE)
    found = device(accounts, device_id) if device_id else None
    said = ": ".join(x for x in (found.device[:48] if found is not None else "", detail) if x)
    runtime.history.event(event, user, said, actor=actor)


def rank_in_line(
    runtime: Runtime, accounts: Accounts, kind: Kind, name: str, rank: Rank | None, *, actor: str = ""
) -> None:
    """Has an account, or a console by its id, always go before the others, after them, or like everybody (None)."""
    found = device(accounts, name) if kind == "console" else None
    if (found is None) if kind == "console" else (accounts.user(name) is None):
        raise Refused("gone", "No such device." if kind == "console" else "No such account.")
    line = runtime.line
    if line is None:
        raise Refused("not_done", NOT_WRITTEN)
    if line.ranks().get((kind, name)) == rank:
        return
    try:
        line.set_rank(kind, name, rank)
    except LineOff:
        raise Refused("not_done", NOT_WRITTEN) from None
    said = [found.device[:48]] if found is not None else []
    subject = found.user if found is not None else name
    runtime.history.event("queue_rank", subject, ": ".join([*said, rank or "usual"]), actor=actor)


def answer_requests(
    lantern: LanternApp, runtime: Runtime, ids: Sequence[str], verdict: str, word: str = "", *, actor: str = ""
) -> list[str]:
    """Says that games were added (`done`), or no (`declined`, with a word), to who asked; the requests answered. One
    answered already is left as it is. Each person has one line in the journal, whatever the number of their games."""
    done = lantern.answer_requests(ids, verdict, word or None if verdict == DECLINED else None).answered
    people = list(dict.fromkeys(r.user for r in done))
    detail = "the game was added" if verdict == DONE else "declined"
    runtime.history.event_each("request_answered", people, detail, actor=actor)
    return [r.id for r in done]
