# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The messages between an account and whoever runs the server (Lantern spec § 5.9), as the bridge keeps them.

The SDK does the protocol and its store (``messages.sqlite3``); this adds what a bridge needs around it: which
conversations wait for an answer, a word to the operators when a person writes or answers (never the text), since when
an account shares which messages it saw, and the erasing of what is too old even when nobody reads anything.

``messages-handled.json`` (0600, ``schema`` 1) remembers the last message an operator settled without answering
(``handled``), and when each account that shares its views agreed to (``views``): of a message sent before, the bridge
cannot say that it was not seen. A file of a newer schema is read as absent and never written over. What is kept of the
messages sent to chosen consoles is in ``sendings.sqlite3`` (sendings.py), what is still being written or waits for its
time in ``outbox.sqlite3`` (outbox.py). The four are in the sealed copy alone; ``message-templates.json`` is
(message_templates.py).

What the bridge itself writes to a person (console_notes.py) is in the same file, for their apps to read it, but it is
no part of a conversation: a *note* has `NOTE` for its writer, and the store gives it to its person alone.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Collection, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from lantern.http import Headers
from lantern.models import RatingCap
from lantern.server import LanternApp, ServerRequest, ServerResponse, SqliteMessages
from lantern.server.accounts import utc
from lantern.server.http import ProblemError
from lantern.server.library import Account
from lantern.server.messages import StoredMessage, Target
from lantern.server.sqlite_messages import MessagesSchemaError

from lantern_bridge.message_templates import FILE as TEMPLATES
from lantern_bridge.message_templates import Templates
from lantern_bridge.outbox import FILE as OUTBOX
from lantern_bridge.outbox import Outbox
from lantern_bridge.sendings import FILE as SENDINGS
from lantern_bridge.sendings import Sendings

log = logging.getLogger("lantern_bridge.messages")

FILE = "messages.sqlite3"
HANDLED = "messages-handled.json"
SCHEMA = 1
#: One account that writes several messages in a row is announced once in this many seconds.
QUIET = 600.0
_TIDY = 3600.0
#: The writer of what the bridge says by itself: no account can have this name. And how many of them a person keeps.
NOTE = "@bridge"
NOTES = 20
_FRESH = 30.0  # another process (the command line) may delete an account: the summary is not older than this


@dataclass(frozen=True, slots=True)
class Conversation:
    user: str
    last: StoredMessage
    count: int
    waiting: bool  # its last message is the person's, and no operator settled it


