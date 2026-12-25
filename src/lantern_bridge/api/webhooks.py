# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""How the webhooks do, over the API: their health, what was sent, and the gestures that need no password on the pages
(a trial, another try, a pause, turning one on again).

Never where one sends, not even its host, nor its secret: adding one, changing its address and allowing a machine of
the house stay on the pages, which ask for a password or a code again. Nor what a receiver answered: only its code is
ever read (`webhooks.py`).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Literal

from fastapi import Request
from lantern.server.http import ProblemError, not_found
from pydantic import BaseModel, Field

from lantern_bridge import hook_health
from lantern_bridge.api.answers import Listed
from lantern_bridge.api.reading import Cursor, Reader, Size, listing, text
from lantern_bridge.api.routes import Document, Routes, stamp
from lantern_bridge.api.writing import actor_of
from lantern_bridge.hook_store import WAITING, Delivery, Destination, HookError, Store

if TYPE_CHECKING:
    from lantern.server.paging import SortKey

    from lantern_bridge.runtime import Runtime
    from lantern_bridge.webhooks import Webhooks

_WHY = (
    "Why the last call was not taken: `status` (see `code`), `timeout`, `refused`, `connect`, `dns`, `tls`, "
    "`tls_expired`, `tls_name`, `tls_unknown`, `redirect`, `not_agreed`, `not_https`, `forbidden`, `itself`, "
    "`protocol` or `failed`. More may come."
)


class WebhookLine(BaseModel):
    id: str
    name: str
    events: list[str] = Field(description="The types it hears of.")
    state: Literal["ok", "idle", "failing", "losing", "blocked", "paused", "off"] = Field(
        description="`idle`: no call yet. `failing`: the last call was not taken. `losing`: some are taken, more are "
        "lost. `blocked`: it leads to an address of the network that nobody allowed. `paused`: by a person. `off`: by "
        "the bridge (`off_because`)."
    )
    trouble: bool = Field(description="Whether somebody is to look at it: a failure counts after an hour.")
    since: str | None = Field(default=None, description="When it began to fail, or was turned off.")
    problem: str | None = Field(default=None, description=_WHY)
    code: int | None = Field(default=None, description="The HTTP code of the last call that was not taken.")
    off_because: str | None = Field(
        default=None,
        description="Why the bridge turned it off: `gone` (it answered 410), `failing` (nothing got through for five "
        "days) or `losing` (more calls lost than taken in seven days, on five of them at least).",
    )
    taken: int = Field(description="Calls taken over seven days, or since it was last turned on or changed.")
    lost: int = Field(description="Calls given up after their last try, over the same time.")
    last_taken: str | None = Field(default=None, description="When it last took a call.")


class WebhookList(Listed):
    items: list[WebhookLine]


class Webhook(Document, WebhookLine):
    """A webhook, and how it does."""


class DeliveryLine(BaseModel):
    id: int
    event: str = Field(description="The `webhook-id` of the call.")
    type: str
    at: str = Field(description="When it happened.")
    state: Literal["waiting", "done", "failed", "dropped"] = Field(
        description="`waiting`: to be sent, or sent again. `failed`: lost after the last try. `dropped`: given up "
        "because the webhook was turned off, or too many were waiting."
    )
    tries: int
    last: str | None = Field(default=None, description="When it was last tried.")
    next: str | None = Field(default=None, description="When it is tried again.")
    problem: str | None = Field(default=None, description=_WHY)
    code: int | None = Field(default=None, description="The HTTP code of the last answer.")
    ms: int | None = Field(default=None, description="How long the last call took.")


class DeliveryList(Listed):
    items: list[DeliveryLine]


def _line(store: Store, one: Destination) -> WebhookLine:
    how = hook_health.look(store, one)
    return WebhookLine(
        id=one.id,
        name=one.name,
        events=sorted(one.types),
        state=how.state,  # type: ignore[arg-type]
        trouble=how.trouble,
        since=stamp(how.since) if how.since is not None else None,
        problem=how.why,
        code=how.code,
        off_because=one.off_because,
        taken=how.tally.taken,
        lost=how.tally.lost,
        last_taken=stamp(one.taken_at) if one.taken_at is not None else None,
    )


def _delivery(one: Delivery, resume: float) -> DeliveryLine:
    later = max(one.next_at, resume) if one.state == WAITING and one.attempts else 0.0
    return DeliveryLine(
        id=one.id,
        event=one.event,
        type=one.type,
        at=stamp(one.at),
        state=one.state,  # type: ignore[arg-type]
        tries=one.attempts,
        last=stamp(one.last_at) if one.last_at is not None else None,
        next=stamp(later) if later else None,
        problem=one.why,
        code=one.code,
        ms=one.ms,
    )


