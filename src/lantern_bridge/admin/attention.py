# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What needs the administrator's attention, most urgent first, each with the way to deal with it.

The home page shows this list above everything else. Each item is a text (English, translated by the page), the
level it deserves, where to go, and, when one gesture settles it, the action behind a button. What only informs is not
here: it is a line of the state of the bridge (``home.py``).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from lantern.server.accounts import parse_time, utc

from lantern_bridge import health, hook_health, plain_http
from lantern_bridge.admin import hooks, netguard, words
from lantern_bridge.admin.mirrors import place
from lantern_bridge.admin.outgoing import headline
from lantern_bridge.admin.tokens import SOON
from lantern_bridge.api.tokens import TokensOff
from lantern_bridge.config import ShopSource
from lantern_bridge.copies import when
from lantern_bridge.game_requests import OPEN, gather
from lantern_bridge.mirrors import SILENCE, UNREACHED, WRONG
from lantern_bridge.nearby import proxies_of

if TYPE_CHECKING:
    from lantern.server.pairing import Pending

    from lantern_bridge.runtime import Runtime

BAD, WAIT, INFO, OK = "bad", "wait", "info", "ok"
_ORDER = {BAD: 0, WAIT: 1, INFO: 2}


#: How many people, or consoles, have a line of their own; one more line says how many others wait.
EACH = 3
#: How long a game somebody asked for stays on the home page.
RECENT = timedelta(days=14)
HREF = "/admin/requests"


@dataclass(frozen=True, slots=True)
class Item:
    level: str  # bad (failing), wait (worth a look), info (somebody waits, or something to know)
    text: str  # English, translated by the page
    fields: Mapping[str, object] = field(default_factory=dict)  # what fills the {places} of `text` and `note`
    note: str = ""  # English: the second line
    detail: str = ""  # a name or the words of an error or of a person, shown as they are
    at: float | None = None  # since when, or when
    href: str = ""  # where to deal with it
    link: str = ""  # the words of the button (English)
    scan: str = ""  # a source to read again: the page shows a button when set
    news: str = ""  # what an update brought: the page shows a button that settles it
    icon: str = ""  # a name of _icons.html; the level has its own
    private: bool = False  # it names a person or a console: only for who may open `href`
    key: str = ""  # the check it comes from, by which `problems.py` knows since when it is so


def _since(stamp: str) -> float | None:
    moment = parse_time(stamp)
    return moment.timestamp() if moment is not None else None


def _backup(runtime: Runtime, level: str, detail: str) -> Item:
    schedule, href = runtime.backups, "/admin/config/backup"
    sender = runtime.archiver.sender
    if sender is not None and sender.error and (schedule is None or not schedule.error):
        return Item(level, "The copy did not leave this machine", href=href, link="Settings")
    if schedule is not None and schedule.error:
        return Item(level, "The scheduled backup failed", detail=schedule.error, href=href, link="Settings")
    last = schedule.last() if schedule is not None else None
    if schedule is not None and last is None:
        return Item(level, "The scheduled backup has not run yet", href=href, link="Settings")
    if last is not None:
        return Item(level, "The last backup is old", at=last, href=href, link="Settings")
    return Item(level, "The scheduled backup needs a look", detail=detail, href=href, link="Settings")


def _twin(runtime: Runtime, level: str, detail: str) -> Item:
    """Another bridge lives with this identity: which one is to be stopped, as far as anybody can say."""
    twin = runtime.twins.twin if runtime.twins is not None else None
    mine = runtime.archiver.record.restorations
    note = "Stop one of them: both answer the consoles, each with its own accounts and messages."
    if twin is not None and twin.restored < mine:
        note = "It is the one from before the restoration: stop it."
    elif twin is not None and twin.restored > mine:
        note = "It was restored after this one: this one is probably the old one, to be stopped."
    text = "Another bridge runs with the identity of this one"
    return Item(level, text, note=note, detail=twin.address if twin is not None else detail)


def _restored(runtime: Runtime) -> list[Item]:
    """After a restoration without newer accesses, somebody has to look at who may come in, once."""
    done = runtime.archiver.record.get("restored")
    made = when(done, "made") if done is not None else None
    if done is None or made is None or done.get("access") is not None or done.get("seen") is True:
        return []
    text = "This bridge comes from a copy: what was taken back after it may be open again"
    note = "Look at the accounts, the consoles and the API tokens."
    return [Item(WAIT, text, note=note, at=made, href="/admin/config/backup", link="Settings")]


