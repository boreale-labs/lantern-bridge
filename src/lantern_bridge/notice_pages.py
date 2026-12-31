# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The page of the notifications: what was told, on which devices, and the choice of what to be told and where. The
same one for the holder of an account (`/account/notifications`) and for an operator (`/admin/notifications`), who
each see only their own: every device and line is looked up through the person of the session.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import Response
from lantern.server.pairing import Limiter

from lantern_bridge import wish_releases
from lantern_bridge.admin.i18n import counter
from lantern_bridge.alerts import Alerts
from lantern_bridge.follows import named
from lantern_bridge.inbox import REASONS
from lantern_bridge.mail.store import Mailbox
from lantern_bridge.notices import (
    APP,
    CONSOLE,
    DIGEST,
    MAIL,
    SEVERAL,
    Digest,
    Line,
    Notices,
    Quiet,
    Reader,
    iso,
    subject,
    told_text,
    words,
)
from lantern_bridge.push import MAX_NAME, Push

log = logging.getLogger("lantern_bridge.notices")

#: What the page says once something is done (a fixed word in the address, never a text).
DONE = {
    "address_on": "Your address is confirmed. What is urgent comes at once, the rest in a summary each day: choose "
    "below.",
    "notices_saved": "Your choices are saved.",
    "notices_cleared": "The list is empty.",
    "device_renamed": "Device renamed.",
    "device_removed": "This device takes no notification any more.",
    "test_sent": "Test sent: it shows on the device in a few seconds.",
    "device_on": "Notifications are on for this device.",
}
_TRIALS = {
    "gone": "This device no longer takes notifications: it was removed. Turn them on again from it.",
    "busy": "The push service of this browser does not answer: try again in a few minutes.",
    "failed": "The push service of this browser refused the test.",
}
_TIME = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")
_NAMED = 8  # games named on one line of the list
#: What quiet hours start as, for whoever turns them on.
_NIGHT = Quiet(22 * 60, 8 * 60)


@dataclass(frozen=True, slots=True)
class Person:
    """Who is there, and the form they sent."""

    who: Reader
    fields: Mapping[str, str]
    signed: Any  # what the pages of this side call their session


@dataclass(frozen=True, slots=True)
class Side:
    """What differs between the two sides."""

    base: str  # "/account" or "/admin"
    notices: Notices
    push: Push
    #: Who is there, or the answer to give instead.
    person: Callable[[Request], Awaitable[Person | Response]]
    page: Callable[..., Response]  # (request, template, signed, status, **what the page shows)
    redirect: Callable[[Request, str], Response]
    lang: Callable[[Request], str]
    tr: Callable[[Request], Callable[..., str]]
    secure: Callable[[Request], bool]
    game: Callable[[Any, str], str | None]  # the name of a game this person may see
    headers: Mapping[str, str]
    #: And of a wished game that came out, which the library may not have; no operator is told of one.
    wished: Callable[[Any, str, str], str | None] = lambda _signed, _title, _name: None
    address: Callable[[Any], Mailbox | None] = lambda _signed: None  # where their e-mail goes, once confirmed
    mail_page: str = "/account/security#mail"  # where that address is given
    alerts: Alerts | None = None  # what goes wrong on the bridge, in words
    #: Whether their page asks if the releases of their wishes may go to the webhooks of the server.
    offers_home: Callable[[Reader], bool] = lambda _who: False


