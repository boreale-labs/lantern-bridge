# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The routes of the accounts' own pages. What they hold to:

- HTTPS, or the machine itself: a password never crosses a network in clear;
- a session opens the pages of its own account and nothing else: every device, line and right is looked up through
  the account of the session, never through a name or an id the browser sends alone;
- a person approves a device for themselves only, within the rights of their account, and never the scope ``admin``;
- wrong passwords and codes are counted before they are checked, per address and per name.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
import re
import secrets
import sqlite3
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import partial
from importlib import resources
from typing import Any
from urllib.parse import quote, unquote, urlencode

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from jinja2 import ChoiceLoader, Environment, PackageLoader, PrefixLoader, select_autoescape
from lantern import ratings
from lantern import signatures as sig
from lantern.http import Headers
from lantern.server.accounts import Device, User, key_suspended, typed_code, utc
from lantern.server.http import ProblemError, ServerRequest
from lantern.server.library import Account
from lantern.server.pairing import Limiter, Pending
from lantern.server.sqlite_sync import SqliteSync
from lantern.server.title_requests import StoredRequest

from lantern_bridge import composer, console_history, kept_lists, links, notice_pages, tls, wish_list, wish_releases
from lantern_bridge.account import export, family_pages, game_saves, own_network, picks, places, sends, upcoming
from lantern_bridge.account import find as finding
from lantern_bridge.account import game as facts_of
from lantern_bridge.account.diary import Line
from lantern_bridge.account.errors import PeopleSchemaError
from lantern_bridge.account.shelf import NEW_DAYS, ONLY, SORTS, Asked, On, Shelves, on_consoles
from lantern_bridge.account.store import (
    COOKIE,
    SESSION_SECONDS,
    TIED_ELSEWHERE,
    PeopleStore,
    PersonSession,
    too_short,
)
from lantern_bridge.accounts import BridgeAccounts
from lantern_bridge.admin import (
    _HEADERS,
    _STATIC,
    OLD_FORM,
    Admin,
    compiled,
    is_loopback,
    maintenance_page,
    nav,
    netguard,
    opening,
    pair_code,
    permissions,
    picture,
    signin,
    title_page,
    tokens,
    words,
)
from lantern_bridge.admin.auth import OUTSIDE
from lantern_bridge.admin.i18n import COOKIE as LANG_COOKIE
from lantern_bridge.admin.i18n import HTML_LANG, LANGUAGES, NAMES, counter, flag, marked
from lantern_bridge.api import BASE as API_BASE
from lantern_bridge.api.tokens import LIFETIMES, MAX_MEMBER, TokenError, TokensOff
from lantern_bridge.app_backups import PART_NAMES, app_names
from lantern_bridge.atlas import genres_of
from lantern_bridge.catalog import BUZZ, PRESS, TRENDING, TitleInfo
from lantern_bridge.config import ATLAS_SITE, TELEMETRY_SECTIONS, parse_mailbox
from lantern_bridge.feeds import routes as feeds
from lantern_bridge.feeds.store import LIBRARY, Feed, FeedError, FeedsOff
from lantern_bridge.fleet import KEEP_DAYS
from lantern_bridge.follows import GAME, MOST, SERIES, Follow, game_id, matching
from lantern_bridge.game_requests import OPEN
from lantern_bridge.mail import FAILS as MAIL_FAILS
from lantern_bridge.mail import RESET
from lantern_bridge.mail.store import Person as Letters
from lantern_bridge.messages import PER_PAGE, Desk, refusal, typed
from lantern_bridge.notice_events import network, reader_of
from lantern_bridge.notices import Notices
from lantern_bridge.passkey_pages import card as passkey_card
from lantern_bridge.passkey_pages import mount as mount_passkeys
from lantern_bridge.people import holds_of
from lantern_bridge.pickups import LIMITS as PICKUPS
from lantern_bridge.rankings import DOWNLOADED, most_downloaded
from lantern_bridge.second import STEP_SECONDS
from lantern_bridge.second_pages import COOKIE as STEP_COOKIE
from lantern_bridge.second_pages import LATE, Person, Side
from lantern_bridge.second_pages import mount as mount_second
from lantern_bridge.service_status import DOWN, PART
from lantern_bridge.suspending import messages_open
from lantern_bridge.telemetry import SECTION_NAMES, Sheet, own

log = logging.getLogger("lantern_bridge.account")

_THEME_COOKIE = "lb_theme"
_OIDC_COOKIE = "lb_account_oidc"
#: Tells a browser that signed in before from a new one, which the account is told of by e-mail.
_KNOWN_COOKIE = "lb_account_known"
#: The code of the device to approve, kept while its person signs in.
_PAIR_COOKIE = "lb_account_pair"
#: The game a web site led to, likewise.
_GAME_COOKIE = "lb_account_game"
#: The web site that asked for the list of games, likewise.
_SHARE_COOKIE = "lb_account_share"
#: The web site that asked to keep a list here, likewise.
_LIST_COOKIE = "lb_account_list"
#: What waits for a sign-in: one at a time, the last asked for.
_WAITING = (_PAIR_COOKIE, _GAME_COOKIE, _SHARE_COOKIE, _LIST_COOKIE)
_HOME = ("localhost", "127.0.0.1", "::1")
_NEW = 8  # games on the first page, under what is new
_SERIES = 12  # those of its series, on the page of a game
_PAGE = 100  # lines of activity on one page
_LOCKED = "The accounts' pages are off: people.json comes from a newer version of lantern-bridge or cannot be read."
#: An account may hold it, but it is given by an operator: a password of these pages must not lead to it.
OPERATORS_ONLY = "admin"
#: What each scope lets a device do, in words.
RIGHTS = {
    "library": "Browse the library and download from it",
    "saves": "Back up and restore saves",
    "cheats": "Read cheats",
    "cheats.write": "Write cheats",
    "requests": "Ask for games",
    "sync.read": "Read what is synced between devices",
    "sync.write": "Sync between devices",
    "account": "See this account, its devices and its activity",
    "messages": "Write to the people who run the server, and read their messages",
    "app_backups": "Keep encrypted backups of what the console's apps hold",
    "pickups": "Send games to your consoles, and take those sent to this one",
    "groups": "Share the time played between your consoles",
    "admin": "Administer the server from an app",
}
KINDS = {
    "signed_in": "Signed in",
    "signed_out": "Signed out",
    "download": "Download",
    "save": "Save backup",
    "request": "Game request",
}
#: What happened to the device, on the lines that tell of no game.
ABOUT = {"signed_in": "Device paired", "signed_out": "Device revoked"}
#: What a feed of the library may tell of, as the page says it.
FEED_PARTS = {"base": "Games", "update": "Updates", "dlc": "DLC"}
#: What a search among what to follow shows.
FOUND, FOUND_SERIES = 20, 8
PARTS = {"base": "Game", "update": "Update", "dlc": "DLC", "homebrew": "Homebrew"}
_DONE = {
    "renamed": "Device changed.",
    "pick_hidden": "That game is not suggested to you any more.",
    "picks_off": "Suggestions are off. My account brings them back.",
    "picks_on": "Suggestions are on your home page again.",
    "picks_again": "The games you put aside may be suggested again.",
    "list_erased": "The list is erased here. The site still has it in the browsers where you used it.",
    "pass_used": "It has a fast pass: it goes before the others, this time.",
    "pass_late": "No pass was used: its turn came, or none is left.",
    "signed_out": "The device is signed out: it has to pair again.",
    "paired": "Approved: the device connects by itself in a few seconds.",
    "refused": "Refused: the device was told.",
    "feed_deleted": "The feed is deleted: nothing answers at its address any more.",
    "message_sent": "Message sent.",
    "message_answered": "Your answer is sent.",
    "views_on": "From now on, they know which messages you saw.",
    "views_off": "Stopped: what was said of the messages you saw is erased.",
    "message_removed": "The message is removed from your view.",
    "erased": "Your activity was erased.",
    "backup_erased": "The backup was erased.",
    "backups_erased": "Your apps' backups were erased.",
    "save_erased": "The save was erased.",
    "saves_erased": "Your game saves were erased.",
    "request_withdrawn": "The request is withdrawn.",
    "request_made": "The request is sent. Its answer will be on the page of your requests.",
    "game_sent": "The game is sent.",
    "game_sent_some": "The game is sent, but not to every console you chose: the others cannot take it now.",
    "send_cancelled": "Cancelled: the console will not come for it.",
    "sends_cancelled": "Cancelled: no console will come for it.",
    "send_removed": "Removed from this page.",
    "sends_cleared": "What is over was removed from this page.",
    "wish_added": "The game is in your wishes.",
    "wish_removed": "The game is no longer in your wishes.",
    "wish_full": "Your wishes are full: remove some first.",
    "followed": "You follow it. What is new for it is on My notifications.",
    "unfollowed": "You no longer follow it.",
    "request_removed": "The request is removed from your page.",
    "telemetry_unchosen": "Stopped: nobody chooses you by what this console shares any more.",
    "downloads_stopped": "Stopped: this server no longer reads what this console downloaded.",
    "rankings_stopped": "Stopped: your games leave the rankings at the next count, within a week.",
    "telemetry_stopped": "Stopped, and what this server had of it was erased.",
    "password_changed": "Password changed.",
    "account_made": "Your account is made, and tied to your single sign-on. Your rights have not changed.",
    "tied": "Done: this account is tied to your single sign-on.",
    "untied": "Done: your single sign-on no longer opens this account.",
    "address_asked": "A message is on its way to this address: open its link to confirm it.",
    "address_confirmed": "Your address is confirmed.",
    "address_removed": "Your address is erased.",
    "second_off": "Two-factor sign-in is off.",
    "passkey_added": "Passkey added. Next time, sign in with it.",
    "passkey_renamed": "Passkey renamed.",
    "passkey_removed": "Passkey removed: it opens nothing any more.",
    "token_revoked": "The token is revoked: it opens nothing any more.",
    "ended": "Your other sessions were ended.",
    "welcome": "You are signed in. Next time, sign in the same way.",
    **family_pages.DONE,
    **notice_pages.DONE,
}


#: What the sign-in page says to who was led there, by the word in its address.
_LOGIN_NOTES = {
    "out": "You are signed out.",
    "changed": "Password changed.",
    "confirmed": "Your address is confirmed.",
}
_NOT_NOW = "The server could not do it now: try again later."
#: Why a game cannot be sent again, by the reason of the SDK.
_NOT_AGAIN = {
    "title": "This game is not on this server any more.",
    "console": "This console takes no game for now.",
    "rating_cap": "The age limit of this console hides this game.",
    "waiting": "This game is already on its way to this console.",
    "full": "Too many games already wait: cancel some first.",
}
#: The changes a person confirms with their password or their code when the last check is old (see `Side.checked`).
_CONFIRMED = re.compile(
    r"/account/(security/(two-factor/(start|codes|off)|passkeys/(start|remove)|tokens|(sso|proxy)(/remove)?)"
    r"|feeds(/[^/]+/renew)?)"
)
#: These ask for the password of now in their own form. The code comes on top of it, or the provider when there is none.
_ADDRESS = re.compile(r"/account/security/email(/remove)?")


@dataclass(slots=True)
class _Linking:
    code: str
    expires: float


@dataclass(slots=True)
class _Tying:
    """A signed-in account that went to the provider to be tied to who it says they are."""

    name: str
    created: str
    token: str  # the session that asked: the tie is made only while it is still open
    expires: float


def _host(header: str | None) -> str:
    text = (header or "").strip().lower()
    return text[1:].partition("]")[0] if text.startswith("[") else text.partition(":")[0]