def _mirror(runtime: Runtime, device: str, level: str, code: str) -> Item | None:
    found = runtime.mirrors.accepted() if runtime.mirrors is not None else []
    one = next((m for m in found if m.device == device), None)
    if one is None:
        return None
    text, note, link = _ILL[code]
    return Item(level, text, {"name": one.name}, note=note, at=one.since, href=MIRRORS, link=link, private=True)


#: Why no console is sent to a mirror: what is said, what it means, and the words of the button.
MIRRORS, _MEANWHILE = "/admin/mirrors", "This bridge gives the games itself meanwhile."
_ILL = {
    SILENCE: ("The mirror {name} says nothing any more", _MEANWHILE, "Look at the mirror"),
    UNREACHED: ("The mirror {name} cannot be reached", _MEANWHILE, "Look at the mirror"),
    WRONG: ("The mirror {name} gave something else than a game it holds", "No console is sent there.", "Decide"),
}


def _refused(runtime: Runtime, level: str, why: str) -> Item:
    """What to set so that the request refused for coming in plain HTTP is answered."""
    one = next(r for r in runtime.plain.refusals if r.why == why and plain_http.is_local_network(r.peer))
    href, link = "/admin/config/access", "Settings"
    network = f"{one.peer}/{128 if ':' in one.peer else 32}"
    fields = {"ip": one.peer, "line": f'trusted_proxies = ["{network}"]'}
    if why == plain_http.PROXY:
        text = "A request was refused: a proxy that the bridge does not know forwards it"
        note = "If {ip} is your reverse proxy, add this line to the settings file: {line}"
        return Item(level, text, fields, note=note, at=one.at)
    if why == plain_http.SILENT:
        text = "A request was refused: your reverse proxy does not say whom it forwards"
        note = "Have the proxy at {ip} send X-Forwarded-For and X-Forwarded-Proto."
        return Item(level, text, fields, note=note, at=one.at)
    text = "A console was refused: it came without HTTPS"
    note = "Give it the https:// address of this server, or accept consoles without HTTPS in the settings."
    proxied = netguard.within(one.peer, netguard.parse_networks(proxies_of(runtime.config)))
    if proxied or (one.client != one.peer and netguard.within(one.peer, netguard.parse_networks(["127.0.0.0/8"]))):
        note = "If your proxy at {ip} ends the HTTPS itself, have it send X-Forwarded-Proto: https."
    return Item(level, text, fields, note=note, detail=one.client, at=one.at, href=href, link=link)


def _source(runtime: Runtime, name: str, level: str, detail: str) -> Item:
    source = next((s for s in runtime.config.sources if s.id == name), None)
    held = runtime.certificate(source) if isinstance(source, ShopSource) else None
    fields, certificates = {"name": name}, "/admin/sources#certificates"
    if held is not None and held.state == "changed":
        text = "The certificate of {name} changed: the bridge no longer reads it"
        return Item(BAD, text, fields, detail=held.short, href=certificates, link="Decide")
    if held is not None and held.state == "unknown":
        text = "The certificate of {name} is not recognised: nothing was sent to it"
        return Item(BAD, text, fields, detail=held.short, href=certificates, link="Decide")
    seen = runtime.stats.sources.get(name)
    if seen is None or seen.reachable is None:
        return Item(level, "The source {name} has not been read yet", fields, scan=name)
    if seen.error is not None and words.settled(seen.error) and not seen.reachable:
        text, note = "The server {name} does not let the bridge in", words.sentence(seen.error)
        return Item(level, text, fields, note=note, href="/admin/sources", link="Look at the source")
    if seen.degraded:
        why = detail.removeprefix("degraded: ")
        return Item(level, "The source {name} is slow or unstable", fields, detail=why, scan=name)
    return Item(level, "The source {name} does not answer", fields, detail=detail, scan=name)


def checks(runtime: Runtime) -> list[tuple[health.Check, Item]]:
    """The checks that are not right, each with what it asks for (`problems.py` reads them too)."""
    wrong = [check for check in health.run(runtime) if check.status != health.OK]
    return [(check, replace(item, key=check.name)) for check in wrong if (item := _asked(runtime, check)) is not None]