def _clock(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _minutes(text: str) -> int | None:
    found = _TIME.fullmatch(text)
    return int(found[1]) * 60 + int(found[2]) if found else None


def quiet_of(fields: Mapping[str, str]) -> Quiet | str:
    """The quiet hours of a form, or what is wrong with them. Off, they still hold the zone, which the summary uses."""
    start, end, name = _minutes(fields.get("start", "")), _minutes(fields.get("end", "")), fields.get("zone", "UTC")
    if "quiet" in fields and (start is None or end is None or start == end):
        return "Give two different times for the quiet hours."
    try:
        ZoneInfo(name)
    except (KeyError, OSError, ValueError):
        return "This time zone is not known. Write one like Europe/Paris."
    if "quiet" not in fields or start is None or end is None:
        return Quiet(zone=name)
    return Quiet(start, end, name, "urgent" in fields)


def digest_of(fields: Mapping[str, str]) -> Digest | str:
    """When the summary of a form leaves, or what is wrong with it."""
    usual = Digest()
    every, minute = fields.get("every", usual.every), _minutes(fields.get("at", _clock(usual.minute)))
    if every not in ("day", "week") or minute is None:
        return "Give a time for the summary."
    return Digest(every, minute)


def _wanted(fields: Mapping[str, str], key: str, channel: str) -> bool:
    if channel in (MAIL, DIGEST):  # one list for the two: at once, in the summary, or neither
        return fields.get(f"{MAIL}:{key}") == channel
    return f"{channel}:{key}" in fields


def add(router: APIRouter, side: Side) -> None:
    notices, push = side.notices, side.push
    trials = Limiter(6, 300.0)  # tests, per person

    def told(request: Request, person: Person, line: Line) -> dict[str, Any]:
        """A line of the list, with the names no locked screen shows."""
        said = words(person.who, line.subject, {**line.facts, "count": str(line.count)}, counter(side.lang(request)))
        names = named(line.facts, lambda i: side.game(person.signed, i), side.tr(request))
        names += [n for n in line.facts.get("name", "").split("\n") if n]
        why = [side.tr(request)(REASONS[code]) for code in line.facts.get("why", "").split("\n") if code in REASONS]
        out = [
            (name, day, url)
            for title_id, day, url, held in wish_releases.lines(line.facts)
            if (name := side.wished(person.signed, title_id, held))
        ]
        wrong = side.alerts.said(person.who, line.facts, side.tr(request)) if side.alerts is not None else []
        return {
            "said": said,
            "out": out[:_NAMED],
            "wrong": [(one.text, iso(one.began)) for one in wrong[:_NAMED]],
            "names": names[:_NAMED],
            "more": max(line.count, len(names)) > min(len(names), _NAMED) if names else False,
            "from": iso(float(line.facts["start"])) if said.span else None,
            "to": iso(float(line.facts["end"])) if said.span and line.facts.get("end") else None,
            "note": " · ".join(why) if why else told_text(line.facts, side.lang(request)),
            "agent": line.facts.get("agent"),
            "at": iso(line.at),
            "seen": line.seen,
        }

    def show(request: Request, person: Person, status: int = 200, error: str | None = None) -> Response:
        who, usable = person.who, notices.usable
        lines = notices.store.lines(who)
        quiet, subjects = notices.store.quiet(who), notices.subjects(who)
        answer = side.page(
            request,
            "notifications.html",
            person.signed,
            status,
            error=error,
            base=side.base,
            usable=usable,
            pushes=push.on,
            secure=side.secure(request),
            lines=[told(request, person, line) for line in lines],
            subjects=subjects,
            columns=[
                (APP, "On this page"),
                *((c.key, c.label) for c in notices.channels.values() if c.key not in (MAIL, CONSOLE)),
            ],
            consoles=[s for s in subjects if CONSOLE in notices.channels and notices.carries(s, CONSOLE)],
            reached=CONSOLE in notices.channels and notices.channels[CONSOLE].ready(who),
            mailed=[s for s in subjects if MAIL in notices.channels and notices.carries(s, MAIL)],
            address=side.address(person.signed),
            mail_page=side.mail_page,
            digest=notices.store.digest(who) or Digest(),
            home=notices.store.at_home(who) if side.offers_home(who) else None,
            carries=notices.carries,
            on=notices.choices(who),
            quiet=quiet,
            hours=quiet if quiet.on else _NIGHT,
            clock=_clock,
            devices=push.store.of(who) if push.on else [],
            iso=iso,
        )
        if lines and any(not line.seen for line in lines):
            try:
                notices.store.see(who, max(line.id for line in lines))
            except sqlite3.Error:
                log.warning("the notices could not be marked as seen")
        return answer

    def answered(body: object, status: int = 200) -> Response:
        return Response(json.dumps(body), status, headers=dict(side.headers), media_type="application/json")

    def done(request: Request, key: str) -> Response:
        return side.redirect(request, f"/notifications?m={key}")

    @router.get("/notifications")
    async def page(request: Request) -> Response:
        person = await side.person(request)
        return show(request, person) if isinstance(person, Person) else person

    @router.post("/notifications")
    async def choose(request: Request) -> Response:
        person = await side.person(request)
        if not isinstance(person, Person):
            return person
        t = side.tr(request)
        quiet = quiet_of(person.fields)
        if isinstance(quiet, str):
            return show(request, person, 400, t(quiet))
        digest = digest_of(person.fields)
        if isinstance(digest, str):
            return show(request, person, 400, t(digest))
        mailed = notices.writes(person.who)  # without an address the page asks nothing of e-mail
        try:
            for (key, channel), was in notices.choices(person.who).items():
                if channel in (MAIL, DIGEST) and not mailed:
                    continue
                if (wanted := _wanted(person.fields, key, channel)) != was:
                    notices.set(person.who, key, channel, wanted)
            notices.store.set_quiet(person.who, quiet)
            # only when the page asked: a form without the box takes no agreement back
            if "home_asked" in person.fields and side.offers_home(person.who):
                notices.store.set_at_home(person.who, "home" in person.fields)
            if f"{CONSOLE}:request_answered" in person.fields and notices.store.tongue(person.who) is None:
                notices.store.set_tongue(person.who, side.lang(request))
            if mailed:
                summed = any(on for (_, channel), on in notices.choices(person.who).items() if channel == DIGEST)
                notices.store.set_digest(person.who, digest if summed else None, time.time())
                notices.wake()
        except sqlite3.Error:
            return show(request, person, 503, t("This could not be saved: the disk of the server does not take it."))
        return done(request, "notices_saved")

    @router.post("/notifications/clear")
    async def clear(request: Request) -> Response:
        person = await side.person(request)
        if not isinstance(person, Person):
            return person
        try:
            notices.store.clear(person.who)
        except sqlite3.Error:
            return show(request, person, 503, side.tr(request)("Nothing was erased: the disk does not take it."))
        return done(request, "notices_cleared")

    @router.get("/notifications/key")
    async def key(request: Request) -> Response:
        """The key a browser subscribes with, or null when push is off."""
        person = await side.person(request)
        if not isinstance(person, Person):
            return answered({"key": None}, 403)
        return answered({"key": push.public_key() if notices.usable else None})

    def origin(request: Request) -> str:
        """The address the browser opened, which its notifications lead back to: only this very host."""
        given = request.headers.get("origin", "")
        named = request.headers.get("host", "").lower()
        here = f"{'https' if side.secure(request) else 'http'}://{named}"
        try:
            return given if urlsplit(given).netloc.lower() == named else here
        except ValueError:
            return here

    @router.post("/notifications/devices")
    async def device(request: Request) -> Response:
        """This browser subscribed (or comes back: `renew`, which adds nothing)."""
        person = await side.person(request)
        if not isinstance(person, Person):
            return answered({"error": "session"}, 403)
        who, fields = person.who, person.fields
        endpoint = fields.get("endpoint", "")
        if "renew" in fields and not push.store.owns(who, endpoint):
            return answered({"error": "unknown"}, 404)
        agent = request.headers.get("user-agent", "")
        kept = push.subscribe(
            who,
            endpoint,
            fields.get("p256dh", ""),
            fields.get("auth", ""),
            title=side.tr(request)(_named(agent)),
            lang=side.lang(request),
            origin=origin(request),
        )
        if kept is None:
            return answered({"error": "refused"}, 400)
        if kept[1]:
            log.info("a device was added to the notifications of an %s", who.kind)
            try:
                notices.begin(who, push.key)
            except sqlite3.Error:
                log.warning("the first choices could not be kept")
        return answered({"id": kept[0], "new": kept[1]})

    @router.post("/notifications/devices/{ident}/{deed}")
    async def change(request: Request, ident: str, deed: str) -> Response:
        person = await side.person(request)
        if not isinstance(person, Person):
            return person
        t, who = side.tr(request), person.who
        found = next((d for d in push.store.of(who) if d.id == ident), None) if push.on else None
        if found is None or deed not in ("rename", "remove", "test"):
            return show(request, person, 404, t("This device is not in your list any more."))
        try:
            if deed == "remove":
                push.store.drop(who, ident)
                return done(request, "device_removed")
            if deed == "rename":
                name = " ".join(person.fields.get("name", "").split())[:MAX_NAME]
                if not name or not name.isprintable():
                    return show(request, person, 400, t("Give the device a name."))
                push.store.rename(who, ident, name)
                return done(request, "device_renamed")
        except sqlite3.Error:
            return show(request, person, 503, t("This could not be saved: the disk of the server does not take it."))
        if wait := trials.hit(f"{who.kind}:{who.name}"):
            return show(request, person, 429, t("Too many tries: wait {wait} s.", wait=f"{wait:.0f}"))
        text = str(side.tr(request)("Notifications reach this device."))
        problem = await asyncio.to_thread(push.test, found, text, f"{side.base}/notifications")
        return done(request, "test_sent") if problem is None else show(request, person, 502, t(_TRIALS[problem]))


def _named(agent: str) -> str:
    """What a new device is called until its person says better."""
    from lantern_bridge.admin.words import browser

    return browser(agent) or "Browser"


def silent(notices: Notices, who: Reader, key: str) -> bool:
    """Whether a page may offer to tell them of this: they may be told, and chose nothing for it."""
    return (
        notices.usable
        and subject(who.kind, key) is not None
        and notices.may(who, key)
        and not any(s == key for s, _ in notices.store.choices(who))
    )


__all__ = ["DONE", "SEVERAL", "Person", "Side", "add", "silent"]
