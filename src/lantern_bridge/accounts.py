# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The bridge's accounts: the SDK's store, which also keeps what belongs to an account's own pages in step.

Whoever deletes an account (the pages, the administration API, the command line) goes through here, so that nothing of
it stays. The SDK notes the accounts' activity (``account/diary.py``); the bytes each device was sent, and of which
versions, come from here.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from lantern import ratings
from lantern.homebrew import packages_of
from lantern.models import RatingCap
from lantern.server import SqliteAccounts
from lantern.server.accounts import Device, User, utc
from lantern.server.activity import StoredActivity, new_activity_id
from lantern.server.offline import SqliteOffline
from lantern.server.sqlite_pickups import SqlitePickups
from lantern.server.sqlite_sync import SqliteSync
from lantern.server.sqlite_telemetry import SqliteTelemetry

from lantern_bridge.account.diary import Content, Diary
from lantern_bridge.account.store import PeopleStore
from lantern_bridge.api.tokens import FILE, TokenStore
from lantern_bridge.app_backups import BridgeAppBackups, open_app_backups
from lantern_bridge.config import ConfigError, load
from lantern_bridge.copied import Copied
from lantern_bridge.family import Family
from lantern_bridge.feeds.store import FILE as FEEDS_FILE
from lantern_bridge.feeds.store import FeedStore
from lantern_bridge.game_requests import GameRequests
from lantern_bridge.history import History
from lantern_bridge.kept_lists import KeptLists, open_lists
from lantern_bridge.line import Line, Store
from lantern_bridge.mail import Mail
from lantern_bridge.mail.store import FILE as MAIL_FILE
from lantern_bridge.messages import BridgeMessages, open_messages
from lantern_bridge.network import Network, Took
from lantern_bridge.notices import ACCOUNT, NoticeStore
from lantern_bridge.notices import FILE as NOTICES
from lantern_bridge.passes import FILE as OFFLINE
from lantern_bridge.passes import open_offline
from lantern_bridge.pickups import FILE as PICKUPS
from lantern_bridge.pickups import open_pickups
from lantern_bridge.push import FILE as DEVICES
from lantern_bridge.push import DeviceStore
from lantern_bridge.runtime import Runtime
from lantern_bridge.sealing import Sealer
from lantern_bridge.sight import Limit, Sights
from lantern_bridge.telemetry import open_telemetry
from lantern_bridge.traffic import Transfer
from lantern_bridge.webhooks import Webhooks
from lantern_bridge.wish_list import open_sync

log = logging.getLogger("lantern_bridge.account")

_FILES = "/v1/files/"