class Space:
    """The accounts' own pages. It borrows from the administration what reads a request (address, HTTPS, language)."""

    def __init__(self, admin: Admin, people: PeopleStore, accounts: BridgeAccounts) -> None:
        self.admin, self.people, self.accounts = admin, people, accounts
        self.config, self.runtime, self.lantern = admin.config, admin.runtime, admin.lantern
        self.oidc: signin.OidcSignIn | None = None
        if admin.oidc is not None:  # the same provider, its own way back and its own attempts
            self.oidc = admin.oidc.sibling("/account")
        self.second: Side  # the pages of a person's second factor, set by `mount`
        self.linking: dict[str, _Linking] = {}  # the first-access code each sign-on under way will use
        self.tying: dict[str, _Tying] = {}  # the account each sign-on under way will be tied to
        self.attempts = Limiter(10, 300.0)  # passwords and first-access codes, per address
        self.names = Limiter(30, 900.0)  # passwords, per account
        self.codes = Limiter(10, 600.0)  # pairing codes that name no device, per address (spec § 5.2)
        self.forgotten = Limiter(5, 900.0)  # new passwords asked for, per address
        self.starts = Limiter(20, 300.0)  # single sign-ons begun, per address
        self.making = Limiter(10, 3600.0)  # tokens of the API made, per account: each is a line of the journal
        self.copies = Limiter(6, 3600.0)  # copies of an account's data, per account: each reads all its backups
        self.mail = self.runtime.mail
        self.sends = sends.Sends(self.lantern, accounts, self.runtime)
        self.shelves = Shelves(self.runtime, self.accounts)
        self.hashing = asyncio.Semaphore(2)  # each hash takes 64 MiB: a crowd waits instead of filling the memory
        self.env = Environment(
            loader=ChoiceLoader(
                [
                    PackageLoader("lantern_bridge.account", "templates"),
                    PrefixLoader({"shared": PackageLoader("lantern_bridge.admin", "templates")}),
                    PackageLoader("lantern_bridge.admin", "templates"),  # what the shared ones include
                ]
            ),
            autoescape=select_autoescape(["html"]),
            bytecode_cache=compiled.KEPT,
        )
        self.env.filters.update(admin.env.filters)
        self.env.globals["still"] = admin.env.globals["still"]
        self.env.globals["agreed_names"] = admin.env.globals["agreed_names"]
        self.env.globals["service_names"] = admin.env.globals["service_names"]
        self.env.globals["fingerprint"] = lambda key: sig.short_fingerprint(key) if key else ""

    # -- a request ---------------------------------------------------------------

    def safe(self, request: Request) -> bool:
        """Whether a password may be typed: over HTTPS, or in a browser on the machine itself."""
        return self.admin.secure(request) or (
            is_loopback(self.admin.client(request)) and _host(request.headers.get("host")) in _HOME
        )

    def offered(self, request: Request) -> bool:
        """Whether a page may lead here: the pages are on, somebody can sign in, and this address is a safe one."""
        return self.config.account_pages.enabled and self.people.anyone and self.safe(request)

    @property
    def open_status(self) -> bool:
        """Whether anybody reads the status page, without signing in."""
        return (
            self.config.status_page == "everyone" and self.config.account_pages.enabled and self.people.locked is None
        )

    @property
    def writes(self) -> bool:
        """Whether the server sends e-mail."""
        return self.mail is not None and self.mail.on

    def key(self, request: Request) -> str:
        return netguard.counted_by(self.admin.client(request))

    def token(self, request: Request) -> str | None:
        return request.cookies.get(COOKIE)

    def signed(self, request: Request, touch: bool = True) -> tuple[PersonSession, User] | None:
        """The session of this browser and its account as it is now (deleted, or made again: nobody)."""
        session = self.people.session(request.cookies.get(COOKIE), touch)
        user = self.accounts.user(session.name) if session is not None else None
        if session is None or user is None or user.created != session.created:
            return None
        if session.source == "proxy" and not self.admin.still_said(request, session, user):
            # the trusted proxy opened it: it holds only while the proxy still names that person, on every page
            self.people.close(request.cookies.get(COOKIE))
            return None
        return session, user

    def enter(
        self,
        response: Response,
        request: Request,
        user: User,
        source: str,
        *,
        extra: tuple[str, ...] = (),
        outside: str = "",
    ) -> PersonSession:
        """Opens the session of an account that proved who it is, in place of the one this browser had, and puts its
        cookie in `response`. The same session serves on every page of the bridge. `extra`: the roles the groups of
        somebody from outside give it; `outside`: the name their proxy gave."""
        self.people.close(request.cookies.get(COOKIE))
        token = self.people.open(
            user,
            source,
            address=self.admin.client(request),
            agent=request.headers.get("user-agent", ""),
            extra=extra,
            outside=outside,
        )
        self.cookie(response, request, COOKIE, token, max_age=SESSION_SECONDS, samesite="strict")
        found = self.people.session(token, touch=False)
        if found is None:  # closed by somebody else in the same instant
            raise HTTPException(503, "The session could not be opened: sign in again.")
        return found

    def cookie(self, response: Response, request: Request, name: str, value: str | None, **how: Any) -> None:
        path = "/" if name == COOKIE else "/account"  # the session serves the administration too
        if value is None:
            response.delete_cookie(name, path=path)
        else:
            response.set_cookie(name, value, path=path, httponly=True, secure=self.admin.secure(request), **how)

    def own(self, user: User, t: Callable[..., str]) -> tuple[places.Places, dict[str, int]]:
        """A person's own places, and what the menu marks on them."""
        unread = self.unread(user)
        waits = {"own-messages": unread or 0, "own-me": self.untold(user)}
        return places.build(self.has(user, unread), t), waits

    def page(
        self,
        request: Request,
        template: str,
        who: tuple[PersonSession, User] | None = None,
        status: int = 200,
        *,
        query: str = "",
        **ctx: Any,
    ) -> HTMLResponse:
        """`query`: the part of the address that says what the page shows, which another language or theme keeps."""
        lang = self.admin.lang(request)
        t = self.admin.tr(request)
        mode = request.cookies.get(_THEME_COOKIE)
        path = request.url.path
        mine, waits = self.own(who[1], t) if who else (None, {})
        # the administration, in the same menu, where this account's roles open it and its network reaches it
        session = self.admin.session_of(*who) if who and self.admin.welcome(request) else None
        role = session.role if session else None
        administration = self.admin.menu(role, t)
        badges = self.admin.badges(role) if session else {}
        html = self.env.get_template(template).render(
            session=who[0] if who else None,
            account=who[1] if who else None,
            name=self.config.name,
            server_key=tls.server_key(self.config) or self.runtime.serving_key.found,
            key_read_at=self.runtime.serving_key.host if self.runtime.serving_key.found else "",
            lang=lang,
            htmllang=HTML_LANG[lang],
            mode=mode if mode in ("light", "dark") else "auto",
            languages=[(code, NAMES[code], flag(code)) for code in LANGUAGES],
            # a form answered with a page is not an address to come back to
            here=path if request.method == "GET" and path.startswith("/account/") else "/account",
            query=f"?{query}" if query and request.method == "GET" else "",
            unread=self.unread(who[1]) if who else 0,
            menu=nav.joined(administration, mine, t),
            finds=(mine.pages if mine else []) + administration.pages,
            waits=waits,
            mark=partial(nav.total, badges),
            role_name=self.admin.role_names(t, session)[session.role] if session else "",
            untold=self.admin.events.notices.store.unseen(self.admin.events.operator(session)) if session else 0,
            silent=lambda key: who is not None and notice_pages.silent(self.notices, reader_of(who[1]), key),
            places=mine,
            app_backups=self.keeps(who[1]) if who else False,
            cared=self.runtime.family.care(who[1]) if who and self.runtime.family_on else None,
            paused_by=self.runtime.family.paused_by(who[1]) if who else "",
            message=t(_DONE[request.query_params["m"]]) if request.query_params.get("m") in _DONE else None,
            _=t,
            _n=counter(lang),
            _h=marked(lang),
            **(self.second.notices(self.second.person(who)) if who is not None else {}),
            **ctx,
        )
        return HTMLResponse(html, status_code=status, headers=_HEADERS)

    # -- what a page shows ---------------------------------------------------------

    def may_here(self, request: Request, who: tuple[PersonSession, User], method: str, path: str) -> bool:
        """Whether this person, on their own page, could also make this request of the administration: a page then
        offers it instead of sending them to whoever runs the server, who may well be them."""
        session = self.admin.session_of(*who) if self.admin.welcome(request) else None
        return session is not None and permissions.may(session.role, method, path)

    def may_write(self, user: User) -> bool:
        """Whether the account has its messages open: they are on, it holds the right, and no suspension closed
        them."""
        return self.runtime.messages is not None and messages_open(user)

    def unread(self, user: User) -> int | None:
        """How many messages the account has not read; None when the pages have nothing to say of messages."""
        if self.runtime.messages is None:
            return None
        if not self.may_write(user):
            return 0
        read = self.runtime.messages.read_up_to(user.name)
        quiet = self.lantern.message_parts.quiet  # what an administrator wrote as quiet counts for nothing
        return sum(
            m.sender == "server" and m.seq > read and not (quiet and m.level == "quiet")
            for m in self.lantern.messages_of(user.name)
        )

    @property
    def notices(self) -> Notices:
        return self.admin.events.notices

    def untold(self, user: User) -> int:
        """How many notices of the list the account has not seen."""
        return self.notices.store.unseen(reader_of(user))

    def has(self, user: User, unread: int | None) -> set[str]:
        """The pages this account has a use for, by the key of their tab (places.py)."""
        return {
            key
            for key, on in (
                ("games", self.browses(user)),
                ("wishes", self.wants(user)),
                ("upcoming", self.wants(user) and self.runtime.atlas is not None),
                ("follows", self.watches(user)),
                ("sent", self.sends.on(user)),
                ("requests", self.asks(user)),
                ("messages", unread is not None),
                ("activity", True),
                ("game-saves", self.saves_games(user)),
                ("app-backups", self.keeps(user)),
                ("telemetry", self.shares(user)),
                ("family", self.runtime.family_on and not user.frozen and bool(self.runtime.family.children(user))),
                ("feeds", bool(feeds.available(self, user) or self.feeds(user))),
                ("status", self.config.status_page != "admins"),
            )
            if on
        }

    def browses(self, user: User) -> bool:
        """Whether the account sees the library on its pages, as its consoles do."""
        return self.runtime.games_on and "library" in user.scopes and not user.frozen

    def on(self, user: User) -> dict[str, list[On]]:
        """Where the person has each game, as far as their consoles say it here."""
        return on_consoles([sheet for _, sheet in self.sheets(user)], partial(self.hides, user))

    def sheets(self, user: User) -> list[tuple[str, Sheet]]:
        """What the apps of a person's consoles said here, each with the id of its device."""
        records = self.lantern.telemetry
        if records is None:
            return []
        said = own(records, self.runtime.projection, user.name, partial(self.hides, user))
        return [(entry.device_id, sheet) for entry, sheet in said]

    def icons(self, titles: Sequence[TitleInfo]) -> set[str]:
        """Those of these games whose sheet has an icon."""
        sheets = ((t.title_id, self.runtime.projection.title(t.title_id)) for t in titles)
        return {title_id for title_id, sheet in sheets if sheet is not None and sheet.icon is not None}

    def keeps(self, user: User) -> bool:
        """Whether the pages speak of the apps' backups: the server takes them, or this account still has some."""
        store = self.accounts.app_backups
        return store is not None and (self.config.app_backups.enabled or bool(store.backups(user.name)))

    def saves_games(self, user: User) -> bool:
        """Whether the pages speak of game saves: this account may send some, or has some here."""
        store = self.runtime.own_saves  # the bridge's own list: no AeroFoil is asked for a menu
        return store is not None and ("saves" in user.scopes or bool(store.saves(user.name)))

    def asks(self, user: User) -> bool:
        """Whether the pages speak of the games asked for: this account may ask, or did."""
        store = self.runtime.asks
        return store is not None and ("requests" in user.scopes or bool(store.requests(user.name)))

    @property
    def sync(self) -> SqliteSync | None:
        """The wishes and the installed games, while the service is on. What is kept stays when it is off."""
        return self.accounts.sync if self.runtime.wishes_on else None

    def wants(self, user: User) -> bool:
        """Whether the pages speak of the games wished for: this account may keep some, or did."""
        store = self.sync
        return store is not None and ("sync.write" in user.scopes or bool(wish_list.wishes(store, user.name)))

    def coming(self, user: User, lang: str) -> list[upcoming.Coming]:
        """The games still to come that this account may hear of."""
        atlas = self.runtime.atlas
        if atlas is None:
            return []
        limit = self.accounts.limit(user)
        return upcoming.coming(atlas.announced(), lang, datetime.now(UTC).date(), limit.hides)

    def may_follow(self, user: User) -> bool:
        return self.runtime.wishes_on and self.notices.usable and not user.frozen and "library" in user.scopes

    def watches(self, user: User) -> bool:
        """Whether the pages speak of what a person follows: this account may follow something, or does."""
        had = self.runtime.wishes_on and bool(self.notices.store.follows(reader_of(user)))
        return self.may_follow(user) or had

    def followed(self, user: User) -> set[tuple[str, str]]:
        return {(f.what, f.id) for f in self.notices.store.follows(reader_of(user))}

    def seen_by(self, user: User) -> Callable[[str], bool]:
        """Whether a game of the library may be shown among what to follow: as in the notices, the strictest age limit
        among the account and its consoles holds."""
        limit = self.admin.events.limit(user)
        return lambda title_id: not limit.hides(title_id)

    def to_follow(self, user: User, text: str) -> dict[str, Any]:
        """The games of the library and the series this search finds, each with whether they follow it already."""
        titles, seen, on = self.runtime.browser.catalog().titles, self.seen_by(user), self.followed(user)
        found = [i for i in matching(text, ((t.title_id, t.name) for t in titles.values())) if seen(i)]
        series = self.admin.events.shelf.series()
        listed = matching(text, ((s.id, s.name) for s in series.values()))
        atlas = self.runtime.atlas
        for i in found[:FOUND] if atlas is not None else ():  # and those of the games it finds
            listed += [ident for ident, _ in atlas.series(i)] if atlas is not None else []
        kinds = []
        for one in (series[i] for i in dict.fromkeys(listed) if i in series):
            if games := sum(seen(i) for i in one.games):
                kinds.append({"id": one.id, "name": one.name, "games": games, "on": (SERIES, one.id) in on})
        return {
            "games": [{"id": i, "name": titles[i].name, "on": (GAME, i) in on} for i in found[:FOUND]],
            "series": kinds[:FOUND_SERIES],
            "more": len(found) > FOUND or len(kinds) > FOUND_SERIES,
        }

    def picked(self, user: User) -> list[picks.Pick]:
        """What their home page proposes to them (picks.py)."""
        atlas = self.runtime.projection.atlas
        if atlas is None or not self.browses(user):
            return []
        off, hidden = self.people.suggestions(user)
        if off:
            return []
        downloaded = [x.title_id for x in self.activity(user) if x.kind == "download" and x.title_id is not None]
        followed = [f.id for f in self.notices.store.follows(reader_of(user)) if f.what == GAME]
        played, installed = self.plays(user)
        wished, store = set(), self.sync
        if store is not None:
            wished = {w.title_id for w in wish_list.wishes(store, user.name) if w.platform == "switch"}
            installed |= facts_of.installed(store.read(user.name, "installed", None)[2])
        if not (played or downloaded or followed or installed):
            return []
        shelf = self.shelves.of(user).titles
        return picks.choose(
            shelf,
            partial(self._facts_of, user, shelf),
            atlas.alike,
            self.admin.events.shelf.same,
            played=played,
            owned=[*downloaded, *followed, *sorted(installed)],
            has=wished,
            unwanted=hidden,
            today=date.today(),
        )

    def _facts_of(self, user: User, shelf: Mapping[str, TitleInfo], title_id: str) -> picks.Facts | None:
        """What the suggestions may know of a game, None when this account is not to be told of it."""
        atlas, title = self.runtime.projection.atlas, shelf.get(title_id)
        if atlas is None or (title is None and self.hides(user, title_id)):
            return None
        known = atlas.get(title_id)
        name = title.name if title is not None else self.runtime.atlas_name(title_id)
        if not name:
            return None
        if known is None:
            return picks.Facts(name, title.genres if title is not None else ())
        votes = []
        if (total := known.positive + known.negative) >= 50:
            votes.append(known.positive / total)
        if known.igdb_rating is not None and known.igdb_votes >= 20:
            votes.append(known.igdb_rating / 100)
        renown = atlas.popularity(title_id)
        try:
            release = date.fromisoformat(known.release or "")
        except ValueError:
            release = None
        return picks.Facts(
            name,
            title.genres if title is not None else genres_of(known.genres),
            atlas.series(title_id),
            known.developers,
            renown[0] if renown else 0,
            known.critics or 0,
            sum(votes) / len(votes) if votes else None,
            release,
        )

    def plays(self, user: User) -> tuple[dict[str, int], set[str]]:
        """The minutes of each game in the last weeks, and the games installed, as the person's consoles say them.

        Nothing while the server takes no telemetry (L-5.10-5), nor from an app whose person only agreed to the
        rankings, which read it for nothing else (L-5.10-44)."""
        records = self.lantern.telemetry
        minutes: Counter[str] = Counter()
        installed: set[str] = set()
        if records is None or not records.settings.uses:
            return {}, installed
        said = own(records, self.runtime.projection, user.name, partial(self.hides, user))
        for entry, sheet in said:
            if not set(entry.uses) & {"view", "statistics", "messages"}:
                continue
            for item in sheet.games or ():
                minutes[item.id] += item.minutes or 0
                if item.version is not None:
                    installed.add(item.id)
        return {k: v for k, v in minutes.items() if v}, installed

    def following(self, user: User) -> list[dict[str, Any]]:
        """What they follow, the latest first. A game their age limit hides is shown as one that is not here."""
        titles, seen = self.runtime.browser.catalog().titles, self.seen_by(user)
        series, out = self.admin.events.shelf.series(), []
        for f in self.notices.store.follows(reader_of(user)):
            if f.what == SERIES:
                one = series.get(f.id)
                games = sum(seen(i) for i in one.games) if one is not None else 0
                out.append({"follow": f, "name": one.name if one is not None and games else f.label, "games": games})
                continue
            here = f.id in titles and seen(f.id)
            told = f.id if self.hides(user, f.id) else f.label  # not even the name it was followed under
            name = titles[f.id].name if here else self.runtime.atlas_name(f.id) or told
            link = links.title_query("switch", (f.id,))
            out.append({"follow": f, "name": name, "here": here, "link": link})
        return out

    def here_for(self, user: User, title_id: str) -> TitleInfo | None:
        """A game of the library, as this account may see it. None for one that is not there and for one its age limit
        hides: nothing on a page tells the two apart (spec § 24.1)."""
        if "library" not in user.scopes or self.runtime.projection.title(title_id) is None:
            return None
        return self.shelves.of(user).titles.get(title_id)

    def shared(self, user: User, platform: str) -> list[str]:
        """The games this account sees, for a web site it sends them to (spec § 24.2): in no order that tells
        anything, unless there are too many to send, when what came lately goes first. Never those only a friend's
        bridge has: they are not told outside."""
        if platform != "switch" or not self.browses(user):
            return []
        ids = sorted(i for i in self.shelves.of(user).titles if not self.runtime.projection.borrowed(i))
        if len(ids) <= links.SHARED_LIMIT:
            return ids
        told = set(ids)
        return [*dict.fromkeys([*(i for i in self.shelves.new(user) if i in told), *ids])]

    def name_for(self, user: User, title_id: str) -> str | None:
        """The name this account may be told of a game: never the library's for one it hides."""
        if self.hides(user, title_id):
            return self.runtime.atlas_name(title_id)
        return self.runtime.game_name(title_id)

    def can(self, user: User, platform: str = "switch") -> dict[str, bool]:
        """What the account may do about a game the server lacks."""
        may = not user.frozen and platform == "switch"
        return {
            "wish": may and self.sync is not None and "sync.write" in user.scopes,
            "ask": may and self.runtime.asks is not None and "requests" in user.scopes,
            "follow": may and self.may_follow(user),
        }

    def chosen(
        self, user: User, platform: str, ids: Sequence[str], search: tuple[str, str] = ("", "")
    ) -> list[dict[str, Any]]:
        """What the page of a game shows for the ids a web site gave: those of the library, else one game to wish for
        or ask for, the same whether the library lacks it or hides it. `search`: the game somebody looks for a console
        to send to, and the name they wrote."""
        account, store = user.name, self.sync
        wished = {w.title_id for w in wish_list.wishes(store, account) if w.platform == platform} if store else set()
        asked = {r.title_id for r in self.asked(account) if r.platform == platform and r.status == OPEN}
        can = self.can(user, platform)
        followed, atlas = self.followed(user), self.runtime.atlas
        sending = self.sends.on(user)

        def sent(title_id: str) -> dict[str, Any] | None:
            if not sending:
                return None
            ours = search[0] == title_id
            return {**self.sends.choice(user, platform, title_id, search[1] if ours else ""), "opened": ours}

        def follows(title_id: str) -> dict[str, Any]:
            known = atlas.series(title_id) if atlas is not None and platform == "switch" else []
            return {
                "followed": (GAME, title_id) in followed,
                "series": [{"id": i, "name": name, "on": (SERIES, i) in followed} for i, name in known],
            }

        if platform == "switch" and (found := [t for i in ids if (t := self.here_for(user, i)) is not None]):
            facts, about = self.runtime.projection.atlas, self.about(user, found)
            return [
                {
                    "id": t.title_id,
                    "title": t,
                    "name": t.name,
                    "sheet": (sheet := self.runtime.projection.title(t.title_id)),
                    "icon": sheet is not None and sheet.icon is not None,
                    "shots": len(sheet.screenshots or []) if sheet is not None else 0,
                    "players": facts.player_count(self.runtime.projection.sheet_id(t.title_id))
                    if facts is not None
                    else None,
                    "wished": t.title_id in wished,
                    "asked": False,
                    "can": {**can, "ask": False},
                    "send": sent(t.title_id),
                    **about[t.title_id],
                    **follows(t.title_id),
                }
                for t in found
            ]
        names = {i: self.runtime.atlas_name(i) for i in ids} if platform == "switch" else {}
        one = next((i for i in ids if i in asked), None) or next((i for i in ids if i in wished), None)
        one = one or next((i for i in ids if names.get(i)), ids[0])
        said: dict[str, Any] = {"title": None, "icon": False, "send": None, **follows(one)}
        return [{"id": one, "name": names.get(one), "wished": one in wished, "asked": one in asked, "can": can, **said}]

    def about(self, user: User, found: Sequence[TitleInfo]) -> dict[str, dict[str, Any]]:
        """What the page of a game says beside its sheet, for these games of the library: what there is of each, where
        it stands on the person's consoles, and the others of its series."""
        runtime, store, line = self.runtime, self.sync, self.runtime.line
        atlas, records = runtime.projection.atlas, self.lantern.telemetry
        apps, sheets, devices = runtime.projection.library.apps(), self.sheets(user), self.accounts.devices(user.name)
        installed = store.read(user.name, "installed", None)[2] if store is not None else []
        lines, shelf = self.activity(user), self.shelves.of(user).titles
        said = self.lantern.pickup_consoles(user.name) if self.sends.on(user) else []
        sent = [p for p in self.lantern.pickups_of(user.name) if p.open] if said else []
        first = most_downloaded(records)
        out: dict[str, dict[str, Any]] = {}
        for t in found:
            offered = facts_of.offer(t, apps, runtime.history)
            files = {f.sha256 for f in t.files if f.sha256}
            series = self.admin.events.shelf.series()
            near = [i for s, _ in (atlas.series(t.title_id) if atlas else ()) if s in series for i in series[s].games]
            near = [i for i in dict.fromkeys(near) if i != t.title_id and i in shelf][:_SERIES]
            close = atlas.similar(t.title_id) if atlas is not None else ()
            popular = atlas.popularity(t.title_id) if atlas is not None else None
            out[t.title_id] = {
                "known": atlas.get(runtime.projection.sheet_id(t.title_id)) if atlas is not None else None,
                "edition": runtime.projection.beside(t.title_id) if "switch2" in t.consoles else None,
                "trend": popular[1] if popular is not None and popular[1] >= TRENDING else None,
                "stores": atlas.stores(t.title_id) if atlas is not None else (),
                # asked by the page, in its language: the first lines of the game's Wikipedia page
                "wiki": partial(atlas.summary, t.title_id) if atlas is not None else None,
                "alike": title_page.alike(close, shelf, (t.title_id, *near)),
                "offer": offered,
                "on": facts_of.consoles(
                    t.title_id,
                    offered,
                    devices,
                    sheets,
                    installed,
                    names={f.version: f.version_name for f in t.files if f.version_name and f.type != "dlc"},
                    platform={c.id for c in said if c.platform == "switch"},
                    coming={p.console for p in sent if (p.platform, p.title_id) == ("switch", t.title_id)},
                    places=line.after(user.name, files) if line is not None else None,
                    lines=lines,
                ),
                "line": line.outlook(user.name) if line is not None and offered.parts else None,
                "liked": t.title_id in first,
                "lent": runtime.projection.borrowed(t.title_id),
                "near": [shelf[i] for i in near],
                # what another site shows is not chosen by this server: not for an account with an age limit
                "atlas": f"{ATLAS_SITE}/open/?switch={t.title_id}"
                if user.rating_cap is None and atlas is not None and atlas.get(t.title_id) is not None
                else None,
            }
        return out

    def asked(self, name: str) -> list[StoredRequest]:
        store = self.runtime.asks
        return store.requests(name) if store is not None else []

    def feeds(self, user: User) -> list[Feed]:
        """The feeds of this account; none when they cannot be read."""
        try:
            return self.accounts.feeds.of(user)
        except (FeedsOff, sqlite3.Error):
            return []

    def here(self, request: Request) -> str:
        """The address people reach this server by, or the one of this machine for a browser or a reader on it."""
        scheme = "https" if self.admin.secure(request) else "http"
        return self.admin.address(request) or f"{scheme}://{request.url.netloc}"

    def shares(self, user: User) -> bool:
        """Whether the pages speak of telemetry: the server takes it, or still has some of this account."""
        records = self.lantern.telemetry
        return records is not None and (self.config.telemetry.enabled or bool(records.entries(user.name)))

    def devices(self, user: User) -> list[dict[str, Any]]:
        _, clients, _ = self.runtime.traffic.snapshot()
        seen = {c.key: c for c in clients}
        return [
            {"device": d, "online": self.runtime.traffic.online(d.id), "seen": seen.get(f"device:{d.id}")}
            for d in self.accounts.devices(user.name)
        ]

    def opening(self, user: User) -> dict[str, Any]:
        """The top of a person's own page: their consoles on the shore, and what those download on the bridge. It is
        dark when nothing can be downloaded, without a word of why: that is the operators' to know."""
        traffic, stats = self.runtime.traffic, self.runtime.stats
        devices = [d for d in self.accounts.devices(user.name) if not d.frozen]
        names = {f"device:{d.id}": d.device for d in devices}
        crossings = [c for c in traffic.crossings() if c.key in names]
        loads = [
            dataclasses.replace(load, id="", name="") if load.id and self.hides(user, load.id) else load
            for load in self.admin.loads(crossings, names)
        ]
        mine = [s.id for s in self.config.sources if s.id not in self.runtime.friends]
        down = [s for s in mine if (seen := stats.sources.get(s)) and seen.reachable is False]
        titles = self.runtime.browser.catalog().titles
        here, games = opening.reachable(titles, down)
        _, clients, _ = traffic.snapshot()
        out = bool(games) and not here
        here_now = [c.key for c in crossings] + [f"device:{d.id}" for d in devices if traffic.online(d.id)]
        top = opening.Opening(
            "down" if out else "fine",
            dark=out or user.frozen,
            loads=loads,
            more=max(len(crossings) - opening.SHOWN, 0),
            consoles=len({c.key for c in crossings if not c.done}),
            houses=opening.houses(devices, clients, here_now, True),
        )
        shown = {"top": top, "looks": opening.looks(loads), "short": opening.short, "titles": titles, "covers": ()}
        return shown | self.trouble()

    def trouble(self) -> dict[str, str]:
        """What a person is told, wherever they look for a game, when downloading does not go as usual: the words of the
        page of the services (service_status.py), so that both say the same, and never why."""
        found = next((s for s in self.runtime.services.look().services if s.key == "downloads"), None)
        return {"trouble": found.text if found is not None and found.state in (PART, DOWN) else ""}

    def in_line(self, user: User) -> dict[str, Any]:
        """The consoles of an account in the waiting line, once one of them waits; and the passes it has left."""
        line, known = self.runtime.line, {d.id: d for d in self.accounts.devices(user.name)}
        mine = line.mine(user.name) if line is not None else []
        places = [(known[ident], here, place) for ident, here, place in mine if ident in known]
        if all(place.state == "turn" for _, _, place in places):
            places = []
        return {
            "lined": line is not None and line.on,
            "seats": places,
            "passes": next((place.passes for _, _, place in places), None),
        }

    def own_device(self, user: User, device_id: str) -> Device | None:
        return next((d for d in self.accounts.devices(user.name) if d.id == device_id), None)

    def activity(self, user: User) -> list[Line]:
        """The account's lines, without the titles its age limit hides now (spec § 5.6)."""
        lines = self.runtime.diary.lines(user.name, user.created)
        return [line for line in lines if line.title_id is None or not self.hides(user, line.title_id)]

    def hides(self, user: User, title_id: str) -> bool:
        """Whether this title is hidden from the account now: by its age limit, or as a friend's."""
        return self.accounts.limit(user).hides(title_id)

    def grantable(self, entry: Pending, user: User) -> tuple[str, ...]:
        return tuple(s for s in entry.scopes if s in user.scopes and s != OPERATORS_ONLY)

    def held_back(self, entry: Pending) -> bool:
        """Whether this very device (by its key) is one an operator suspended, on any account, signed out or not."""
        return entry.key is not None and key_suspended(self.accounts, entry.key)

    def has_suspended(self, user: User) -> bool:
        """Whether a console of this account is suspended: it may come back with a new key (spec § 5.11)."""
        return any(d.frozen for d in self.accounts.devices(user.name)) or any(
            h.user == user.name for h in holds_of(self.accounts)
        )

    async def hashed[T](self, work: Callable[[], T]) -> T:
        async with self.hashing:
            return await asyncio.to_thread(work)


