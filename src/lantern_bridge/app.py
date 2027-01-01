"""The web application: the SDK's LanternApp behind its FastAPI adapter.

The protocol (routes, pairing, tokens, files, events) is the toolkit's; the
bridge brings the library it serves: the hashed files of its sources, and
its accounts, kept in the state directory.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import logging
import sqlite3
import time
from collections.abc import Callable, Collection, Iterable, Sequence
from datetime import UTC, date, datetime
from functools import partial
from importlib import resources
from math import ceil
from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from lantern import ratings
from lantern._base import JSONObject, JSONValue
from lantern.grants import make_grant
from lantern.models import App, Title
from lantern.server import LanternApp, ServerRequest, ServerResponse, SqliteAccounts
from lantern.server.accounts import AccountError, Device, utc
from lantern.server.events import LibraryChange, NewEvent, Recorded
from lantern.server.fastapi import include
from lantern.server.http import ProblemError, json_response, not_found, platform_of
from lantern.server.library import LIBRARY_FAMILIES, Account, Library
from lantern.server.message_parts import MessageParts
from lantern.server.messages import MessageLimits
from lantern.server.pairing import PairingDesk, Pending
from lantern.server.rankings import Download, Rankings
from lantern.server.title_requests import RequestAnswers, StoredRequest
from lantern.server.views import View
from starlette.exceptions import HTTPException as StarletteHTTPException

from lantern_bridge import (
    channel,
    closing,
    health,
    links,
    passes,
    plain_door,
    rankings,
    reaging,
    speeds,
    takeover,
    twins,
)
from lantern_bridge import services as registry
from lantern_bridge.about import server_about
from lantern_bridge.account import pages as own_pages
from lantern_bridge.account.store import PeopleStore
from lantern_bridge.accounts import BridgeAccounts
from lantern_bridge.admin import Admin, mount, netguard, network_page
from lantern_bridge.admin.auth import Office
from lantern_bridge.admin.i18n import LANGUAGES, translator
from lantern_bridge.admin.i18n import counter as plural
from lantern_bridge.admin.roles import RoleStore
from lantern_bridge.admin.watching import watcher
from lantern_bridge.announce import Announcer
from lantern_bridge.api import routes as api
from lantern_bridge.api.limits import Limits
from lantern_bridge.api.tokens import FILE as TOKENS_FILE
from lantern_bridge.api.tokens import TokenStore
from lantern_bridge.app_backups import FOLDER as BACKUPS_FOLDER
from lantern_bridge.app_backups import BridgeAppBackups, limits_of, open_app_backups
from lantern_bridge.companions import Companions
from lantern_bridge.compress import Compressor
from lantern_bridge.config import Config, save
from lantern_bridge.connections import MAIL, METRICS, MQTT, NTFY, SIGNIN, Connections
from lantern_bridge.copied import Copied
from lantern_bridge.delivery import Delivery
from lantern_bridge.deposits import Deposits
from lantern_bridge.downloads import Downloads
from lantern_bridge.family import Family
from lantern_bridge.feeds import routes as feeds
from lantern_bridge.feeds.store import FILE as FEEDS_FILE
from lantern_bridge.feeds.store import FeedStore
from lantern_bridge.fleet import counter
from lantern_bridge.game_cache import GameCache
from lantern_bridge.game_requests import FILE as REQUESTS_FILE
from lantern_bridge.game_saves import FOLDER as SAVES_FOLDER
from lantern_bridge.game_saves import limits_of as limits_of_saves
from lantern_bridge.game_saves import over_the_room
from lantern_bridge.history import machine_of
from lantern_bridge.hook_events import Item
from lantern_bridge.keeping import behind
from lantern_bridge.kept_lists import FILE as LISTS_FILE
from lantern_bridge.kept_lists import open_lists
from lantern_bridge.line import HOW, Line
from lantern_bridge.logs import LogRing, install
from lantern_bridge.mail import Mail, returns
from lantern_bridge.maintenance import Keeper
from lantern_bridge.messages import FILE as MESSAGES_FILE
from lantern_bridge.messages import open_messages
from lantern_bridge.metrics import render
from lantern_bridge.mirroring import Mirroring
from lantern_bridge.mirrors import Mirrors
from lantern_bridge.nearby import proxies_of
from lantern_bridge.neighbours import Links
from lantern_bridge.network import Names, Network
from lantern_bridge.notice_events import Events, wire
from lantern_bridge.notices import FILE as NOTICES_FILE
from lantern_bridge.notices import Notices, NoticeStore
from lantern_bridge.outbox import Postman
from lantern_bridge.pacing import Pacer
from lantern_bridge.pickups import FILE as PICKUPS_FILE
from lantern_bridge.pickups import LIMITS as PICKUP_LIMITS
from lantern_bridge.pickups import OVER, open_pickups
from lantern_bridge.push import FILE as DEVICES_FILE
from lantern_bridge.push import DeviceStore, Push
from lantern_bridge.reload import Reloadable
from lantern_bridge.runtime import Runtime
from lantern_bridge.sealing import Sealer
from lantern_bridge.sending import FILLING, Sender, include_files, include_mirror
from lantern_bridge.sendings import Follower, stop_all
from lantern_bridge.shared_time import FILE as GROUPS_FILE
from lantern_bridge.shared_time import open_groups
from lantern_bridge.shares import Shares
from lantern_bridge.sight import Sight, Sights
from lantern_bridge.sources.certificates import Guard
from lantern_bridge.sources.lantern import COPY, SPENT, VIA
from lantern_bridge.standby import Standby
from lantern_bridge.standin import StandIns
from lantern_bridge.targeting import USE as CHOSEN
from lantern_bridge.targeting import follow_up
from lantern_bridge.telemetry import Shelf, open_telemetry, settings_of, sweeper
from lantern_bridge.traffic import Paired, TrafficMiddleware
from lantern_bridge.upstream import BridgeLibrary
from lantern_bridge.webhooks import Webhooks
from lantern_bridge.wish_list import FILE as SYNC_FILE
from lantern_bridge.wish_list import open_sync


def make_app(
    config: Config,
    state_dir: Path,
    *,
    run: bool = True,
    json_logs: bool = False,
    config_path: Path | None = None,
    port: int | None = None,
    host: str | None = None,
) -> Reloadable:
    """A Lantern server for `config`; its state (index, accounts) lives in `state_dir`.

    `config_path` is the file the settings pages write (by default `config.toml` in `state_dir`). The server it
    returns builds a new one from that file when the settings change (see `reload.py`), with no restart.
    `port` is the one it listens on, which no webhook may call, and `host` its address: a bridge that stands in for
    another one listens there too.
    `run=False` leaves the background pass off (tests call `app.state.runtime.cycle()`).
    """
    state_dir.mkdir(parents=True, exist_ok=True)
    path = config_path or state_dir / "config.toml"
    ring = LogRing()
    install(ring, json_lines=json_logs)
    people = PeopleStore(state_dir / "people.json", RoleStore(state_dir / "roles.json"))
    store = Office(people)
    if takeover.due(state_dir):  # the operators of before become accounts, once (takeover.py)
        try:
            with contextlib.closing(SqliteAccounts(state_dir / "accounts.sqlite3")) as before:
                takeover.take_over(state_dir, before, people)
        except (takeover.TakeoverError, AccountError, OSError, sqlite3.Error) as error:
            store.blocked = f"{takeover.FILE} could not be taken over ({error})"
    if (locked := store.locked) is not None:
        logging.getLogger("lantern_bridge.admin").warning("the administration pages are off: %s", locked)
    elif store.setup_code() is not None:
        logging.getLogger("lantern_bridge.admin").warning(
            "no administrator yet: open /admin/ and enter the setup code %s", store.setup_code()
        )
    if (locked := people.locked) is not None:
        logging.getLogger("lantern_bridge.account").warning("the accounts' own pages are off: %s", locked)
    compressor = Compressor(state_dir)  # shared: a job goes on through a settings reload
    cache = GameCache(state_dir)  # shared: the games of the shops kept here, and what is being read of them
    cache.waits = True  # until the library says which games are pinned
    network = Network(state_dir)  # shared: a minute being measured does not end with a settings reload
    cache.meter = network.read
    pacer = Pacer()  # shared: the files on their way go on, at the speed of the new settings
    pacer.usual = lambda key: known.rate if (known := network.usual(key)) is not None else None
    line = Line(state_dir, network, pacer)  # shared: nobody loses their place
    guard = Guard()  # shared: a certificate trusted until the bridge stops stays so through a settings reload
    connections = Connections()  # shared: one that is down is not news again after a settings reload
    mirrors = Mirrors(state_dir)  # shared: what each holds is not asked again
    mirroring = Mirroring(state_dir, cache)  # shared: what it gives goes on
    mirroring.sent, mirroring.line = lambda: network.sent, lambda: network.line
    standby = Standby(state_dir, path)  # shared: it knows this machine, and who took its place
    deposits = Deposits(state_dir)  # shared: who was heard of is not asked again
    standins = StandIns(state_dir, deposits, host=host, port=port, json_logs=json_logs)  # shared: they go on
    deposits.raised = standins.raised
    copied = Copied(state_dir)  # shared: who the main bridge is
    companions = Companions(copied)  # shared: the consoles are told the same through a settings reload
    neighbours = Links(state_dir, Sealer(state_dir))  # shared: a server being asked to let the bridge in goes on
    shares = Shares(state_dir)  # shared: what is given to other bridges, and who sees what they give
    family = Family(state_dir)  # shared: who looks after whose account
    webhooks = Webhooks(state_dir, port=port)  # shared: what waits to be sent goes on through a settings reload
    # The subscriptions of before had no owner, and told every operator of everything: they are dropped, and each
    # browser is turned on again by its person. This line goes with the first release after 0.1.0.
    (state_dir / "push.json").unlink(missing_ok=True)
    # shared: the browsers' subscriptions, and what waits to be told
    notices = Notices(NoticeStore(state_dir / NOTICES_FILE))
    push = Push(DeviceStore(state_dir / DEVICES_FILE, Sealer(state_dir)), config.name, counter=plural)
    mail = Mail(state_dir)  # shared likewise
    mail.translate = translator  # a message speaks the language of its person
    keeper = Keeper(state_dir)  # shared: a maintenance, and the downloads it lets end, go on through a settings reload
    # shared, and the same after a restart: a console goes on with its download, and with the list it reads page by page
    sealer = Sealer(state_dir)
    addresses, marks = sealer.derive("addresses of the files"), sealer.derive("marks of the lists")
    lookout = twins.Lookout(config)  # shared: a change of settings makes no new bridge
    limits = Limits()  # shared: a token that changes the settings is not counted anew
    kept = (
        store,
        people,
        ring,
        compressor,
        guard,
        webhooks,
        notices,
        push,
        mail,
        cache,
        network,
        pacer,
        line,
        neighbours,
        shares,
        family,
        lookout,
        limits,
        keeper,
        connections,
        mirrors,
        mirroring,
        standby,
        deposits,
        standins,
        copied,
        companions,
        addresses,
        marks,
    )
    shell = Reloadable(
        lambda cfg, shell: _build(cfg, state_dir, path, kept, shell),
        config,
        path,
        run=run,
    )
    shell.door = closing.door(standby, lambda: shell.state.admin_pages)
    return shell


def _hidden(runtime: Runtime, accounts: BridgeAccounts, name: str, title_id: str) -> bool:
    """Whether this title is there, and hidden from this account."""
    user = accounts.user(name)
    return user is not None and runtime.projection.title(title_id) is not None and accounts.limit(user).hides(title_id)


def _wire_sights(runtime: Runtime, lantern: _Server, accounts: BridgeAccounts, sights: Sights) -> None:
    """Who sees what is asked of `sights` by the protocol; those concerned are told when a game changes place."""

    def moved(everybody: bool) -> None:
        lantern.view_changed(None if everybody else [share.account for share in runtime.shares.given()])

    def reaged() -> None:
        """Who has an age limit asks what changed: what was hidden from them, or shown, may not be."""
        lantern.look_again([user.name for user in accounts.users() if accounts.strictest_cap(user) is not None])

    lantern.view = sights.view
    runtime.projection.moved = moved
    runtime.projection.reaged = reaged
    accounts.capped = lambda name: lantern.look_again([name])
    try:
        runtime.shares.settle([user.name for user in accounts.users()], runtime.friends)
    except OSError as error:
        logging.getLogger("lantern_bridge.shares").error("%s cannot be written: %s", runtime.shares.path.name, error)
    try:
        runtime.family.settle(accounts.users())
    except OSError as error:
        logging.getLogger("lantern_bridge.family").error("%s cannot be written: %s", runtime.family.path.name, error)


def _no_page(_: ServerRequest) -> ServerResponse:
    """The SDK asks for a page of ours instead of its fallback; its adapter then leaves `/pair` to the application."""
    raise RuntimeError("/pair is a route of the application")


def _move_webhook(config: Config, path: Path, webhooks: Webhooks) -> None:
    """`webhook` of config.toml, the only address there was before the destinations, becomes one of them and leaves the
    file. Only bridges older than the first release have it: this goes with the second release."""
    url = config.left("webhook")
    if url is None or (isinstance(url, str) and url.strip() and not webhooks.take_over(url)):
        return
    config.drop("webhook")
    try:
        save(path, config)
    except OSError as error:  # moved all the same: the next start finds the address there already
        logging.getLogger("lantern_bridge.webhooks").warning(
            "the settings file still holds its old webhook: %s", type(error).__name__
        )


def _wire_mirrors(
    runtime: Runtime, lantern: _Server, accounts: BridgeAccounts, *, mirrors: Mirrors, mirroring: Mirroring
) -> None:
    """The mirrors of this bridge, and the bridges it is a mirror of, follow the library and the accounts of now."""

    def device(ident: str) -> Device | None:
        found = accounts.device(ident) if ident else None
        user = accounts.user(found.user) if found is not None else None
        return found if user is not None and not user.frozen else None

    runtime.mirrors, runtime.mirroring, lantern.mirrors = mirrors, mirroring, mirrors
    runtime.keeper.mirroring = mirroring
    if mirrors.runtime is not None:  # built again with other settings
        mirrors.rename(mirrors.runtime.config.networks, runtime.config.networks)
    mirrors.runtime, mirrors.device = runtime, device
    if (seed := lantern.grant_seed) is not None:
        mirrors.grant = lambda sha256, size: make_grant(seed, lantern.uid, sha256, size, int(time.time()) + 60)
    mirroring.local = runtime.projection.here
    mirroring.own = lambda sha256: sha256 in runtime.projection.far
    mirroring.changed = runtime.keeper.plan


def _tell_of_pairings(desk: PairingDesk, webhooks: Webhooks) -> None:
    """Somebody waits for an approval: the webhooks are told which device, never its code, which is what approves it."""
    before = desk.announce

    def waiting(entry: Pending) -> None:
        if before is not None:
            before(entry)
        webhooks.tell("pairing.waiting", {"device": entry.device})

    desk.announce = waiting


class _Server(LanternApp):
    """The SDK's server, whose sign-out by a device leaves its line in the bridge's journal too, and which ranks its
    games once its library is read."""

    def __init__(self, runtime: Runtime, library: Library, **how: Any) -> None:
        super().__init__(library, **how)
        self.runtime, self.history = runtime, runtime.history
        self.mirrors: Mirrors | None = None
        self.pages_locked = False  # the accounts' pages answer nothing: their file cannot be read
        self.told: Callable[[Sequence[StoredRequest]], None] | None = None  # of the answers, by the notices
        self.asked: Callable[[str, str | None], None] | None = None  # who asks for a game, and in which languages
        self.moved: Callable[[Sequence[NewEvent]], None] | None = None  # of the games sent, likewise

    def route(self, request: ServerRequest) -> ServerResponse:
        """An empty list, said before the first reading ends, would empty the shelf of who reads it: later, instead."""
        # looked at first: it may be filled meanwhile. With Games off there is no list to wait for
        early = self.runtime.games_on and self.runtime.unread and not self.runtime.listed
        if not early or request.path.removeprefix(f"{self.base}/v1/").split("/")[0] not in (
            "apps",
            "titles",
            "sections",
        ):
            return super().route(request)
        try:
            answer = super().route(request)
        except ProblemError as error:  # who may not read is told so
            if error.status != 404:
                raise
        else:
            if answer.status not in (200, 304):
                return answer
        later = {"Retry-After": str(FILLING)}
        raise ProblemError(503, "unavailable", "The library is being read again; ask again.", headers=later)

    def caps(self, account: Account) -> Callable[[str, str], bool]:
        """What the SDK hides for their age, and the games whose age no source could tell yet. What `view` hides comes
        on top of it: `hides` stays the SDK's."""
        cap, projection = account.rating_cap, self.runtime.projection
        if cap is None:
            return super().caps(account)
        elsewhere = ratings.hidden((), cap)  # the bridge has games of one platform: no other has a rating
        return lambda platform, title_id: projection.hides(title_id, cap) if platform == "switch" else elsewhere

    def _ranked(self) -> tuple[Rankings | None, dict[tuple[str, str], App]]:
        """Before the library is read, those already counted: the lists of the week would be counted on an empty one,
        and kept."""
        return super()._ranked() if self.runtime.listed else (rankings.standing(self.telemetry), {})

    def _downloads(self, first: date, users: Collection[str]) -> list[Download] | None:
        """What the most downloaded games are counted from; None, and nothing is read, when that list is not given or
        when the activity does not hold the whole period."""
        records = self.telemetry
        if records is None or rankings.DOWNLOADED not in records.settings.rankings:
            return None
        if not rankings.covers(self.runtime.diary.whole_since(), first):
            return None
        given = {share.account for share in self.runtime.shares.given()}  # what a bridge takes, nobody plays
        return super()._downloads(first, [user for user in users if user not in given])

    def file_hidden(self, account: Account, file_id: str) -> bool:
        """The same answer as the SDK's, without going through the whole library for each piece of each game."""
        place = self.runtime.projection.place_of(file_id)
        if place is None:
            if self.runtime.shares.of(account.name) is not None:
                return True
            return super().file_hidden(account, file_id)
        view = self.view_of(account)
        if view is not None and not (isinstance(view, Sight) and view.sees(place)):
            return True
        return self.runtime.projection.hides(place.title_id, account.rating_cap)

    # What an age limit shows and hides is told as a change, without the library being read again (`reaging.py`).

    def account_of(self, token: str) -> Account | None:
        account = super().account_of(token)
        if account is not None and not self.runtime.bridges_on and self.runtime.shares.of(account.name) is not None:
            # as if down, not as if cut off: the other bridge keeps its link and what it has of it
            raise ProblemError(503, "unavailable", "This bridge does not share its games now.")
        if account is not None and account.device is not None:
            self.runtime.projection.history.saw(account.device, account.rating_cap)
        return account

    def look_again(self, users: Sequence[str]) -> None:
        """Those of these accounts that listen ask what changed: nothing of the library did, for the others."""
        if self.hub is None or not users:
            return
        changes = [LibraryChange(family, "switch") for family in ("apps", "titles")]  # the bridge's games
        news = [NewEvent("library", {"schema": 1}, "library", user, changes=changes) for user in users]
        self.hub.emit_all(news, self._token_at)

    def _ungated(self, account: Account) -> View | None:
        """What the caller is shown of the library whatever the age of its games."""
        view = self.view_of(account)
        return dataclasses.replace(view, limited=False) if isinstance(view, Sight) else view

    def _lent(self, title_id: str) -> bool:
        projection = self.runtime.projection
        places = projection.of_title.get(title_id)
        return bool(places) and all(place.holders <= projection.friends for place in places or ())

    def _app_changes(
        self, account: Account, since: str, platform: str | None
    ) -> tuple[list[JSONValue], list[JSONValue]]:
        added, removed = super()._app_changes(account, since, platform)
        journal = self.library.journal()
        if journal is None or not self._may(account, "changes") or platform not in (None, "switch"):
            return added, removed
        after = self.since.position("s", since, journal.epoch, journal.oldest(), journal.position())
        history, cap = self.runtime.projection.history, account.rating_cap
        old_cap, recapped = history.limits(account.device, after, cap)
        if cap is None and old_cap is None:
            return added, removed
        apps = {app.id: app for app in self.library.apps()}
        view = self._ungated(account)
        sent = {app["id"] for app in added if isinstance(app, dict)}
        for app_id in apps if recapped else history.changed("app", after):
            app, ages = apps.get(app_id), history.ages("app", app_id, after)
            if app is None or ages is None or (view is not None and not view.app(app)):
                continue
            lent = self._lent(app.title_id)
            was, now = reaging.hidden(ages[0], old_cap, lent=lent), reaging.hidden(ages[1], cap, lent=lent)
            if now and not was:
                removed.append(app_id)
            elif was and not now and app_id not in sent:
                added.append(app.to_json())
        return added, removed

    def h_title_changes(self, request: ServerRequest, account: Account, args: Sequence[str]) -> ServerResponse:
        answer = super().h_title_changes(request, account, args)
        since, journal = request.query.get("since"), self.library.journal()
        if since is None or journal is None or answer.status != 200 or platform_of(request) not in (None, "switch"):
            return answer
        after = self.since.position("t", since, journal.epoch, journal.oldest(), journal.position())
        history, cap = self.runtime.projection.history, account.rating_cap
        old_cap, recapped = history.limits(account.device, after, cap)
        if cap is None and old_cap is None:
            return answer
        titles = {t.title_id: t for t in self.library.titles(request.languages)}
        view = self._ungated(account)
        lost: list[str] = []
        gained: list[Title] = []
        for title_id in titles if recapped else history.changed("title", after):
            title, ages = titles.get(title_id), history.ages("title", title_id, after)
            if title is None or ages is None or (view is not None and not view.title("switch", title_id)):
                continue
            lent = self._lent(title_id)
            was, now = reaging.hidden(ages[0], old_cap, lent=lent), reaging.hidden(ages[1], cap, lent=lent)
            if now and not was:
                lost.append(title_id)
            elif was and not now:
                gained.append(title)
        if not lost and not gained:
            return answer
        doc = json.loads(cast("bytes", answer.body))  # a JSON answer is made whole
        sent = {sheet["title_id"] for sheet in doc["titles"]}
        doc["titles"] += self._sheets(account, request.languages, [t for t in gained if t.title_id not in sent])
        doc["removed"] += [{"platform": "switch", "title_id": title_id} for title_id in lost]
        return json_response(request, doc)

    def h_account_sign_out(self, request: ServerRequest, account: Account, args: Sequence[str]) -> ServerResponse:
        answer = super().h_account_sign_out(request, account, args)
        name = account.name or ""
        self.history.event("revoked", name, (account.device_name or "")[:64], actor=name)
        return answer

    def delete_account(self, name: str) -> None:
        super().delete_account(name)
        self.runtime.traffic.forget(name)  # after its requests under way, which note its consoles

    def h_requests(self, request: ServerRequest, account: Account, args: Sequence[str]) -> ServerResponse:
        answer = super().h_requests(request, account, args)
        if answer.status == 201 and account.name and self.asked is not None:
            self.asked(account.name, request.header("Accept-Language"))
        return answer

    def _library_change(self, change: LibraryChange) -> None:
        """The SDK marks the requests of a title as done when any of its apps arrives. Here an update or an add-on
        that came alone (dropped in the arrival folder, say) does not give the game: the request stays open until the
        base game is there."""
        if change.family == "apps" and change.title_id is not None and self.requests is not None:
            title = (change.platform, change.title_id)
            with self._requests_lock:
                asked = any(r.status == "open" and (r.platform, r.title_id) == title for r in self.requests.requests())
            # the requests first: a library of thousands of apps is not read again for each one that comes
            if asked and not any(a.type == "base" and (a.platform, a.title_id) == title for a in self.library.apps()):
                self.library_changed([change])
                return
        super()._library_change(change)

    def answer_requests(self, request_ids: Iterable[str], status: str, reason: str | None = None) -> RequestAnswers:
        """Every answer goes through here: a person's, the AeroFoil's, and the game that comes."""
        said = super().answer_requests(request_ids, status, reason)
        if said.answered and self.runtime.webhooks is not None:
            answer = "declined" if status == "declined" else "added"
            items: list[Item] = [{"account": r.user, "answer": answer} for r in said.answered]
            self.runtime.webhooks.tell("request.answered", *items)
        if said.answered and self.told is not None:
            self.told(said.answered)
        return said

    def emit_all(self, events: Sequence[NewEvent]) -> list[Recorded]:
        """What became of the games sent goes by here: a console's word, and the thirty days that end."""
        recorded = super().emit_all(events)
        over = [e for e in events if e.event == "pickup" and e.data.get("state") in OVER]
        if self.moved is not None and over:
            self.moved(over)
        return recorded

    def is_plain_lan(self, request: ServerRequest) -> bool:
        """What `plain_http.Door` let through in plain HTTP takes tokens bound to a device key alone (spec § 2.6). Off,
        only the machine itself comes so, and nothing changes for it."""
        return request.scheme == "http" and self.runtime.config.plain_http

    def check_signature(self, request: ServerRequest, account: Account) -> None:
        super().check_signature(request, account)
        if account.device is None:
            return
        if self.runtime.plain.came(account.device, self.is_plain_lan(request)):
            self.history.event("plain_console", account.name or "", (account.device_name or "")[:64])

    def handshake(
        self, account: Account, languages: Sequence[str] = (), address: str | None = None, bound: bool = False
    ) -> JSONObject:
        """`pages`: what a web site may link to (spec § 24), the same for every caller."""
        doc = super().handshake(account, languages, address, bound)
        if self.runtime.config.account_pages.enabled and not self.pages_locked:
            doc["pages"] = [*links.pages(self.runtime.config)]
        return doc

    def maintenance_for(self, account: Account, languages: Sequence[str] = ()) -> tuple[JSONObject | None, str | None]:
        """What a console is told of a maintenance, by the handshake or by a refusal: whoever has to wait is told once
        it is over (`maintenance_notices`)."""
        said = super().maintenance_for(account, languages)
        keeper = self.runtime.maintenance
        if account.name and keeper is not None and self.closes(account, "library"):
            keeper.waited.add(account.name)
        return said

    def h_file(self, request: ServerRequest, account: Account, args: Sequence[str]) -> ServerResponse:
        """A game goes through one bridge, never two (`sources.lantern`): another one does not get it from here, unless
        it is a mirror of this one, which copies what is on the disk here, and passes it on to consoles alone."""
        if request.header(COPY):
            sha256 = self.runtime.projection.hash_of(args[0]) or ""
            if self.mirrors is None or not self.mirrors.is_on(account.device) or not self.mirrors.gives(sha256):
                raise not_found("This file is not here to be copied.")
            HOW.set("copy")  # it does not wait: the copy is what makes the line shorter
            return super().h_file(request, account, args)
        if request.header(VIA) and self.runtime.projection.passes_on(args[0]):
            raise not_found("This file comes from another server: ask that one.")
        shares = self.runtime.shares
        HOW.set("linked" if request.header(VIA) or shares.of(account.name) is not None else "")
        if (until := shares.spent(account.name)) is not None:
            raise ProblemError(
                429,
                "slow_down",
                "This bridge had all it may take of this one for the month.",
                headers={"Retry-After": str(max(1, ceil(until - time.time())))},
                members={SPENT: utc(datetime.fromtimestamp(until, UTC))},
            )
        return super().h_file(request, account, args)

    def h_grant(self, request: ServerRequest, account: Account, args: Sequence[str]) -> ServerResponse:
        """Whoever asks for a grant takes the game, from here or from a mirror: it counts the same. A linked bridge has
        its games from here alone, where what it takes is counted."""
        self._to_consoles_alone(account)
        answer = super().h_grant(request, account, args)
        if account.device is not None and self.runtime.cache is not None:
            self.runtime.cache.asked(args[0], f"device:{account.device}")
        return answer

    def _to_consoles_alone(self, account: Account) -> None:
        """With a pass, as with a grant, a linked bridge would have its games from a mirror, which counts nothing."""
        if self.runtime.shares.of(account.name) is not None:
            raise not_found("The files are given here.")

    def h_offline(self, request: ServerRequest, account: Account, args: Sequence[str]) -> ServerResponse:
        self._to_consoles_alone(account)
        return super().h_offline(request, account, args)

    def h_offline_files(self, request: ServerRequest, account: Account, args: Sequence[str]) -> ServerResponse:
        self._to_consoles_alone(account)
        return super().h_offline_files(request, account, args)

    def h_offline_card(self, request: ServerRequest, account: Account, args: Sequence[str]) -> ServerResponse:
        self._to_consoles_alone(account)
        return super().h_offline_card(request, account, args)

    def h_offline_withdrawn(self, request: ServerRequest, account: Account, args: Sequence[str]) -> ServerResponse:
        """The mirrors ask for it every minute: the page says when each last did."""
        answer = super().h_offline_withdrawn(request, account, args)
        if self.mirrors is not None:
            self.mirrors.listened(account.device)
        return answer

    def offered(self, family: str) -> bool:
        """The apps' backups, once closed to new ones, stay as long as somebody has some to take back or erase. The
        grants, and the passes with them, are given while there is somebody to show them to: a mirror, or the other
        consoles when they may give each other games."""
        if family == "app_backups" and isinstance(store := self.app_backups, BridgeAppBackups):
            return store.usable() and (self.app_backups_mode == "open" or not store.empty())
        if family == "peers" and not self.offline_settings.peers and (self.mirrors is None or not self.mirrors.any()):
            return False  # a grant opens nothing yet
        return super().offered(family)


