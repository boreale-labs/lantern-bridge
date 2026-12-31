# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The pages of the webhooks, in the settings: their list, the form that adds or changes one, and the page of each with
what was sent to it. The engine (`webhooks.py`) decides where a call may go; the pages put its words into sentences.

An address of the house is refused until somebody allows that very address, for that webhook: the form comes back with
the question, and the page of a webhook asks again when its name has come to lead elsewhere.

Never shown: the whole address, which is often a secret (Home Assistant's is); its host stands for it. The secret that
signs the calls is shown once, on the page that follows its making, and never again.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, Request
from fastapi.responses import Response

from lantern_bridge import addresses, hook_health
from lantern_bridge.admin.i18n import counter
from lantern_bridge.admin.settings import ADDRESS
from lantern_bridge.hook_events import FAMILIES, NAMING, TEST
from lantern_bridge.hook_health import Health
from lantern_bridge.hook_store import (
    DONE,
    DROPPED,
    MAX_DESTINATIONS,
    MAX_NAME,
    WAITING,
    Delivery,
    Destination,
    HookError,
    check,
)

if TYPE_CHECKING:
    from lantern_bridge.admin import Admin
    from lantern_bridge.admin.auth import Session
    from lantern_bridge.runtime import Runtime
    from lantern_bridge.webhooks import Webhooks

log = logging.getLogger("lantern_bridge.admin")

PATH = "/admin/config/webhooks"
#: How many deliveries a page shows, and how many of the last ones are drawn beside a name.
SHOWN = 20
DRAWN = 12
#: Seconds a page waits to know where a name leads.
PATIENCE = 5.0

#: The families, as the pages name them.
FAMILY_NAMES: Mapping[str, str] = {
    "library": "Library",
    "source": "Sources",
    "mirror": "Mirrors",
    "request": "Game requests",
    "wish": "Wishes",
    "pairing": "Pairings",
    "device": "Consoles",
    "account": "Accounts",
    "message": "Messages",
    "maintenance": "Maintenance",
    "task": "Conversions",
    "backup": "Backups",
    "inbox": "Arrivals",
    "homebrew": "Homebrew",
    "bridge": "Bridge",
}
#: The events, in the words of the journal wherever it has them.
EVENT_NAMES: Mapping[str, str] = {
    "library.added": "Files added",
    "library.updated": "Files changed",
    "library.removed": "Files removed",
    "source.down": "Source down",
    "source.up": "Source back",
    "source.degraded": "Source degraded",
    "source.recovered": "Source recovered",
    "mirror.down": "Mirror down",
    "mirror.up": "Mirror back",
    "request.created": "New game request",
    "request.answered": "Game request answered",
    "wish.released": "Wished game out (of those who agree)",
    "pairing.waiting": "Device waiting to pair",
    "device.paired": "Device paired",
    "device.revoked": "Device revoked",
    "account.created": "Account added",
    "account.changed": "Account changed",
    "account.deleted": "Account deleted",
    "message.received": "New message",
    "message.answered": "New answer",
    "maintenance.planned": "Maintenance planned",
    "maintenance.changed": "Maintenance changed",
    "maintenance.started": "Maintenance started",
    "maintenance.ended": "Maintenance over",
    "maintenance.cancelled": "Maintenance called off",
    "task.finished": "File converted",
    "task.failed": "Conversion failed",
    "inbox.filed": "Arrival filed",
    "inbox.set_aside": "Arrival set aside",
    "inbox.undone": "Filing undone",
    "backup.done": "Backup made",
    "backup.failed": "Backup failed",
    "homebrew.updated": "New version of a homebrew",
    "homebrew.waiting": "Homebrew update to approve",
    "homebrew.failing": "Homebrew that cannot be fetched",
    "bridge.started": "Bridge started",
    "bridge.update_available": "Newer version out",
    "bridge.health_changed": "Health changed",
    "bridge.settings_changed": "Settings saved",
    "bridge.signin_blocked": "Sign-ins blocked",
    "bridge.token_created": "API token created",
    "bridge.token_revoked": "API token revoked",
    "bridge.webhook_off": "Webhook turned off",
    TEST: "Trial call",
}
_UNREADABLE = "Its answer cannot be read."
#: Why a call was not taken, by the word the engine keeps.
WHY: Mapping[str, str] = {
    "timeout": "No answer within ten seconds.",
    "connect": "It cannot be reached.",
    "refused": "Nothing listens at this address: the connection was refused.",
    "tls": "Its certificate is not valid.",
    "tls_expired": "Its certificate has expired.",
    "tls_name": "Its certificate is for another name.",
    "tls_unknown": "Its certificate comes from an authority the bridge does not know.",
    "dns": "Its name leads nowhere from the bridge.",
    addresses.NOT_AGREED: "It is on your network, and you have not allowed that address.",
    addresses.NOT_HTTPS: "It is on the internet: its address must start with https://.",
    addresses.FORBIDDEN: "The bridge never calls this kind of address.",
    addresses.ITSELF: "This address is the bridge itself.",
    "redirect": "It sends the call to another address, which the bridge does not follow.",
    "protocol": _UNREADABLE,
    "failed": _UNREADABLE,
    "too_many": "Given up: too many calls were waiting.",
}
_ANSWERED = "It answered with the error {code}."
_BROKEN = "It has a problem of its own: error {code}."
#: What the codes one meets most mean.
CODES: Mapping[int, str] = {
    401: "It refuses the call: error {code}.",
    403: "It refuses the call: error {code}.",
    404: "There is nothing at this address: error {code}.",
    410: "It asks for no more calls: error {code}.",
    429: "It gets too many calls: error {code}.",
}
#: Why the bridge turned one off (`hook_store.OFF`).
OFF_FOR: Mapping[str, str] = {
    "gone": "Turned off: the receiver asked for no more calls.",
    "failing": "Turned off: nothing got through for five days.",
    "losing": "Turned off: more calls were lost than taken, day after day.",
}
_PAUSED = "Given up: the webhook was paused."
OFF = "The webhooks cannot be used: the log of the bridge says why."
#: What a form is refused for: the field it is said beside (none: above the form), and the sentence.
FAULTS: Mapping[str, tuple[str, str]] = {
    "bad_name": ("name", "Write a name of {most} characters at most."),
    "bad_address": ("url", ADDRESS),
    "credentials_in_address": ("url", ADDRESS),
    "no_event": ("events", "Choose at least one event."),
    "unknown_event": ("events", "Choose at least one event."),
    "too_many": ("", "There are {count} webhooks already: delete one first."),
    "off": ("", OFF),
}
#: What a page says once something is done (a fixed word in the address, never a text).
SAID: Mapping[str, str] = {
    "saved": "Saved.",
    "added": "The webhook is added.",
    "allowed": "Allowed: the calls can leave.",
    "tested": "The test is on its way: its answer appears below.",
    "again": "It is sent again: its answer appears below.",
    "paused": "Paused: nothing is sent until you resume it.",
    "resumed": "Resumed: it hears of what happens from now on.",
    "tried": "It is on again, and a test is on its way: its answer appears below.",
    "deleted": "The webhook is deleted.",
}


@dataclass(frozen=True, slots=True)
class Standing:
    """How a webhook does, in a sentence (English, translated by the page)."""

    level: str  # ok, wait, bad, or empty when there is nothing to judge
    text: str
    code: int | None = None  # what fills the {code} of `text`


def reason(why: str | None, code: int | None) -> tuple[str, int | None]:
    """Why a call was not taken: a sentence, and the code that goes in it."""
    if why != "status":
        return WHY.get(why or "", _UNREADABLE), None
    return CODES.get(code or 0, _BROKEN if (code or 0) >= 500 else _ANSWERED), code


def standing(one: Destination, how: Health) -> Standing:
    if how.state == hook_health.OFF:
        return Standing("bad", OFF_FOR.get(one.off_because or "", OFF_FOR["failing"]))
    if how.state == hook_health.PAUSED:
        return Standing("", "Paused")
    if how.state == hook_health.BLOCKED:
        return Standing("wait", "Waits for you to allow its address")
    if how.state == hook_health.FAILING:
        return Standing("wait", *reason(how.why, how.code))
    if how.state == hook_health.LOSING:
        return Standing("wait", "More calls are lost than taken.")
    if how.state == hook_health.OK:
        return Standing("ok", "The last call was taken.")
    return Standing("", "No call yet")


def troubled(runtime: Runtime) -> tuple[list[tuple[Destination, Health]], list[tuple[Destination, Health]]]:
    """The webhooks somebody is to look at: those nothing reaches until they do something (turned off by the bridge, or
    not allowed), and those that keep failing."""
    if runtime.webhooks is None:
        return [], []
    store = runtime.webhooks.store
    looked = [(one, hook_health.look(store, one)) for one in store.destinations()]
    waits = (hook_health.OFF, hook_health.BLOCKED)
    return (
        [(one, how) for one, how in looked if how.trouble and how.state in waits],
        [(one, how) for one, how in looked if how.trouble and how.state not in waits],
    )


@dataclass(frozen=True, slots=True)
class Row:
    """A delivery, as the page of its webhook shows it."""

    id: int
    name: str  # of the event
    type: str
    at: float
    state: str
    level: str
    text: str  # what came of it; empty when it was taken
    code: int | None
    ms: int | None
    next: float | None  # when it is tried again
    tries: int

    @property
    def again(self) -> bool:
        """Whether one may ask for another try: not of the one that is about to leave."""
        return self.state != WAITING or self.tries > 0


def row(one: Delivery, resume: float) -> Row:
    """`resume`: the webhook is left alone until then."""
    text, code, level, later = "", one.code, "ok", None
    if one.state == WAITING and not one.attempts:
        text, level = "On its way", ""
    elif one.state == DROPPED:
        text, level = (_PAUSED if one.why != "too_many" else WHY["too_many"]), ""
    elif one.state != DONE:
        text, code = reason(one.why, one.code)
        level, later = ("wait", max(one.next_at, resume) or None) if one.state == WAITING else ("bad", None)
    return Row(
        one.id,
        EVENT_NAMES.get(one.type, one.type),
        one.type,
        one.at,
        one.state,
        level,
        text,
        code,
        one.ms,
        later,
        one.attempts,
    )


def families() -> list[tuple[str, bool, list[tuple[str, str]]]]:
    """What the form offers: a family, whether its events name somebody, and its events."""
    return [
        (FAMILY_NAMES[key], not NAMING.isdisjoint(kinds), [(kind, EVENT_NAMES[kind]) for kind in kinds])
        for key, kinds in FAMILIES.items()
    ]


class _Ask(Exception):
    """The address leads to these machines of the house: somebody has to allow them first."""

    def __init__(self, local: tuple[str, ...]) -> None:
        super().__init__()
        self.local = local


class _Wrong(Exception):
    """The address cannot be called, for this reason (a key of `WHY`)."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


def routes(
    router: APIRouter,
    admin: Admin,
    *,
    authed: Callable[[Request], Awaitable[tuple[Session | None, dict[str, str], Response | None]]],
    redirect: Callable[[str, Request], Response],
    frame: Callable[[Request, Session | None, str], dict[str, Any]],
) -> None:
    #: The secrets just made, for the one page that shows each: the operator's session -> the webhook, its secret and
    #: whether it replaces another. In memory only, and gone once shown.
    fresh: dict[str, tuple[str, str, bool]] = {}

    def engine() -> Webhooks:
        found = admin.runtime.webhooks
        if found is None or not found.store.usable:
            raise HookError("off")
        return found

    async def lead(url: str, agreed: frozenset[str]) -> addresses.Verdict:
        """Where an address leads now; a name nobody answers for in time leads nowhere."""
        try:
            return await asyncio.wait_for(asyncio.to_thread(engine().look, url, agreed), PATIENCE)
        except TimeoutError:
            raise HookError("dns") from None

    async def judged(url: str, agreed: frozenset[str]) -> tuple[str, ...]:
        """The addresses of the house to note as allowed. Raises when it may not be called, or not yet."""
        try:
            verdict = await lead(url, agreed)
        except HookError as error:
            if error.code == "dns":
                raise _Wrong("dns") from None
            raise
        if not agreed.issuperset(verdict.local):
            raise _Ask(verdict.local)
        if verdict.why is not None:
            raise _Wrong(verdict.why)
        return verdict.local

    def show(request: Request, template: str, session: Session, status: int = 200, **more: Any) -> Response:
        said = SAID.get(request.query_params.get("m", ""))
        around = {
            **frame(request, session, "webhooks"),
            "path": PATH,
            "message": admin.tr(request)(said) if said else None,
            "error": None,
        }
        return admin.page(request, template, session, status=status, **{**around, **more})

    def listed(request: Request, session: Session, status: int = 200, error: str | None = None) -> Response:
        rows, t = [], admin.tr(request)
        try:
            store = engine().store
            for one in store.destinations():
                how = hook_health.look(store, one)
                rows.append((one, how, standing(one, how), store.latest(one.id, DRAWN)))
        except HookError:
            status, error = 503, t(OFF)
        fragment = bool(request.query_params.get("fragment"))
        template = "_webhooks.html" if fragment else "settings_webhooks.html"
        return show(request, template, session, status, rows=rows, usable=error is None, error=error)

    def form(
        request: Request,
        session: Session,
        one: Destination | None,
        typed: Mapping[str, str] | None = None,
        status: int = 200,
        **more: Any,
    ) -> Response:
        """The form of a new webhook, or that of `one`; `typed`: what it held, given back."""
        if typed is None:
            chosen = one.types if one is not None else frozenset(FAMILIES["library"])
            values = {"name": one.name if one is not None else "", "url": ""}
        else:
            chosen = frozenset(k.removeprefix("event.") for k in typed if k.startswith("event."))
            values = {"name": typed.get("name", ""), "url": typed.get("url", "")}
        return show(
            request,
            "settings_webhook_form.html",
            session,
            status,
            one=one,
            values=values,
            chosen=chosen,
            typed=typed,
            families=families(),
            longest=MAX_NAME,
            **{"wrong": None, "asks": (), **more},
        )

    async def save(request: Request, session: Session, fields: dict[str, str], one: Destination | None) -> Response:
        """Adds a webhook, or changes `one`; the form comes back when something is wrong, or to ask."""
        t = admin.tr(request)
        name, url = fields.get("name", ""), fields.get("url", "").strip()
        types = {k.removeprefix("event.") for k in fields if k.startswith("event.")}
        moved = one is None or bool(url)  # the page never shows the address: an empty field keeps it
        marked = t("Nothing is saved yet: put right what is marked below.")
        try:
            hooks = engine()
            check(name, url if moved else None, types)
            local: tuple[str, ...] | None = None
            if moved:
                before = one.agreed if one is not None and one.url == url else frozenset()
                local = await judged(url, before | frozenset(fields.get("agree", "").split()))
            if one is None:
                one = await asyncio.to_thread(hooks.store.add, name, url, types, local or ())
                fresh[session.csrf] = (one.id, one.secret, False)
                done = "added"
            else:
                one = await asyncio.to_thread(
                    lambda: hooks.store.change(one.id, name=name, url=url if moved else None, types=types, agreed=local)
                )
                done = "saved"
        except _Ask as ask:
            text = t("Nothing is saved yet: this address is on your network, and you have to allow it.")
            return form(request, session, one, fields, 400, asks=ask.local, error=text)
        except _Wrong as problem:
            return form(request, session, one, fields, 400, wrong=("url", t(WHY[problem.why])), error=marked)
        except HookError as problem:
            field, text = FAULTS.get(problem.code, ("", OFF))
            said = t(text, most=MAX_NAME, count=MAX_DESTINATIONS) if "{" in text else t(text)
            wrong = (field, said) if field else None
            return form(request, session, one, fields, 400, wrong=wrong, error=marked if field else said)
        hooks.changed()
        noted(session, one, done)
        return redirect(f"/config/webhooks/{one.id}?m={done}", request)

    def noted(session: Session, one: Destination, what: str) -> None:
        """In the log and in the journal: which webhook, never its address."""
        log.info("webhook %s: %s from the pages", one.id, what)
        admin.audit(session, [f"{one.name}: {what}"], "webhooks")

    @router.get("/config/webhooks")
    async def webhooks_page(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return listed(request, session)

    @router.get("/config/webhooks/new")
    async def webhook_new(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return form(request, session, None)

    @router.post("/config/webhooks")
    async def webhook_add(request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return await save(request, session, fields, None)

    async def known(
        ident: str, request: Request
    ) -> tuple[Session | None, dict[str, str], Destination | None, Response | None]:
        """What `authed` says, with the webhook the address names, or the answer to give when there is none."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return None, {}, None, refused or redirect("/login", request)
        try:
            one = engine().store.destination(ident)
        except HookError:
            one = None
        return session, fields, one, None if one is not None else redirect("/config/webhooks", request)

    @router.get("/config/webhooks/{ident}")
    async def webhook_page(ident: str, request: Request) -> Response:
        """How a webhook does and what was sent to it, which follow the server; then what can be done with it."""
        session, _, one, refused = await known(ident, request)
        if refused is not None or session is None or one is None:
            return refused or redirect("/config/webhooks", request)
        store, asked = engine().store, request.query_params.get("before", "")
        before = int(asked) if asked.isascii() and asked.isdigit() and len(asked) < 16 else None
        found = store.deliveries(one.id, SHOWN + 1, before)
        how = hook_health.look(store, one)
        shared: dict[str, Any] = {
            "one": one,
            "how": how,
            "standing": standing(one, how),
            "cause": reason(one.off_why, one.off_code) if one.off_why and one.off_because != "gone" else None,
            "tries": len(engine().steps) + 1,
            "rows": [row(each, one.resume_at) for each in found[:SHOWN]],
            "before": before,
            "older": found[SHOWN - 1].id if len(found) > SHOWN else None,
        }
        if request.query_params.get("fragment"):
            return show(request, "_webhook.html", session, **shared)
        asks: tuple[str, ...] = ()
        trouble = ""
        if one.enabled:
            try:
                await judged(one.url, one.agreed)
            except _Ask as ask:
                asks = ask.local
            except _Wrong as problem:
                trouble = WHY[problem.why]
            except HookError:
                trouble = OFF
        secret = None
        if (made := fresh.get(session.csrf)) is not None and made[0] == one.id:
            del fresh[session.csrf]
            secret = made[1:]
        tn = counter(admin.lang(request))
        return show(
            request,
            "settings_webhook.html",
            session,
            **shared,
            asks=asks,
            trouble=trouble,
            secret=secret,
            events=[EVENT_NAMES[kind] for kinds in FAMILIES.values() for kind in kinds if kind in one.types],
            counted=tn("{count} event", "{count} events", len(one.types)),
        )

    @router.get("/config/webhooks/{ident}/edit")
    async def webhook_edit(ident: str, request: Request) -> Response:
        session, _, one, refused = await known(ident, request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return form(request, session, one)

    @router.post("/config/webhooks/{ident}/edit")
    async def webhook_change(ident: str, request: Request) -> Response:
        session, fields, one, refused = await known(ident, request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return await save(request, session, fields, one)

    @router.post("/config/webhooks/{ident}/{what}")
    async def webhook_do(ident: str, what: str, request: Request) -> Response:
        """The buttons of a webhook's page."""
        session, fields, one, refused = await known(ident, request)
        if refused is not None or session is None or one is None:
            return refused or redirect("/config/webhooks", request)
        hooks, done = engine(), ""
        store = hooks.store
        try:
            if what == "allow":
                # what is written down is where the name leads now, and only if it is what the person was shown
                local = await judged(one.url, frozenset(fields.get("agree", "").split()))
                await asyncio.to_thread(lambda: store.change(one.id, agreed=local))
                done = "allowed"
            elif what == "test":
                await asyncio.to_thread(hooks.test, one.id)
                done = "tested"
            elif what == "again":
                asked = fields.get("delivery", "")
                if asked.isascii() and asked.isdigit() and len(asked) < 16:
                    done = "again" if await asyncio.to_thread(store.again, int(asked), one.id) else ""
            elif what == "pause":
                await asyncio.to_thread(store.turn, one.id, False)
                done = "paused"
            elif what == "resume":
                done = "tried" if await asyncio.to_thread(hooks.resume, one.id) else "resumed"
            elif what == "secret":
                renewed = await asyncio.to_thread(store.renew_secret, one.id)
                fresh[session.csrf] = (one.id, renewed.secret, True)
                noted(session, one, "secret renewed")
                return redirect(f"/config/webhooks/{one.id}", request)
            elif what == "delete":
                await asyncio.to_thread(store.remove, one.id)
                noted(session, one, "deleted")
                return redirect("/config/webhooks?m=deleted", request)
        except (_Ask, _Wrong, HookError):  # it changed meanwhile: its page says how it stands now
            done = ""
        if done:
            hooks.changed()
            if done not in ("tested", "again"):
                noted(session, one, "resumed" if done == "tried" else done)
        return redirect(f"/config/webhooks/{one.id}" + (f"?m={done}" if done else ""), request)
