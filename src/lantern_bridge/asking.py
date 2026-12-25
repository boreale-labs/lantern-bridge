# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A game somebody here would like, asked of a friend's bridge; and what a bridge that reads this one asks of it.

A person of this bridge asks for a game as usual. An operator may pass it on to a friend's bridge, one game at a time:
nothing leaves by itself. Over there it is a request of this bridge, with its name, and never says who wants the game
nor how many they are.

``POST /api/link/v1/ask`` carries **all** the games this bridge waits for, each time it reads the other one: what was
lost on the way is said again, and a game that is not in the list any more is not asked any more. The answer says what
became of each: `open`, `done` (it is shared now) or `declined`, with a word. A game the friend has without sharing it
stays `open`, as one it does not have: only its operator reads that it is there.

What was asked is kept in ``shares.json`` (`shares.Asked`); what is asked of this bridge is a request like the others
(`game_requests`), of the account the other one has here, and goes with it.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from lantern._base import JSONObject, JSONValue
from lantern.server.accounts import parse_time, utc
from lantern.server.title_requests import StoredRequest, new_request_id

from lantern_bridge.game_requests import DECLINED, DONE, OPEN, REASON_BYTES
from lantern_bridge.shares import MOST_ASKED
from lantern_bridge.sources.lantern import PLATFORM, LanternShop, NotThere, clean_name
from lantern_bridge.sources.tinfoil import UpstreamError

if TYPE_CHECKING:
    from lantern_bridge.runtime import Runtime

log = logging.getLogger("lantern_bridge.asking")

SCHEMA = 1
_TITLE = re.compile(r"[0-9A-F]{16}")


def _schema(document: object) -> bool:
    schema = document.get("schema") if isinstance(document, dict) else None
    return isinstance(schema, int) and not isinstance(schema, bool) and 1 <= schema <= SCHEMA


# -- what this bridge asks ---------------------------------------------------------------------------------------


def wanted(runtime: Runtime) -> set[str]:
    """The games the people here wait for. What another bridge asks of this one is not passed on."""
    store = runtime.asks
    return {
        r.title_id.upper()
        for r in (store.requests() if store is not None else ())
        if r.status == OPEN and r.platform == PLATFORM and runtime.shares.of(r.user) is None
    }


def talk(runtime: Runtime, source: str, shop: LanternShop) -> None:
    """Tells a friend's bridge what is asked of it, and notes what it answers. Never raises: its games were read, and
    this is said again the next time."""
    shares = runtime.shares
    try:
        if runtime.asks is None or not (shares.asked(source) or shares.owed(source)):
            return
        shares.keep_asked(source, wanted(runtime))  # answered or taken back here: it is asked no more
        asked = shares.asked(source)
        if not asked and not shares.owed(source):
            return
        now = time.time()
        games: list[JSONValue] = [
            {"title_id": a.title_id, "name": clean_name(a.name), "age": max(0, round(now - a.at))}
            for a in asked.values()
        ]
        told = _read(shop.ask({"schema": SCHEMA, "games": games}))
        before = shares.asked(source)
        shares.answered(source, set(asked), told)
        for title_id, (status, _) in told.items():
            if status != OPEN and title_id in before and before[title_id].status != status:
                runtime.history.event("bridge_answered", "", f"{source}: {status}")
                runtime.pulse.bump()
    except NotThere:
        log.info("source %s: this bridge cannot be asked for games", source)
    except (UpstreamError, OSError) as error:
        log.warning("source %s: the games asked of it could not be said: %s", source, error)
    except Exception:
        log.exception("source %s: asking for games failed", source)


def _read(document: Any) -> dict[str, tuple[str, str]]:
    """What the other bridge says of each game: its status and a word."""
    rows = document.get("games") if _schema(document) else None
    found: dict[str, tuple[str, str]] = {}
    for row in rows[:MOST_ASKED] if isinstance(rows, list) else ():
        if not isinstance(row, dict):
            continue
        title_id, status, word = row.get("title_id"), row.get("status"), row.get("reason")
        if isinstance(title_id, str) and status in (OPEN, DONE, DECLINED):
            word = " ".join(word.split()) if isinstance(word, str) and status == DECLINED else ""
            found[title_id] = status, word if word.isprintable() and len(word.encode()) <= REASON_BYTES else ""
    return found


# -- what is asked of it -----------------------------------------------------------------------------------------


def take(
    runtime: Runtime,
    account: str,
    document: Any,
    hidden: Callable[[str, str], bool],
    answer: Callable[[str, str], object],
) -> JSONObject | None:
    """Brings the requests of a linked bridge to what it says it waits for; what became of each. None: this is not what
    a bridge says. `answer(id, "done")` closes the request of a game it sees now."""
    store, rows = runtime.asks, document.get("games") if _schema(document) else None
    if store is None or not isinstance(rows, list):
        return None
    now, asked = time.time(), dict[str, tuple[str, float]]()
    for row in rows[:MOST_ASKED]:
        title_id = row.get("title_id") if isinstance(row, dict) else None
        if not isinstance(title_id, str) or not _TITLE.fullmatch(title_id):
            continue
        name, age = row.get("name"), row.get("age")
        since = now - age if isinstance(age, int) and not isinstance(age, bool) and 0 <= age < now else now
        asked[title_id] = clean_name(name[:500]) if isinstance(name, str) else "", since
    kept: dict[str, StoredRequest] = {}
    for one in store.requests(account):  # the last one said of a game counts
        if one.status == OPEN and one.title_id not in asked:
            store.remove(account, one.id)
        else:
            kept[one.title_id] = one
    games: list[JSONObject] = []
    for title_id, (name, since) in asked.items():
        shown = bool(runtime.projection.of_title.get(title_id)) and not hidden(PLATFORM, title_id)
        found = kept.get(title_id)
        status, word = (found.status, found.reason) if found is not None else (OPEN, None)
        if shown:
            if found is not None and status == OPEN:
                answer(found.id, DONE)
            status = DONE
        elif found is None or (status == DONE and _over(found, since)):  # it was shared once, and is asked for again
            store.add(StoredRequest(new_request_id(), account, PLATFORM, title_id, OPEN, utc(), name=name or None))
            status = OPEN
        said: JSONObject = {"title_id": title_id, "status": status}
        if status == DECLINED and word:
            said["reason"] = word
        games.append(said)
    return {"schema": SCHEMA, "games": [*games]}


def _over(request: StoredRequest, since: float) -> bool:
    """Whether a request was closed before the other bridge asked: it asks again. By the clock of this machine alone."""
    closed = parse_time(request.updated or request.created)
    return closed is None or closed.timestamp() < since
