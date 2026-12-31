# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Who gets in the API. Two steps, and no way around them:

- ``Gate``, before anything is read: the address of the client, the name it calls the bridge by, and HTTPS;
- ``Door``, on every route: the token, where it comes from when it is limited to some addresses, how often it calls,
  whose it is, and the right the route asks for.

A cookie opens nothing here, and no answer lets a page of another site read it (no CORS). A token is taken from the
``Authorization`` header only, never from an address, which ends up in logs.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from fastapi import Request
from fastapi.responses import JSONResponse
from lantern.server.accounts import User
from lantern.server.http import ProblemError
from lantern.server.pairing import slow_down

from lantern_bridge.admin import netguard
from lantern_bridge.api import addresses
from lantern_bridge.api.limits import Counted, Limits
from lantern_bridge.api.rights import ACCOUNTS, MEMBER_RIGHTS, RIGHTS, SOURCES, for_member
from lantern_bridge.api.tokens import Token, TokensOff, TokenStore

if TYPE_CHECKING:
    from lantern_bridge.accounts import BridgeAccounts
    from lantern_bridge.admin import Admin
    from lantern_bridge.config import Config

REALM = 'Bearer realm="lantern-bridge"'
log = logging.getLogger("lantern_bridge.api")
#: On every answer. Nothing here is a page: a browser that is made to open one runs nothing of it.
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}
_RAW_HEADERS = [(name.lower().encode(), value.encode()) for name, value in HEADERS.items()]


def problem(error: ProblemError) -> JSONResponse:
    return JSONResponse(
        error.document(),
        error.status,
        headers={"Cache-Control": "no-store", **error.headers},
        media_type="application/problem+json",
    )


class Gate:
    """The ASGI layer around the API."""

    def __init__(self, app: Any, config: Config, admin: Admin) -> None:
        self.app, self.config, self.admin = app, config, admin

    def refusal(self, request: Request) -> ProblemError | None:
        # as for the pages: a proxy the settings do not name makes the whole internet look local by its address, but
        # not by the name it is called by
        local = self.admin.reachable(request) and netguard.host_ok(request.headers.get("host"), self.config.admin_hosts)
        if local:
            return None
        if self.config.api.lan_only:
            return ProblemError(403, "forbidden", "This API answers on the local network only.")
        if request.url.scheme != "https":
            return ProblemError(403, "https_required", "Outside the local network, this API answers over HTTPS only.")
        return None

    async def __call__(
        self, scope: Any, receive: Callable[[], Awaitable[Any]], send: Callable[[Any], Awaitable[None]]
    ) -> None:
        async def dressed(message: Any) -> None:
            if message["type"] == "http.response.start":
                message = {**message, "headers": [*message["headers"], *_RAW_HEADERS]}
            await send(message)

        if scope["type"] == "http" and (refused := self.refusal(Request(scope))) is not None:
            await problem(refused)(scope, receive, dressed)
            return
        await self.app(scope, receive, dressed)


class LacksRight(ProblemError):
    """A good token that may not do this: the journal is told (`Door.tell`)."""

    def __init__(self, detail: str, right: str, headers: dict[str, str] | None = None) -> None:
        super().__init__(403, "forbidden", detail, headers=headers or {})
        self.right = right


@dataclass(frozen=True, slots=True)
class Caller:
    """Who makes a request, once let in."""

    token: Token
    #: The member whose token it is: a route shows them what their own console would, and nothing else. None: the
    #: bridge's own.
    account: User | None
    rights: tuple[str, ...]
    counted: Counted = field(default_factory=lambda: Counted(()))
    address: str = ""  # where it came from
    #: What the token is limited to, for the routes to keep to. None: no limit of that kind. Empty: nothing is left.
    sources: frozenset[str] | None = None
    accounts: frozenset[str] | None = None

    def sees(self, account: str | None) -> bool:
        """Whether an account is one its token may know of."""
        return self.accounts is None or account in self.accounts

    @property
    def actor(self) -> str:
        """Who did it, for the journal."""
        return f"API: {self.token.name}"


def _refused(detail: str) -> ProblemError:
    return ProblemError(401, "unauthorized", detail, headers={"WWW-Authenticate": f'{REALM}, error="invalid_token"'})