def add_routes(routes: Routes, reader: Reader) -> None:
    """Every route of this file."""
    runtime = reader.runtime

    @routes.add("GET", "/webhooks", "settings.read", WebhookList)
    def list_webhooks(request: Request, cursor: Cursor = None, page_size: Size = None) -> WebhookList:
        """The webhooks and how each one does.

        Never the address one sends to, nor its secret: those are on the pages.
        """
        store = _engine(runtime).store
        rows = sorted((_line(store, one) for one in store.destinations()), key=_place)
        items, said = reader.cut(request, rows, _place, cursor, page_size)
        return WebhookList(items=items, **said)

    @routes.add("GET", "/webhooks/{webhook}", "settings.read", Webhook)
    def get_webhook(webhook: str) -> Webhook:
        """One webhook and how it does."""
        return _sheet(webhook)

    @routes.add("GET", "/webhooks/{webhook}/deliveries", "settings.read", DeliveryList)
    def list_deliveries(request: Request, webhook: str, cursor: Cursor = None, page_size: Size = None) -> DeliveryList:
        """What was sent to a webhook, the latest first.

        Kept for seven days. What a receiver answers is not read, so only its code is here.
        """
        store = _engine(runtime).store
        one = _known(store, webhook)

        def read(after: SortKey | None, count: int) -> Sequence[Delivery]:
            return store.deliveries(one.id, count, -int(str(after[0])) if after is not None else None)

        found, following = reader.pages().cut(
            read, lambda d: (-d.id,), cursor=cursor, size=text(page_size), listing=listing(request, one.id)
        )
        return DeliveryList(
            items=[_delivery(d, one.resume_at) for d in found], total=store.count(one.id), next=following
        )

    @routes.add("POST", "/webhooks/{webhook}/test", "settings.write", Webhook, status=202)
    def test_webhook(webhook: str) -> Webhook:
        """Sends a trial.

        An event of type `webhook.test`, before all that waits. `GET /webhooks/{webhook}/deliveries` says what became
        of it. One that is off is refused (409).
        """
        return _do(webhook, lambda hooks, one: hooks.test(one.id))

    @routes.add("POST", "/webhooks/{webhook}/deliveries/{delivery}/again", "settings.write", Webhook, status=202)
    def send_again(webhook: str, delivery: int) -> Webhook:
        """Sends one call again now.

        With the same `webhook-id`. One that is about to leave already, or a webhook that is off, is refused (409).
        """

        def again(hooks: Webhooks, one: Destination) -> None:
            if not 0 < delivery < 1 << 62 or not hooks.store.again(delivery, one.id):
                raise ProblemError(409, "conflict", "This call is not kept, is about to leave, or its webhook is off.")
            hooks.changed()

        return _do(webhook, again)

    @routes.add("POST", "/webhooks/{webhook}/pause", "settings.write", Webhook)
    def pause_webhook(request: Request, webhook: str) -> Webhook:
        """Pauses a webhook.

        What waits to be sent is given up, and nothing is kept for later. One that is off already is left as it is.
        """

        def pause(hooks: Webhooks, one: Destination) -> None:
            if one.enabled:
                hooks.store.turn(one.id, False)
                hooks.changed()
                _note(request, one, "paused")

        return _do(webhook, pause)

    @routes.add("POST", "/webhooks/{webhook}/resume", "settings.write", Webhook)
    def resume_webhook(request: Request, webhook: str) -> Webhook:
        """Turns a webhook on again.

        It hears of what happens from now on: nothing old is sent. One the bridge had turned off is sent a trial at
        once. One that is on already is left as it is.
        """

        def resume(hooks: Webhooks, one: Destination) -> None:
            if not one.enabled:
                hooks.resume(one.id)
                _note(request, one, "resumed")

        return _do(webhook, resume)

    def _sheet(ident: str) -> Webhook:
        store = _engine(runtime).store
        return Webhook(**_line(store, _known(store, ident)).model_dump())

    def _do(ident: str, what: Callable[[Webhooks, Destination], object]) -> Webhook:
        hooks = _engine(runtime)
        try:
            what(hooks, _known(hooks.store, ident))
        except HookError as error:
            if error.code == "unknown_destination":
                raise not_found("No such webhook.") from None
            raise ProblemError(409, "conflict", "This webhook is off.") from None
        except sqlite3.Error:
            raise ProblemError(500, "not_done", "The webhooks cannot be written.") from None
        return _sheet(ident)

    def _note(request: Request, one: Destination, what: str) -> None:
        actor = actor_of(request)
        runtime.history.event("settings", actor, f"webhooks: {one.name}: {what}", actor=actor)


def _place(line: WebhookLine) -> SortKey:
    return line.name.lower(), line.id


def _engine(runtime: Runtime) -> Webhooks:
    found = runtime.webhooks
    if found is None or not found.store.usable:
        raise ProblemError(503, "unavailable", "The webhooks cannot be used: the log of the bridge says why.")
    return found


def _known(store: Store, ident: str) -> Destination:
    found = store.destination(ident)
    if found is None:
        raise not_found("No such webhook.")
    return found
