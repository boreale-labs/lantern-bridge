# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Is the bridge in good shape: the sources answer, the scans are recent, there is room on the disk.

Each check is `ok`, `warn` (worth a look, the bridge still serves) or `fail` (it cannot do its job). The
whole is the worst of them. `/healthz` gives only the whole (a load balancer or a container needs no more);
the overview page lists the checks.
"""

from __future__ import annotations

import shutil
import sqlite3
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from lantern_bridge import hook_health, plain_http
from lantern_bridge.config import ShopSource
from lantern_bridge.connections import NTFY, SIGNIN
from lantern_bridge.game_cache import WRONG
from lantern_bridge.mail.ways import WHY as MAIL_WHY
from lantern_bridge.mirrors import WHY as MIRROR_WHY
from lantern_bridge.sources.lantern import SAID, WAITS

if TYPE_CHECKING:
    from lantern_bridge.backup import Scheduled
    from lantern_bridge.runtime import Runtime

OK, WARN, FAIL = "ok", "warn", "fail"
_ORDER = {OK: 0, WARN: 1, FAIL: 2}
LOW_DISK = 500 << 20  # below this, a warning (the default: the settings say `low_disk_mb`)
EMPTY_DISK = 20 << 20  # below this, the index cannot be written any more
STALE_SCAN = 1800.0  # seconds without a read of a source (a shop is read every 5 minutes)
OLD_ATLAS = 21 * 86400.0


@dataclass(frozen=True, slots=True)
class Check:
    #: "source:<id>", "scan:<id>", "disk", "index", "atlas", "cache", "backup", "twin", "mirror:<device>", "homebrew",
    #: "mqtt", "alerts", "webhooks", "mail", "signin", "store-<key>"
    name: str
    status: str
    detail: str = ""  # for the pages: it may quote a path, or what a shop answered
    code: str = ""  # why it is not ok, in a word that says nothing of either (the API); empty when it is


def run(runtime: Runtime, now: float | None = None) -> list[Check]:
    now = time.time() if now is None else now
    checks: list[Check] = []
    for source in runtime.config.sources if runtime.games_on else ():
        seen = runtime.stats.sources.get(source.id)
        if source.id in runtime.friends and seen is not None and seen.error is not None and seen.error not in SAID:
            # A friend's bridge may be off at night, and nobody here can do anything about it: only its page says so
            checks.append(Check(f"source:{source.id}", OK))
        elif seen is not None and seen.degraded:
            why = seen.error or (f"read took {seen.latency:.0f} s" if seen.latency is not None else "slow")
            checks.append(Check(f"source:{source.id}", WARN, f"degraded: {why}", "failing" if seen.error else "slow"))
        elif seen is None or seen.reachable is None:
            checks.append(Check(f"source:{source.id}", WARN, "not read yet", "unread"))
        elif not seen.reachable:
            found = runtime.certificate(source) if isinstance(source, ShopSource) else None
            code = "certificate" if found is not None and found.blocked else "unreachable"
            if seen.error in SAID:  # a Lantern server that does not let the bridge in, or that nobody connected yet
                code = "access"
            state = WARN if seen.error in WAITS else FAIL
            checks.append(Check(f"source:{source.id}", state, seen.error or "unreachable", code))
        else:
            checks.append(Check(f"source:{source.id}", OK))
            if seen.scanned is not None and now - seen.scanned > STALE_SCAN:
                late = f"last read {int((now - seen.scanned) // 60)} min ago"
                checks.append(Check(f"scan:{source.id}", WARN, late, "stale"))
    try:
        runtime.index.counts()
        if runtime.index_problems:
            why = f"{runtime.index_problems[0]}; restart the bridge to rebuild it"
            checks.append(Check("index", FAIL, why, "damaged"))
        elif runtime.index_aside is not None:
            why = f"rebuilt after a damage, the old file is {runtime.index_aside.name}"
            checks.append(Check("index", WARN, why, "rebuilt"))
        else:
            checks.append(Check("index", OK))
    except sqlite3.Error as error:  # a broken database is the one thing to say loudly
        checks.append(Check("index", FAIL, str(error), "unreadable"))
    try:
        free = shutil.disk_usage(runtime.state_dir).free
        status = FAIL if free < EMPTY_DISK else WARN if free < runtime.config.low_disk_mb << 20 else OK
        code = {FAIL: "full", WARN: "low"}.get(status, "")
        checks.append(Check("disk", status, f"{free >> 20} MB free", code))
    except OSError as error:
        checks.append(Check("disk", WARN, str(error), "unreadable"))
    atlas = runtime.atlas
    if atlas is not None:
        if atlas.error and atlas.fetched is None:
            checks.append(Check("atlas", WARN, atlas.error, "failing"))
        elif atlas.fetched is not None and now - atlas.fetched > OLD_ATLAS:
            why = f"the copy is {int((now - atlas.fetched) // 86400)} days old"
            checks.append(Check("atlas", WARN, why, "stale"))
        else:
            checks.append(Check("atlas", OK))
    if runtime.cache is not None and runtime.far:
        kept = runtime.cache.standing()
        if kept.on:  # without it the games are read at the shops each time: slower, never broken
            wrong = kept.trouble if kept.trouble in WRONG else ""
            why = {"newer": "a newer bridge wrote its state", "unwritable": "it cannot be written"}.get(wrong, "")
            checks.append(Check("cache", WARN if wrong else OK, why, wrong))
    if runtime.inbox is not None and runtime.inbox.problem:
        checks.append(Check("inbox", WARN, runtime.inbox.problem))
    schedule, sender = runtime.backups, runtime.archiver.sender
    backed = _backup_check(schedule, now) if schedule is not None else None
    if sender is not None and sender.error and (backed is None or backed.status == OK):
        backed = Check("backup", WARN, f"the copy did not leave this machine: {sender.error}", "away")
    if backed is not None:
        checks.append(backed)
    twin = runtime.twins.twin if runtime.twins is not None else None
    if twin is not None:
        checks.append(Check("twin", WARN, f"another bridge has the identity of this one, at {twin.address}", "twin"))
    for mirror in runtime.mirrors.accepted() if runtime.mirrors is not None else ():
        if mirror.state == "on":  # the bridge gives everything itself without one: worth a look, never a failure
            ill = mirror.ill
            checks.append(Check(f"mirror:{mirror.device}", WARN if ill else OK, MIRROR_WHY.get(ill, ""), ill))
    if (plain := _plain_http(runtime, now)) is not None:
        checks.append(plain)
    return checks + _links(runtime)


def _links(runtime: Runtime) -> list[Check]:
    """What the bridge does beside serving the games: a trouble here is worth a look and never fails the whole."""
    checks: list[Check] = []
    if runtime.releases is not None:
        rows = [row for row in runtime.releases.status() if row["checked"]]
        if rows and all(row["error"] for row in rows):  # one alone is that repository's, said on its page
            checks.append(Check("homebrew", WARN, str(rows[0]["error"])))
        else:
            checks.append(Check("homebrew", OK))
    if (sources := runtime.homebrew_sources) is not None:
        followed = runtime.releases.status() if runtime.releases is not None else []
        held, failing = len(sources.held()) + sum(bool(row.get("held")) for row in followed), sources.failing()
        if held:
            checks.append(Check("homebrew-risks", WARN, str(held), "held"))
        lasting = sources.lasting() + sum(bool(row.get("lasting")) for row in followed)
        if lasting:
            checks.append(Check("homebrew-failing", WARN, str(lasting), "lasting"))
        if failing:  # what it offered is still served; a source nobody uses is not worth a look
            checks.append(Check("homebrew-sources", WARN, failing[0][1], failing[0][0].name))
    if runtime.publisher is not None and runtime.publisher.connected is not None:  # None: no answer yet
        up = runtime.publisher.connected
        checks.append(Check("mqtt", OK if up else WARN, "" if up else "the broker does not answer"))
    if runtime.notifier is not None:
        why = runtime.connections.error(NTFY)
        checks.append(Check("alerts", WARN if why else OK, why or ""))
    if runtime.webhooks is not None:
        store = runtime.webhooks.store
        hooks = [hook_health.look(store, one) for one in store.destinations()]
        wrong = [how for how in hooks if how.trouble]  # its page and the home page say which, and why
        if wrong or any(how.state != hook_health.PAUSED for how in hooks):
            checks.append(Check("webhooks", WARN if wrong else OK, str(len(wrong)) if wrong else ""))
    if runtime.mail is not None and runtime.config.mail.enabled:
        mail = runtime.mail
        why = MAIL_WHY[mail.trouble] if mail.trouble else "" if mail.store.usable else "mail.sqlite3 cannot be used"
        checks.append(Check("mail", WARN if why else OK, why))
    if (link := runtime.connections.of(SIGNIN)) is not None and (link.at is not None or link.error):  # asked already
        checks.append(Check("signin", WARN if link.error else OK, link.error or ""))
    checks += [Check(f"store-{key}", WARN, file) for key, file in runtime.unusable.items()]
    return checks


def _backup_check(schedule: Scheduled, now: float) -> Check:
    if schedule.error:
        return Check("backup", WARN, f"the last one failed: {schedule.error}", "failing")
    last = schedule.last()
    if last is None:
        return Check("backup", WARN, "none made yet", "none")
    # Late when two intervals have passed (a weekly one is allowed two weeks).
    allowed = (14 if schedule.plan.every == "weekly" else 2) * 86400.0
    if now - last > allowed:
        return Check("backup", WARN, f"the last one is {int((now - last) // 86400)} days old", "stale")
    return Check("backup", OK)


#: How long a refusal of a plain HTTP request is told, in seconds.
REFUSED_FOR = 86400


def _plain_http(runtime: Runtime, now: float) -> Check | None:
    """A request refused for coming in plain HTTP, from the local network; or that plain HTTP is answered there."""
    for one in runtime.plain.refusals:
        # an address from outside says nothing about the settings of this house
        if one.why != plain_http.FAR and now - one.at < REFUSED_FOR and plain_http.is_local_network(one.peer):
            return Check("https", WARN, f"a plain HTTP request from {one.peer} was refused", one.why)
    if runtime.config.plain_http:
        return Check("https", OK, "consoles are answered without HTTPS on the local network", "plain")
    return None


def overall(checks: list[Check]) -> str:
    return max((c.status for c in checks), key=lambda s: _ORDER[s], default=OK)