def _asked(runtime: Runtime, check: health.Check) -> Item | None:
    level = BAD if check.status == health.FAIL else WAIT
    kind, _, name = check.name.partition(":")
    detail = check.detail
    if kind == "source":
        return _source(runtime, name, level, detail)
    if kind == "mirror":
        return _mirror(runtime, name, level, check.code)
    if kind == "scan":
        seen = runtime.stats.sources.get(name)
        text = "The source {name} has not been read for a while"
        return Item(level, text, {"name": name}, at=seen.scanned if seen else None, scan=name)
    if kind == "disk":
        text = "The disk of the bridge is nearly full"
        return Item(level, text, href="/admin/config/speed", link="Settings")  # the state says how full
    if kind == "index":
        text = "The index of hashes is broken" if check.status == health.FAIL else "The index of hashes was rebuilt"
        return Item(level, text, detail=detail, href="/admin/logs", link="Logs")
    if kind == "cache":
        text = "The games of the shops are not kept: their folder cannot be written"
        if check.code == "newer":
            text = "The games of the shops are not kept: a newer version of the bridge left them here"
        return Item(level, text, href="/admin/config/cache", link="Settings")
    if kind == "inbox":
        text = "The arrival folder is left alone: nothing moves"
        return Item(level, text, detail=detail, href="/admin/config/inbox", link="Settings")
    if kind == "backup":
        return _backup(runtime, level, detail)
    if kind == "twin":
        return _twin(runtime, level, detail)
    if kind == "atlas":
        text = "Atlas data is missing or old"
        at = runtime.atlas.fetched if runtime.atlas is not None else None
        why = detail if at is None else ""
        return Item(level, text, detail=why, at=at, href="/admin/config/atlas", link="Settings")
    if kind == "homebrew":
        text = "The homebrew repositories cannot be read"
        return Item(level, text, detail=detail, href="/admin/homebrew", link="Homebrew")
    if kind == "homebrew-risks":
        text = "A serious risk is now known for a homebrew: the consoles no longer see it"
        return Item(level, text, href="/admin/homebrew", link="Homebrew")
    if kind == "homebrew-failing":
        text = "Homebrew that could not be fetched for more than a day: {name}"
        return Item(level, text, {"name": check.detail}, href="/admin/homebrew", link="Homebrew")
    if kind == "homebrew-sources":
        text = "The homebrew source {name} cannot be read: what was read before stays"
        return Item(level, text, {"name": check.code}, detail=detail, href="/admin/homebrew", link="Homebrew")
    if kind == "mqtt":
        text = "The broker does not answer, or refuses the bridge"
        return Item(level, text, detail="MQTT", href="/admin/config/integrations", link="Settings")
    if kind == "webhooks":
        return None  # `_hooks` says which
    if kind == "alerts":
        text = "The last alert did not leave"
        return Item(level, text, detail=detail, href="/admin/config/notifications", link="Settings")
    if kind == "mail":
        text = "The e-mails do not leave"
        return Item(level, text, detail=detail, href="/admin/config/mail", link="Settings")
    if kind == "https":
        return _refused(runtime, level, check.code)
    if kind == "signin":
        text = "The sign-in provider does not answer: nobody can sign in with it"
        return Item(level, text, detail=detail, href="/admin/connections", link="Connections")
    if kind.startswith("store-"):
        text = "A file of the bridge cannot be used: what it holds is off"
        return Item(level, text, detail=detail, href="/admin/logs", link="Logs")
    # a check the page does not know yet is still shown
    return Item(level, "A check needs a look", detail=f"{check.name}: {detail}".strip(": "))


ARRIVALS = "/admin/library/arrivals"


def _arrivals(runtime: Runtime) -> list[Item]:
    """What the arrival folder waits for somebody to decide."""
    held, asked = runtime.arrivals_waiting()
    found = []
    for count, text in ((held, "Arrivals set aside: {count}"), (asked, "Arrivals that wait for your click: {count}")):
        if count:
            found.append(Item(WAIT, text, {"count": count}, href=ARRIVALS, link="Look at them", private=True))
    return found