class BridgeAccounts(SqliteAccounts):
    def __init__(
        self,
        path: Path,
        people: PeopleStore,
        diary: Diary | None,
        messages: BridgeMessages | None,
        app_backups: BridgeAppBackups | None,
        *,
        telemetry: SqliteTelemetry | None,
        tokens: TokenStore,
        feeds: FeedStore,
        notices: NoticeStore,
        push: DeviceStore,
        requests: GameRequests | None = None,
        sync: SqliteSync | None = None,
        family: Family | None = None,
        lists: KeptLists | None = None,
    ) -> None:
        super().__init__(path)
        self.people, self.diary = people, diary
        self.messages = messages  # there even when messages are off: a deleted account's go all the same
        self.app_backups = app_backups  # likewise
        self.telemetry = telemetry  # likewise
        self.tokens = tokens  # those of the API; likewise
        self.feeds = feeds  # likewise
        self.requests = requests  # likewise
        self.sync = sync  # their wishes and what their consoles have installed; likewise
        self.family = family or Family(path.parent)  # who looks after whom; likewise
        self.lists = lists  # those of their games they made on web sites; likewise
        self.pickups: SqlitePickups | None = None  # the games sent to their consoles; likewise
        self.offline: SqliteOffline | None = None  # the passes of their consoles; the SDK follows the accounts itself
        self.notices, self.push = notices, push  # what they chose to be told of, and on which devices; likewise
        self.webhooks: Webhooks | None = None  # told of the accounts and devices, whoever changes them
        self.history: History | None = None  # told which devices are bridges, before they are gone
        self.network: Network | None = None  # what it measured of a device goes with it
        self.line: Line | Store | None = None  # likewise its place; a terminal only has the file
        self.mail: Mail | None = None  # keeps their addresses, and tells them they are deleted
        self.sights: Sights | None = None  # what each of them sees of the library, beside its age limit
        self.copied: Copied | None = None  # those that the main bridge has here
        self.others: dict[str, Callable[[], Iterable[str]]] = {}  # the devices that are no console, by what they are
        self.paired: Callable[[Device], None] | None = None  # told of each new device, by the notices
        self.capped: Callable[[str], None] | None = None  # told whose age limit, or a device's, was set
        self._files: dict[str, tuple[str, str, tuple[Content, ...]]] = {}  # file id -> title id, part, versions
        self._read, self._edition = 0.0, 0  # when they were, and of which library
        if diary is not None:
            diary.born = self._born
            diary.keep([(u.name, u.created) for u in self.users()])  # one deleted while the bridge was off

    def _born(self, name: str) -> str | None:
        user = self.user(name)
        return user.created if user is not None else None

    def sign_out(self, device: Device) -> bool:
        """Revokes a device from outside the running server (the command line), which notes it otherwise."""
        done = self.revoke(device.id)
        if done and self.diary is not None:
            item = StoredActivity(new_activity_id(), device.user, "signed_out", utc(), device.device, device.id)
            self.diary.add(item, "")
        if done and self.telemetry is not None:  # what it sent goes with it (spec § 5.10)
            for entry in self.telemetry.entries(device.user):
                if entry.device_id == device.id:
                    self.telemetry.drop(entry.key, entry.consent)
        return done

    def delete_user(self, name: str) -> None:
        user, paired = self.user(name), [d.id for d in self.devices(name)]
        self.note_bridges()
        super().delete_user(name)
        for device_id in paired:
            if self.network is not None:
                self.network.forget(device_id)
            if self.line is not None:
                self.line.forget_device(device_id)
        if self.line is not None:
            self.line.forget_account(name)
        if self.mail is not None and user is not None:
            self.mail.farewell(user)
        self.people.remove(name)
        if self.copied is not None:
            self.copied.deleted(name)
        self._unshare(name)
        self._family(lambda: self.family.forget(name), "who looked after a deleted account is still written")
        try:
            self.tokens.forget(name)
        except sqlite3.Error as error:  # they open nothing without their account
            log.error("the API tokens of a deleted account are still kept: %s", type(error).__name__)
        try:
            self.feeds.forget(name, user.created if user is not None else "")
        except sqlite3.Error as error:  # likewise
            log.error("the feeds of a deleted account are still kept: %s", type(error).__name__)
        for kept in (self.notices, self.push):
            if kept.usable:
                try:
                    kept.forget_name(ACCOUNT, name)
                except sqlite3.Error as error:  # nobody is told without their account, and the next sweep erases it
                    log.error("the notices of a deleted account are still kept: %s", type(error).__name__)
        if self.messages is not None:
            self.messages.forget(name)
        if self.app_backups is not None:
            self.app_backups.forget(name)
        if self.requests is not None:
            self.requests.forget(name)
        if self.sync is not None:
            try:
                self.sync.forget(name)
            except sqlite3.Error as error:  # nobody reads it without the account
                log.error("the synced data of a deleted account is still kept: %s", type(error).__name__)
        if self.lists is not None:
            try:
                self.lists.forget(name)
            except sqlite3.Error as error:  # an account of the same name made later does not read them
                log.error("the lists of web sites of a deleted account are still kept: %s", type(error).__name__)
        if self.pickups is not None:
            try:
                self.pickups.forget(name)
            except sqlite3.Error as error:  # nobody reads them without the account, and the next sweep erases them
                log.error("the games sent by a deleted account are still kept: %s", type(error).__name__)
        if self.offline is not None:
            try:
                with self.offline.changing() as state:
                    state.forget_account(name)  # its consoles' passes are withdrawn at the next question of a mirror
            except sqlite3.Error as error:
                log.error("the name of a deleted account in its passes is still kept: %s", type(error).__name__)
        if self.telemetry is not None:
            try:
                self.telemetry.forget(name)
            except sqlite3.Error as error:  # the account is gone all the same, and the next sweep erases it
                log.error("the telemetry of a deleted account is still kept: %s", type(error).__name__)
        if self.diary is not None:
            self.diary.forget(name)
        if self.webhooks is not None:
            self.webhooks.forget(name)
            self.webhooks.tell("account.deleted", {"account": name})

    def _tell(self, kind: str, account: str, device: str | None = None) -> None:
        if self.webhooks is not None:
            self.webhooks.tell(kind, {"account": account, "device": device})

    def create_user(self, name: str, scopes: Sequence[str], state: str = "active") -> User:
        user = super().create_user(name, scopes, state)
        self._tell("account.created", user.name)
        return user

    def update_user(self, name: str, **what: Any) -> User:
        user = super().update_user(name, **what)
        if what.get("state") is not None:
            self._family(lambda: self.family.settled([name]), "a pause its family made is still noted")
        self._tell("account.changed", user.name)
        if "rating_cap" in what and self.capped is not None:
            self.capped(user.name)
        return user

    def update_device(self, device_id: str, **what: Any) -> Device:
        record = super().update_device(device_id, **what)
        if "rating_cap" in what and self.capped is not None:
            self.capped(record.user)
        return record

    def issue(self, user: str, device: str, scopes: Sequence[str], **how: Any) -> tuple[str, Device]:
        token, record = super().issue(user, device, scopes, **how)
        self._tell("device.paired", record.user, record.device)
        if self.paired is not None:
            self.paired(record)
        return token, record

    def device(self, device_id: str) -> Device | None:
        """The device of this id, from the few of its account: the SDK's store only reads them all, or an account's."""
        with self._lock:
            row = self._db.execute("SELECT user FROM devices WHERE id = ?", (device_id,)).fetchone()
        return next((d for d in self.devices(row[0]) if d.id == device_id), None) if row is not None else None

    def consoles(self) -> list[Device]:
        """The devices of people: all but the other bridges and the mirrors."""
        found = self.devices()
        machines = self.machines(found)
        return [device for device in found if device.id not in machines]

    def machines(self, devices: Iterable[Device]) -> dict[str, str]:
        """Which of these devices are no console, and what each is: "bridge" (this one shares its games with it),
        "mirror", "standby" (it leaves its copies here) or "companion" (its accounts are copied here)."""
        links = {share.account for share in self.sights.shares.given()} if self.sights is not None else set[str]()
        others = {id_: kind for kind, ids in self.others.items() for id_ in ids()}
        kinds = ((d.id, "bridge" if d.user in links else others.get(d.id)) for d in devices)
        return {id_: kind for id_, kind in kinds if kind is not None}

    def note_bridges(self) -> None:
        """Writes down which devices are the bridges this one gives to: the statistics tell them from the consoles once
        their link is cut too."""
        if self.history is not None and self.sights is not None:
            given = self.sights.shares.given()
            self.history.link([device.id for share in given for device in self.devices(share.account)])

    def strictest_cap(self, user: User) -> RatingCap | None:
        """The strictest age limit there is on this person: the account's, or one put on any of their consoles. For
        what is read away from a console, a feed or a token of the API: it does not say which one it stands for, so it
        never shows what one of them hides."""
        cap = user.rating_cap
        for device in self.devices(user.name):
            cap = ratings.stricter(cap, device.rating_cap)
        return cap

    def rights(self, name: str) -> Sequence[str]:
        user = self.user(name)
        return user.scopes if user is not None else ()

    def limit(self, user: User, *, strictest: bool = False) -> Limit:
        """All that hides a game from this person, as `strictest_cap` when asked so."""
        return self.limit_of(user.name, self.strictest_cap(user) if strictest else user.rating_cap)

    def limit_of(self, name: str, cap: RatingCap | None) -> Limit:
        """All that hides a game from this account, with the age limit that holds there."""
        if self.sights is None:  # outside of the server, nothing is shown to anybody
            raise RuntimeError("nobody said what the accounts see")
        return self.sights.limit(name, cap)

    def _unshare(self, name: str) -> None:
        """What is shared with this account, and shown to it, ends with it."""
        if self.sights is not None:
            try:
                self.sights.shares.forget(name)
            except OSError as error:  # settled at the next start
                log.error("what was shared with a deleted account is still written: %s", error)

    def _family(self, change: Callable[[], None], left: str) -> None:
        """A change of an account that its family's file follows; it is settled at the next start otherwise."""
        try:
            change()
        except OSError as error:
            log.error("%s: %s", left, error)

    def revoke(self, device_id: str) -> bool:
        known = self.device(device_id) if self.webhooks is not None else None
        self.note_bridges()
        done = super().revoke(device_id)
        if done and self.network is not None:
            self.network.forget(device_id)
        if done and self.line is not None:
            self.line.forget_device(device_id)
        if done and known is not None:
            self._tell("device.revoked", known.user, known.device)
        return done

    def close(self) -> None:
        if self.messages is not None:
            self.messages.close()
        if self.sync is not None:
            self.sync.close()
        if self.lists is not None:
            self.lists.close()
        if self.pickups is not None:
            self.pickups.close()
        if self.offline is not None:
            self.offline.close()
        if self.telemetry is not None:
            self.telemetry.close()
        self.tokens.close()
        self.feeds.close()
        super().close()

    # -- what the devices do, for the account's own page -----------------------------

    def listen(self, runtime: Runtime) -> None:
        """Hears of the bytes each device was sent. The rest of the activity is noted by the SDK."""
        self.history = runtime.history
        runtime.traffic.ended = lambda transfer: self._sent(runtime, transfer)
        if self.network is not None:
            self.network.heard = self._took

    def _took(self, at: int, took: Mapping[str, Took]) -> None:
        """A minute of downloads is over (network.py)."""
        if self.diary is not None and self.diary.on and took:
            whose = {d.id: d for d in self.devices() if d.id in took}
            self.diary.took(at, [(d.user, id_, d.device, took[id_]) for id_, d in whose.items()])

    def _sent(self, runtime: Runtime, transfer: Transfer) -> None:
        """A request is over that read a file of the library: its game is dated (cleanup.py), and a paired device gets
        a line in its account's activity."""
        if (
            transfer.method != "GET"
            or transfer.status not in (200, 206)
            or not transfer.sent
            or _FILES not in transfer.path
        ):
            return
        try:
            known = self.behind(runtime, transfer.path.rpartition(_FILES)[2])
        except Exception as error:  # noqa: BLE001  (the answer is already sent: a line is not worth an error)
            log.warning("a download could not be noted: %s", type(error).__name__)
            return
        if known is not None:
            what, part, held = known
            if part != "homebrew":
                runtime.history.sent_title(what)
            if self.diary is None or not self.diary.on or not transfer.key.startswith("device:"):
                return
            # Its account comes with it: this runs at the end of every piece, where the devices are not read again
            device = transfer.key.removeprefix("device:")
            self.diary.sent(transfer.account, device, what, part, transfer.sent, held=held, began=transfer.started)

    def behind(self, runtime: Runtime, file_id: str) -> tuple[str, str, tuple[Content, ...]] | None:
        """What is behind a file's address: a title's or a homebrew's id, the part of it, and the versions the file
        holds (more than one when an update is merged into the game). The addresses are read again when one is new, or
        when the library changed (at most every second)."""
        edition = runtime.projection.edition
        if (file_id not in self._files or edition != self._edition) and time.monotonic() - self._read > 1:
            self._read, self._edition = time.monotonic(), edition
            library = runtime.projection.library
            found = {}
            for app in library.apps():
                merged = [Content(other.app_id, other.version_code) for other in app.includes or ()]
                held = (Content(app.app_id, app.version_code, app.version_name), *merged)
                found[app.file.rpartition("/")[2]] = (app.title_id, app.type, held)
            for entry in library.homebrew(()):
                for package in packages_of(entry):
                    found[package.file.rpartition("/")[2]] = (
                        entry.id,
                        "homebrew",
                        (Content(entry.id, entry.build, entry.version),),
                    )
            self._files = found
        return self._files.get(file_id)