def _build(
    config: Config,
    state_dir: Path,
    config_path: Path,
    shared: tuple[
        Office,
        PeopleStore,
        LogRing,
        Compressor,
        Guard,
        Webhooks,
        Notices,
        Push,
        Mail,
        GameCache,
        Network,
        Pacer,
        Line,
        Links,
        Shares,
        Family,
        twins.Lookout,
        Limits,
        Keeper,
        Connections,
        Mirrors,
        Mirroring,
        Standby,
        Deposits,
        StandIns,
        Copied,
        Companions,
        bytes,
        bytes,
    ],
    shell: Reloadable,
) -> FastAPI:
    """One Lantern server for `config`: what a reload makes again. What outlives it is `shared`: the operators'
    and the accounts' sessions, the recent log, the compression jobs, the webhooks, the notices with their
    devices, the e-mail, the kept games, the measurements of the network, the turns of the consoles, the waiting
    line, the other Lantern servers, what the API counted, the maintenance, how each connection goes, the mirrors,
    the copies left here and elsewhere with the bridges started from them, the accounts copied here and
    elsewhere, the addresses of the files and the secret of the marks, what was seen
    of the shops' certificates, and of another bridge of the same identity."""
    (
        store,
        people,
        ring,
        compressor,
        guard,
        webhooks,
        notices,
        push,
        mail,
        cache,
        network,
        pacer,
        line,
        neighbours,
        shares,
        family,
        lookout,
        limits,
        keeper,
        connections,
        mirrors,
        mirroring,
        standby,
        deposits,
        standins,
        copied,
        companions,
        addresses,
        marks,
    ) = shared
    # A service that is off takes its family with it: none of it is offered, and its routes answer 404
    # With Games off, the server has no library (spec § 6): only homebrew's files are served then
    kinds = {"library": "games", "titles": "games", "sections": "games", "cheats": "cheats", "homebrew": "homebrew"}
    families = [f for f in LIBRARY_FAMILIES if registry.on(config, kinds[f])]
    library = BridgeLibrary(base="/api/lantern", cache=cache, addresses=addresses, families=families)
    runtime = Runtime(
        config,
        state_dir,
        library,
        config_path=config_path,
        certificates=guard,
        links=neighbours,
        connections=connections,
        shares=shares,
        family=family,
    )
    neighbours.told = runtime.read_now
    backups = open_app_backups(state_dir, config.app_backups)
    groups = open_groups(state_dir, create=registry.on(config, "play_time"))
    telemetry = open_telemetry(state_dir)
    runtime.people = people
    accounts = BridgeAccounts(
        state_dir / "accounts.sqlite3",
        people,
        runtime.diary,
        open_messages(state_dir),
        backups,
        telemetry=telemetry,
        tokens=TokenStore(state_dir / TOKENS_FILE),
        feeds=FeedStore(state_dir / FEEDS_FILE),
        requests=runtime.requests,
        notices=notices.store,
        push=push.store,
        sync=open_sync(state_dir),
        lists=open_lists(state_dir),
        family=family,
    )
    accounts.pickups = open_pickups(state_dir, accounts)
    accounts.sights = Sights(runtime.projection, shares, scopes=accounts.rights)
    seed = passes.signing_key(state_dir)  # before the file it depends on
    accounts.offline = passes.open_offline(state_dir) if seed is not None else None
    if runtime.own_saves is not None:
        names = [user.name for user in accounts.users()]
        for name in over_the_room(runtime.own_saves, names, limits_of_saves(config.saves)):
            logging.getLogger("lantern_bridge.game_saves").warning(
                "the account %r keeps more game saves than `saves.account_mib` allows: none is erased for it, "
                "and no new one is taken",
                name,
            )
    kept = config.messages
    messages = accounts.messages if kept.enabled else None
    # A service that is off: what is shared between the settings reloads is told of it before it is configured
    mirrors.off = not registry.on(config, "mirrors")
    mirroring.off = mirrors.off
    companions.off = copied.off = not registry.on(config, "companions")
    deposits.off = standins.off = not registry.on(config, "standby")
    offline = config.offline
    if not registry.on(config, "offline"):
        offline = dataclasses.replace(offline, days=0, peers=False)
    runtime.unusable = {
        key: file
        for key, on, store, file in (
            ("messages", kept.enabled, accounts.messages, MESSAGES_FILE),
            ("requests", registry.on(config, "requests"), runtime.requests, REQUESTS_FILE),
            ("wishes", registry.on(config, "wishes"), accounts.sync, SYNC_FILE),
            ("pickups", registry.on(config, "pickups"), accounts.pickups, PICKUPS_FILE),
            ("site-lists", registry.on(config, "site-lists"), accounts.lists, LISTS_FILE),
            ("offline", offline.days > 0 and seed is not None, accounts.offline, passes.FILE),
            ("app-backups", config.app_backups.enabled, backups, BACKUPS_FOLDER),
            ("saves", True, runtime.saves, SAVES_FOLDER),
            ("play_time", registry.on(config, "play_time"), groups, GROUPS_FILE),
        )
        if on and store is None
    }
    app = FastAPI(title="lantern-bridge", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.runtime = runtime
    app.state.accounts = accounts
    app.state.compressor = compressor
    runtime.compressor = compressor
    compressor.attach(runtime)
    app.state.cache = runtime.cache = cache
    app.state.network = runtime.network = accounts.network = network
    app.state.pacer = runtime.pacer = pacer
    app.state.line = runtime.line = accounts.line = line
    app.state.maintenance = runtime.maintenance = keeper
    app.state.webhooks = webhooks
    webhooks.attach(runtime)
    if runtime.archiver.sender is not None:  # never the bridge itself, whatever name leads to it
        runtime.archiver.sender.own_port = webhooks.port
    _move_webhook(config, config_path, webhooks)
    accounts.webhooks = webhooks
    app.state.mail = mail
    runtime.mail = accounts.mail = mail
    mail.noted = partial(connections.note, MAIL)
    mail.configure(config.mail, config.name, accounts)
    mail.told = runtime.history.event
    returns.mount(app, mail.door)
    app.state.notices, app.state.push = notices, push
    runtime.tokens = accounts.tokens if config.api.enabled else None
    lantern = _Server(
        runtime,
        library,
        uid=config.uid,
        name=config.name,
        accounts=accounts,
        public=config.public,
        saves=runtime.saves,
        encrypted_saves=True,  # kept as sent; the AeroFoil is only given the plain ones
        save_limits=limits_of_saves(config.saves),
        saves_new=config.saves.enabled,
        # What the owner proposes or requires of a service (page Services); only of one that has somewhere to keep it
        services={
            registry.BY_KEY[name].wire or name: level
            for name, level in registry.levels(config).items()
            if {"saves": runtime.saves, "app_backups": backups, "play_time": groups}[name] is not None
        },
        groups=groups,
        groups_on=registry.on(config, "play_time"),
        groups_new=registry.on(config, "play_time"),
        requests=runtime.asks,
        messages=messages,
        sync=accounts.sync if registry.on(config, "wishes") else None,
        pickups=accounts.pickups,
        pickup_limits=PICKUP_LIMITS,
        message_limits=MessageLimits(per_minute=kept.per_minute, per_day=kept.per_day, kept=kept.kept, days=kept.days),
        message_parts=dataclasses.replace(MessageParts() if kept.rich else MessageParts.none(), views=kept.views),
        app_backups=backups,
        app_backups_mode="off" if backups is None else "open" if config.app_backups.enabled else "closed",
        app_backup_limits=limits_of(config.app_backups),
        # None erases what the store kept of it, here and at every later start
        app_backup_parts=None if backups is None or config.app_backups.parts == "refused" else config.app_backups.parts,
        telemetry=telemetry,
        telemetry_settings=settings_of(
            config.telemetry, messages=messages is not None, activity_days=runtime.diary.kept_days
        )
        if telemetry is not None
        else None,
        ranking_titles=rankings.titles(LANGUAGES, translator),
        motd=config.motd,
        activity=runtime.diary if runtime.diary.on else None,
        activity_days=runtime.diary.days,
        about=server_about(config.about, config_path),
        pair_page=_no_page,  # the bridge's own, below: it signs the operator in and approves
        pace=pacer.told,
        queue=line if registry.on(config, "queue") else None,
        maintenance=keeper.door,
        secret=marks,
        grant_seed=seed,
        sources=mirrors.sources if seed is not None else None,
        offline=accounts.offline,
        offline_settings=passes.settings_of(offline),
        offline_mirrors=mirrors.takers,
        offline_away=lambda: () if runtime.listed else None,  # a source that does not answer keeps its games
        companions=companions,
    )
    lantern.pickups_on = registry.on(config, "pickups")
    _wire_sights(runtime, lantern, accounts, accounts.sights)
    app.state.mirrors, app.state.mirroring = mirrors, mirroring
    _wire_mirrors(runtime, lantern, accounts, mirrors=mirrors, mirroring=mirroring)
    app.state.standby, app.state.deposits, app.state.standins = standby, deposits, standins
    runtime.standby, runtime.deposits, runtime.standins = standby, deposits, standins
    deposits.device = mirrors.device
    runtime.copied, runtime.companions, accounts.copied = copied, companions, copied
    accounts.others = {
        "companion": copied.ids,
        "standby": deposits.ids,
        "mirror": mirrors.ids,
    }  # a machine that is both is a mirror first
    lantern.pages_locked = people.locked is not None
    if messages is None and accounts.messages is not None:
        accounts.messages.untarget()  # nobody is chosen any more while they are off, and the SDK does not see them
    runtime.answer_request = lantern.answer_request
    if runtime.asks is not None:  # who asks is told to the operators; for which game stays on the page of the requests
        runtime.asks.changed = runtime.pulse.bump
        runtime.asks.hides, runtime.asks.outside = partial(_hidden, runtime, accounts), runtime.atlas_name
        runtime.asks.asked = lambda user: runtime.history.event("requested", user)
    runtime.twins = lookout
    # Discovery names an HTTPS port (spec § 4.1): with plain HTTP on and no proxy to hold one, there is none (L-2.6-24)
    if config.announce and not (config.plain_http and not proxies_of(config)):
        runtime.announcer = Announcer(lantern, config.announce_port)
    if lantern.desk is not None:
        _tell_of_pairings(lantern.desk, webhooks)
    sender = Sender(cache, network=network, pacer=pacer, source_of=runtime.source_of, line=line, meter=shares.meter)
    include_files(app, lantern, sender, listed=lambda: runtime.listed)
    include_mirror(app, mirroring, sender)
    include(app, lantern)
    channel.mount(app, lantern, runtime, mirrors=mirrors, deposits=deposits, copied=copied)

    def identify(token: str) -> Paired | None:
        device = accounts.device_of(token)
        return Paired(device.id, machine_of(device.user, device.device), device.user) if device is not None else None

    runtime.traffic.identify = identify
    accounts.listen(runtime)
    if accounts.messages is not None:
        if not kept.enabled:  # nobody can take their agreement back any more: it ends here, with what it gave
            accounts.messages.stop_views()
        runtime.tidy.append(partial(accounts.messages.tidy, kept.days))
    if lantern.telemetry is not None:
        runtime.tidy.append(sweeper(lantern.telemetry))
        runtime.tidy.append(rankings.ranker(lantern.rankings))
        runtime.keeper.behind = partial(behind, lantern.telemetry, runtime.projection)
        runtime.tidy.append(counter(lantern.telemetry, runtime.counts, lambda: Shelf.of(runtime.projection)))
        told = partial(network_page.told, speeds.Reader(), lantern.telemetry, network, runtime.traffic)
        runtime.tidy.append(speeds.weekly(lantern.telemetry, runtime.counts, told))
    if (kept_messages := accounts.messages) is not None:
        records, sendings = lantern.telemetry, kept_messages.sendings
        if messages is None or records is None or CHOSEN not in records.settings.uses:
            stop_all(sendings, partial(runtime.history.event, "sending_ended", ""))
        else:
            runtime.tidy.append(
                Follower(
                    sendings,
                    lambda one, now: follow_up(
                        lantern,
                        sendings,
                        one,
                        now,
                        shelf=Shelf.of(runtime.projection),
                        downloads=Downloads(runtime.diary, accounts) if runtime.diary.on else None,
                        wrote=lambda ident, user: runtime.group_mail and runtime.group_mail.address(ident, [user]),
                    ),
                    news=lambda: max((e.seq for e in records.entries(use=CHOSEN)), default=0),
                    tell=lambda kind, detail: runtime.history.event(kind, "", detail),
                )
            )
    if messages is not None:
        runtime.messages = messages
        # the operators learn that somebody wrote, and from which device; the text stays in the conversation
        messages.wrote = lambda user, device: runtime.history.event("message", user, device[:64])
        messages.answered = lambda user, everyone: runtime.history.event(
            "message_answered", user, "announcement" if everyone else ""
        )
        delivery = Delivery(
            lantern, runtime, messages, lambda: Downloads(runtime.diary, accounts) if runtime.diary.on else None
        )
        runtime.postman = Postman(
            messages.outbox,
            delivery,
            delivery.written,
            lambda kind, subject, detail, who: runtime.history.event(kind, subject, detail, actor=who),
        )
    app.add_middleware(
        plain_door.Door,
        base=lantern.base,
        trusted=netguard.parse_networks(proxies_of(config)),
        allowed=config.plain_http,
        watch=runtime.plain,
    )
    app.add_middleware(TrafficMiddleware, traffic=runtime.traffic)
    app.add_middleware(netguard.ForwardedScheme, trusted=netguard.parse_networks(proxies_of(config)))
    app.state.admin = store
    app.state.logs = ring
    app.state.people = people

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> JSONResponse:
        """The whole status (`schema`, `status`) and nothing else: 200 when it works (a warning too), 503 when not."""
        status = health.overall(health.run(runtime))
        return JSONResponse({"schema": 1, "status": status}, status_code=503 if status == health.FAIL else 200)

    pages = Admin(config, runtime, lantern, ring, store, config_path=config_path)
    pages.reloader = shell
    if runtime.messages is not None:
        pages.delivery = delivery
    app.state.admin_pages = pages
    pages.space = own_pages.Space(pages, people, accounts)
    events = Events(
        notices,
        push,
        mail,
        runtime=runtime,
        lantern=lantern,
        accounts=accounts,
        operators=store,
    )
    wire(events)
    going = messages.sendings.going_on if messages is not None else list
    runtime.tidy.append(lambda: events.group.settle({one.id for one in going()}))
    lantern.told, lantern.asked, lantern.moved = events.answered, events.asked, events.moved
    pages.events = events
    desk = lantern.desk
    runtime.tidy.append(watcher(runtime, desk.waiting if desk is not None else list, pages.restart_needed))
    runtime.tidy.append(events.alerts.turn)  # after them: it tells what they just saw
    mount(app, pages)
    own_pages.mount(app, pages.space)
    feeds.mount(app, pages.space)
    app.state.api = api.mount(app, config, runtime, pages, accounts, webhooks=webhooks, limits=limits)

    async def refused(request: Request, error: Exception) -> Response:
        """A page that cannot be shown says so as a page; the protocol's own routes keep their plain answers."""
        there = request.url.path.startswith(("/admin", "/account")) and "text/html" in request.headers.get("accept", "")
        if isinstance(error, StarletteHTTPException):
            if not there:
                return await http_exception_handler(request, error)
            answer = pages.refusal(request, error.status_code, str(error.detail))
            answer.headers.update(error.headers or {})
            return answer
        return pages.refusal(request, 500) if there else PlainTextResponse("Internal Server Error", 500)

    app.add_exception_handler(StarletteHTTPException, refused)
    app.add_exception_handler(Exception, refused)

    @app.get("/", include_in_schema=False)
    async def home(request: Request) -> Response:
        """A page for a browser; any other client (a console's app included) keeps the plain 404 it always had."""
        if "text/html" not in request.headers.get("accept", ""):
            raise HTTPException(404)
        return pages.home(request, runtime.services.look().state)

    icon = (resources.files("lantern_bridge.admin") / "static" / "bridge.svg").read_bytes()

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> Response:
        """What a browser asks for by itself, most of all for the two public pages, which name no file."""
        return Response(icon, media_type="image/svg+xml", headers={"Cache-Control": "max-age=86400"})

    @app.get("/pair", include_in_schema=False)
    async def pair(request: Request) -> Response:
        """Where a device's QR code leads (`verify` and `verify_complete`, spec § 5.2)."""
        return pages.pair(request)

    @app.get("/.well-known/change-password", include_in_schema=False)
    async def change_password(request: Request) -> Response:
        """Where a password manager sends a person who changes their password (W3C, A Well-Known URL for Changing
        Passwords): their own page, the operators', or the choice when both are there."""
        return pages.change_password(request)

    @app.get(twins.PATH, include_in_schema=False)
    async def who() -> Response:
        """Which bridge this is, for one that has the same identity to find out it is not alone (twins.py)."""
        restored = runtime.archiver.record.restorations
        card = twins.card(config.uid, lookout.instance, restored, standby.closed is not None)
        return JSONResponse(card, headers={"Cache-Control": "no-store"})

    @app.get(links.TITLE, include_in_schema=False)
    async def title_link(request: Request) -> Response:
        """A game chosen on a web site (spec § 24.1): its page among the accounts' own."""
        return pages.title_link(request)

    @app.get(links.SHARE, include_in_schema=False)
    async def share_link(request: Request) -> Response:
        """A web site that asks a person for their list of games (spec § 24.2): the page where they say yes."""
        return pages.share_link(request)

    @app.get("/.well-known/passkey-endpoints", include_in_schema=False)
    async def passkey_endpoints(request: Request) -> Response:
        """The same for passkeys (W3C, A Well-Known URL for Relying Party Passkey Endpoints)."""
        return pages.passkey_endpoints(request)

    @app.get("/status", include_in_schema=False)
    async def status_page() -> Response:
        """The address to give to people; the page is among the accounts' own, which sign in who has to."""
        if config.status_page == "admins" or not config.account_pages.enabled:
            raise HTTPException(404)
        return RedirectResponse("/account/status", status_code=303, headers={"Cache-Control": "no-store"})

    @app.get("/metrics", include_in_schema=False)
    async def metrics_page(request: Request) -> Response:
        """The figures for a monitoring tool: off unless the settings say so, and for the local network only."""
        if not config.metrics:
            raise HTTPException(404)
        if not pages.reachable(request):
            raise HTTPException(403)
        connections.note(METRICS, None)
        return PlainTextResponse(render(runtime), media_type="text/plain; version=0.0.4; charset=utf-8")

    # last: a server that cannot be built changes nothing of what is kept
    connections.tell = runtime.history.event
    oidc = config.sign_in.oidc if config.sign_in is not None else None
    connections.aim(
        {
            MQTT: config.mqtt,
            METRICS: "on" if config.metrics else None,
            NTFY: config.notify or None,
            MAIL: config.mail.table() if config.mail.enabled else None,
            SIGNIN: oidc.issuer if oidc is not None else None,
        }
    )
    if pages.oidc is not None:
        runtime.tidy.append(pages.oidc.watch)
    cache.pace = int(config.remote_rate * (1 << 20))
    cache.configure(dataclasses.replace(config.cache, enabled=registry.on(config, "cache")))
    network.line, network.names = config.line_mbps * 125_000, Names(config.networks)
    pacer.configure(config.limits)
    line.frozen, line.came = lambda: keeper.active, lantern.turn_came
    line.configure(config.queue if registry.on(config, "queue") else dataclasses.replace(config.queue, mode="off"))
    runtime.tidy.append(shares.note_volumes)
    runtime.tidy.append(accounts.note_bridges)
    lookout.config = config
    runtime.projection.slowed = pacer.shops.slowed
    if runtime.notifier is not None:
        runtime.notifier.waits = lambda: keeper.active
        runtime.tidy.append(runtime.notifier.turn)
    runtime.traffic.waits = lambda: keeper.active
    keeper.mirrored = mirrors.any
    mirroring.configure(runtime.roles())
    standby.configure(runtime)
    copied.configure(runtime, lantern, accounts)
    companions.configure(runtime, accounts)
    deposits.floor, standins.config = config.low_disk_mb << 20, config
    keeper.tell, keeper.consoles = runtime.history.event, lambda: len(accounts.consoles())
    keeper.turn()
    return app