def _people(runtime: Runtime, pairings: Sequence[Pending]) -> list[Item]:
    """Who waits for the administrator, the oldest first: a console to let in, a message to answer."""
    items = [
        Item(
            INFO,
            "{device} asks to connect",
            {"device": one.device, "code": one.code},
            note="Its screen shows the code {code}",
            at=_since(one.created),
            href="/admin/pairings",
            link="Check the code",
            icon="consoles",
            private=True,
        )
        for one in pairings[:EACH]
    ]
    if len(pairings) > EACH:
        left = {"count": len(pairings) - EACH}
        text = "Other consoles that ask to connect: {count}"
        items.append(Item(INFO, text, left, href="/admin/pairings", link="Pairings", icon="consoles", private=True))
    talks = [c for c in runtime.messages.conversations() if c.waiting] if runtime.messages is not None else []
    talks.sort(key=lambda c: c.last.seq)
    items += [
        Item(
            INFO,
            "{name} wrote to you",
            {"name": one.user},
            detail=" ".join(one.last.body.split()),
            at=_since(one.last.created),
            href=f"/admin/messages/with/{one.user}",
            link="Reply",
            icon="messages",
            private=True,
        )
        for one in talks[:EACH]
    ]
    if len(talks) > EACH:
        left = {"count": len(talks) - EACH}
        text = "Other conversations that wait for an answer: {count}"
        items.append(Item(INFO, text, left, href="/admin/messages", link="Messages", icon="messages", private=True))
    return items + _wishes(runtime)


def _wishes(runtime: Runtime) -> list[Item]:
    """The games asked for lately, a line for each, the oldest first, and how many others wait on their own page."""
    since = utc(datetime.now(UTC) - RECENT)
    store = runtime.asks
    open_ones = [r for r in store.requests() if r.status == OPEN] if store is not None else []
    waiting = gather(open_ones, runtime.shares.accounts())
    wished = sorted((a for a in waiting if a.last >= since), key=lambda a: a.last)
    items = [
        Item(
            INFO,
            "{name} would like {game}" if len(one.people) == 1 else "Several people would like {game}",
            {
                "name": share.name if (share := runtime.shares.of(one.people[0])) is not None else one.people[0],
                "game": name,
            },
            detail=", ".join(one.people) if len(one.people) > 1 else "",
            at=_since(one.last),
            href=HREF + "?" + urlencode({"q": name[:100]}),
            link="Open",
            icon="requests",
            private=True,
        )
        for one in wished[:EACH]
        if (name := runtime.game_name(one.title_id) or one.name or one.title_id)
    ]
    if items and len(waiting) > len(items):
        left = {"count": len(waiting) - len(items)}
        text = "Other games people would like: {count}"
        items.append(
            Item(INFO, text, left, href="/admin/requests", link="Game requests", icon="requests", private=True)
        )
    return items


def _missed(runtime: Runtime) -> list[Item]:
    """The messages planned for a time at which they could not leave: somebody has to say what becomes of them."""
    missed = runtime.messages.outbox.missed() if runtime.messages is not None else []
    items = [
        Item(
            WAIT,
            "A message did not leave at its time",
            note=one.missed if "{" not in one.missed else "",
            detail=headline(one.fields),
            at=one.leaves,
            href=f"/admin/messages/outbox/{one.id}",
            link="Decide",
            icon="messages",
            private=True,
        )
        for one in missed[:EACH]
    ]
    if len(missed) > EACH:
        left = {"count": len(missed) - EACH}
        text = "Other messages that did not leave: {count}"
        items.append(
            Item(WAIT, text, left, href="/admin/messages/outbox", link="To send", icon="messages", private=True)
        )
    return items


#: Those that wait for a decision; the others may still come back by themselves.
_HOOKS = {
    hook_health.OFF: "The webhook {name} was turned off",
    hook_health.BLOCKED: "The webhook {name} cannot be called",
}


def _mirrors(runtime: Runtime) -> list[Item]:
    """The machines that ask to give games in the place of this bridge, or whose address changed."""
    waiting = runtime.mirrors.waiting() if runtime.mirrors is not None else []
    return [
        Item(
            WAIT,
            "{name} has a new address" if one.moved else "{name} asks to be a mirror",
            {"name": one.name},
            detail=place(one.moved or one.url),
            href="/admin/mirrors",
            link="Decide",
            private=True,
        )
        for one in waiting[:EACH]
    ]


