# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What an administrator does to the accounts and to their consoles, one or a thousand at once: the pages call these,
and whatever else changes them calls them too, so that a rule is written once. Each account and each console has its own
line in the journal, with who asked: its owner finds it in what they take away.

They read and write files, once per console: call them from a thread of their own, never from the loop.

A refusal is a `Refused` (actions.py). `role` is that of who asks: nobody gives a right or a role they do not hold, nor
changes an account that holds more than they do. A token of the API asks as a manager does. The roles of an account
are given here too (`set_roles`), with what keeps an owner from being left outside.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from lantern.server.accounts import ACCOUNT_NAME, UNSET, AccountError, Suspension, ordered_scopes, parse_time, utc
from lantern.server.pairing import SuspendedKey

from lantern_bridge.actions import Refused
from lantern_bridge.family import MOST
from lantern_bridge.game_requests import DECLINED, DONE
from lantern_bridge.line import Kind, LineOff, Rank
from lantern_bridge.suspending import shown

if TYPE_CHECKING:
    from lantern.models import RatingCap
    from lantern.server import LanternApp
    from lantern.server.accounts import Accounts, Device, Hold, Invitation, User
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
STRONGER = "This person holds rights that yours does not: somebody who has them does it."
LAST_OWNER = "This is the only owner who can sign in: make someone else an owner first."
HAS_ROLES = "This account holds a role: take its roles away first."
NO_ROLE_FOR_IT = (
    "An account with an age limit, looked after by its family or that comes from another bridge gets no role."
)
NO_SUCH_ROLE = "Choose a role from the list."
NO_ROLE_NO_WORD = "An account with no role gets its password from a link."
ROLES_NOT_WRITTEN = "The roles could not be kept: the logs of the bridge say why."


def outranks(runtime: Runtime, user: User, role: str | None) -> bool:
    """Whether this account holds, by its roles, something that who asks with `role` does not."""
    from lantern_bridge.admin.roles import covers  # here: that package reads this module

    people = runtime.people
    target = people.standing(user) if people is not None else None
    if people is None or target is None:
        return False
    return not covers(people.roles.resolve(role), target)


def may_change(runtime: Runtime, user: User, role: str) -> bool:
    """Whether somebody of this role may change this account, its consoles and its ways in."""
    from lantern_bridge.admin import presets  # here: that package reads this module

    return not presets.holds_more_than(user.scopes, role) and not outranks(runtime, user, role)


def _guard(runtime: Runtime, user: User, role: str) -> None:
    if outranks(runtime, user, role):
        raise Refused("protected", STRONGER)
    if not may_change(runtime, user, role):
        raise Refused("protected", HELD)


# -- the roles ---------------------------------------------------------------------------------------


def last_owner(runtime: Runtime, accounts: Accounts, user: User) -> bool:
    """Whether nobody else could run the whole bridge without this account: it is an owner, and no other owner is
    active with a way to sign in."""
    people = runtime.people
    if people is None or "owner" not in people.roles_of(user):
        return False
    for name, created, held, opens in people.holders():
        other = accounts.user(name)
        if "owner" not in held or not opens or other is None or other.created != created:
            continue
        if not other.frozen and (name, created) != (user.name, user.created):
            return False
    return True


def _keeps_an_owner(runtime: Runtime, accounts: Accounts, user: User) -> None:
    if last_owner(runtime, accounts, user):
        raise Refused("last_owner", LAST_OWNER)


def why_no_role(runtime: Runtime, user: User) -> str:
    """Why this account can hold no role, in a fixed text; empty when it can."""
    if user.rating_cap is not None or runtime.family.care(user) is not None:
        return NO_ROLE_FOR_IT
    if runtime.shares.of(user.name) is not None or copied(runtime, user.name):
        return NO_ROLE_FOR_IT
    return ""


