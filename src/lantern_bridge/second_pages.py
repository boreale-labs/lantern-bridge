# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The pages of the second factor, the same for an operator (`/admin/me`) and for the holder of an account
(`/account/security`): the code asked after the password, turning it on and off, the recovery codes, and the fresh
check before a sensitive change.

`Side` is what differs between the two: how a page is drawn, who is signed in, and what counts the tries. The passkeys
stand beside it (`passkey_pages.py`). The templates (`two_factor.html`, `login_code.html`, `confirm.html`) extend the
`base.html` of whichever side shows them.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any, ClassVar

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from lantern.server.pairing import Limiter

from lantern_bridge import qr, second
from lantern_bridge.passkeys import Keyring, PasskeyError, Site, read
from lantern_bridge.second import STEP_SECONDS, Gate, Step, Steps

log = logging.getLogger("lantern_bridge.second")

COOKIE = "lb_step"
#: What a passkey is asked for on the pages where nobody is signed in yet.
SIGN_IN = "sign-in"
#: Why the pages say that a sign-in has to start again.
LATE = "This sign-in took too long or was tried too often: type your password again."


@dataclass(slots=True)
class Person:
    """Who is signed in, whichever side they are on."""

    who: Any  # what the store knows them by: a name, or an account
    name: str
    csrf: str
    gate: Gate
    password: bool  # whether they have a password here, to be asked again
    outside: bool  # signed in by something else than a password of the bridge
    asked: bool = False  # a trusted proxy says who is there at every request: there is nothing to ask again


