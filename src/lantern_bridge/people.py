# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What an administrator does to the accounts and to their consoles, one or a thousand at once: the pages call these,
and whatever else changes them calls them too, so that a rule is written once. Each account and each console has its own
line in the journal, with who asked: its owner finds it in what they take away.

They read and write files, once per console: call them from a thread of their own, never from the loop.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from typing import TYPE_CHECKING

from lantern.server.accounts import AccountError

if TYPE_CHECKING:
    from lantern.server import LanternApp
    from lantern.server.accounts import Accounts, Device

    from lantern_bridge.runtime import Runtime

log = logging.getLogger("lantern_bridge.people")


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
) -> int:
    """Suspends these consoles, or lifts their suspension; how many changed. One that is so already, or that is not
    there any more, is left out."""
    accounts, state, done = lantern.accounts, "suspended" if suspended else "active", 0
    if accounts is None:
        return 0
    for found in _named(accounts, ids):
        if found.suspended == suspended:
            continue
        try:
            accounts.update_device(found.id, suspended=suspended)
        except AccountError:  # revoked since the list was read
            continue
        runtime.history.event("device_changed", found.user, f"{found.device[:48]}: {state}", actor=actor)
        done += 1
    log.info("%d console(s) are now %s", done, state)
    return done


def revoke_devices(lantern: LanternApp, runtime: Runtime, ids: Collection[str], *, actor: str = "") -> int:
    """Revokes these consoles; how many were. As `LanternApp.revoke_device` for each of them, which reads every
    console to find one."""
    accounts, done = lantern.accounts, 0
    if accounts is None:
        return 0
    for found in _named(accounts, ids):
        if not accounts.revoke(found.id):
            continue
        lantern.note_activity(found.user, found.id, found.device, "signed_out")
        if lantern.telemetry is not None:
            lantern.telemetry.device_gone(found.user, found.id)
        runtime.history.event("revoked", found.user, found.device[:64], actor=actor)
        done += 1
    if done and lantern.hub is not None:
        lantern.hub.wake()  # their streams end now
    log.info("%d console(s) revoked", done)
    return done


def set_accounts_state(
    lantern: LanternApp, runtime: Runtime, names: Collection[str], state: str, *, actor: str = ""
) -> int:
    """Freezes these accounts (`frozen`) or thaws them (`active`); how many changed."""
    accounts, wanted, done = lantern.accounts, set(names), 0
    if accounts is None:
        return 0
    for user in accounts.users():
        if user.name not in wanted or user.state == state:
            continue
        try:
            accounts.update_user(user.name, state=state)
        except AccountError:  # deleted since the list was read
            continue
        runtime.history.event("account_changed", user.name, state, actor=actor)
        done += 1
    log.info("%d account(s) are now %s", done, state)
    return done
