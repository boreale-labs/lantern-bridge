# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The pages of the passkeys, the same for an operator (`/admin/me`) and for the holder of an account
(`/account/security`), on the `Side` of `second_pages.py`: signing in with one, adding, renaming and removing one's own.

The browser's part is `static/passkeys.js`. A page gives it what to ask in an attribute, and gets the answer in a form
like any other: nothing here needs an address of its own for scripts, but a fresh challenge for a sign-in page left
open. The templates are `_passkeys.html` (one's own), `_passkey.html` (the button that uses one) and `passkey_new.html`.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import date
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from lantern_bridge.admin.words import browser
from lantern_bridge.passkeys import PasskeyError, read
from lantern_bridge.second import FRESH_SECONDS
from lantern_bridge.second_pages import COOKIE, SIGN_IN, Side

log = logging.getLogger("lantern_bridge.passkeys")

NOT_KEPT = "The passkey was not kept. Try again; if it was saved in your password manager, delete it there first."
STRANGER = "This passkey does not open these pages. Pick another one, or sign in another way."
LAST = (
    "This server asks for two-factor sign-in, and this passkey stands for it: add another one, or turn two-factor "
    "sign-in on, then remove it."
)


def card(side: Side, request: Request, session: Any) -> dict[str, Any]:
    """What the page that shows one's own passkeys says of them."""
    person = side.person(session)
    if not person.password:
        return {"passkeys": None}
    at, held, user = side.site(request), side.store.passkeys(person.who), side.store.passkey_user(person.who)
    known = None
    if at is not None and user is not None:  # so that a manager forgets those that were removed
        ids = [one.id for one in held if one.rp == at.rp]
        known = json.dumps({"rpId": at.rp, "userId": user, "allAcceptedCredentialIds": ids})
    return {
        "passkeys": [
            {
                "form": one.form,
                "name": one.name,
                "added": date.fromtimestamp(one.added).isoformat(),
                "used": date.fromtimestamp(one.used).isoformat() if one.used is not None else None,
                "synced": one.synced,
                "elsewhere": None if at is not None and one.rp == at.rp else one.rp,
            }
            for one in held
        ],
        "passkeys_known": known,
        "passkeys_here": at is not None,
        "passkeys_address": request.headers.get("host", ""),
    }


def mount(router: APIRouter, side: Side) -> None:
    """Adds the pages to a router whose prefix is `side.root`."""
    here = side.keys.removeprefix(side.root)
    home = side.home.removeprefix(side.root)

    @router.get("/login/passkey")
    async def fresh(request: Request) -> Response:
        """What a sign-in page left open asks its browser next."""
        if (refused := side.unsafe(request)) is not None:
            return refused
        asked = side.passkey_sign_in(request)
        if asked is None:
            raise HTTPException(404)
        return Response(asked, media_type="application/json", headers={"Cache-Control": "no-store"})

    @router.post("/login/passkey")
    async def sign_in(request: Request) -> Response:
        if (refused := side.unsafe(request)) is not None:
            return refused
        if not side.own_form(request):
            return side.old_form(request)
        fields, at, t = await side.form(request), side.site(request), side.tr(request)
        if at is None or not side.local():
            return side.sign_in_page(request, 403, t("A passkey does not open these pages at this address."))
        address = side.address(request)
        if wait := side.passkeys.wait(address):
            return side.sign_in_page(request, 429, side.too_many(request, wait))
        text = side.PASSKEY_REFUSED
        try:
            answer = read(fields.get("credential", ""))
            name = side.store.holder(answer.id, at.rp)
            who = side.find(name) if name is not None else None
            if name is None or who is None:
                # Never said to the password manager (`signalUnknownCredential`): it may be of the other pages, or of
                # another service of this machine, which has the same name on another port.
                text = STRANGER
                raise PasskeyError("nobody here has it")
            side.store.try_passkey(who, at, answer, SIGN_IN)
        except PasskeyError as error:
            side.passkeys.record(address)
            log.warning("a sign-in with a passkey failed (%s pages): %s", side.kind, error)
            return side.sign_in_page(request, 401, t(text))
        token = request.cookies.get(COOKIE)
        step = side.steps.get(token)  # the password came first: the sign-in goes where it was going
        ahead = step.ahead if step is not None and step.who == name else side.ahead(request)
        side.steps.end(token)
        log.info("an %s signed in with a passkey", side.kind)
        response = side.enter(request, who, side.step(name, ahead))
        side.cookie(response, request, COOKIE, None)
        return response

    # -- one's own -----------------------------------------------------------------------------------------------------

    def purpose(person: Any) -> str:
        return f"add:{side.kind}:{person.csrf}"

    def new_page(request: Request, session: Any, status: int = 200, error: str | None = None) -> Response:
        person, at = side.person(session), side.site(request)
        if at is None:
            return side.redirect(home)
        label = f"{person.name} (admin)" if side.kind == "operator" else person.name
        asked = side.store.ask_new(
            person.who, at, purpose(person), server=side.server(), label=label, person=person.name
        )
        return side.show(
            request,
            session,
            "passkey_new.html",
            status,
            error=error,
            options=asked,
            site=at.rp,
            home=side.home,
            forced=side.must(person),
        )

    @router.post(f"{here}/start")
    async def start(request: Request) -> Response:
        session, _, refused = await side.authed(request)
        if refused is not None or session is None:
            return refused or side.redirect("/login")
        person = side.person(session)
        if not person.password or side.site(request) is None:
            return side.redirect(home)
        person.gate.adding = time.monotonic() + FRESH_SECONDS
        return side.redirect(here)

    @router.get(here)
    async def new(request: Request) -> Response:
        session, _, refused = await side.authed(request)
        if refused is not None or session is None:
            return refused or side.redirect("/login")
        person = side.person(session)
        if not person.password or person.gate.adding <= time.monotonic():
            return side.redirect(home)
        return new_page(request, session)

    @router.post(here)
    async def add(request: Request) -> Response:
        session, fields, refused = await side.authed(request)
        if refused is not None or session is None:
            return refused or side.redirect("/login")
        person, at, t = side.person(session), side.site(request), side.tr(request)
        if at is None or not person.password or person.gate.adding <= time.monotonic():
            return side.redirect(home)
        called = browser(request.headers.get("user-agent")) or t("Passkey")
        try:
            side.store.add_passkey(person.who, at, fields.get("credential", ""), purpose(person), called)
        except PasskeyError as error:
            log.warning("a passkey of an %s was not kept: %s", side.kind, error)
            return new_page(request, session, 400, t(NOT_KEPT))
        person.gate.adding = 0.0
        log.info("an %s added a passkey", side.kind)
        side.event("passkey_added", person.name, actor=person.name)
        side.changed(person.who, "passkey_added")
        return side.redirect(f"{home}?m=passkey_added")

    @router.post(f"{here}/rename")
    async def rename(request: Request) -> Response:
        session, fields, refused = await side.authed(request)
        if refused is not None or session is None:
            return refused or side.redirect("/login")
        if side.store.rename_passkey(side.person(session).who, fields.get("passkey", ""), fields.get("name", "")):
            return side.redirect(f"{home}?m=passkey_renamed")
        return side.redirect(home)

    @router.post(f"{here}/remove")
    async def remove(request: Request) -> Response:
        session, fields, refused = await side.authed(request)
        if refused is not None or session is None:
            return refused or side.redirect("/login")
        person, ident = side.person(session), fields.get("passkey", "")
        held = side.store.passkeys(person.who)
        if not any(one.form == ident for one in held):  # the same form sent twice
            return side.redirect(home)
        if len(held) == 1 and side.passkey_stands(person.who):
            return side.home_page(request, session, 409, side.tr(request)(LAST))
        side.store.remove_passkey(person.who, ident)
        log.info("an %s removed a passkey", side.kind)
        side.event("passkey_removed", person.name, actor=person.name)
        side.changed(person.who, "passkey_removed")
        return side.redirect(f"{home}?m=passkey_removed")