def standby_items(runtime: Runtime) -> list[Item]:
    """The bridges that ask to leave their copies here, those that went silent, the copies of this one that do not
    leave, and what is to be sorted out after it came back."""
    found: list[Item] = []
    page = partial(Item, WAIT, href="/admin/standby", private=True)
    if runtime.deposits is not None:
        for one in runtime.deposits.waiting()[:EACH]:
            text = "{name} asks to leave its copies here"
            found.append(page(text, {"name": one.name}, link="Decide"))
        for one in runtime.deposits.silent()[:EACH]:
            run = runtime.standins.get(one.device) if runtime.standins is not None else None
            if run is None or run.state != "on":
                text, note = "{name} is silent", "If its machine is gone, you can start it here from its last copy."
                found.append(page(text, {"name": one.name}, note=note, at=one.at, link="Look at it"))
    if runtime.standby is not None and runtime.standby.closed is None:
        for target in runtime.standby.places.values():
            if target.error or target.state == "refused":
                text = "The copies of this bridge do not leave for {name}"
                found.append(page(text, {"name": target.name or target.source}, link="Look at it"))
        if strays := len(runtime.standby.strays):
            text = "Made here before another machine took over, to take back or to leave: {count}"
            found.append(page(text, {"count": strays}, link="Decide"))
    return found


def bridge_items(runtime: Runtime) -> list[Item]:
    """The accounts copied between two bridges: what waits for somebody, on either side."""
    found: list[Item] = []
    page = partial(Item, WAIT, href="/admin/bridges", private=True)
    if (kept := runtime.copied) is not None:
        for one in kept.waiting()[:EACH]:
            found.append(page("{name} asks to copy its accounts here", {"name": one.name}, link="Decide"))
        if (main := kept.main) is not None:
            if kept.silent:
                note = "Its consoles that know this bridge go on here."
                found.append(page("{name} is silent", {"name": main.name}, note=note, at=main.at, link="Look at it"))
            if main.clashes:
                text = "Accounts of the main bridge that have the name of one here: {count}"
                found.append(page(text, {"count": len(main.clashes)}, link="Decide"))
    for there in list(runtime.companions.places.values()) if runtime.companions is not None else []:
        at = partial(page, href=f"/admin/bridges/from/{there.source.id}", link="Look at it")
        named = {"name": there.name or there.source.id}
        if there.error or there.state in ("refused", "itself", "superseded"):
            found.append(at("The accounts of this bridge are not copied to {name}", named))
        elif there.unnamed and there.state == "on":
            found.append(at("The consoles cannot be told of {name}", named))
    return found


def _hooks(runtime: Runtime) -> list[Item]:
    """The webhooks that somebody is to look at."""
    items: list[Item] = []
    for found in hooks.troubled(runtime):
        for one, how in found:
            said = hooks.standing(one, how)
            text = _HOOKS.get(how.state, "The webhook {name} is failing")
            link = "Decide" if how.state in _HOOKS else "See what was sent"
            fields = {"name": one.name, "code": said.code} if said.code else {"name": one.name}
            items.append(
                Item(
                    WAIT,
                    text,
                    fields,
                    note=said.text,
                    at=how.since,
                    href=f"{hooks.PATH}/{one.id}",
                    link=link,
                    key=f"webhooks:{one.id}",
                )
            )
    return items


def _tokens(runtime: Runtime) -> list[Item]:
    """The tokens of the bridge that end soon: whatever uses one stops that day, without a word."""
    try:
        ending = runtime.tokens.ending(SOON) if runtime.tokens is not None else []
    except (TokensOff, sqlite3.Error):
        return []  # its page says that the file cannot be used
    href = "/admin/config/api?kind=ending#tokens"
    items = [
        Item(
            WAIT,
            "The API token {name} ends soon",
            {"name": one.name},
            note="What uses it stops then: make another one.",
            at=float(one.expires or 0),
            href=href,
            link="See the tokens",
            icon="code",
            private=True,
        )
        for one in ending[:EACH]
    ]
    if len(ending) > EACH:
        left = {"count": len(ending) - EACH}
        text = "Other API tokens that end soon: {count}"
        items.append(Item(WAIT, text, left, href=href, link="See the tokens", icon="code", private=True))
    return items


def _unread(runtime: Runtime) -> list[Item]:
    """The storages whose files wait for somebody to say they may be read."""
    items = []
    for name in sorted(runtime.held):
        if runtime.waiting_files(name)[0]:
            text = "The source {name} waits for you before its files are read"
            fields, where = {"name": name}, f"/admin/sources#source-{name}"
            items.append(Item(WAIT, text, fields, href=where, link="Look at the source"))
    return items