@dataclass
class Side:
    kind: str  # "operator" or "account"
    root: str  # "/admin" or "/account"
    base: str  # where the pages of the second factor are
    keys: str  # and those of the passkeys
    home: str  # the page that leads to them
    session_cookie: str
    store: Keyring[Any]
    server: Callable[[], str]
    plan: Callable[[], Any]
    #: The session, the form and the refusal of a request, as the side checks them, and the person of that session.
    authed: Callable[[Request], Awaitable[tuple[Any, dict[str, str], Response | None]]]
    person: Callable[[Any], Person]
    find: Callable[[str], Any]  # who has this name now, or None
    show: Callable[..., Response]  # (request, session or None, template, status, **context)
    redirect: Callable[[str], Response]
    cookie: Callable[[Response, Request, str, str | None], None]
    own_form: Callable[[Request], bool]
    form: Callable[[Request], Awaitable[dict[str, str]]]
    old_form: Callable[[Request], Response]
    unsafe: Callable[[Request], Response | None]
    enter: Callable[[Request, Any, Step], Response]  # opens the session, once the code is right
    #: The password: seconds to wait before a try, whether it is right, and a wrong one to count.
    spend: Callable[[Request, str], float]
    proves: Callable[[Any, str], Awaitable[bool]]
    miss: Callable[[Request, str], None]
    tr: Callable[[Request], Callable[..., str]]
    event: Callable[..., None]
    changed: Callable[[Any, str], None]  # tells the person, on their devices, that their way in changed
    again: Callable[[], str | None]  # where one signs in again with the single sign-on
    #: Passkeys: where the request is, whether the bridge's own ways in are open, who sends it, where its sign-in leads,
    #: and the two pages that say what went wrong.
    site: Callable[[Request], Site | None]
    local: Callable[[], bool]
    address: Callable[[Request], str]
    ahead: Callable[[Request], str]
    sign_in_page: Callable[..., Response]  # (request, status, error, **context)
    home_page: Callable[[Request, Any, int, str], Response]
    #: Whether this person runs the bridge: an account that holds a role answers to the rule of the operators on both
    #: sides, or signing in by its own pages would be the way round it. None: everybody here is of `kind`.
    kind_of: Callable[[Any], str] | None = None
    steps: Steps = field(default_factory=Steps)
    #: Wrong codes, per person. Only who has the password, or an open session, gets to try one.
    codes: Limiter = field(default_factory=lambda: Limiter(10, 900.0))
    #: Passkeys that opened nothing, per address: nothing is guessed there, but each costs a look at the file.
    passkeys: Limiter = field(default_factory=lambda: Limiter(20, 300.0))

    PASSKEY_REFUSED: ClassVar[str] = "The passkey was not accepted. Try again, or sign in another way."

    def kind_for(self, who: Any) -> str:
        return self.kind_of(who) if self.kind_of is not None and who is not None else self.kind

    def due(self, person: Person) -> date | None:
        """From when this person must have a second factor; None when they do not, or have one. A passkey is one: it is
        something they hold, and it checks who holds it."""
        day = None if person.outside or not person.password else second.due(self.plan(), self.kind_for(person.who))
        if day is None or self.store.second(person.who).on or self.store.passkeys(person.who):
            return None
        return day

    def must(self, person: Person) -> bool:
        """Whether nothing else opens before they set one up."""
        day = self.due(person)
        return day is not None and day <= date.today()

    def notices(self, person: Person) -> dict[str, Any]:
        """What every page says at its top."""
        due, found = self.due(person), self.store.second(person.who)
        return {
            "told": [
                {**one, "day": date.fromtimestamp(one["at"]).isoformat()}
                for one in self.store.told(person.who)
                if isinstance(one.get("at"), (int, float))
            ],
            "second": found,
            "second_since": date.fromtimestamp(found.since).isoformat() if found.since is not None else None,
            "second_base": self.base,
            "keys_base": self.keys,
            "second_required": second.due(self.plan(), self.kind_for(person.who)) is not None,
            "second_due": due.isoformat() if due is not None and due > date.today() else None,
        }

    def too_many(self, request: Request, wait: float) -> str:
        return self.tr(request)("Too many tries: wait {wait} s.", wait=f"{wait:.0f}")

    def try_code(self, request: Request, who: Any, name: str, typed: str) -> str | None:
        """What is wrong with this code, in the reader's words; None when it served. No `await` in here: many at once
        get no more tries than one after the other."""
        if wait := self.codes.wait(name):
            return self.too_many(request, wait)
        served = self.store.try_code(who, typed)
        if served is None:
            self.codes.record(name)
            log.warning("a wrong second factor for an %s of the pages", self.kind)
            if self.codes.wait(name):
                self.event("signin_blocked", "", "too many wrong codes")
            return self.tr(request)(second.WRONG)
        if served == "recovery":
            self.event("recovery_used", name)
        return None

    # -- the passkeys (their own pages: `passkey_pages.py`) ----------------------------------------------------------

    def passkey_stands(self, who: Any) -> bool:
        """Whether a passkey is all this person has where a second factor is compulsory: their password alone must not
        open anything then."""
        return (
            second.must(self.plan(), self.kind_for(who))
            and not self.store.second(who).on
            and bool(self.store.passkeys(who))
        )

    def only_passkey(self, request: Request, who: Any) -> bool:
        """Whether a change is confirmed with a passkey and not with the password, which would prove too little."""
        at = self.site(request)
        return self.passkey_stands(who) and at is not None and any(one.rp == at.rp for one in self.store.passkeys(who))

    def asks_more(self, who: Any, outside: bool = False) -> bool:
        """Whether a sign-in goes on with a second step. `outside`: it came by the single sign-on."""
        return self.store.second(who).on or (not outside and self.passkey_stands(who))

    def passkey_sign_in(self, request: Request) -> str | None:
        """What a sign-in page asks the browser for; None where no passkey opens anything."""
        at = self.site(request) if self.local() else None
        return self.store.ask(at, SIGN_IN) if at is not None and self.store.any_passkey(at.rp) else None

    def passkey_of(self, request: Request, who: Any, purpose: str) -> str | None:
        """The same for one person, whose passkeys are named to the browser; None when none of them serves here."""
        at = self.site(request)
        here = at is not None and any(one.rp == at.rp for one in self.store.passkeys(who))
        return self.store.ask(at, purpose, who) if at is not None and here else None

    @staticmethod
    def step(who: str, ahead: str) -> Step:
        """A sign-in that has nothing left to prove."""
        return Step(who, "", "passkey", time.monotonic() + STEP_SECONDS, ahead)

    # -- after the password ----------------------------------------------------------------------------------------

    def ask_code(self, request: Request, who: Any, name: str, source: str, **how: Any) -> str:
        """Begins the second step of a sign-in: the value of its cookie. The page is `login/code`."""
        return self.steps.begin(name, self.store.mark(who), source, **how)

    # -- a fresh check ----------------------------------------------------------------------------------------------

    async def checked(
        self, request: Request, session: Any, fields: dict[str, str]
    ) -> tuple[dict[str, str], Response | None]:
        """The form to go on with, or the page that asks for the password or the code first. The form waits in memory
        and goes on once, as it was sent."""
        person, path = self.person(session), request.url.path
        held = fields.get("held")
        if held is None:
            if person.gate.fresh or person.asked:
                return fields, None
            return {}, self.confirm(request, session, person.gate.hold(path, fields))
        if not person.gate.waiting(held, path):
            return {}, self.old_form(request)
        if "credential" in fields:
            at = self.site(request)
            try:
                if at is None:
                    raise PasskeyError("no passkey serves at this address")
                self.store.try_passkey(person.who, at, read(fields["credential"]), self._confirming(person))
            except PasskeyError as error:
                log.warning("a passkey did not confirm a change: %s", error)
                return {}, self.confirm(request, session, held, 400, self.tr(request)(self.PASSKEY_REFUSED))
        elif self.store.second(person.who).on:
            problem = self.try_code(request, person.who, person.name, fields.get("code", ""))
            if problem is not None:
                return {}, self.confirm(request, session, held, 400, problem)
        elif person.password and not self.only_passkey(request, person.who):
            if wait := self.spend(request, person.name):
                return {}, self.confirm(request, session, held, 429, self.too_many(request, wait))
            if not await self.proves(person.who, fields.get("password", "")):
                self.miss(request, person.name)
                return {}, self.confirm(
                    request, session, held, 400, self.tr(request)("The current password is not right.")
                )
        else:
            return {}, self.confirm(request, session, held)
        if not person.gate.waiting(held, path):  # the same page sent twice: the other one went on with it
            return {}, self.old_form(request)
        return person.gate.release(held), None

    def _confirming(self, person: Person) -> str:
        return f"confirm:{self.kind}:{person.csrf}"

    def confirm(
        self, request: Request, session: Any, held: str, status: int = 200, error: str | None = None
    ) -> Response:
        person = self.person(session)
        return self.show(
            request,
            session,
            "confirm.html",
            status,
            error=error,
            held=held,
            action=request.url.path,
            person=person.name,
            by_code=self.store.second(person.who).on,
            by_password=person.password and not self.only_passkey(request, person.who),
            passkey=self.passkey_of(request, person.who, self._confirming(person)) if person.password else None,
            sign_in_again=self.again(),
            back=self.home,
        )