class BridgeMessages(SqliteMessages):
    def __init__(self, state_dir: Path) -> None:
        super().__init__(state_dir / FILE)
        self.sendings = Sendings(state_dir / SENDINGS)
        self.outbox = Outbox(state_dir / OUTBOX)
        self.templates = Templates(state_dir / TEMPLATES)
        self._handled_path = state_dir / HANDLED
        self._lock = threading.RLock()
        self._handled = self._read()
        self._told: dict[str, float] = {}
        self._answers_told: dict[str, float] = {}  # by message
        self._summary: list[Conversation] | None = None
        self._summed = 0.0
        self._tidied: float | None = None
        #: Called with (account, device) when a person writes, from a thread of its own: what listens may be slow.
        self.wrote: Callable[[str, str], None] | None = None
        #: Called with a message the operators sent, as `wrote` is.
        self.sent: Callable[[StoredMessage], None] | None = None
        #: Called with (account, whether the message went to everyone) when a person answers one, as `wrote` is.
        self.answered: Callable[[str, bool], None] | None = None
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="lantern-bridge-messages")

    def close(self) -> None:
        self._pool.shutdown(wait=True)
        self.sendings.close()
        self.outbox.close()
        super().close()

    # -- what was settled without an answer ------------------------------------------

    def _read(self) -> dict[str, Any] | None:
        """The file's document; None when it must not be written over."""
        try:
            data = json.loads(self._handled_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"schema": SCHEMA, "handled": {}}
        except (OSError, ValueError) as error:
            log.warning("%s cannot be read (%s): it is left as it is", HANDLED, type(error).__name__)
            return None
        schema = data.get("schema") if isinstance(data, dict) else None
        if isinstance(schema, bool) or not isinstance(schema, int) or not 1 <= schema <= SCHEMA:
            log.warning("%s is of another version: it is left as it is", HANDLED)
            return None
        if not isinstance(data.get("handled"), dict):
            data["handled"] = {}
        if not isinstance(data.get("views", {}), dict):
            data["views"] = {}
        return dict(data)

    def _write(self) -> None:
        tmp = self._handled_path.with_name(f".{HANDLED}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self._handled, handle, indent=2)
            tmp.replace(self._handled_path)
        except OSError as error:
            log.warning("%s could not be written: %s", HANDLED, type(error).__name__)
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)

    def settle(self, user: str, message_id: str) -> None:
        """Nothing to answer up to this message: the conversation no longer waits, until the person writes again."""
        with self._lock:
            if self._handled is not None:
                self._handled["handled"][user] = message_id
                self._write()
            self._summary = None

    # -- the conversations ---------------------------------------------------------------

    def conversations(self) -> list[Conversation]:
        """One line for each account that wrote or was written to, those that wait first, then the latest. A message
        sent to many is in none: it is in *Messages sent*, and an account that only received one has no line."""
        with self._lock:
            if self._summary is None or time.monotonic() - self._summed > _FRESH:
                last: dict[str, StoredMessage] = {}
                count: dict[str, int] = {}
                many = self.targets()
                for message in self.every():
                    if message.user is not None and message.id not in many:
                        last[message.user] = message
                        count[message.user] = count.get(message.user, 0) + 1
                settled = self._handled["handled"] if self._handled is not None else {}
                found = [
                    Conversation(user, m, count[user], m.sender == "account" and settled.get(user) != m.id)
                    for user, m in last.items()
                ]
                self._summary = sorted(found, key=lambda c: (not c.waiting, -c.last.seq))
                self._summed = time.monotonic()
            return self._summary

    def waiting(self) -> int:
        return sum(1 for c in self.conversations() if c.waiting)

    # -- their list, for the API -----------------------------------------------------------

    def _tellable(
        self, user: str | None, sender: str | None, since: str | None, days: int, among: Collection[str] | None = None
    ) -> tuple[str, list[object]]:
        """Which messages the API tells of: none that telemetry chose, as being chosen says what a console has, and
        nobody agreed that a script reads that; and none that is over."""
        now = datetime.now(UTC)
        where = [
            "NOT EXISTS (SELECT 1 FROM message_targets t WHERE t.message = l.id)",
            "(l.expires IS NULL OR l.expires > ?)",
            "l.created >= ?",
            "l.by != ?",
        ]
        args: list[object] = [utc(now), max(utc(now - timedelta(days=days)), since or ""), NOTE]
        for column, value in (("user", user), ("sender", sender)):
            if value is not None:
                where.append(f"l.{column} = ?")
                args.append(value)
        if among is not None:  # their conversations, and what was sent to many, one of them included
            marks = ",".join("?" * len(among))
            where.append(
                f"(l.user IN ({marks}) OR (l.user IS NULL AND EXISTS "  # noqa: S608  (only question marks)
                f"(SELECT 1 FROM message_to r WHERE r.message = l.id AND r.user IN ({marks}))))"
            )
            args += [*among, *among]
        return " AND ".join(where), args

    def lines(
        self,
        *,
        user: str | None = None,
        sender: str | None = None,
        since: str | None = None,
        days: int,
        before: int | None = None,
        limit: int,
        among: Collection[str] | None = None,
    ) -> list[StoredMessage]:
        """Messages, the newest first: at most `limit`, those before the number `before`."""
        where, args = self._tellable(user, sender, since, days, among)
        if before is not None:
            where, args = f"{where} AND l.seq < ?", [*args, before]
        inner = f"SELECT l.seq FROM messages l WHERE {where} ORDER BY l.seq DESC LIMIT ?"  # noqa: S608
        return self._select(f"seq IN ({inner})", (*args, limit))[::-1]

    def count_lines(
        self,
        *,
        user: str | None = None,
        sender: str | None = None,
        since: str | None = None,
        days: int,
        among: Collection[str] | None = None,
    ) -> int:
        where, args = self._tellable(user, sender, since, days, among)
        with self._file.lock:
            found = self._file.db.execute(f"SELECT COUNT(*) FROM messages l WHERE {where}", args).fetchone()  # noqa: S608
        return int(found[0])

    def line(self, message_id: str, *, days: int, among: Collection[str] | None = None) -> StoredMessage | None:
        """A message the API tells of."""
        where, args = self._tellable(None, None, None, days, among)
        found = self._select(f"seq IN (SELECT l.seq FROM messages l WHERE {where} AND l.id = ?)", (*args, message_id))  # noqa: S608
        return found[0] if found else None

    # -- the store, whatever writes to it (a device, an admin app, the pages) ----------------

    def every(self, user: str | None = None) -> list[StoredMessage]:
        """What the operators see: what people and they wrote, without the notes of the bridge."""
        return self._select("by != ? AND (? IS NULL OR user = ?)", (NOTE, user, user))

    def notes(self, user: str) -> set[str]:
        """Which of an account's messages the bridge wrote by itself."""
        return {m.id for m in self._select("user = ? AND by = ?", (user, NOTE))}

    def hide(self, user: str, message_id: str) -> None:
        """A note is its person's alone: removed, it is gone."""
        with self._file.transaction() as db:
            db.execute("DELETE FROM messages WHERE id = ? AND user = ? AND by = ?", (message_id, user, NOTE))
        super().hide(user, message_id)

    def add(
        self, message: StoredMessage, to: Sequence[str] = (), targets: Sequence[Target] | None = None
    ) -> StoredMessage:
        kept = super().add(message, to, targets)
        if kept.id != message.id or kept.by == NOTE:  # the same one, sent again; or nobody's to answer
            return kept
        if kept.sender == "server" and self.sent is not None:
            self._pool.submit(self._tell_people, kept)
        with self._lock:
            self._summary = None
            user, now = kept.user, time.monotonic()
            if user is None:
                return kept
            if kept.sender == "server":
                self._told.pop(user, None)  # answered: what the person writes next is news
                return kept
            told = self._told.get(user)
            if self.wrote is None or (told is not None and now - told < QUIET):
                return kept
            self._told[user] = now
        self._pool.submit(self._tell, user, kept.device or "")
        return kept

    def answer(self, user: str, message_id: str, choice: str, time_: str) -> bool:
        """The operators are told of the first answer to a message, then once in `QUIET` seconds at most: an
        announcement may bring many."""
        changed = super().answer(user, message_id, choice, time_)
        if not changed or self.answered is None:
            return changed
        message = next((m for m in self.every() if m.id == message_id), None)
        if message is None:
            return changed
        with self._lock:
            now = time.monotonic()
            self._answers_told = {k: t for k, t in self._answers_told.items() if now - t < QUIET}
            if message_id in self._answers_told:
                return changed
            self._answers_told[message_id] = now
        self._pool.submit(self._tell_answer, user, message.user is None)
        return changed

    def _tell_people(self, message: StoredMessage) -> None:
        try:
            if self.sent is not None:
                self.sent(message)
        except Exception:
            log.exception("the people could not be told of a message")

    def _tell(self, user: str, device: str) -> None:
        try:
            if self.wrote is not None:
                self.wrote(user, device)
        except Exception:
            log.exception("the operators could not be told of a message")

    def _tell_answer(self, user: str, everyone: bool) -> None:
        try:
            if self.answered is not None:
                self.answered(user, everyone)
        except Exception:
            log.exception("the operators could not be told of an answer")

    # -- who says which messages they saw ------------------------------------------------------

    def share_views(self, user: str, share: bool) -> None:
        with self._lock:
            if share and self.shares_views(user):
                return
            super().share_views(user, share)
            self._agreed(user, utc() if share else None)

    def stop_views(self) -> None:
        with self._lock:
            super().stop_views()
            if self._handled is not None and self._handled.pop("views", None):
                self._write()

    def shares_since(self, user: str) -> str | None:
        """When an account agreed to share its views; None when it does not, or when that is not known."""
        with self._lock:
            since = self._handled.get("views", {}).get(user) if self._handled is not None else None
            return since if isinstance(since, str) and self.shares_views(user) else None

    def views_since(self) -> dict[str, str]:
        """When each account agreed to share its views, for a page about many: `Recipient.views` says who still does."""
        with self._lock:
            kept = self._handled.get("views", {}) if self._handled is not None else {}
            return {user: since for user, since in kept.items() if isinstance(since, str)}

    def _agreed(self, user: str, since: str | None) -> None:
        if self._handled is None:
            return
        views = self._handled.setdefault("views", {})
        if since is not None:
            views[user] = since
        elif views.pop(user, None) is None:
            return
        self._write()

    def trim(self, user: str | None, kept: int) -> None:
        """The notes make room first: they never push a conversation out."""
        if user is not None:
            with self._file.transaction() as db:
                db.execute(
                    "DELETE FROM messages WHERE user = ? AND by = ? AND seq <= "
                    "(SELECT seq FROM messages WHERE user = ? AND by = ? ORDER BY seq DESC LIMIT 1 OFFSET ?)",
                    (user, NOTE, user, NOTE, min(NOTES, kept // 2)),
                )
        super().trim(user, kept)
        with self._lock:
            self._summary = None

    def purge(self, until: str, now: str) -> None:
        super().purge(until, now)
        with self._lock:
            self._summary = None

    def sweep(self) -> None:
        """Erases the images no message holds any more, and those of a form that was never sent."""
        self.sweep_images(utc(datetime.now(UTC) - timedelta(days=1)))

    def forget(self, user: str) -> None:
        super().forget(user)
        self.sendings.forget(user)
        self.outbox.forget(user)
        self.sweep()
        with self._lock:
            self._told.pop(user, None)
            self._summary = None
            self._agreed(user, None)
            if self._handled is not None and self._handled["handled"].pop(user, None) is not None:
                self._write()

    def tidy(self, days: int) -> None:
        """Erases what is too old (once an hour at most), also while messages are off or nobody reads them."""
        now = time.monotonic()
        if self._tidied is not None and now - self._tidied < _TIDY:
            return
        self._tidied = now
        self.purge(utc(datetime.now(UTC) - timedelta(days=days)), utc())
        self.sweep()
        self.sendings.prune({m.client_id for m in self.every() if m.sender == "server"}, datetime.now(UTC))
        self.outbox.prune(days)


PER_PAGE = 50


def _document(**fields: str | list[str]) -> ServerRequest:
    body = json.dumps({"schema": 1, **fields}).encode()
    return ServerRequest("POST", "/", headers=Headers({"Content-Type": "application/json"}), body=body)


@dataclass(frozen=True, slots=True)
class Desk:
    """The routes of § 5.9 as the bridge's own pages call them, for a caller whose session the page checked: the
    same text rules, limits, events and age limit as for a device, with no token."""

    lantern: LanternApp
    account: Account

    @classmethod
    def of(cls, lantern: LanternApp, user: str, scopes: Sequence[str], cap: RatingCap | None) -> Desk:
        """The account's own side, with its rights and its age limit."""
        return cls(lantern, Account(scopes=frozenset(scopes), name=user, rating_cap=cap))

    @classmethod
    def operators(cls, lantern: LanternApp) -> Desk:
        return cls(lantern, Account(scopes=frozenset({"admin", "library"}), name=""))

    def page(self, user: str | None = None, cursor: str = "") -> dict[str, Any]:
        """Messages, the newest first; `user`: the conversation an operator reads. A cursor of no page (an old
        link) starts from the newest."""
        query = {"page_size": str(PER_PAGE)}
        if user is not None:
            query["user"] = user
        if cursor:
            with contextlib.suppress(ProblemError):
                return self._page({**query, "cursor": cursor})
        return self._page(query)

    def _page(self, query: dict[str, str]) -> dict[str, Any]:
        route = self.lantern.h_admin_messages if "admin" in self.account.scopes else self.lantern.h_messages
        return dict(json.loads(b"".join(route(ServerRequest("GET", "/", query), self.account, ()).iter_body())))

    def write(self, body: str, client_id: str) -> None:
        """ProblemError as the route answers: 400 for a text that is not one, 413 too long, 429 too many."""
        self.lantern.h_messages(_document(client_id=client_id, body=body), self.account, ())

    def read(self, message_id: str) -> None:
        with contextlib.suppress(ProblemError):  # erased meanwhile
            self.lantern.h_messages_read(_document(up_to=message_id), self.account, ())

    def share(self, on: bool) -> None:
        """Whether this account says which messages it saw: its own choice, made on its page as in an app. To stop
        erases what it said."""
        if self.lantern.messages is not None and (self.lantern.message_parts.views or not on):
            with self.lantern._messages_lock:  # the SDK calls the store under it
                self.lantern.messages.share_views(self.lantern.owner(self.account), on)

    def saw(self, message_ids: Sequence[str]) -> None:
        """Messages whose whole text was on the account's screen; nothing is kept of it for one that did not agree."""
        with contextlib.suppress(ProblemError):
            self.lantern.h_messages_read(_document(seen=[*message_ids]), self.account, ())

    def answer(self, message_id: str, choice: str) -> bool:
        """The account's answer to a message that asks for one, in place of the one before; False when it is not one."""
        try:
            self.lantern.h_message_answer(_document(choice=choice), self.account, (message_id,))
        except ProblemError:
            return False
        return True

    def image(self, sha256: str) -> ServerResponse | None:
        """An image of a message this caller sees."""
        with contextlib.suppress(ProblemError):
            return self.lantern.h_message_image(ServerRequest("GET", "/"), self.account, (sha256,))
        return None

    def remove(self, message_id: str) -> None:
        with contextlib.suppress(ProblemError):  # already gone
            self.lantern.h_message_delete(ServerRequest("DELETE", "/"), self.account, (message_id,))


def typed(text: str) -> str:
    """What a form sends, as a message holds it: its line ends are CR LF, a message's are LF."""
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def refusal(error: ProblemError) -> str:
    """Why a message was not taken, as one of the fixed texts of the pages."""
    if error.status == 413:
        return "The message is too long."
    if error.status == 429:
        return "Too many messages: wait a little before writing again."
    if error.status == 409:
        return "This form was already sent: open the page again before writing another message."
    return "Write a message: plain text, not empty."


def open_messages(state_dir: Path) -> BridgeMessages | None:
    """The messages' store; None, and the file left alone, when a newer bridge wrote it or it cannot be read."""
    try:
        return BridgeMessages(state_dir)
    except MessagesSchemaError as error:
        log.warning("messages are off: %s", error)
    except (OSError, sqlite3.Error) as error:
        log.warning("messages are off: %s cannot be used (%s)", FILE, type(error).__name__)
    return None