def set_roles(
    accounts: Accounts,
    runtime: Runtime,
    user: User,
    names: Sequence[str],
    *,
    role: str | None,
    actor: str = "",
    keep: str | None = None,
) -> tuple[str, ...]:
    """Gives an account these roles and no other; the roles it holds then. `role`: what who asks holds, None from the
    machine itself (the command line). `keep`: the cookie of a session that stays when the account gains a role.
    Refused `role`, `protected`, `roles`, `last_owner` or `not_done`."""
    from lantern_bridge.admin.roles import BEYOND, Granted, covers  # here: that package reads this module

    people = runtime.people
    if people is None:
        raise Refused("not_done", ROLES_NOT_WRITTEN)
    wanted = tuple(dict.fromkeys(names))
    before = people.roles_of(user)
    known = {one.name for one in people.roles.every()}
    if any(name not in known for name in set(wanted) - set(before)):
        raise Refused("role", NO_SUCH_ROLE)
    if role is not None:
        by = people.roles.resolve(role) or Granted((), ())
        if not covers(by, people.standing(user)):  # nobody touches someone stronger
            raise Refused("protected", STRONGER)
        if any(not covers(by, people.roles.resolve(name)) for name in set(wanted) ^ set(before)):
            raise Refused("protected", BEYOND)  # nor gives, nor takes away, what they do not hold
    if set(wanted) - set(before) and (why := why_no_role(runtime, user)):
        raise Refused("roles", why)
    if "owner" not in wanted:
        _keeps_an_owner(runtime, accounts, user)
    if wanted == before:
        return before
    try:
        people.give(user, wanted, keep)
    except (OSError, RuntimeError) as error:
        log.error("%s could not be written: %s", people.path.name, error)
        raise Refused("not_done", ROLES_NOT_WRITTEN) from None
    if not wanted:
        _left_the_desk(runtime, user)
    log.info("the roles of account %s were changed", user.name)
    runtime.history.event("roles_changed", user.name, ", ".join(wanted) or "none", actor=actor)
    return wanted


def set_password_for(runtime: Runtime, user: User, password: str, *, role: str | None, actor: str = "") -> None:
    """Sets the password of an account that holds a role, for the person who cannot open a link over HTTPS: every
    session of the account ends. `role`: what who asks holds, None from the machine itself (the command line).
    Refused `protected`, `roles` (the account holds none), `password` (too short) or `not_done`."""
    from lantern_bridge.admin.roles import Granted, covers  # here: that package reads this module

    people = runtime.people
    if people is None:
        raise Refused("not_done", ROLES_NOT_WRITTEN)
    if role is not None:
        if not people.roles_of(user):
            raise Refused("roles", NO_ROLE_NO_WORD)
        if not covers(people.roles.resolve(role) or Granted((), ()), people.standing(user)):
            raise Refused("protected", STRONGER)
    try:
        problem = people.set_password(user, password, None)
    except (OSError, RuntimeError) as error:
        log.error("%s could not be written: %s", people.path.name, error)
        raise Refused("not_done", ROLES_NOT_WRITTEN) from None
    if problem:  # too short, or an account that never had a way in to its pages
        raise Refused("password", problem if people.access(user).any or people.roles_of(user) else NO_ROLE_NO_WORD)
    log.info("the password of account %s was set", user.name)
    runtime.history.event("password_changed", user.name, actor=actor)


def _left_the_desk(runtime: Runtime, user: User) -> None:
    """Somebody who runs the bridge no longer does: their drafts of messages go, and with them the devices, the
    address and the feed they were told on (`notice_events.Events.sweep`). Never raises for those: the hourly pass
    takes what a file in trouble kept."""
    if runtime.messages is not None:
        runtime.messages.outbox.forget_operator(user.name)
    if runtime.desk_left is not None:
        try:
            runtime.desk_left()
        except (OSError, sqlite3.Error) as error:
            log.warning("what %s was told on stays until the next pass: %s", user.name, type(error).__name__)