def mount(router: APIRouter, side: Side) -> None:
    """Adds the pages to a router whose prefix is `side.root`."""
    here = side.base.removeprefix(side.root)

    # -- the code of a sign-in -----------------------------------------------------------------------------------------

    def waiting(request: Request) -> tuple[str, Step, Any] | None:
        token = request.cookies.get(COOKIE)
        step = side.steps.get(token)
        who = side.find(step.who) if step is not None else None
        if token is None or step is None or who is None or side.store.mark(who) != step.mark:
            side.steps.end(token)
            return None
        return token, step, who

    def code_page(request: Request, step: Step, status: int = 200, error: str | None = None, **more: Any) -> Response:
        who = side.find(step.who)
        return side.show(
            request,
            None,
            "login_code.html",
            status,
            error=error,
            person=step.who,
            login=f"{side.root}/login",
            by_code=side.store.second(who).on,
            passkey=side.passkey_of(request, who, SIGN_IN),
            sites=sorted({one.rp for one in side.store.passkeys(who)}),
            **more,
        )

    @router.get("/login/code")
    async def code_form(request: Request) -> Response:
        if (refused := side.unsafe(request)) is not None:
            return refused
        found = waiting(request)
        return code_page(request, found[1]) if found is not None else side.redirect("/login?late=1")

    @router.post("/login/code")
    async def code_post(request: Request) -> Response:
        if (refused := side.unsafe(request)) is not None:
            return refused
        if not side.own_form(request):
            return side.old_form(request)
        fields = await side.form(request)
        found = waiting(request)
        if found is None:
            return side.redirect("/login?late=1")
        token, step, who = found
        problem = side.try_code(request, who, step.who, fields.get("code", ""))
        if problem is not None:
            if side.steps.missed(token):
                return side.redirect("/login?late=1")
            return code_page(request, step, 401, problem, recovering="recovery" in fields)
        side.steps.end(token)
        response = side.enter(request, who, step)
        side.cookie(response, request, COOKIE, None)
        return response

    # -- one's own -----------------------------------------------------------------------------------------------------

    def own_page(request: Request, session: Any, status: int = 200, error: str | None = None, **more: Any) -> Response:
        person = side.person(session)
        secret = person.gate.enrolling
        setup: dict[str, Any] = {}
        if secret is not None and "codes" not in more:
            label = f"{person.name} (admin)" if side.kind == "operator" else person.name
            link = second.address(secret, label, second.issuer(side.server()))
            setup = {
                "link": link,
                "qr": qr.draw(link),
                "secret": " ".join(secret[n : n + 4] for n in range(0, len(secret), 4)),
            }
        return side.show(
            request,
            session,
            "two_factor.html",
            status,
            error=error,
            person=person.name,
            home=side.home,
            setup=setup,
            forced=side.must(person),
            passkey_too=side.site(request) is not None,
            **more,
        )

    @router.get(here)
    async def own(request: Request) -> Response:
        session, _, refused = await side.authed(request)
        if refused is not None or session is None:
            return refused or side.redirect("/login")
        person = side.person(session)
        if side.store.second(person.who).on or not person.password:
            return side.redirect(side.home.removeprefix(side.root))
        return own_page(request, session)

    @router.post(f"{here}/start")
    async def start(request: Request) -> Response:
        session, _, refused = await side.authed(request)
        if refused is not None or session is None:
            return refused or side.redirect("/login")
        person = side.person(session)
        if person.password and not side.store.second(person.who).on:
            person.gate.enrolling = second.new_secret()
        return side.redirect(here)

    @router.post(here)
    async def turn_on(request: Request) -> Response:
        session, fields, refused = await side.authed(request)
        if refused is not None or session is None:
            return refused or side.redirect("/login")
        person, t = side.person(session), side.tr(request)
        secret = person.gate.enrolling
        if secret is None:  # nothing is being set up: the page says where one stands
            return side.redirect(here)
        typed = fields.get("code", "")
        codes = None
        with second.sealed() as problems:
            codes = side.store.turn_on(person.who, secret, typed, request.cookies.get(side.session_cookie))
        if codes is None:
            said = t(problems[0]) if problems else t(second.WRONG)
            if not problems and (minutes := second.drift(secret, typed)) is not None:
                said = t(
                    "This code is for another time: the clock of the bridge and the one of your device differ by about "
                    "{minutes} min. Set them right, then try again.",
                    minutes=minutes,
                )
            return own_page(request, session, 500 if problems else 400, said)
        person.gate.enrolling = None
        log.info("an %s turned two-factor sign-in on", side.kind)
        side.event("second_on", person.name, actor=person.name)
        side.changed(person.who, "second_on")
        return own_page(request, session, codes=codes, fresh=True)

    @router.post(f"{here}/codes")
    async def renew(request: Request) -> Response:
        session, _, refused = await side.authed(request)
        if refused is not None or session is None:
            return refused or side.redirect("/login")
        person = side.person(session)
        codes = side.store.new_codes(person.who)
        if codes is None:
            return side.redirect(here)
        log.info("an %s made new recovery codes", side.kind)
        side.event("recovery_renewed", person.name, actor=person.name)
        return own_page(request, session, codes=codes, fresh=False)

    @router.post(f"{here}/off")
    async def turn_off(request: Request) -> Response:
        session, _, refused = await side.authed(request)
        if refused is not None or session is None:
            return refused or side.redirect("/login")
        person = side.person(session)
        home = side.home.removeprefix(side.root)
        if second.due(side.plan(), side.kind_for(person.who)) is not None:  # the page has no such button then
            raise HTTPException(409)
        if side.store.turn_off(person.who, request.cookies.get(side.session_cookie)):
            log.info("an %s turned two-factor sign-in off", side.kind)
            side.event("second_off", person.name, actor=person.name)
            side.changed(person.who, "second_off")
        return side.redirect(f"{home}?m=second_off")

    @router.post(f"{here}/read")
    async def read(request: Request) -> Response:
        """What was told is read: it goes from the top of the pages."""
        session, fields, refused = await side.authed(request)
        if refused is not None or session is None:
            return refused or side.redirect("/login")
        side.store.read(side.person(session).who)
        ahead = fields.get("next", "")
        good = ahead.startswith(side.root + "/") and "//" not in ahead and "\\" not in ahead
        return side.redirect(ahead.removeprefix(side.root) if good else "")