def collect(runtime: Runtime, pairings: Sequence[Pending], restart: bool, paired: int | None = None) -> list[Item]:
    items: list[Item] = []
    if runtime.games_on and not runtime.config.sources:
        text = "No source configured yet."
        items.append(Item(WAIT, text, href="/admin/start", link="Start the setup", icon="sources"))
    elif paired == 0 and not runtime.config.public and not pairings:
        text = "No device is paired yet"
        items.append(Item(INFO, text, href="/admin/start", link="Setup guide", icon="consoles"))
    items += [item for _, item in checks(runtime)]
    items += _restored(runtime)
    items += _unread(runtime)
    items += _missed(runtime)
    items += _mirrors(runtime)
    items += _arrivals(runtime)
    items += standby_items(runtime)
    items += bridge_items(runtime)
    items += _hooks(runtime)
    items += _tokens(runtime)
    if restart:
        text = "The settings file changed but was not applied: the bridge keeps running with the settings it has."
        items.append(Item(WAIT, text, href="/admin/config", link="Settings"))
    contradicted = sum(1 for one in runtime.associations.all() if one.against)
    if contradicted:
        text = "Files that say they are another game than the one chosen by hand: {count}"
        items.append(Item(WAIT, text, {"count": contradicted}, href="/admin/library/ignored", link="Decide"))
    items += _people(runtime, pairings)
    for one in runtime.news.waiting(runtime.config):
        items.append(Item(INFO, one.text, href=one.href, link=one.link, news=one.id, icon="new"))
    return sorted(items, key=lambda item: _ORDER[item.level])


#: What the guide says of the first reading: a sentence (English, translated by the page) and the icon beside it.
READING: dict[str, tuple[str, str]] = {
    "held": ("The bridge could not start reading: the source is saved, but not in use.", BAD),
    "down": ("The bridge cannot read this source.", BAD),
    "waiting": ("The bridge is opening the source…", INFO),
    "reading": ("The bridge is reading your files. Your games appear as they are read.", INFO),
    "empty": ("There is no game file in this source.", WAIT),
    "unknown": ("The bridge found files, but could not tell which games they are.", WAIT),
    "ok": ("", OK),
}


#: The steps of the guide, in their order. Those of the games are left out of a bridge without them.
CHOOSE, SOURCE, READ, ADDRESS, CONSOLE, BACKUP = 1, 2, 3, 4, 5, 6


@dataclass(frozen=True, slots=True)
class Guide:
    """Where a new bridge stands, from nothing to a console that uses it and a copy of its settings."""

    step: int  # one of `CHOOSE` … `BACKUP`, 0 when all is done
    reading: str  # a key of `READING`
    trouble: str = ""  # the words of an error, shown as they are
    games: bool = True  # whether the bridge has games: without them it has no source to choose nor read

    @property
    def steps(self) -> tuple[int, ...]:
        """The steps this bridge goes through: the number a person reads is the place here."""
        return (CHOOSE, SOURCE, READ, ADDRESS, CONSOLE, BACKUP) if self.games else (CHOOSE, ADDRESS, CONSOLE, BACKUP)


def guide(
    state: Mapping[str, Any],
    paired: int,
    *,
    saved: bool,
    held: bool,
    public: bool,
    ignored: int,
    https: bool,
    backed: bool,
    chosen: bool = True,
    games: bool = True,
) -> Guide:
    """`saved`: the settings file has a source; `held`: it is not in use. The first game is enough to go on: a large
    library is read for hours, and a console can be connected in the meantime. `https`: the page was opened at an
    address a console takes; a console already paired (or a public bridge) says the same, and a bridge in service is
    not asked again. `backed`: a scheduled backup is on and has written one. `chosen`: what the bridge is for was
    said, or need not be: a bridge that has a source or a console is not asked. `games`: the service Games is on."""
    sources = state["sources"]
    # a source that failed before it was ever read is down here, whatever patience a shop is given elsewhere
    down = [s for s in sources if s["reachable"] is False or (s["error"] and s["scanned"] is None)]
    if held:
        reading = "held"
    elif state["titles"]:
        reading = "ok"
    elif state["pending"]:
        reading = "reading"
    elif down:
        reading = "down"
    elif any(s["reachable"] is None or s["scanned"] is None for s in sources):
        reading = "waiting"
    else:
        reading = "unknown" if ignored or state["total"] else "empty"
    trouble = next((str(s["error"]) for s in down if s["error"]), "") if reading == "down" else ""
    connected = bool(paired) or public
    if not chosen:
        step = CHOOSE
    elif games and not saved:
        step = SOURCE
    elif games and reading != "ok":
        step = READ
    elif not connected:
        step = CONSOLE if https else ADDRESS
    else:
        step = 0 if backed else BACKUP
    return Guide(step, reading, trouble, games)