def shut_access(accounts: Accounts, runtime: Runtime, user: User, *, role: str, actor: str = "") -> None:
    """Takes the way in of an account to the pages away. Refused `protected` or `last_owner`."""
    _guard(runtime, user, role)
    _keeps_an_owner(runtime, accounts, user)
    if runtime.people is not None:
        runtime.people.shut(user)
    log.info("the way in of account %s to its pages was removed", user.name)
    runtime.history.event("account_changed", user.name, "own pages: no access", actor=actor)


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
    lantern: LanternApp,
    runtime: Runtime,
    ids: Collection[str],
    suspended: bool,
    *,
    suspension: Suspension | None = None,
    actor: str = "",
) -> list[str]:
    """Suspends these consoles, or lifts their suspension; those that changed. One that is so already, or that is not
    there any more, is left out. `suspension`: the reason, the end and the messages, replacing those there were; None
    leaves what a console already suspended has."""
    accounts, state = lantern.accounts, "suspended" if suspended else "active"
    done: list[str] = []
    if accounts is None:
        return done
    for found in _named(accounts, ids):
        said = suspension if suspended else None
        if found.frozen == suspended and (said is None or said == shown(found)):
            continue
        try:
            if said is None:
                accounts.update_device(found.id, suspended=suspended)
            else:
                accounts.update_device(found.id, suspended=True, suspension=said)
        except AccountError:  # revoked since the list was read
            continue
        runtime.history.event("device_changed", found.user, f"{found.device[:48]}: {state}", actor=actor)
        done.append(found.id)
    log.info("%d console(s) are now %s", len(done), state)
    return done


SUSPENDED_PAIRING = "This console is suspended: lift the suspension before letting it in."


def holds_of(accounts: Accounts | None) -> list[Hold]:
    """The keys of the suspended consoles that signed out: none of them is paired again (spec § 5.11)."""
    ask = getattr(accounts, "holds", None)
    return [h for h in ask() if not h.over()] if ask is not None else []


@dataclass(frozen=True)
class Suspended:
    """What is suspended under an account, for whoever approves a console for it."""

    account: str
    frozen: bool
    consoles: tuple[str, ...]


def suspensions(accounts: Accounts | None) -> list[Suspended]:
    """The accounts that are frozen or have a suspended console, one that signed out included: an app whose data was
    erased makes a new key, which only a person can notice (spec § 5.11, L-5.11-12)."""
    if accounts is None:
        return []
    consoles: dict[str, list[str]] = {}
    for device in accounts.devices():
        if device.frozen:
            consoles.setdefault(device.user, []).append(device.device)
    for hold in holds_of(accounts):
        consoles.setdefault(hold.user, []).append(hold.device)
    frozen = {u.name for u in accounts.users() if u.frozen}
    return [
        Suspended(name, name in frozen, tuple(consoles.get(name, ())))
        for name in sorted(frozen | consoles.keys(), key=str.casefold)
    ]


def release_hold(lantern: LanternApp, runtime: Runtime, hold_id: str, *, actor: str = "") -> Hold | None:
    """Lifts the suspension of a console that signed out: it can be paired again. None when there is none."""
    accounts = lantern.accounts
    found = next((h for h in holds_of(accounts) if h.id == hold_id), None)
    release = getattr(accounts, "release_hold", None)
    if found is None or release is None or not release(hold_id):
        return None
    log.info("the suspension of a console that signed out was lifted")
    runtime.history.event("device_changed", found.user, f"{found.device[:48]}: active", actor=actor)
    return found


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