@contextlib.contextmanager
def opened(state: Path, config_path: Path) -> Iterator[BridgeAccounts]:
    """The accounts for a command line, beside a bridge that may be running."""
    try:
        config = load(config_path)
    except (ConfigError, OSError):
        config = None
    days = config.account_pages.activity_days if config is not None and config.account_pages.enabled else 0
    diary = Diary(state / "diary.sqlite3", days) if days else None
    notices, push = NoticeStore(state / NOTICES), DeviceStore(state / DEVICES, Sealer(state))
    accounts = BridgeAccounts(
        state / "accounts.sqlite3",
        PeopleStore(state / "people.json"),
        diary,
        open_messages(state),
        open_app_backups(state),
        telemetry=open_telemetry(state),
        tokens=TokenStore(state / FILE),
        feeds=FeedStore(state / FEEDS_FILE),
        notices=notices,
        push=push,
        sync=open_sync(state),
        lists=open_lists(state),
    )
    if (state / PICKUPS).exists():  # the bridge makes it, and gives the right to send the first time
        accounts.pickups = open_pickups(state)
    if (state / OFFLINE).exists():
        accounts.offline = open_offline(state)
    if (state / MAIL_FILE).exists():
        accounts.mail = Mail(state)  # writes down what the bridge sends
        if config is not None:
            accounts.mail.configure(config.mail, config.name, accounts)
    try:
        yield accounts
    finally:
        if accounts.mail is not None:
            accounts.mail.close()
        accounts.close()
        notices.close()
        push.close()
        if diary is not None:
            diary.close()