def mount(app: FastAPI, space: Space) -> None:
    admin, people, accounts = space.admin, space.people, space.accounts

    async def opened(request: Request) -> None:
        if request.url.path.startswith("/account/unsubscribe/"):
            return  # what stops an e-mail always works, for the operators too
        if not space.config.account_pages.enabled:
            raise HTTPException(404)
        if people.locked is not None:
            raise HTTPException(503, _LOCKED)

    router = APIRouter(prefix="/account", dependencies=[Depends(opened)], include_in_schema=False)
    static = resources.files("lantern_bridge.admin") / "static"

    def redirect(path: str) -> RedirectResponse:
        return RedirectResponse("/account" + path, status_code=303, headers=_HEADERS)

    def old_form(request: Request) -> Response:
        return admin.refusal(request, 403, OLD_FORM)

    def unsafe(request: Request) -> Response | None:
        """The page that says why nothing is asked here, over plain HTTP; None where it is safe."""
        return None if space.safe(request) else space.page(request, "insecure.html", status=403)

    def too_many(request: Request, wait: float) -> str:
        return str(admin.tr(request)("Too many tries: wait {wait} s.", wait=f"{wait:.0f}"))

    async def authed(
        request: Request,
    ) -> tuple[tuple[PersonSession, User] | None, dict[str, str], Response | None]:
        """Who is signed in, the form of a POST, and the answer to give instead when the request is refused."""
        if (refused := unsafe(request)) is not None:
            return None, {}, refused
        who = space.signed(request)
        if who is None:
            return None, {}, redirect("/login")
        fields: dict[str, str] = {}
        if request.method == "POST":
            fields = await admin.form(request)
            if not secrets.compare_digest(fields.get("csrf", "").encode(), who[0].csrf.encode()):
                return None, {}, old_form(request)
        path = request.url.path
        if side.must(side.person(who)) and not path.startswith(
            ("/account/security/two-factor", "/account/security/passkeys", "/account/logout")
        ):
            return None, {}, redirect("/security/two-factor")  # nothing else opens before
        access = people.access(who[1]) if request.method == "POST" and _ADDRESS.fullmatch(path) else None
        again = access is not None and (side.asks_more(who[1]) or not access.password)
        if again or (request.method == "POST" and _CONFIRMED.fullmatch(path)):
            fields, held = await side.checked(request, who, fields)
            if held is not None:
                return None, {}, held
        return who, fields, None

    # -- what every page needs -------------------------------------------------------

    @router.get("/static/{name}")
    async def asset(name: str) -> Response:
        kind = _STATIC.get(name)
        if kind is None or name == "manifest.webmanifest":
            return Response(status_code=404)
        return Response(
            (static / name).read_bytes(), media_type=kind, headers={**_HEADERS, "Cache-Control": "max-age=3600"}
        )

    async def preference(request: Request, field: str, cookie: str, allowed: tuple[str, ...]) -> Response:
        if not admin.own_form(request):
            return old_form(request)
        fields = await admin.form(request)
        target = fields.get("next", "")
        back = target if target.startswith("/account/") and "//" not in target and "\\" not in target else "/account"
        response = RedirectResponse(back, status_code=303, headers=_HEADERS)
        value = fields.get(field, "")
        space.cookie(
            response, request, cookie, value if value in allowed else None, max_age=365 * 86400, samesite="strict"
        )
        return response

    @router.post("/lang")
    async def language(request: Request) -> Response:
        return await preference(request, "lang", LANG_COOKIE, tuple(LANGUAGES))

    @router.post("/theme")
    async def theme(request: Request) -> Response:
        return await preference(request, "theme", _THEME_COOKIE, ("light", "dark"))

    # -- signing in and out ------------------------------------------------------------

    def login_page(request: Request, status: int = 200, error: str | None = None, name: str = "") -> Response:
        label = admin.sign_in.oidc.label if admin.sign_in is not None and admin.sign_in.oidc is not None else ""
        if error is None and request.query_params.get("late"):
            status, error = 401, admin.tr(request)(LATE)
        return space.page(
            request,
            "login.html",
            status=status,
            error=error,
            typed=name[:64],
            note=next(
                (admin.tr(request)(text) for key, text in _LOGIN_NOTES.items() if key in request.query_params), None
            ),
            forgotten=space.writes,
            changing=request.query_params.get("to") == "password",
            pairing=bool(pair_code(request.cookies.get(_PAIR_COOKIE))),
            choosing=game_asked(request) is not None,
            sharing=share_asked(request) is not None,
            listing=list_asked(request) is not None,
            passkey=side.passkey_sign_in(request),
            oidc=space.oidc is not None,
            oidc_label=label,
        )

    def game_asked(request: Request) -> tuple[str, tuple[str, ...]] | None:
        """The game a web site led this browser to before it signed in; read again, as from any address."""
        return links.read_title(unquote(request.cookies.get(_GAME_COOKIE, "")))

    def share_asked(request: Request) -> links.ShareLink | None:
        return links.read_share_link(unquote(request.cookies.get(_SHARE_COOKIE, "")))

    def list_asked(request: Request) -> links.ShareLink | None:
        return links.read_list_link(unquote(request.cookies.get(_LIST_COOKIE, "")))

    def wait_for(response: Response, request: Request, name: str, value: str) -> None:
        """Keeps what brought this browser here while its person signs in, in place of what did before. Lax: single
        sign-on comes back from another site."""
        for other in _WAITING:
            if other != name:
                space.cookie(response, request, other, None)
        space.cookie(response, request, name, value, max_age=600, samesite="lax")

    def landing(request: Request, welcome: bool) -> str:
        code = pair_code(request.cookies.get(_PAIR_COOKIE))
        if code:
            return f"/account/pair?code={code}"
        if (game := game_asked(request)) is not None:
            return f"{links.PAGE}?{links.title_query(*game)}"
        if (asked := share_asked(request)) is not None:
            return f"{links.SHARE_PAGE}?{links.share_query(asked)}"
        if (asked := list_asked(request)) is not None:
            return f"{links.LIST_PAGE}?{links.list_query(asked)}"
        if request.query_params.get("to") == "password":
            return "/account/security"
        return "/account?m=welcome" if welcome else "/account"

    def sign_in(
        request: Request, user: User, source: str, *, welcome: bool = False, extra: tuple[str, ...] = ()
    ) -> Response:
        """After the password, the link or the single sign-on: the code first when the account has a second factor,
        whichever way the person came in, else the session. `extra`: the roles the groups of the provider give."""
        ahead = landing(request, welcome)
        if not side.asks_more(user, outside=source == "sso"):
            return open_session(request, user, source, ahead, extra)
        response = admin.onward(request, "/account/login/code")
        step = side.ask_code(request, user, user.name, source, ahead=ahead, extra=extra)
        side.cookie(response, request, STEP_COOKIE, step)
        space.cookie(response, request, _OIDC_COOKIE, None)
        return response

    def open_session(request: Request, user: User, source: str, ahead: str, extra: tuple[str, ...] = ()) -> Response:
        """Opens the session, on a page that leads on by itself: the cookie is strict, and a redirect that follows a
        visit from another site (the provider) would be sent without it. `extra`: the roles the groups of the
        provider give this session in the administration, where its network may reach it."""
        space.notices.signed_in(reader_of(user), request.headers.get("user-agent", ""), network(admin.client(request)))
        response = admin.onward(request, ahead)
        space.enter(response, request, user, source, extra=extra if source == "sso" else ())
        if source == "sso":
            with contextlib.suppress(PeopleSchemaError, OSError):
                people.vouch(user, extra)
        people.arrived(user)
        for name in (*_WAITING, _OIDC_COOKIE):
            space.cookie(response, request, name, None)
        if space.mail is not None:
            agent = words.browser(request.headers.get("user-agent"))
            if known := space.mail.signed_in(user, request.cookies.get(_KNOWN_COOKIE), agent):
                space.cookie(response, request, _KNOWN_COOKIE, known, max_age=400 * 86400, samesite="strict")
        log.info("an account signed in to its own pages")
        return response

    def first_used(user: User, code: str) -> None:
        """A first-access link just served. An account that had an address learns that its way in changed."""
        if space.mail is not None:
            if space.mail.mailbox(user) is not None:
                space.mail.tell_account(user, "password")
            space.mail.first_used(user, typed_code(code))

    @router.get("/login")
    async def login_form(request: Request) -> Response:
        if (refused := unsafe(request)) is not None:
            return refused
        if space.signed(request) is None:
            return login_page(request)
        return redirect("/security" if request.query_params.get("to") == "password" else "")

    @router.post("/login")
    async def login_post(request: Request) -> Response:
        if (refused := unsafe(request)) is not None:
            return refused
        if not admin.own_form(request):
            return old_form(request)
        fields = await admin.form(request)
        name, password = fields.get("name", "").strip()[:128], fields.get("password", "")
        key = space.key(request)
        # counted before the check, so that many at once get no more tries than one after the other
        if wait := space.attempts.hit(key) or space.names.hit(name):
            log.warning("sign-ins to an account's pages are blocked for a while (from %s)", key)
            return login_page(request, 429, too_many(request, wait), name)
        user = accounts.user(name)
        if not await space.hashed(lambda: people.check(user, password)) or user is None:
            log.warning("a sign-in to an account's pages failed from %s", key)
            if space.attempts.wait(key) or space.names.wait(name):  # this very failure shut the door
                space.runtime.history.event("signin_blocked", detail="too many wrong passwords (accounts' pages)")
            return login_page(request, 401, admin.tr(request)("Wrong name or password."), name)
        return sign_in(request, user, "password")

    @router.post("/logout")
    async def logout(request: Request) -> Response:
        who, _, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        people.close(request.cookies.get(COOKIE))
        response = redirect("/login?out=1")
        space.cookie(response, request, COOKIE, None)
        return response

    def person_of(who: tuple[PersonSession, User]) -> Person:
        session, user = who
        return Person(
            user,
            user.name,
            session.csrf,
            session.gate,
            password=people.access(user).password,
            outside=session.source in OUTSIDE,
        )

    def way_in_changed(user: User, what: str) -> None:
        """On their devices, and at the address they confirmed; in the administration too when they run the bridge."""
        admin.events.way_in(reader_of(user), what)
        if space.people.roles_of(user):
            admin.events.way_in(admin.events.operator_of(user), what)
        if space.mail is not None:
            space.mail.tell_account(user, what)

    def step_cookie(response: Response, request: Request, name: str, value: str | None) -> None:
        if value is None:
            response.delete_cookie(name, path="/account/login")
        else:
            response.set_cookie(
                name,
                value,
                max_age=STEP_SECONDS,
                path="/account/login",
                httponly=True,
                samesite="strict",
                secure=admin.secure(request),
            )

    async def proves(user: User, password: str) -> bool:
        return await space.hashed(lambda: people.check(user, password))

    side = space.second = Side(
        kind="account",
        kind_of=lambda who: "operator" if space.people.roles_of(who) else "account",
        root="/account",
        base="/account/security/two-factor",
        keys="/account/security/passkeys",
        home="/account/security",
        session_cookie=COOKIE,
        store=people,
        server=lambda: space.config.name,
        plan=lambda: space.config.two_factor,
        authed=authed,
        person=person_of,
        find=accounts.user,
        show=lambda request, who, template, status=200, **ctx: space.page(
            request, template, who, status, active="security" if who is not None else "", **ctx
        ),
        redirect=redirect,
        cookie=step_cookie,
        own_form=admin.own_form,
        form=admin.form,
        old_form=old_form,
        unsafe=unsafe,
        enter=lambda request, user, step: open_session(request, user, step.source, step.ahead, step.extra),
        spend=lambda request, name: space.attempts.hit(space.key(request)) or space.names.hit(name),
        proves=proves,
        miss=lambda request, name: None,  # counted before the check
        tr=admin.tr,
        event=space.runtime.history.event,
        changed=way_in_changed,
        again=lambda: "/account/login/oidc" if space.oidc is not None else None,
        site=admin.site,
        local=lambda: True,
        address=space.key,
        ahead=lambda request: landing(request, False),
        sign_in_page=login_page,
        home_page=lambda request, who, status, error: security_page(request, who, status, error),  # noqa: PLW0108 (defined below)
    )
    mount_second(router, side)
    mount_passkeys(router, side)
    family_pages.mount(router, space, authed=authed, redirect=redirect)

    async def to_provider(request: Request, code: str | None) -> tuple[str, str] | Response:
        """The provider's address and the cookie of the attempt; `code` is the first-access code it will use up."""
        if space.oidc is None:
            raise HTTPException(404)
        if wait := space.starts.hit(space.key(request)):
            return login_page(request, 429, too_many(request, wait))
        try:
            url, binder = await asyncio.to_thread(space.oidc.start)
        except signin.SignInError as error:
            log.warning("single sign-on could not start: %s", error)
            return login_page(request, 502, admin.tr(request)(error.text))
        now = time.monotonic()
        space.linking = {b: x for b, x in space.linking.items() if x.expires > now}
        space.tying = {b: x for b, x in space.tying.items() if x.expires > now}
        if code is not None:
            space.linking[binder] = _Linking(code, now + signin.ATTEMPT_SECONDS)
        return url, binder

    def bound(response: Response, request: Request, binder: str) -> Response:
        # lax: sent when the provider sends the browser back
        space.cookie(response, request, _OIDC_COOKIE, binder, max_age=signin.ATTEMPT_SECONDS, samesite="lax")
        return response

    @router.get("/login/oidc")
    async def login_oidc(request: Request) -> Response:
        if (refused := unsafe(request)) is not None:
            return refused
        found = await to_provider(request, None)
        if isinstance(found, Response):
            return found
        return bound(RedirectResponse(found[0], status_code=303, headers=_HEADERS), request, found[1])

    @router.get("/login/oidc/callback")
    async def login_oidc_back(request: Request) -> Response:
        if (refused := unsafe(request)) is not None:
            return refused
        if space.oidc is None:
            raise HTTPException(404)
        query, t = request.query_params, admin.tr(request)
        code, state, binder = query.get("code", ""), query.get("state", ""), request.cookies.get(_OIDC_COOKIE)
        if query.get("error") or not code or not state:
            return login_page(request, 400, t(signin.FAILED))
        try:
            identity = await asyncio.to_thread(space.oidc.finish, code, state, binder)
        except signin.SignInError as error:
            log.warning("single sign-on failed: %s", error)
            return login_page(request, 400, t(error.text))
        issuer = space.oidc.oidc.issuer
        linking = space.linking.pop(binder or "", None)
        tying = space.tying.pop(binder or "", None)
        if tying is not None:
            return tie_back(request, tying, (issuer, identity.subject, identity.name))
        if linking is not None:
            opens = people.link_opens(linking.code)
            problem = people.use_link(linking.code, sso=(issuer, identity.subject, identity.name))
            if problem is not None or opens is None:
                return login_page(
                    request, 400, t(problem or "This link has expired or was already used. Ask for a new one.")
                )
            found = opens
        else:
            tied = people.tied(issuer, identity.subject)
            if tied is None:
                log.warning("a single sign-on user is tied to no account")
                return login_page(
                    request,
                    403,
                    t("Your single sign-on is tied to no account here. Ask the person who runs the server for a link."),
                )
            found = tied
        user = accounts.user(found[0])
        if user is None or user.created != found[1]:
            return login_page(request, 403, t("This account is no longer there."))
        if linking is not None:
            first_used(user, linking.code)
        return sign_in(request, user, "sso", welcome=linking is not None, extra=admin.group_roles(identity))

    def tie_back(request: Request, tying: _Tying, sso: tuple[str, str, str]) -> Response:
        """The provider said who the person of a signed-in account is: the account is tied to them. The session
        cookie is strict and did not come with this visit from the provider: the session that asked is found by what
        the bridge kept of the attempt, which only that browser can name."""
        held = people.session(tying.token, touch=False)
        user = accounts.user(tying.name)
        asked = (tying.name, tying.created)
        if held is None or user is None or (user.name, user.created) != asked or (held.name, held.created) != asked:
            return login_page(request, 401, admin.tr(request)(LATE))
        problem = people.tie(user, sso=sso, keep=tying.token)
        response = admin.onward(request, f"/account/security?m={'tied' if problem is None else 'tie_taken'}")
        space.cookie(response, request, _OIDC_COOKIE, None)
        if problem is None:
            log.info("an account was tied to the single sign-on by its own person")
            space.runtime.history.event("account_tied", user.name, "single sign-on", actor=user.name)
            way_in_changed(user, "tied")
        return response

    # -- the first access -----------------------------------------------------------------

    def first_page(request: Request, status: int = 200, error: str | None = None, code: str = "") -> Response:
        label = admin.sign_in.oidc.label if admin.sign_in is not None and admin.sign_in.oidc is not None else ""
        return space.page(
            request,
            "first.html",
            status=status,
            error=error,
            code=code,
            oidc=space.oidc is not None,
            oidc_label=label,
        )

    @router.get("/first")
    async def first_form(request: Request) -> Response:
        """Where a first-access link leads. Its code is after the `#`: no browser sends it, so no log has it, and
        a messenger that looks at the link uses nothing up. The page's script puts it in the form."""
        return unsafe(request) or first_page(request)

    @router.post("/first")
    async def first_post(request: Request) -> Response:
        if (refused := unsafe(request)) is not None:
            return refused
        if not admin.own_form(request):
            return old_form(request)
        fields, t = await admin.form(request), admin.tr(request)
        code, password = fields.get("code", "")[:128], fields.get("password", "")
        if wait := space.attempts.hit(space.key(request)):
            return first_page(request, 429, too_many(request, wait))
        opens = people.link_opens(code)
        user = accounts.user(opens[0]) if opens is not None else None
        if opens is None or user is None or user.created != opens[1]:
            return first_page(request, 400, t("This link has expired or was already used. Ask for a new one."))
        if fields.get("how") == "sso":
            found = await to_provider(request, code)
            if isinstance(found, Response):
                return found
            # a page that leads on: the policy of these pages lets no form end at another site
            return bound(admin.onward(request, found[0]), request, found[1])
        if password != fields.get("again", ""):
            return first_page(request, 400, t("The two new passwords differ."), code)
        problem = await space.hashed(lambda: people.use_link(code, password=password))
        if problem is not None:
            return first_page(request, 400, t(problem), code)
        first_used(user, code)
        return sign_in(request, user, "password", welcome=True)

    # -- what comes by e-mail: a new password, and an address to confirm ----------------------

    @router.get("/forgot")
    async def forgot_form(request: Request) -> Response:
        if (refused := unsafe(request)) is not None:
            return refused
        if not space.writes:
            raise HTTPException(404)
        return space.page(request, "forgot.html", sent="sent" in request.query_params)

    @router.post("/forgot")
    async def forgot_post(request: Request) -> Response:
        """Answers the same at once whatever was typed: whether an account exists is not said here, nor shown by the
        time it takes."""
        if (refused := unsafe(request)) is not None:
            return refused
        if not space.writes or space.mail is None:
            raise HTTPException(404)
        if not admin.own_form(request):
            return old_form(request)
        said = (await admin.form(request)).get("who", "").strip()[:254]
        if wait := space.forgotten.hit(space.key(request)):
            return space.page(request, "forgot.html", status=429, sent=False, error=too_many(request, wait))
        if said:
            space.mail.ask_reset(said)
        return redirect("/forgot?sent=1")

    def reset_page(request: Request, status: int = 200, error: str | None = None, code: str = "") -> Response:
        return space.page(request, "reset.html", status=status, error=error, code=code, minutes=round(RESET / 60))

    @router.get("/reset")
    async def reset_form(request: Request) -> Response:
        """As for a first access, the code is after the `#` of the link."""
        return unsafe(request) or reset_page(request)

    @router.post("/reset")
    async def reset_post(request: Request) -> Response:
        """Sets the password and nothing more: the person signs in afterwards, with all that asks for."""
        if (refused := unsafe(request)) is not None:
            return refused
        if not admin.own_form(request):
            return old_form(request)
        fields, t = await admin.form(request), admin.tr(request)
        code, new = fields.get("code", "")[:128], fields.get("password", "")
        if wait := space.attempts.hit(space.key(request)):
            return reset_page(request, 429, too_many(request, wait))
        over = t("This link has expired or was already used. Ask for a new one.")
        try:
            if space.mail is None or space.mail.reset_opens(code) is None:
                return reset_page(request, 400, over)
            if new != fields.get("again", ""):
                return reset_page(request, 400, t("The two new passwords differ."), code)
            if (short := too_short(new)) is not None:
                return reset_page(request, 400, t(short), code)
            user = space.mail.use_reset(code)
        except MAIL_FAILS:
            return reset_page(request, 503, t(_NOT_NOW), code)
        if user is None or await space.hashed(lambda: people.set_password(user, new, None)) is not None:
            return reset_page(request, 400, over)
        space.mail.tell_account(user, "password")
        log.info("an account chose a new password by its e-mail address")
        return redirect("/login?changed=1")

    @router.get("/email")
    async def email_form(request: Request) -> Response:
        """Where the link that confirms an address leads. Opening it does nothing: a mail server may look at links."""
        return unsafe(request) or space.page(request, "email.html", code="")

    @router.post("/email")
    async def email_post(request: Request) -> Response:
        if (refused := unsafe(request)) is not None:
            return refused
        if not admin.own_form(request):
            return old_form(request)
        code, t = (await admin.form(request)).get("code", "")[:128], admin.tr(request)
        if wait := space.attempts.hit(space.key(request)):
            return space.page(request, "email.html", status=429, error=too_many(request, wait), code=code)
        try:
            user = space.mail.confirm(code) if space.mail is not None else None
        except MAIL_FAILS:
            return space.page(request, "email.html", status=503, error=t(_NOT_NOW), code=code)
        if user is None:
            over = t("This link has expired or was already used. Ask for a new one.")
            return space.page(request, "email.html", status=400, error=over, code="")
        who = space.signed(request)
        same = who is not None and who[1].name == user.name
        return redirect("/security?m=address_confirmed" if same else "/login?confirmed=1")

    def stopping(request: Request, whose: User | Letters | None, status: int = 200, **shown: Any) -> Response:
        operator = isinstance(whose, Letters)
        name = whose.shown if isinstance(whose, Letters) else whose.name if whose is not None else ""
        shown |= {"whose": name, "operator": operator, "side": "/admin" if operator else "/account"}
        return space.page(request, "unsubscribe.html", status=status, **shown)

    @router.get("/unsubscribe/{code}")
    async def stop_form(request: Request, code: str) -> Response:
        """Where the link under a chosen message leads. Opening it stops nothing: a mail server may look at links."""
        user = space.mail.stopped_by(code) if space.mail is not None else None
        return stopping(request, user, status=200 if user else 404, done=False)

    @router.post("/unsubscribe/{code}")
    async def stop_post(request: Request, code: str) -> Response:
        """The button of that page, or the one of a mailbox, which posts here by itself with no cookie, no page before
        and no form of ours (RFC 8058): the code is all it takes, and stopping these messages all it does."""
        user = space.mail.stopped_by(code) if space.mail is not None else None
        if user is None:
            return stopping(request, user, status=404, done=False)
        try:
            admin.events.stop_mail(user)
        except MAIL_FAILS:
            error = admin.tr(request)(_NOT_NOW)
            return stopping(request, user, status=503, done=False, error=error)
        log.info("somebody stopped the e-mails they had chosen")
        return stopping(request, user, done=True)

    # -- the account ------------------------------------------------------------------------

    def account_page(
        request: Request, who: tuple[PersonSession, User], status: int = 200, error: str | None = None
    ) -> Response:
        new = space.shelves.new(who[1]) if space.browses(who[1]) else {}
        titles = space.shelves.of(who[1]).titles if new else {}
        fresh = [(titles[k], v) for k, v in list(new.items())[:_NEW]]
        picked = space.picked(who[1])
        return space.page(
            request,
            "account.html",
            who,
            status=status,
            active="home",
            devices=space.devices(who[1]),
            **space.opening(who[1]),
            **space.in_line(who[1]),
            words=RIGHTS,
            motd=space.config.motd,
            fresh=fresh,
            wanting=[(c, n) for c in family_pages.children(space, who[1]) if (n := family_pages.waiting(space, c))],
            picked=picked,
            icons=space.icons([*(one[0] for one in fresh), *(one.title for one in picked)]),
            error=error,
        )

    @router.get("/me")
    async def me(request: Request) -> Response:
        """One's own account: the pages about it, its rights, its data, and how these pages look."""
        who, _, refused = await authed(request)
        if who is None:
            return refused or redirect("/login")
        cap = who[1].rating_cap
        return space.page(
            request,
            "me.html",
            who,
            active="me",
            rights=[RIGHTS.get(s, s) for s in who[1].scopes],
            gives=space.may_here(request, who, "POST", f"/admin/accounts/{who[1].name}/edit"),
            suggestions=space.people.suggestions(who[1]) if space.browses(who[1]) else None,
            age=cap.age if cap is not None else None,
            site_lists=await asyncio.to_thread(accounts.lists.of, who[1]) if accounts.lists is not None else [],
        )

    @router.get("/find")
    async def find_all(request: Request) -> Response:
        """What the search box finds beside the pages (find.py)."""
        who, _, refused = await authed(request)
        if refused is not None or who is None:
            return Response(status_code=401, headers=_HEADERS)
        asked = request.query_params.get("q", "")[:100]
        groups = await asyncio.to_thread(finding.find, space, who[1], asked, admin.tr(request))
        return Response(json.dumps(groups), media_type="application/json", headers=_HEADERS)

    @router.get("/games")
    async def games_page(request: Request) -> Response:
        """The library, as this account may see it."""
        who, _, refused = await authed(request)
        if who is None:
            return refused or redirect("/login")
        user = who[1]
        if not space.browses(user):
            raise HTTPException(404)
        said, number = request.query_params, request.query_params.get("page", "1")
        only, sort = said.get("only", ""), said.get("sort", "")
        asked = Asked(
            said.get("q", "")[:100],
            said.get("genre", ""),
            said.get("console", ""),
            only if only in ONLY else "",
            sort if sort in SORTS else "name",
            said.get("theme", "")[:60],
            said.get("press", "") if said.get("press", "") in map(str, PRESS) else "",
            said.get("buzz", "") if said.get("buzz", "") in BUZZ else "",
        )

        def look() -> dict[str, Any]:
            on, shelf, store = space.on(user), space.shelves.of(user), space.sync
            page = int(number) if number.isascii() and number.isdigit() and len(number) < 6 else 1
            found = space.shelves.browse(user, asked, on, page)
            wishes = wish_list.wishes(store, user.name) if store is not None else []
            offers = any(space.can(user).values()) and bool(asked.q) and found.page == 1
            return space.trouble() | {
                "found": found,
                "total": len(shelf.titles),
                "genres": shelf.genres,
                "consoles": shelf.consoles,
                "themes": shelf.themes,
                "figures": shelf.figures,
                "new": space.shelves.new(user),
                "on": on,
                "late": sum(1 for devices in on.values() if any(one.late for one in devices)),
                "elsewhere": space.shelves.elsewhere(user, asked.q) if offers else [],
                "wished": {w.title_id for w in wishes if w.platform == "switch"},
                "icons": space.icons(found.titles),
            }

        shown = await asyncio.to_thread(look)
        return space.page(
            request, "games.html", who, query=request.url.query, active="games", asked=asked, days=NEW_DAYS, **shown
        )

    @router.get("")
    async def home(request: Request) -> Response:
        who, _, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        if request.query_params.get("fragment") == "opening":
            return space.page(request, "_own_opening.html", who, **space.opening(who[1]))
        if request.query_params.get("fragment") == "line":
            return space.page(request, "_own_line.html", who, **await asyncio.to_thread(space.in_line, who[1]))
        return account_page(request, who)

    @router.post("/for-you")
    async def for_you(request: Request) -> Response:
        """A suggestion put aside, or the whole section; and back."""
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        do, _, ident = fields.get("do", "").partition(":")
        if do == "hide" and game_id(ident):
            space.people.suggest(who[1], hide=ident)
            return redirect("?m=pick_hidden")
        if do == "off":
            space.people.suggest(who[1], off=True)
            return redirect("?m=picks_off")
        if do in ("on", "again"):
            space.people.suggest(who[1], off=False, again=do == "again")
            return redirect("/me?m=picks_on" if do == "on" else "/me?m=picks_again")
        return Response("Bad request.", 400, headers=_HEADERS)

    @router.post("/line/{device_id}/pass")
    async def use_pass(device_id: str, request: Request) -> Response:
        """A console of theirs goes before the others, once, with a pass of their account."""
        who, _, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        found, line = space.own_device(who[1], device_id), space.runtime.line
        if found is None or line is None:
            return Response("No such device.", 404, headers=_HEADERS)
        place = await asyncio.to_thread(line.spend_pass, f"d:{found.id}")
        return redirect("?m=pass_used" if place is not None else "?m=pass_late")

    @router.post("/devices/{device_id}/rename")
    async def rename(device_id: str, request: Request) -> Response:
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        found = space.own_device(who[1], device_id)
        if found is None:
            return Response("No such device.", 404, headers=_HEADERS)
        name = " ".join(fields.get("name", "").split())
        if not name or len(name) > 64 or not name.isprintable():
            return account_page(request, who, 400, admin.tr(request)("A device name is 1 to 64 characters."))
        accounts.update_device(found.id, device=name)
        space.runtime.history.event("device_changed", who[1].name, name, actor=who[1].name)
        return redirect("?m=renamed")

    @router.post("/devices/{device_id}/signout")
    async def sign_out_device(device_id: str, request: Request) -> Response:
        who, _, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        found = space.own_device(who[1], device_id)
        if found is None:
            return Response("No such device.", 404, headers=_HEADERS)
        if found.frozen:  # else it would come back by pairing again, no longer suspended
            return account_page(
                request,
                who,
                403,
                admin.tr(request)(
                    "This device was suspended by the person who runs the server: only they can remove it."
                ),
            )
        space.lantern.revoke_device(found.id)
        space.runtime.history.event("revoked", who[1].name, found.device[:64], actor=who[1].name)
        return redirect("?m=signed_out")

    @router.get("/activity")
    async def activity(request: Request) -> Response:
        who, _, refused = await authed(request)
        if who is None:
            return refused or redirect("/login")
        lines, records = space.activity(who[1]), space.lantern.telemetry
        typed = request.query_params.get("p", "1")
        period = own_network.asked(request.query_params.get("period", ""), space.runtime.diary.kept_days)
        last = max(1, (len(lines) + _PAGE - 1) // _PAGE)
        number = min(last, max(1, int(typed))) if typed.isascii() and typed.isdigit() and len(typed) < 6 else 1
        return space.page(
            request,
            "activity.html",
            who,
            active="activity",
            network=own_network.read(space.runtime.diary, space.runtime.network, who[1], period, time.time()),
            period=period,
            periods=own_network.offered(space.runtime.diary.kept_days),
            telemetry=space.shares(who[1]),
            lines=lines[(number - 1) * _PAGE : number * _PAGE],
            number=number,
            last=last,
            on=space.runtime.diary.on,
            days=space.config.account_pages.activity_days,
            ranks=records is not None
            and "rankings" in records.settings.uses
            and DOWNLOADED in records.settings.rankings,
            kinds=KINDS,
            about=ABOUT,
            parts=PARTS,
        )

    @router.post("/activity/erase")
    async def erase(request: Request) -> Response:
        who, _, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        space.runtime.diary.forget(who[1].name)
        return redirect("/activity?m=erased")

    # -- the backups of the consoles' apps ---------------------------------------------------------

    @router.get("/app-backups")
    async def app_backups(request: Request) -> Response:
        who, _, refused = await authed(request)
        if who is None:
            return refused or redirect("/login")
        store, kept = accounts.app_backups, space.config.app_backups
        entries = store.of(who[1].name) if store is not None else []
        return space.page(
            request,
            "app_backups.html",
            who,
            active="app-backups",
            entries=entries,
            names=app_names(space.runtime.projection.library),
            part_names=PART_NAMES,
            parts_asked=kept.parts,
            paired={d.id for d in accounts.devices(who[1].name)},
            used=sum(e.size for e in entries),
            room=kept.account_mib << 20,
            kept=kept.kept,
            on=store is not None and kept.enabled,
        )

    @router.post("/app-backups/erase")
    async def erase_app_backups(request: Request) -> Response:
        """One of the account's own, or all of them: what cannot be erased is said, never passed over."""
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        store, one = accounts.app_backups, fields.get("id")
        if store is not None:
            store.drop(who[1].name, {one} if one else {e.backup_id for e in store.of(who[1].name)})
        return redirect("/app-backups?m=" + ("backup_erased" if one else "backups_erased"))

    # -- the games' saves -------------------------------------------------------------------------

    @router.get("/game-saves")
    async def game_saves_page(request: Request) -> Response:
        who, _, refused = await authed(request)
        if who is None:
            return refused or redirect("/login")
        store, kept, user = space.runtime.saves, space.config.saves, who[1]
        mine = await asyncio.to_thread(game_saves.held, space.lantern, store, user.name) if store is not None else []
        return space.page(
            request,
            "game_saves.html",
            who,
            active="game-saves",
            games=game_saves.games(mine, partial(space.name_for, user)),
            used=sum(save.size for save in mine),
            room=kept.account_mib << 20,
            kept=kept.kept,
            taking=kept.enabled,
            kinds=game_saves.KINDS,
        )

    @router.get("/game-saves/{save_id}")
    async def download_game_save(request: Request, save_id: str) -> Response:
        """One of the account's own, as it is kept."""
        who, _, refused = await authed(request)
        if who is None:
            return refused or redirect("/login")
        store = space.runtime.saves
        mine = await asyncio.to_thread(game_saves.held, space.lantern, store, who[1].name) if store is not None else []
        save = next((one for one in mine if one.save_id == save_id), None)
        ref = store.archive(who[1].name, save_id) if store is not None and save is not None else None
        if save is None or ref is None:
            return Response("No such save.", 404, headers=_HEADERS)
        name = f"{save.title_id}-{save.created[:10]}-{save.save_id}.{'zip' if save.encryption is None else 'bin'}"
        return FileResponse(
            ref.path,
            media_type=ref.content_type,
            headers={**_HEADERS, "Content-Disposition": f'attachment; filename="{name}"'},
        )

    @router.post("/game-saves/erase")
    async def erase_game_saves(request: Request) -> Response:
        """One, every one of a game, or all of them; a form that names none erases nothing."""
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        store = space.runtime.saves
        one, game = fields.get("id") or None, fields.get("game") or None
        if store is None or (one is None and game is None and fields.get("all") != "1"):
            return redirect("/game-saves")
        await asyncio.to_thread(game_saves.erase, space.lantern, store, who[1].name, one, game)
        return redirect("/game-saves?m=" + ("save_erased" if one else "saves_erased"))

    # -- the games asked for ---------------------------------------------------------------------

    @router.get("/requests")
    async def requests_page(request: Request) -> Response:
        who, _, refused = await authed(request)
        if who is None:
            return refused or redirect("/login")
        store = space.runtime.asks
        mine = store.requests(who[1].name) if store is not None else []
        care = space.runtime.family.care(who[1])
        rows = [
            {
                "id": r.id,
                "agreed": care.agreed.get(r.id, "") if care is not None else "",
                "name": space.name_for(who[1], r.title_id)
                or (None if space.hides(who[1], r.title_id) else r.name)
                or r.title_id,
                "status": r.status,
                "reason": r.reason,
                "at": r.created if r.status == OPEN else r.updated or r.created,
                "asked": r.created,
            }
            for r in mine
        ]
        rows.sort(key=lambda r: (r["status"] == OPEN, r["at"]), reverse=True)  # what waits first, then the newest
        return space.page(request, "requests.html", who, active="requests", rows=rows, on=store is not None)

    @router.get("/status")
    async def status_page(request: Request) -> Response:
        """Which services work. Nothing is asked here, so where everybody may read it, plain HTTP will do."""
        if space.config.status_page == "admins":
            raise HTTPException(404)
        who = space.signed(request) if space.safe(request) else None
        if who is None and not space.open_status:
            _, _, refused = await authed(request)
            return refused or redirect("/login")
        board = await asyncio.to_thread(space.runtime.services.look)
        # Whoever is not signed in learns that a maintenance is under way, and nothing else of it (spec § 4.4)
        if request.query_params.get("fragment"):
            return space.page(request, "_board.html", who, board=board)
        said = maintenance_page.bar(space.runtime.maintenance)
        if who is None and said is not None and not said.active:
            said = None
        wording = maintenance_page.words(said.window.text, space.admin.lang(request)) if who and said else ""
        return space.page(request, "status.html", who, active="status", board=board, said=said, wording=wording)

    @router.post("/requests/withdraw")
    async def withdraw(request: Request) -> Response:
        """Takes back one of the account's own requests, or an answered one off its page: through the SDK, which tells
        the consoles."""
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        store, ident = space.runtime.asks, fields.get("id", "")
        mine = store.requests(who[1].name) if store is not None else []
        one = next((r for r in mine if r.id == ident), None)
        if one is not None:
            caller = Account(scopes=frozenset(who[1].scopes), name=who[1].name)
            with contextlib.suppress(ProblemError):  # withdrawn meanwhile, from a console
                space.lantern.h_request_delete(ServerRequest("DELETE", "/", {}), caller, (ident,))
        done = "request_removed" if one is not None and one.status != OPEN else "request_withdrawn"
        return redirect(f"/requests?m={done}#content")

    # -- the game a web site led to (spec § 24.1), and the wishes -----------------------------------

    async def game_page(
        request: Request,
        who: tuple[PersonSession, User],
        asked: tuple[str, tuple[str, ...]],
        status: int = 200,
        error: str | None = None,
        *,
        search: tuple[str, str] = ("", ""),
    ) -> Response:
        chosen = await asyncio.to_thread(space.chosen, who[1], *asked, search=search)
        near = [t for one in chosen for t in (*one.get("near", ()), *one.get("alike", ()))]
        said = maintenance_page.bar(space.runtime.maintenance)
        return space.page(
            request,
            "game.html",
            who,
            status,
            query=links.title_query(*asked),
            active="game",
            why=sends.WHY,
            platform=asked[0],
            ids=",".join(asked[1]),
            games=chosen,
            icons=await asyncio.to_thread(space.icons, near),
            said=said if said is not None and said.soon else None,
            wording=maintenance_page.words(said.window.text, admin.lang(request)) if said is not None else "",
            # led here by one of these pages, and not by a link on another site
            within=request.headers.get("sec-fetch-site") == "same-origin",
            error=error,
            **await asyncio.to_thread(space.trouble),
        )

    @router.get("/game")
    async def game(request: Request) -> Response:
        """Only the ids come from the address: every name and image is this server's. Nothing changes here."""
        asked = links.read_title(request.url.query)
        if asked is None:
            return admin.refusal(request, 400)
        who, _, refused = await authed(request)
        if who is None:
            response = refused or redirect("/login")
            if space.safe(request):
                wait_for(response, request, _GAME_COOKIE, quote(links.title_query(*asked), safe=""))
            return response
        look = request.query_params
        return await game_page(request, who, asked, search=(look.get("to", ""), look.get("console", "")[:64]))

    @router.get("/game/{title_id}/image/{kind}")
    async def game_image(title_id: str, kind: str, request: Request) -> Response:
        who, _, refused = await authed(request)
        if who is None:
            return refused or redirect("/login")
        if space.here_for(who[1], title_id) is None:
            return Response("No such image.", 404, headers=_HEADERS)
        return await admin.image(title_id, kind)

    async def acting(
        request: Request,
    ) -> tuple[tuple[PersonSession, User], dict[str, str], tuple[str, tuple[str, ...]] | None] | Response:
        """Who changes something about a game, and the page they came from: only with the session's own value, and
        from one of our own pages."""
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        if not admin.own_form(request):
            return old_form(request)
        page = links.read_title(links.title_query(fields.get("platform", ""), fields.get("ids", "").split(",")))
        return who, fields, page

    def back(page: tuple[str, tuple[str, ...]], done: str) -> Response:
        return redirect(f"/game?{links.title_query(*page)}&m={done}#content")

    @router.post("/game/ask")
    async def ask_for_game(request: Request) -> Response:
        said = await acting(request)
        if isinstance(said, Response):
            return said
        who, fields, page = said
        one = next((g for g in space.chosen(who[1], *page) if g["id"] == fields.get("id")), None) if page else None
        if page is None or one is None or not (one["can"]["ask"] or one["asked"]):
            return old_form(request)  # it came to the library meanwhile, or the right was taken back
        body = json.dumps({"schema": 1, "platform": page[0], "title_id": one["id"]}).encode()
        said_in = {"Content-Type": "application/json", "Accept-Language": admin.lang(request)}
        caller = Account(scopes=frozenset(who[1].scopes), name=who[1].name)
        try:
            space.lantern.h_requests(ServerRequest("POST", "/", headers=Headers(said_in), body=body), caller, ())
        except ProblemError as problem:
            t = admin.tr(request)
            full = t("You already wait for many answers: ask again once some have come.")
            return await game_page(request, who, page, problem.status, full if problem.status == 429 else t(_NOT_NOW))
        return back(page, "request_made")

    @router.post("/game/wish")
    async def wish(request: Request) -> Response:
        said = await acting(request)
        if isinstance(said, Response):
            return said
        who, fields, page = said
        one = next((g for g in space.chosen(who[1], *page) if g["id"] == fields.get("id")), None) if page else None
        if page is None or one is None or not one["can"]["wish"]:
            return old_form(request)
        wished = fields.get("wished") == "yes"
        caller = Account(scopes=frozenset(who[1].scopes), name=who[1].name)
        try:
            wish_list.change(space.lantern, caller, f"{page[0]}/{one['id']}", one["name"], wished=wished)
        except ProblemError as problem:
            t = admin.tr(request)
            full = t("Your wishes are full: remove some first.")
            return await game_page(request, who, page, problem.status, full if problem.status == 413 else t(_NOT_NOW))
        return back(page, "wish_added" if wished else "wish_removed")

    # -- the games sent to a console (sends.py) ----------------------------------------------------

    @router.post("/game/send")
    async def send_game(request: Request) -> Response:
        said = await acting(request)
        if isinstance(said, Response):
            return said
        who, fields, page = said
        user, t = who[1], admin.tr(request)
        ident, text, draw = fields.get("id", ""), fields.get("console", "")[:64], fields.get("draw", "")
        shown = page is not None and page[0] == "switch" and ident in page[1] and space.here_for(user, ident)
        if page is None or not shown or not space.sends.on(user) or not re.fullmatch(r"[A-Za-z0-9_-]{24}", draw):
            return old_form(request)  # it left the library meanwhile, or the right was taken back
        to = None if "all" in fields else {key[3:] for key in fields if key.startswith("to.")}
        if to is not None and not to:
            return await game_page(request, who, page, 400, t("Choose a console first."), search=(ident, text))
        try:
            gone, left = await asyncio.to_thread(
                space.sends.send, user, page[0], ident, to=to, text=text if to is None else "", draw=draw
            )
        except ProblemError as problem:
            return await game_page(request, who, page, problem.status, t(_NOT_NOW), search=(ident, text))
        if not gone:
            why = t("No console you chose can take it now.")
            return await game_page(request, who, page, 409, why, search=(ident, text))
        return redirect("/sent?m=" + ("game_sent_some" if left and to is not None else "game_sent") + "#content")

    def sent_page(
        request: Request, who: tuple[PersonSession, User], status: int = 200, error: str | None = None
    ) -> Response:
        look, on = request.query_params, space.sends.on(who[1])
        listed = space.sends.sent(who[1], space.name_for) if on else []
        show, one = look.get("show", ""), next((g for g in listed if g.key == look.get("game")), None)
        many = Counter(key for g in listed for key, count in g.counts for _ in range(count))
        games = [one] if one is not None else sends.chosen(listed, show)
        size, total = (sends.ROWS, len(one.rows)) if one is not None else (sends.GAMES, len(games))
        typed = look.get("p", "1")
        last = max(1, (total + size - 1) // size)
        number = min(last, max(1, int(typed))) if typed.isascii() and typed.isdigit() and len(typed) < 6 else 1
        part = slice((number - 1) * size, number * size)
        shown = [
            {
                "game": g,
                "rows": g.rows[part] if one is not None else g.rows[: sends.UNDER],
                "title": (title := space.here_for(who[1], g.title_id) if g.platform == "switch" else None),
                "icon": title is not None
                and (sheet := space.runtime.projection.title(g.title_id)) is not None
                and sheet.icon is not None,
                "link": links.title_query(g.platform, [g.title_id]) if title is not None else None,
            }
            for g in (games if one is not None else games[part])
        ]
        kept = {k: v for k, v in (("show", show if show in sends.SHOWS else ""), ("game", one and one.key)) if v}
        fragment = look.get("fragment") == "list"
        return space.page(
            request,
            "_sends.html" if fragment else "sends.html",
            who,
            status,
            query=urlencode({**kept, "p": number} if number > 1 else kept),
            active="sent",
            on=on,
            games=shown,
            one=one,
            show=kept.get("show", ""),
            many=many,
            days=PICKUPS.days,
            number=number,
            last=last,
            kept=urlencode(kept),
            error=error,
        )

    @router.get("/sent")
    async def sent_games(request: Request) -> Response:
        who, _, refused = await authed(request)
        if who is None:
            return refused or redirect("/login")
        return await asyncio.to_thread(sent_page, request, who)

    @router.post("/sent/withdraw")
    async def withdraw_sent(request: Request) -> Response:
        """Cancels a game sent, for one console (`id`) or all those that have not taken it (`game`), or takes off the
        page one that is over, or all of them (`over`)."""
        said = await acting(request)
        if isinstance(said, Response):
            return said
        who, fields, _ = said
        user, ident, game = who[1], fields.get("id", ""), fields.get("game", "")
        if not space.sends.on(user):
            return old_form(request)
        if "over" in fields:
            await asyncio.to_thread(space.sends.clear, user)
            return redirect("/sent?m=sends_cleared#content")
        if game:
            await asyncio.to_thread(
                space.sends.withdraw, user, lambda p: p.open and f"{p.platform}/{p.title_id}" == game
            )
            return redirect("/sent?m=sends_cancelled#content")
        opened = fields.get("open") == "yes"  # as the page said it: a console may have answered meanwhile
        gone = await asyncio.to_thread(space.sends.withdraw, user, lambda p: p.id == ident and p.open == opened)
        if opened and not gone:
            return sent_page(request, who, 409, admin.tr(request)("Too late: the console has answered already."))
        return redirect("/sent?m=" + ("send_cancelled" if opened else "send_removed") + "#content")

    @router.post("/sent/again")
    async def send_again(request: Request) -> Response:
        said = await acting(request)
        if isinstance(said, Response):
            return said
        who, fields, _ = said
        if not space.sends.on(who[1]):
            return old_form(request)
        try:
            why = await asyncio.to_thread(space.sends.again, who[1], fields.get("id", ""))
        except ProblemError as problem:
            return sent_page(request, who, problem.status, admin.tr(request)(_NOT_NOW))
        if why is not None:
            return sent_page(request, who, 409, admin.tr(request)(_NOT_AGAIN.get(why, _NOT_NOW)))
        return redirect("/sent?m=game_sent#content")

    # -- the list of games, for a web site that asks for it (spec § 24.2) ----------------------------

    @router.get("/share")
    async def share(request: Request) -> Response:
        """Says to which site it would send what. Nothing leaves before the button (share.js)."""
        asked = links.read_share_link(request.url.query)
        if asked is None:
            return admin.refusal(request, 400)
        if not links.shares(space.config, asked.origin):
            return admin.refusal(request, 403, links.NOT_SHARED)
        who, _, refused = await authed(request)
        if who is None:
            response = refused or redirect("/login")
            if space.safe(request):
                wait_for(response, request, _SHARE_COOKIE, quote(links.share_query(asked), safe=""))
            return response
        return space.page(
            request,
            "share.html",
            who,
            query=links.share_query(asked),
            active="share",
            asked=asked,
            site=asked.origin.partition("://")[2],
            games=len(await asyncio.to_thread(space.shared, who[1], asked.platform)),
        )

    @router.post("/share")
    async def share_list(request: Request) -> Response:
        """The message for the site, once its person pressed the button: this page's own script posts it."""
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        said = links.ShareLink(*(fields.get(name, "") for name in ("platform", "origin", "state")))
        asked = links.read_share_link(links.share_query(said))
        if not admin.own_form(request) or asked is None:
            return old_form(request)
        if not links.shares(space.config, asked.origin):  # taken off the list meanwhile
            return admin.refusal(request, 403, links.NOT_SHARED)
        ids = await asyncio.to_thread(space.shared, who[1], asked.platform)
        return JSONResponse(links.shared_titles(asked, ids), headers=_HEADERS)

    # -- the list of their own games, that a web site keeps here (kept_lists.py) ----------------------

    def lists_for(user: User, asked: links.ShareLink) -> kept_lists.KeptLists | None:
        """Where the list goes; None when nothing is kept: the file cannot be used, the account is frozen, or the site
        is not (any more) one of those the person who runs the server chose."""
        usable = not user.frozen and links.shares(space.config, asked.origin)
        return accounts.lists if usable else None

    @router.get("/site-list/open")
    async def open_site_list(request: Request) -> Response:
        """Where the site leads. The visit comes from it, without the strict cookie: this page leads on to the next
        one, and does nothing else, whoever comes."""
        asked = links.read_list_link(request.url.query)
        if asked is None:
            return admin.refusal(request, 400)
        if not links.shares(space.config, asked.origin):
            return admin.refusal(request, 403, links.NOT_KEPT)
        target = f"{links.LIST_PAGE}?{links.list_query(asked)}"
        return admin.onward(request, target, "Your games on your other devices", "same-origin")

    @router.get("/site-list")
    async def site_list(request: Request) -> Response:
        """Says which site asks, and what is kept from it already. Nothing goes either way before the button."""
        asked = links.read_list_link(request.url.query)
        if asked is None:
            return admin.refusal(request, 400)
        if not links.shares(space.config, asked.origin):
            return admin.refusal(request, 403, links.NOT_KEPT)
        who, _, refused = await authed(request)
        if who is None:
            response = refused or redirect("/login")
            if space.safe(request):
                wait_for(response, request, _LIST_COOKIE, quote(links.list_query(asked), safe=""))
            return response
        store = lists_for(who[1], asked)
        kept = await asyncio.to_thread(store.of, who[1]) if store is not None else []
        return space.page(
            request,
            "site_list.html",
            who,
            query=links.list_query(asked),
            active="site-list",
            asked=asked,
            site=asked.origin.partition("://")[2],
            usable=store is not None,
            kept=next((k for k in kept if k.origin == asked.origin), None),
        )

    @router.post("/site-list/read")
    async def read_site_list(request: Request) -> Response:
        """What the page gives the site, once its person pressed the button: its own script asks for it."""
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        said = links.ShareLink("", fields.get("origin", ""), fields.get("state", ""))
        asked = links.read_list_link(links.list_query(said))
        if not admin.own_form(request) or asked is None:
            return old_form(request)
        if (store := lists_for(who[1], asked)) is None:
            return admin.refusal(request, 403, links.NOT_KEPT)
        kept = await asyncio.to_thread(store.message, who[1], asked.origin)
        return JSONResponse(kept, headers=_HEADERS)

    @router.put("/site-list")
    async def keep_site_list(request: Request) -> Response:
        """Keeps the list the site joined, over the version it read (`If-Match`; none: over nothing)."""
        who, _, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        asked, given = links.read_list_link(request.url.query), request.headers.get("x-csrf", "").encode()
        if not admin.own_form(request) or asked is None or not secrets.compare_digest(given, who[0].csrf.encode()):
            return old_form(request)
        if (store := lists_for(who[1], asked)) is None:
            return admin.refusal(request, 403, links.NOT_KEPT)

        def answer(status: int, why: str) -> Response:
            return Response(why, status, headers=_HEADERS, media_type="text/plain")

        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > kept_lists.MOST_BYTES:
                return answer(413, "The list is too long.")
        if (found := await asyncio.to_thread(kept_lists.read, bytes(body))) is None:
            return answer(400, "This is not a list of games.")
        over = request.headers.get("if-match", "").strip('"') or None
        try:
            token = await asyncio.to_thread(store.keep, who[1], asked.origin, over, *found)
        except kept_lists.Changed:
            return answer(409, "The list changed since it was read.")
        return JSONResponse({"token": token}, headers=_HEADERS)

    @router.post("/site-list/erase")
    async def erase_site_list(request: Request) -> Response:
        """Also for a site that is no longer one of those chosen."""
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        if not admin.own_form(request):
            return old_form(request)
        if accounts.lists is not None:
            await asyncio.to_thread(accounts.lists.erase, who[1], fields.get("site", ""))
        return redirect("/me?m=list_erased#content")

    @router.get("/wishes")
    async def wishes_page(request: Request) -> Response:
        who, _, refused = await authed(request)
        if who is None:
            return refused or redirect("/login")
        user, store = who[1], space.sync
        mine = wish_list.wishes(store, user.name) if store is not None else []
        typed = request.query_params.get("p", "1")
        last = max(1, (len(mine) + _PAGE - 1) // _PAGE)
        number = min(last, max(1, int(typed))) if typed.isascii() and typed.isdigit() and len(typed) < 6 else 1
        rows = []
        for w in mine[(number - 1) * _PAGE : number * _PAGE]:
            switch = w.platform == "switch"
            title = space.here_for(user, w.title_id) if switch else None
            known = title.name if title is not None else space.runtime.atlas_name(w.title_id) if switch else None
            if known is None and not (switch and space.hides(user, w.title_id)):  # not even the one it was kept under
                known = w.name
            link = links.title_query(w.platform, [w.title_id]) if links.valid(w.platform, w.title_id) else None
            out = None
            atlas = space.runtime.atlas
            if atlas is not None and (switch or w.platform == "switch-2") and not space.hides(user, w.title_id):
                out = wish_releases.release(atlas.dates(w.title_id), admin.lang(request))
            rows.append({"wish": w, "name": known or w.title_id, "here": title is not None, "link": link, "out": out})
        on = store is not None
        browses = space.browses(who[1])
        return space.page(
            request,
            "wishes.html",
            who,
            active="wishes",
            rows=rows,
            dated=any(r["out"] is not None for r in rows),
            on=on,
            number=number,
            last=last,
            browses=browses,
            sending=space.sends.on(who[1]),
            coming=space.wants(user) and space.runtime.atlas is not None and bool(space.runtime.atlas.announced()),
        )

    @router.post("/wishes/remove")
    async def unwish(request: Request) -> Response:
        said = await acting(request)
        if isinstance(said, Response):
            return said
        who, fields, _ = said
        store, key = space.sync, fields.get("key", "")
        if store is not None and any(w.key == key for w in wish_list.wishes(store, who[1].name)):
            caller = Account(scopes=frozenset(who[1].scopes), name=who[1].name)
            wish_list.change(space.lantern, caller, key, None, wished=False)
        return redirect("/wishes?m=wish_removed#content")

    # -- the games to come (upcoming.py) -----------------------------------------------------------

    def upcoming_address(q: str, console: str, page: int) -> str:
        said = {"q": q, "console": console, "page": str(page) if page > 1 else ""}
        query = urlencode({k: v for k, v in said.items() if v})
        return f"/upcoming?{query}" if query else "/upcoming"

    def asked_of(said: Mapping[str, str]) -> tuple[str, str, int]:
        console, page = said.get("console", ""), said.get("page", "1")
        number = int(page) if page.isascii() and page.isdigit() and len(page) < 4 else 1
        return said.get("q", "")[:100], console if console in upcoming.CONSOLES else "", max(1, number)

    @router.get("/upcoming")
    async def upcoming_page(request: Request) -> Response:
        who, _, refused = await authed(request)
        if who is None:
            return refused or redirect("/login")
        user, store = who[1], space.sync
        if not space.wants(user) or space.runtime.atlas is None:
            raise HTTPException(404)
        q, console, number = asked_of(request.query_params)
        lang = admin.lang(request)

        def look() -> dict[str, Any]:
            every = space.coming(user, lang)
            found = upcoming.narrowed(every, q, console)
            last = max(1, (len(found) + upcoming.PAGE - 1) // upcoming.PAGE)
            page = min(number, last)
            shown = found[(page - 1) * upcoming.PAGE : page * upcoming.PAGE]
            wished = wish_list.wishes(store, user.name) if store is not None else []
            return {
                "months": upcoming.months(shown),
                "total": len(found),
                "any": bool(every),
                "consoles": sorted({g.console for g in every}),
                "number": page,
                "last": last,
                "wished": {w.title_id for w in wished if w.platform == "switch"},
                "have": {g.title_id for g in shown if space.here_for(user, g.title_id) is not None},
            }

        return space.page(
            request,
            "upcoming.html",
            who,
            query=request.url.query,
            active="upcoming",
            q=q,
            console=console,
            may=space.can(user)["wish"],
            month_names=upcoming.MONTHS,
            soon=upcoming.SOON,
            address=upcoming_address,
            **await asyncio.to_thread(look),
        )

    @router.get("/upcoming/{title_id}/cover")
    async def upcoming_cover(title_id: str, request: Request) -> Response:
        """The cover Atlas names for a game still to come, taken once by the bridge and served from here."""
        who, _, refused = await authed(request)
        if who is None:
            return refused or redirect("/login")
        atlas, images = space.runtime.atlas, space.runtime.atlas_images
        if atlas is None or images is None or title_id not in atlas.announced() or space.hides(who[1], title_id):
            return Response("No such image.", 404, headers=_HEADERS)
        known = atlas.get(title_id)
        cover = known.cover if known is not None else None
        stored = await asyncio.to_thread(images.obtain, "cover", cover) if cover else None
        try:
            data = await asyncio.to_thread(stored.path.read_bytes) if stored is not None else None
        except OSError:
            data = None
        if stored is None or data is None:
            return Response("No such image.", 404, headers=_HEADERS)
        kind = "jpeg" if stored.extension == "jpg" else stored.extension
        return Response(
            data,
            media_type=f"image/{kind}",
            headers={**_HEADERS, "Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"},
        )

    @router.post("/upcoming/wish")
    async def wish_upcoming(request: Request) -> Response:
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        if not admin.own_form(request):
            return old_form(request)
        user, ident = who[1], fields.get("id", "")
        one = next((g for g in space.coming(user, admin.lang(request)) if g.title_id == ident), None)
        if one is None or not space.can(user)["wish"]:
            return old_form(request)  # it came out meanwhile, or the right was taken back
        wished = fields.get("wished") == "yes"
        q, console, number = asked_of(fields)
        caller = Account(scopes=frozenset(user.scopes), name=user.name)
        back = upcoming_address(q, console, number)
        done = "wish_added" if wished else "wish_removed"
        try:
            wish_list.change(space.lantern, caller, f"switch/{ident}", one.name, wished=wished)
        except ProblemError as problem:
            done = "wish_full" if problem.status == 413 else "wish_not_now"
        joint = "&" if "?" in back else "?"
        return redirect(f"{back}{joint}m={done}#game-{ident}")

    # -- what they follow (follows.py) -------------------------------------------------------------

    @router.post("/game/follow")
    async def follow_game(request: Request) -> Response:
        """A game, or its series, from the page of the game."""
        said = await acting(request)
        if isinstance(said, Response):
            return said
        who, fields, page = said
        listed = space.chosen(who[1], *page) if page else []
        on, what, ident = pressed(fields)
        names = {(GAME, g["id"]): g["name"] or g["id"] for g in listed}
        names |= {(SERIES, s["id"]): s["name"] for g in listed for s in g["series"]}
        if page is None or (what, ident) not in names or not listed[0]["can"]["follow"]:
            return old_form(request)
        if problem := follow(request, who[1], Follow(what, ident, names[what, ident], time.time()), on):
            return await game_page(request, who, page, *problem)
        return back(page, "followed" if on else "unfollowed")

    def pressed(fields: dict[str, str]) -> tuple[bool, str, str]:
        """What a button says: to follow it or not, the kind and the id. Never a switch, for the page may be old."""
        do, what, ident = [*fields.get("do", "").split(":", 2), "", ""][:3]
        return do == "yes", what, ident

    def follow(request: Request, user: User, one: Follow, on: bool) -> tuple[int, str] | None:
        """Follows it, or no longer does; what went wrong, if something did."""
        t = admin.tr(request)
        try:
            if not on:
                space.notices.store.unfollow(reader_of(user), one.what, one.id)
            elif not space.notices.wait_for(reader_of(user), one, MOST):
                return 409, t("You follow {count} things already: stop following some first.", count=MOST)
        except sqlite3.Error:
            return 503, t("This could not be saved: the disk of the server does not take it.")
        return None

    def follows_page(
        request: Request, who: tuple[PersonSession, User], text: str, status: int = 200, error: str | None = None
    ) -> Response:
        user, notices = who[1], space.notices
        text = " ".join(text.split())[:100]
        may = space.may_follow(user)
        places = {
            channel for (key, channel), on in notices.choices(reader_of(user)).items() if key == "followed" and on
        }
        return space.page(
            request,
            "follows.html",
            who,
            status,
            query=urlencode({"q": text}) if text else "",
            wishlist=space.wants(user),
            active="follows",
            rows=space.following(user),
            may=may,
            q=text,
            found=space.to_follow(user, text) if may and text else None,
            placed=bool(places),
            atlas=space.runtime.atlas is not None,
            error=error,
        )

    @router.get("/follows")
    async def follows_home(request: Request) -> Response:
        who, _, refused = await authed(request)
        if who is None:
            return refused or redirect("/login")
        return follows_page(request, who, request.query_params.get("q", ""))

    @router.post("/follows")
    async def change_follows(request: Request) -> Response:
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        on, what, ident = pressed(fields)
        text, name = fields.get("q", "")[:100], None
        if on:  # the name, and whether they may know of it, are never the form's to say
            seen = space.seen_by(who[1])
            title = space.runtime.browser.catalog().titles.get(ident) if what == GAME and game_id(ident) else None
            one = space.admin.events.shelf.series().get(ident) if what == SERIES else None
            if title is not None and seen(ident):
                name = title.name
            elif one is not None and any(seen(i) for i in one.games):
                name = one.name
            if name is None or not space.may_follow(who[1]):
                return old_form(request)
        if problem := follow(request, who[1], Follow(what, ident, name or "", time.time()), on):
            return follows_page(request, who, text, *problem)
        asked = f"q={quote(text, safe='')}&" if text else ""
        return redirect(f"/follows?{asked}m={'followed' if on else 'unfollowed'}#content")

    # -- the feeds --------------------------------------------------------------------------------

    def feeds_page(
        request: Request,
        who: tuple[PersonSession, User],
        status: int = 200,
        error: str | None = None,
        made: tuple[str, Feed] | None = None,
    ) -> Response:
        """`made`: the feed that was just given an address, which this answer alone shows."""
        mine, kinds = space.feeds(who[1]), feeds.available(space, who[1])
        if not mine and not kinds and not feeds.offered(space):
            raise HTTPException(404)
        return space.page(
            request,
            "feeds.html",
            who,
            status=status,
            active="account",
            on=feeds.offered(space),
            kinds=kinds,
            feeds=mine,
            read={f.id: utc(datetime.fromtimestamp(f.used, UTC))[:10] for f in mine if f.used is not None},
            address=f"{space.here(request)}/feeds/{made[0]}.atom" if made is not None else "",
            made=made[1] if made is not None else None,
            parts=FEED_PARTS,
            error=error,
        )

    @router.get("/feeds")
    async def feeds_home(request: Request) -> Response:
        who, _, refused = await authed(request)
        return refused or redirect("/login") if who is None else feeds_page(request, who)

    @router.post("/feeds")
    async def make_feed(request: Request) -> Response:
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        t, kind = admin.tr(request), fields.get("kind", "")
        if kind not in feeds.available(space, who[1]):
            return feeds_page(request, who, 403, t("Your account may not have this feed."))
        chosen = [part for part in FEED_PARTS if part in fields] if kind == LIBRARY else []
        try:
            made = accounts.feeds.create(who[1], kind, chosen, lang=admin.lang(request))
        except FeedError as error:
            return feeds_page(request, who, 400, t(str(error)))
        except (FeedsOff, sqlite3.Error):
            return feeds_page(request, who, 503, t("The feeds cannot be read or written for now."))
        space.runtime.history.event("feed_created", who[1].name, actor=who[1].name)
        return feeds_page(request, who, made=made)

    @router.post("/feeds/{ident}/renew")
    async def renew_feed(ident: str, request: Request) -> Response:
        who, _, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        try:
            made = accounts.feeds.renew(who[1], ident, lang=admin.lang(request))
        except (FeedsOff, sqlite3.Error):
            return feeds_page(request, who, 503, admin.tr(request)("The feeds cannot be read or written for now."))
        return feeds_page(request, who, made=made) if made is not None else redirect("/feeds")

    @router.post("/feeds/{ident}/delete")
    async def delete_feed(ident: str, request: Request) -> Response:
        who, _, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        try:
            if accounts.feeds.delete(who[1], ident):
                space.runtime.history.event("feed_deleted", who[1].name, actor=who[1].name)
        except (FeedsOff, sqlite3.Error):
            return feeds_page(request, who, 503, admin.tr(request)("The feeds cannot be read or written for now."))
        left = space.feeds(who[1]) or feeds.offered(space)
        return redirect("/feeds?m=feed_deleted" if left else "?m=feed_deleted")

    # -- what the consoles say of themselves -------------------------------------------------------

    @router.get("/telemetry")
    async def telemetry_page(request: Request) -> Response:
        who, _, refused = await authed(request)
        if who is None:
            return refused or redirect("/login")
        records, user, plan = space.lantern.telemetry, who[1], space.config.telemetry
        hides = partial(space.hides, user)
        shared = own(records, space.runtime.projection, user.name, hides) if records is not None else []
        histories = {
            (entry.console, entry.homebrew): found
            for entry, _ in shared
            if records is not None
            and (found := console_history.read(records, space.runtime.projection, [entry], hides=hides)) is not None
        }
        return space.page(
            request,
            "telemetry.html",
            who,
            active="telemetry",
            shared=shared,
            histories=histories,
            whole=request.query_params.get("history") == "all",
            keeps=plan.enabled and plan.history,
            chooses=records is not None and "messages" in records.settings.uses,
            ranks=plan.rankings_accounts if records is not None and "rankings" in records.settings.uses else None,
            ranks_downloads=records is not None and DOWNLOADED in records.settings.rankings,
            endless=any(h.days is None for h in histories.values()),
            words=SECTION_NAMES,
            downloads=any("downloads" in entry.uses for entry, _ in shared),
            on=records is not None and plan.enabled,
            keep=KEEP_DAYS,
            days=plan.days,
        )

    @router.post("/telemetry/stop")
    async def telemetry_stop(request: Request) -> Response:
        """Stops one section of a console and an app, its downloads being read, its history, its place in the rankings,
        being chosen by it for a message, all of it, or everything: what was kept of it alone is erased, and the
        console learns of it at its next sending."""
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        records, name = space.lantern.telemetry, who[1].name
        console, homebrew, section = (fields.get(k, "") for k in ("console", "homebrew", "section"))
        if records is not None:
            if section in (*TELEMETRY_SECTIONS, "downloads", "history", "messages", "rankings"):
                records.stop_choice(name, console, homebrew, section)
                if section == "messages" and records.entry(name, console, homebrew) is not None:
                    return redirect("/telemetry?m=telemetry_unchosen")
                if section == "rankings":
                    return redirect("/telemetry?m=rankings_stopped")
            elif console:
                records.stop(name, console, homebrew)
            elif fields.get("all"):
                records.stop(name)
            else:
                raise HTTPException(400)
        return redirect("/telemetry?m=" + ("downloads_stopped" if section == "downloads" else "telemetry_stopped"))

    # -- a copy of everything --------------------------------------------------------------------

    @router.get("/export")
    async def copy(request: Request) -> Response:
        who, _, refused = await authed(request)
        if who is None:
            return refused or redirect("/login")
        if wait := space.copies.hit(who[1].name):
            return account_page(request, who, 429, too_many(request, wait))
        name = export.file_name(who[1])
        made = export.Export(space.lantern, space.runtime, accounts, people, space.hides)
        return StreamingResponse(
            made.stream(who[1]),
            media_type="application/zip",
            headers={**_HEADERS, "Content-Disposition": f'attachment; filename="{name}"'},
        )

    # -- the messages --------------------------------------------------------------------------

    def messages_page(
        request: Request,
        who: tuple[PersonSession, User],
        status: int = 200,
        error: str | None = None,
        body: str = "",
    ) -> Response:
        user, cursor = who[1], request.query_params.get("c", "")
        if space.runtime.messages is None:
            raise HTTPException(404)
        t = admin.tr(request)

        def own_buttons(message: dict[str, Any]) -> list[dict[str, Any]]:
            """The buttons these pages have: an answer, a link, the screens that are pages here too. A game or a
            homebrew opens in the Lantern app alone."""
            shown = composer.shown_actions(message.get("actions", ()), t, admin.shelf())
            return [a for a in shown if a["kind"] in ("answer", "link") or a.get("screen") in composer.OWN_SCREENS]

        store, telling = space.runtime.messages, set()
        since = store.shares_since(user.name)
        page: dict[str, Any] = {"items": [], "next": None, "unread": 0}
        if space.may_write(user):
            desk = Desk.of(space.lantern, user.name, user.scopes, user.rating_cap)
            page = desk.page(cursor=cursor)
            # What was on a screen before the person agreed is never said (L-5.9-56)
            telling = {
                m["id"]
                for m in page["items"]
                if since is not None and m["from"] == "server" and (m["created"] >= since or not m["read"])
            }
            if page["unread"] and page["items"] and not cursor:
                desk.read(page["items"][0]["id"])  # what this page shows is read; the page still marks what was new
        return space.page(
            request,
            "messages.html",
            who,
            status=status,
            active="messages",
            open=space.may_write(user),
            gives=space.may_here(request, who, "POST", "/admin/messages/rights"),
            page=page,
            buttons=own_buttons,
            views=space.lantern.message_parts.views,
            chooses=(records := space.lantern.telemetry) is not None and "messages" in records.settings.uses,
            shares=store.shares_views(user.name),
            telling=telling,
            notes=store.notes(user.name),
            words=composer,
            body=body,
            size=space.lantern.message_limits.size,
            days=space.config.messages.days,
            client_id=secrets.token_urlsafe(18),
            error=error,
        )

    @router.get("/messages")
    async def messages(request: Request) -> Response:
        who, _, refused = await authed(request)
        return refused or redirect("/login") if who is None else messages_page(request, who)

    @router.post("/messages")
    async def write(request: Request) -> Response:
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        if not space.may_write(who[1]):
            return messages_page(request, who, 403)
        desk = Desk.of(space.lantern, who[1].name, who[1].scopes, who[1].rating_cap)
        try:
            desk.write(typed(fields.get("body", "")), fields.get("client_id", ""))
        except ProblemError as problem:
            return messages_page(
                request, who, problem.status, admin.tr(request)(refusal(problem)), fields.get("body", "")
            )
        return redirect("/messages?m=message_sent")

    @router.post("/messages/{message_id}/answer")
    async def answer_message(message_id: str, request: Request) -> Response:
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        user = who[1]
        if not space.may_write(user):
            return messages_page(request, who, 403)
        desk = Desk.of(space.lantern, user.name, user.scopes, user.rating_cap)
        if not desk.answer(message_id, fields.get("choice", "")):
            said = admin.tr(request)("This answer was not taken: the message may have changed or be gone.")
            return messages_page(request, who, 400, said)
        return redirect("/messages?m=message_answered")

    @router.post("/messages/views")
    async def share_views(request: Request) -> Response:
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        user, on = who[1], bool(fields.get("share"))
        if not space.may_write(user) or (on and not space.lantern.message_parts.views):
            return messages_page(request, who, 403)
        Desk.of(space.lantern, user.name, user.scopes, user.rating_cap).share(on)
        return redirect("/messages?m=" + ("views_on" if on else "views_off"))

    @router.post("/messages/seen")
    async def saw_messages(request: Request) -> Response:
        """The messages whose whole text came on this page's screen, as its script says it."""
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        if space.may_write(who[1]):
            ids = [i for i in fields.get("ids", "").split(",") if i][:PER_PAGE]
            Desk.of(space.lantern, who[1].name, who[1].scopes, who[1].rating_cap).saw(ids)
        return Response(status_code=204, headers=_HEADERS)

    @router.get("/messages/image/{sha256}")
    async def message_image(sha256: str, request: Request) -> Response:
        who, _, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        user = who[1]
        desk = Desk.of(space.lantern, user.name, user.scopes, user.rating_cap)
        return picture(desk.image(sha256) if space.may_write(user) else None)

    @router.post("/messages/{message_id}/remove")
    async def remove_message(message_id: str, request: Request) -> Response:
        who, _, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        if space.may_write(who[1]):
            Desk.of(space.lantern, who[1].name, who[1].scopes, who[1].rating_cap).remove(message_id)
        return redirect("/messages?m=message_removed")

    # -- the password ------------------------------------------------------------------------

    def own_tokens(request: Request, user: User) -> dict[str, Any] | None:
        """The tokens of the API this account made, and what it may give to a new one; None when there is nothing to
        say: the API is off, or lets the accounts have none and this one has none left."""
        plan, store = space.config.api, accounts.tokens
        if not plan.enabled:
            return None
        try:
            held = [x for x in store.page(user.name) if x.account_created == user.created]
        except (TokensOff, sqlite3.Error):
            return None
        may = tokens.member_choices(user.scopes, plan.member_rights) if not user.frozen else ()
        if not held and not may:
            return None
        return {
            "held": sorted(held, key=lambda x: x.name.casefold()),
            "now": {x.id: tokens.standing(x, user, plan.member_rights) for x in held},
            "may": may,
            "full": len(held) >= MAX_MEMBER,
            "most": MAX_MEMBER,
            "lan_only": plan.lan_only,
            "address": (admin.address(request) or str(request.base_url).rstrip("/")) + API_BASE,
        }

    def security_page(
        request: Request,
        who: tuple[PersonSession, User],
        status: int = 200,
        error: str | None = None,
        **more: Any,
    ) -> Response:
        return space.page(
            request,
            "security.html",
            who,
            status=status,
            active="security",
            access=people.access(who[1]),
            oidc=space.oidc is not None,
            oidc_label=admin.sign_in.oidc.label if admin.sign_in is not None and admin.sign_in.oidc is not None else "",
            proxy_says=identity.name if (identity := admin.proxy_identity(request)) is not None else None,
            others=people.others(request.cookies.get(COOKIE)),
            **passkey_card(side, request, who),
            mailbox=space.mail.mailbox(who[1]) if space.mail is not None else None,
            lost=space.mail is not None and space.mail.lost_check(who[1]),
            writes=space.writes,
            error=error,
            api=own_tokens(request, who[1]),
            words=tokens,
            days=[days for days in LIFETIMES if days is not None],
            **{"wanted": tokens.Draft(), "wrong": "", **more},
        )

    # -- what they are told, and where (notice_pages.py) ---------------------------------------

    @router.get("/sw.js")
    async def worker() -> Response:
        """The service worker, at the root of the pages so that it covers them all (it caches nothing)."""
        return Response(
            (static / "sw.js").read_bytes(),
            media_type="text/javascript",
            headers={**_HEADERS, "Cache-Control": "no-cache"},
        )

    @router.get("/manifest.webmanifest")
    async def manifest() -> Response:
        """What a phone puts on its Home Screen: these pages, under the name of the server."""
        icons = [
            {"src": f"/account/static/icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png", "purpose": "any"}
            for n in (192, 512)
        ]
        body = {
            "name": space.config.name,
            "short_name": space.config.name[:24],
            "id": "/account",
            "start_url": "/account",
            "scope": "/account",
            "display": "standalone",
            "background_color": "#081020",
            "theme_color": "#081020",
            "icons": icons,
        }
        return Response(json.dumps(body), media_type="application/manifest+json", headers=_HEADERS)

    async def person(request: Request) -> notice_pages.Person | Response:
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        return notice_pages.Person(reader_of(who[1]), fields, who)

    notice_pages.add(
        router,
        notice_pages.Side(
            base="/account",
            notices=space.notices,
            push=admin.events.push,
            person=person,
            page=lambda request, template, who, status, **shown: space.page(
                request, f"shared/{template}", who, status, active="notifications", **shown
            ),
            redirect=lambda _request, path: redirect(path),
            lang=admin.lang,
            tr=admin.tr,
            secure=admin.secure,
            game=lambda who, ident: admin.events.game(who[1], ident),
            wished=lambda who, ident, name: admin.events.wished_name(who[1], ident, name),
            headers=_HEADERS,
            address=lambda who: space.mail.mailbox(who[1]) if space.mail is not None else None,
            offers_home=lambda who: admin.events.offers_home(who),  # noqa: PLW0108 (a reload replaces the events)
        ),
    )

    @router.get("/security")
    async def security(request: Request) -> Response:
        who, _, refused = await authed(request)
        if who is None:
            return refused or redirect("/login")
        if request.query_params.get("m") == "tie_taken":
            return security_page(request, who, 409, admin.tr(request)(TIED_ELSEWHERE))
        return security_page(request, who)

    # -- somebody from outside: the single sign-on and the trusted proxy ------------------------

    @router.post("/security/sso")
    async def tie_sso(request: Request) -> Response:
        """Sends a signed-in account to the provider, to be tied to who it says they are. Never by a name."""
        who, _, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        if space.oidc is None:
            raise HTTPException(404)
        found = await to_provider(request, None)
        if isinstance(found, Response):
            return found
        space.tying[found[1]] = _Tying(
            who[1].name, who[1].created, request.cookies.get(COOKIE, ""), time.monotonic() + signin.ATTEMPT_SECONDS
        )
        # a page that leads on: the policy of these pages lets no form end at another site
        return bound(admin.onward(request, found[0]), request, found[1])

    @router.post("/security/proxy")
    async def tie_proxy(request: Request) -> Response:
        """Ties a signed-in account to the person the trusted proxy names in this very request."""
        who, _, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        identity = admin.proxy_identity(request)
        if identity is None:
            raise HTTPException(404)
        keep = request.cookies.get(COOKIE)
        problem = await asyncio.to_thread(lambda: people.tie(who[1], proxy=identity.name, keep=keep))
        if problem is not None:
            return security_page(request, who, 409, admin.tr(request)(problem))
        log.info("an account was tied to the person of the trusted proxy by its own person")
        space.runtime.history.event("account_tied", who[1].name, "proxy", actor=who[1].name)
        way_in_changed(who[1], "tied")
        return redirect("/security?m=tied")

    @router.post("/security/sso/remove")
    @router.post("/security/proxy/remove")
    async def untie(request: Request) -> Response:
        who, _, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        way = request.url.path.rsplit("/", 2)[-2]
        keep = request.cookies.get(COOKIE)
        problem = await asyncio.to_thread(lambda: people.untie(who[1], way, keep))
        if problem is not None:
            return security_page(request, who, 409, admin.tr(request)(problem))
        log.info("an account took its tie to somebody from outside away")
        space.runtime.history.event(
            "account_untied", who[1].name, "single sign-on" if way == "sso" else "proxy", actor=who[1].name
        )
        way_in_changed(who[1], "untied")
        return redirect("/security?m=untied")

    @router.post("/security/password")
    async def password(request: Request) -> Response:
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        t, user = admin.tr(request), who[1]
        new = fields.get("password", "")
        if new != fields.get("again", ""):
            return security_page(request, who, 400, t("The two new passwords differ."))
        if wait := space.attempts.hit(space.key(request)) or space.names.hit(user.name):
            return security_page(request, who, 429, too_many(request, wait))
        if not await space.hashed(lambda: people.check(user, fields.get("current", ""))):
            return security_page(request, who, 400, t("The current password is not right."))
        keep = request.cookies.get(COOKIE)
        problem = await space.hashed(lambda: people.set_password(user, new, keep))
        if problem is not None:
            return security_page(request, who, 400, t(problem))
        log.info("an account changed the password of its own pages")
        if space.mail is not None:
            space.mail.tell_account(user, "password")
        return redirect("/security?m=password_changed")

    async def owner(request: Request, fields: dict[str, str], user: User) -> tuple[int, str] | None:
        """Whoever changes the address could then ask for a new password: the one of now is needed, if there is one.
        The status and the text of the refusal, or None."""
        if not people.access(user).password:
            return None
        if wait := space.attempts.hit(space.key(request)) or space.names.hit(user.name):
            return 429, too_many(request, wait)
        if not await space.hashed(lambda: people.check(user, fields.get("current", ""))):
            return 400, admin.tr(request)("The current password is not right.")
        return None

    @router.post("/security/email")
    async def address(request: Request) -> Response:
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        t = admin.tr(request)
        if space.mail is None or not space.writes:
            raise HTTPException(404)
        found = parse_mailbox(fields.get("address", ""))
        if found is None:
            return security_page(request, who, 400, t("This is not an e-mail address."))
        if (wrong := await owner(request, fields, who[1])) is not None:
            return security_page(request, who, *wrong)
        try:
            if not space.mail.ask_check(who[1], found, admin.lang(request)):
                return security_page(request, who, 429, t("Too many messages were asked for: try again in an hour."))
        except MAIL_FAILS:
            return security_page(request, who, 503, t(_NOT_NOW))
        return redirect("/security?m=address_asked")

    @router.post("/security/email/remove")
    async def address_remove(request: Request) -> Response:
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        if (wrong := await owner(request, fields, who[1])) is not None:
            return security_page(request, who, *wrong)
        try:
            if space.mail is not None:
                space.mail.remove(who[1])
        except MAIL_FAILS:
            return security_page(request, who, 503, admin.tr(request)(_NOT_NOW))
        return redirect("/security?m=address_removed")

    @router.post("/security/others")
    async def end_others(request: Request) -> Response:
        who, _, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        people.end_others(who[1], request.cookies.get(COOKIE))
        return redirect("/security?m=ended")

    # -- the tokens of the API ---------------------------------------------------------------

    @router.post("/security/tokens")
    async def token_create(request: Request) -> Response:
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        t, user, plan = admin.tr(request), who[1], space.config.api
        if not plan.enabled:
            return redirect("/security")
        draft = tokens.read(fields, own=True)
        try:
            accounts.tokens.check(draft.name, draft.rights, days=draft.days)
            if wait := space.making.hit(user.name):
                return security_page(request, who, 429, too_many(request, wait), wanted=draft)
            secret, made = accounts.tokens.create(
                draft.name,
                draft.rights,
                made_by=user.name,
                days=draft.days,
                owner=user,
                member_rights=plan.member_rights,
            )
        except TokenError as problem:
            said = t(problem.text, **problem.values)
            return security_page(request, who, 400, said, wanted=draft, wrong=problem.field or "name")
        except (TokensOff, sqlite3.Error):
            return redirect("/security")
        log.info("an account made a token of the API")
        space.runtime.history.event("token_created", made.name, user.name, actor=user.name)
        return security_page(request, who, made=made, secret=secret)

    @router.post("/security/tokens/revoke")
    async def token_revoke(request: Request) -> Response:
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        user, store = who[1], accounts.tokens
        try:
            found = store.get(fields.get("id", ""))
            if found is None or (found.account, found.account_created) != (user.name, user.created):
                return redirect("/security?m=token_revoked")  # revoked already, or none of theirs: nothing is said
            gone = store.revoke(found.id)
        except (TokensOff, sqlite3.Error):
            return redirect("/security")
        if gone is not None:
            log.info("an account revoked a token of the API")
            space.runtime.history.event("token_revoked", gone.name, user.name, actor=user.name)
        return redirect("/security?m=token_revoked")

    # -- a device that waits --------------------------------------------------------------------

    def as_admin(request: Request, who: tuple[PersonSession, User], entry: Pending | None) -> str:
        """The administration's page of this pairing, for a person who could approve it there; "" for another."""
        if entry is None or not space.may_here(request, who, "POST", f"/admin/pairings/{entry.id}"):
            return ""
        return f"/admin/pair?code={typed_code(entry.code)}&user={quote(who[1].name, safe='')}"

    def pair_page(
        request: Request,
        who: tuple[PersonSession, User],
        status: int = 200,
        error: str | None = None,
        entry: Pending | None = None,
    ) -> Response:
        desk, stage = space.lantern.desk, None
        after = request.query_params.get("after", "")
        if desk is not None and entry is not None:
            desk.saw(entry)  # its console now says that somebody looks at it (spec § 5.2, "While it waits")
            stage = admin.pairs.look(desk, entry, who[1].name)
        elif desk is not None and after:  # a pairing this account just answered, followed to its end
            stage = admin.pairs.stand(desk, after, who[1].name)
        return space.page(
            request,
            "pair.html",
            who,
            status=status,
            active="pair",
            entry=entry,
            stage=stage,
            held=entry is not None and space.held_back(entry),
            suspended_one=entry is not None and space.has_suspended(who[1]),
            as_admin=as_admin(request, who, entry),
            **(admin.code_field(request) | ({"typed": ""} if status == 429 else {})),
            follow=f"/account/pair/state/{quote(stage.id, safe='')}" if stage is not None else "",
            grantable=space.grantable(entry, who[1]) if entry is not None else (),
            words=RIGHTS,
            error=error,
        )

    def find(request: Request, typed: str) -> tuple[Pending | None, int, str | None]:
        """The device that waits with this code, else the status and the text of the answer."""
        t, key, desk = admin.tr(request), space.key(request), space.lantern.desk
        if wait := space.codes.wait(key):
            return None, 429, too_many(request, wait)
        code = pair_code(typed)
        entry = desk.by_code(code) if desk is not None and code else None
        if entry is None:
            space.codes.record(key)
            return None, 404, t("No device is waiting with this code. It may have expired: start again on the device.")
        return entry, 200, None

    @router.get("/pair")
    async def pair(request: Request) -> Response:
        who, _, refused = await authed(request)
        code = pair_code(request.query_params.get("code"))
        if who is None:
            response = refused or redirect("/login")
            if code and space.safe(request):
                wait_for(response, request, _PAIR_COOKIE, code)
            return response
        if not request.query_params.get("code"):
            return pair_page(request, who)
        entry, status, error = find(request, code)
        return pair_page(request, who, status, error, entry)

    @router.post("/pair")
    async def decide(request: Request) -> Response:
        who, fields, refused = await authed(request)
        if refused is not None or who is None:
            return refused or redirect("/login")
        user, t, desk = who[1], admin.tr(request), space.lantern.desk
        entry, status, error = find(request, fields.get("code", ""))  # the code again: an id proves nothing was seen
        if entry is None or desk is None:
            return pair_page(request, who, status, error)
        admin.pairs.look(desk, entry, user.name)
        after = f"&after={quote(entry.id, safe='')}"
        if fields.get("decision") == "refuse":
            desk.refuse(entry)
            admin.pairs.decided(entry.id, "refused")
            space.runtime.history.event("pairing_refused", detail=entry.device[:64], actor=user.name)
            return redirect(f"/pair?m=refused{after}")
        if fields.get("decision") != "approve":
            return pair_page(request, who, 400, None, entry)
        if user.frozen:
            return pair_page(request, who, 403, t("Your account is frozen: it cannot add a device."), entry)
        if space.held_back(entry):
            return pair_page(
                request, who, 403, t("This device was suspended by the person who runs the server."), entry
            )
        kept = tuple(s for s in space.grantable(entry, user) if fields.get(f"scope.{s}"))
        if not kept:
            return pair_page(request, who, 400, t("Keep at least one right."), entry)
        cap = None
        for device in accounts.devices(user.name):  # the same device again keeps the limit an operator put on it
            if entry.key is not None and device.key == entry.key:
                cap = ratings.stricter(cap, device.rating_cap)
        desk.approve(entry, user.name, scopes=kept, rating_cap=cap)
        log.info("an account approved a device for itself: %s", ", ".join(kept))
        admin.pairs.decided(entry.id, "approved")
        space.runtime.history.event("paired", user.name, entry.device[:64], actor=user.name)
        return redirect(f"/pair?m=paired{after}")

    @router.get("/pair/state/{pairing_id}")
    async def pair_state(pairing_id: str, request: Request) -> Response:
        """Where a pairing that this account looked at stands, for the page that follows it: never another's."""
        who, _, refused = await authed(request)
        desk = space.lantern.desk
        if refused is not None or who is None:
            return Response(status_code=401, headers=_HEADERS)
        stand = admin.pairs.stand(desk, pairing_id, who[1].name) if desk is not None else None
        if stand is None:
            return Response(status_code=404, headers=_HEADERS)
        return JSONResponse(stand.document(), headers={**_HEADERS, "Cache-Control": "no-store"})

    app.include_router(router)