def own_account(
    accounts: Accounts,
    runtime: Runtime,
    name: str,
    *,
    sso: tuple[str, str, str] | None = None,
    proxy: str | None = None,
    actor: str = "",
) -> User:
    """The account somebody a single sign-on (`sso`: issuer, subject, name) or a trusted proxy (`proxy`: the name it
    gives) makes for themselves, tied to them. It holds no right of a console and no role: what their groups give
    stays on their sessions, so making it gives and takes nothing. Never an account that exists, whatever its name.
    Refused `name`, `exists`, `tied` or `not_done`."""
    from lantern_bridge.account.store import TIED_ELSEWHERE  # here: that module reads the administration's

    people = runtime.people
    if people is None or (sso is None) == (proxy is None):
        raise Refused("not_done", ROLES_NOT_WRITTEN)
    if not ACCOUNT_NAME.match(name):
        raise Refused("name", "An account name is letters, digits, - _ and . (64 at most).")
    # a name somebody who ran the bridge before still types to sign in is theirs
    if twin(accounts, name) or name.lower() in {old.lower() for old in people.renamed()}:
        raise Refused("exists", "An account has that name already.")
    if (people.tied(sso[0], sso[1]) if sso is not None else people.proxied(proxy or "")) is not None:
        raise Refused("tied", TIED_ELSEWHERE)
    try:
        user = accounts.create_user(name, ())
    except AccountError as error:
        raise Refused("exists", error.detail) from None
    try:
        problem = people.tie(user, sso=sso, proxy=proxy)
    except (OSError, RuntimeError) as error:
        log.error("%s could not be written: %s", people.path.name, error)
        problem = ROLES_NOT_WRITTEN
    if problem is not None:  # nothing is left of an account nobody could open
        accounts.delete_user(user.name)
        raise Refused("tied" if problem != ROLES_NOT_WRITTEN else "not_done", problem)
    log.info("account %s added by its own person, who comes from outside", name)
    runtime.history.event("account_added", name, actor=actor)
    runtime.history.event("account_tied", name, "proxy" if proxy is not None else "single sign-on", actor=actor)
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

    _guard(runtime, user, role)
    _ours(runtime, user.name)
    wanted = user.scopes if scopes is None else ordered_scopes(scopes)
    holds_role = runtime.people is not None and bool(runtime.people.roles_of(user))
    if not wanted and not (holds_role and not user.scopes):  # who runs the bridge may have no console at all
        raise Refused("empty", "Tick at least one right.")
    if holds_role and rating_cap is not UNSET and rating_cap is not None:
        raise Refused("roles", HAS_ROLES)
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
    lantern: LanternApp,
    runtime: Runtime,
    names: Collection[str],
    state: str,
    *,
    suspension: Suspension | None = None,
    actor: str = "",
    detail: str = "",
) -> list[str]:
    """Freezes these accounts (`frozen`) or thaws them (`active`); those that changed. `detail`: what the journal says
    of it instead of the state. `suspension`: the reason, the end and the messages of a freeze, replacing those there
    were; None leaves what a frozen account has. One that comes from the main bridge is left out; Refused `copied` when
    it is alone."""
    accounts, wanted = lantern.accounts, set(names)
    done: list[str] = []
    if accounts is None:
        return done
    if len(wanted) == 1:
        _ours(runtime, *wanted)
    for user in accounts.users():
        if user.name not in wanted or copied(runtime, user.name):
            continue
        if state != "active" and last_owner(runtime, accounts, user):
            if len(wanted) == 1:
                raise Refused("last_owner", LAST_OWNER)
            continue
        # one its family paused is frozen already: from now on, only an operator thaws it
        said = suspension if state != "active" else None
        same = user.frozen == (state != "active") and (said is None or said == shown(user))
        if same and not (state != "active" and runtime.family.paused_by(user)):
            continue
        try:
            if said is None:
                accounts.update_user(user.name, state=state)
            else:
                accounts.update_user(user.name, state=state, suspension=said)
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
    if not may_change(runtime, user, "manager"):  # who looks after it would act on the rights of an administrator
        return HELD
    if runtime.people is not None and runtime.people.roles_of(user):
        return HAS_ROLES
    if runtime.family.children(user):
        return "This account looks after others: nobody can look after it."
    return ""


def look_after(runtime: Runtime, child: User, parent: User, *, role: str, actor: str = "") -> None:
    """`parent` looks after `child` from their own pages (family.py). Refused `protected`, `family` or `not_done`."""
    _guard(runtime, child, role)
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
    _guard(runtime, child, role)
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
    _guard(runtime, user, role)
    _ours(runtime, user.name)
    if lantern.accounts is not None:
        _keeps_an_owner(runtime, lantern.accounts, user)
    try:
        lantern.delete_account(user.name)
    except AccountError as error:
        raise Refused("gone" if error.status == 404 else "failed", error.detail) from None
    _left_the_desk(runtime, user)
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
    _guard(runtime, user, role)
    assert lantern.desk is not None  # noqa: S101
    try:
        granted = lantern.desk.approve(entry, user.name, scopes, rating_cap)
    except SuspendedKey:
        raise Refused("suspended", SUSPENDED_PAIRING) from None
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
    _guard(runtime, user, role)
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