class Door:
    def __init__(
        self,
        tokens: TokenStore,
        accounts: BridgeAccounts,
        member_rights: Collection[str],
        address: Callable[..., str],
        *,
        limits: Limits | None = None,
        blocked: Callable[[], None] = lambda: None,
        refused: Callable[[Token, str], None] = lambda _token, _why: None,
    ) -> None:
        """`limits`: what was counted until now, by the server before a change of the settings. `blocked`: called when
        an address gave too many wrong tokens; `refused`: once a day for a token and a kind of refusal, with what was
        refused (``right library.read``, ``address 192.0.2.9``)."""
        self.tokens, self.accounts, self.member_rights, self.address = tokens, accounts, member_rights, address
        self.limits, self.blocked, self.refused = limits or Limits(), blocked, refused

    def needs(
        self, right: str | None, *, members: bool = False, heavy: bool = False, keeps: Collection[str] = ()
    ) -> Callable[[Request], Caller]:
        """The check of a route: the right it asks for (None: any token that is good). `members`: whether a member's
        token is let in too; the route then keeps to what is that member's (`Caller.account`). `heavy`: whether it is
        counted among the few of these a token may make. `keeps`: the limits (`rights.BOTH`) the route keeps to, or has
        nothing to do with: a token with any other is not let in, so that a new route is closed until it says."""
        if right is not None and right not in RIGHTS:
            raise ValueError(f"no such right: {right}")
        if members and right is not None and right not in MEMBER_RIGHTS:
            raise ValueError(f"no member may have the right {right}")

        def check(request: Request) -> Caller:
            caller = self.enter(request, heavy=heavy)
            if caller.account is not None and not members:
                raise ProblemError(403, "forbidden", "A member's token does not open this.")
            if right is not None and right not in caller.rights:
                self.tell(caller.token, "right", right)
                raise LacksRight(
                    f"This token lacks the right {right}.",
                    right,
                    headers={"WWW-Authenticate": f'{REALM}, error="insufficient_scope", scope="{right}"'},
                )
            limits = ((SOURCES, caller.sources), (ACCOUNTS, caller.accounts))
            if closed := [kind for kind, limit in limits if limit is not None and kind not in keeps]:
                self.tell(caller.token, "limit", request.scope["route"].path)
                raise ProblemError(
                    403,
                    "forbidden",
                    f"This token is limited to some {' and '.join(closed)}: this address tells of more than them.",
                )
            return caller

        return check

    def enter(self, request: Request, *, heavy: bool = False) -> Caller:
        given = request.headers.getlist("authorization")
        scheme, _, secret = (given[0] if len(given) == 1 else "").partition(" ")
        if scheme.lower() != "bearer" or not (secret := secret.strip()):
            raise ProblemError(
                401, "unauthorized", "Send a token: Authorization: Bearer …", headers={"WWW-Authenticate": REALM}
            )
        try:
            token = self.tokens.find(secret)
        except (TokensOff, sqlite3.Error):
            raise ProblemError(503, "unavailable", "The tokens cannot be read.") from None
        address = self.address(request)
        if token is None:
            wait, tell = self.limits.missed(netguard.counted_by(address))
            if tell:
                log.warning("too many wrong tokens from %s", address)
                self.blocked()
            if wait:
                raise slow_down(wait, "Too many wrong tokens from this address.")
            raise _refused("No such token: it is wrong, or it was revoked.")
        if not token.expired() and not addresses.allows(token.networks, address):
            # counted for the address alone: whoever copied a token takes nothing from what its owner may ask
            self.limits.turned_away(netguard.counted_by(address))
            self.tell(token, "address", address)
            raise ProblemError(403, "forbidden", "This token is not taken from this address.")
        counted = self.limits.count(token.id, token.account, netguard.counted_by(address), heavy=heavy)
        if token.expired():
            raise _refused("This token has expired.")
        caller = self._member(token) if token.member else self._bridge(token)
        self.tokens.note(token, address)
        return replace(caller, counted=counted, address=address)

    def tell(self, token: Token, kind: str, what: str) -> None:
        """A refusal of a token that is good, for the journal."""
        if self.limits.first_refusal(token.id, kind):
            self.refused(token, f"{kind} {what}")

    def again(self, caller: Caller) -> Caller | None:
        """What a caller let in a while ago may do now, for an answer that lasts; None when it would not get in."""
        try:
            token = self.tokens.get(caller.token.id)
            if token is None or token.expired() or not addresses.allows(token.networks, caller.address):
                return None
            if token.limited:  # nothing that lasts keeps to a limit
                return None
            now = self._member(token) if token.member else self._bridge(token)
            return replace(now, address=caller.address)
        except (TokensOff, sqlite3.Error, ProblemError):
            return None

    def _bridge(self, token: Token) -> Caller:
        """A token of the bridge, with what it is limited to as things are now."""
        accounts = None
        if token.accounts:  # one deleted since, or another of its name, is not it
            found = {name: self.accounts.user(name) for name in token.account_names}
            accounts = frozenset(
                name for name, made in token.accounts if (user := found[name]) is not None and user.created == made
            )
        return Caller(
            token,
            None,
            token.rights,
            sources=frozenset(token.sources) if token.sources else None,
            accounts=accounts,
        )

    def _member(self, token: Token) -> Caller:
        """A member's token, at what the account and the settings allow right now."""
        user = self.accounts.user(token.account)
        if user is None or user.created != token.account_created:
            raise _refused("The account of this token is gone.")
        if user.state != "active":
            raise ProblemError(403, "account_frozen", "This account may do nothing for now.", title="Account frozen")
        if not self.member_rights:
            raise ProblemError(403, "forbidden", "This server takes no token of its members.")
        most = for_member(user.scopes, self.member_rights)
        return Caller(token, self._capped(user), tuple(r for r in token.rights if r in most))

    def _capped(self, user: User) -> User:
        """This member under the strictest age limit there is on them, as their feeds are."""
        return replace(user, rating_cap=self.accounts.strictest_cap(user))
