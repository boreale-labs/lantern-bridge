# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What needs attention now, as ``problems.py`` follows it: without a name, and one line for all that waits alike.

What is wrong is decided where the home page reads it (``attention.checks``, ``hooks.stuck``...). A new kind of problem
is one more line in `now`; its text is translated by whoever tells of it, so it goes in the catalogs.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from lantern_bridge.admin import attention, hooks
from lantern_bridge.admin.attention import INFO, WAIT
from lantern_bridge.admin.tokens import SOON
from lantern_bridge.api.tokens import TokensOff
from lantern_bridge.game_requests import OPEN, gather
from lantern_bridge.problems import ProblemsOff, Seen

if TYPE_CHECKING:
    from lantern.server.pairing import Pending

    from lantern_bridge.runtime import Runtime

log = logging.getLogger("lantern_bridge.problems")


def now(runtime: Runtime, pairings: Sequence[Pending], restart: bool) -> tuple[list[Seen], set[str]]:
    """The problems, and the keys of what cannot be told yet: a source nobody read since the bridge started is
    neither well nor unwell, so what was known of it stands."""
    found: list[Seen] = []
    unsure: set[str] = set()
    for check, item in attention.checks(runtime):
        if check.code == "unread":
            source = check.name.partition(":")[2]
            unsure |= {f"source:{source}", f"scan:{source}"}
            continue
        page = item.href.partition("#")[0] or "/admin/sources"
        found.append(
            Seen(check.name, item.level, item.text, page, str(item.fields.get("name", "")), private=item.private)
        )
    if restart:
        found.append(Seen("restart", WAIT, "The settings file changed but was not applied", "/admin/config"))
    updates = runtime.updates
    if updates is not None and updates.available:
        text = "Version {name} of the bridge is out"
        found.append(Seen("update", INFO, text, "/admin", (updates.latest or "").removeprefix("v")))
    stuck, failing = hooks.troubled(runtime)
    waiting = (
        ("pairings", INFO, "Consoles ask to connect", "/admin/pairings", len(pairings)),
        ("requests", INFO, "Game requests wait for an answer", "/admin/requests", requests(runtime)),
        ("messages", INFO, "Messages wait for an answer", "/admin/messages", _messages(runtime)),
        ("missed", WAIT, "Messages did not leave at their time", "/admin/messages/outbox", _missed(runtime)),
        ("webhooks", WAIT, "Webhooks wait for a decision", hooks.PATH, len(stuck)),
        ("webhooks-failing", WAIT, "Webhooks are failing", hooks.PATH, len(failing)),
        ("tokens", WAIT, "API tokens end soon", "/admin/config/api", _tokens(runtime)),
        ("mailboxes", WAIT, "Addresses refuse the e-mails of the bridge", "/admin/config/mail", _mailboxes(runtime)),
        (
            "contradicted",
            WAIT,
            "Files say they are another game than the one chosen by hand",
            "/admin/library/ignored",
            sum(1 for one in runtime.associations.all() if one.against),
        ),
    )
    found += [Seen(key, level, text, page, count=n, private=True) for key, level, text, page, n in waiting if n]
    return found, unsure


def requests(runtime: Runtime) -> int:
    """The games asked for, however many people ask for one."""
    store = runtime.asks
    waiting = [r for r in store.requests() if r.status == OPEN] if store is not None else []
    return len(gather(waiting, runtime.shares.accounts()))


def _messages(runtime: Runtime) -> int:
    return sum(1 for c in runtime.messages.conversations() if c.waiting) if runtime.messages is not None else 0


def _missed(runtime: Runtime) -> int:
    return len(runtime.messages.outbox.missed()) if runtime.messages is not None else 0


def _tokens(runtime: Runtime) -> int:
    try:
        return len(runtime.tokens.ending(SOON)) if runtime.tokens is not None else 0
    except (TokensOff, sqlite3.Error):
        return 0


def _mailboxes(runtime: Runtime) -> int:
    mail = runtime.mail
    return len(mail.store.stopped()) if mail is not None and runtime.config.mail.enabled and mail.store.usable else 0


def watcher(
    runtime: Runtime, pairings: Callable[[], Sequence[Pending]], restart: Callable[[], bool]
) -> Callable[[], None]:
    """What each pass does (`runtime.tidy`). One that fails stops nothing: the next one looks again."""

    def look() -> None:
        try:
            runtime.problems.look(*now(runtime, pairings(), restart()))
        except ProblemsOff:
            pass  # said once, when the file was opened
        except Exception:
            log.exception("what needs attention could not be followed")

    return look
