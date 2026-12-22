# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The bridge's accounts: the SDK's store, which also keeps what belongs to an account's own pages in step.

Whoever adds a device, takes one off or deletes an account (the pages, an invitation, the administration API, the
command line) goes through here, so the account's activity has its line, and nothing of a deleted account stays.
"""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Iterator, Sequence
from pathlib import Path

from lantern.homebrew import packages_of
from lantern.models import ClientApp, RatingCap
from lantern.server import SqliteAccounts
from lantern.server.accounts import Device

from lantern_bridge.account.diary import Diary
from lantern_bridge.account.store import PeopleStore
from lantern_bridge.config import ConfigError, load
from lantern_bridge.messages import BridgeMessages, open_messages
from lantern_bridge.runtime import Runtime
from lantern_bridge.traffic import Transfer

log = logging.getLogger("lantern_bridge.account")

_FILES = "/v1/files/"


class BridgeAccounts(SqliteAccounts):
    def __init__(self, path: Path, people: PeopleStore, diary: Diary | None, messages: BridgeMessages | None) -> None:
        super().__init__(path)
        self.people, self.diary = people, diary
        self.messages = messages  # there even when messages are off: a deleted account's go all the same
        self._files: dict[str, tuple[str, str, str]] = {}  # file id -> title id, name, part
        self._read = 0.0
        if diary is not None:
            diary.keep([(u.name, u.created) for u in self.users()])  # one deleted while the bridge was off

    def _note(self, kind: str, device: Device) -> None:
        owner = self.user(device.user)
        if self.diary is not None and owner is not None:
            self.diary.note(owner.name, owner.created, kind, device=device.device)

    def issue(
        self,
        user: str,
        device: str,
        scopes: Sequence[str],
        *,
        key: bytes | None = None,
        rating_cap: RatingCap | None = None,
        invitation: str | None = None,
        lifetime: float | None = None,
        app: ClientApp | None = None,
    ) -> tuple[str, Device]:
        token, found = super().issue(
            user, device, scopes, key=key, rating_cap=rating_cap, invitation=invitation, lifetime=lifetime, app=app
        )
        self._note("signed_in", found)
        return token, found

    def revoke(self, device_id: str) -> bool:
        found = next((d for d in self.devices() if d.id == device_id), None)
        done = super().revoke(device_id)
        if done and found is not None:
            self._note("signed_out", found)
        return done

    def delete_user(self, name: str) -> None:
        super().delete_user(name)
        self.people.remove(name)
        if self.messages is not None:
            self.messages.forget(name)
        if self.diary is not None:
            self.diary.forget(name)

    def close(self) -> None:
        if self.messages is not None:
            self.messages.close()
        super().close()

    # -- what the devices do, for the account's own page -----------------------------

    def listen(self, runtime: Runtime) -> None:
        """Hears of the downloads, the save backups and the requests of this server."""

        def line(user: str, kind: str, title_id: str, name: str | None) -> None:
            owner = self.user(user)
            if self.diary is None or owner is None or not self.diary.on:
                return
            sheet = runtime.projection.title(title_id)
            self.diary.note(
                owner.name, owner.created, kind, what=title_id, name=name or (sheet.name if sheet else "") or ""
            )

        if runtime.saves is not None:
            runtime.saves.kept = lambda user, save: line(user, "save", save.title_id, None)
        if runtime.requests is not None:
            runtime.requests.asked = lambda asked: line(asked.user, "request", asked.title_id, asked.name)
        runtime.traffic.ended = lambda transfer: self._sent(runtime, transfer)

    def _sent(self, runtime: Runtime, transfer: Transfer) -> None:
        """A request of a paired device is over: a line when it read a file of the library."""
        if (
            self.diary is None
            or not self.diary.on
            or transfer.method != "GET"
            or transfer.status not in (200, 206)
            or not transfer.sent
            or _FILES not in transfer.path
        ):
            return
        try:
            known = self._file(runtime, transfer.path.rpartition(_FILES)[2])
            device = next((d for d in self.devices() if f"device:{d.id}" == transfer.key), None)
            owner = self.user(device.user) if device is not None else None
        except Exception as error:  # noqa: BLE001  (the answer is already sent: a line is not worth an error)
            log.warning("a download could not be noted: %s", type(error).__name__)
            return
        if known is not None and device is not None and owner is not None:
            what, name, part = known
            self.diary.note(
                owner.name,
                owner.created,
                "download",
                device=device.device,
                what=what,
                name=name,
                part=part,
                sent=transfer.sent,
            )

    def _file(self, runtime: Runtime, file_id: str) -> tuple[str, str, str] | None:
        """The title behind a file's address. The addresses are read again when one is new (at most every second)."""
        if file_id not in self._files and time.monotonic() - self._read > 1:
            self._read = time.monotonic()
            library = runtime.projection.library
            found = {}
            for app in library.apps():
                sheet = runtime.projection.title(app.title_id)
                name = (sheet.name if sheet is not None else None) or app.name or ""
                found[app.file.rpartition("/")[2]] = (app.title_id, name, app.type)
            for entry in library.homebrew(()):
                for package in packages_of(entry):
                    found[package.file.rpartition("/")[2]] = (entry.id, entry.name, "homebrew")
            self._files = found
        return self._files.get(file_id)


@contextlib.contextmanager
def opened(state: Path, config_path: Path) -> Iterator[BridgeAccounts]:
    """The accounts for a command line, beside a bridge that may be running."""
    try:
        pages = load(config_path).account_pages
        days = pages.activity_days if pages.enabled else 0
    except (ConfigError, OSError):
        days = 0
    diary = Diary(state / "diary.sqlite3", days) if days else None
    accounts = BridgeAccounts(
        state / "accounts.sqlite3", PeopleStore(state / "people.json"), diary, open_messages(state)
    )
    try:
        yield accounts
    finally:
        accounts.close()
        if diary is not None:
            diary.close()
