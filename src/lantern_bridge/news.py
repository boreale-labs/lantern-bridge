# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What an update brought that the people who run the bridge have to know or decide: said once, on the overview.

A new feature that asks nothing of them belongs in the release notes, not here. ``news.json`` (0600, ``schema`` 1)
holds the ids somebody settled. A bridge that starts for the first time has nothing new to say: all is settled at once.
A file that cannot be read, or of a newer schema, is left as it is, and nothing is said.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lantern_bridge.config import Config, ShopSource

log = logging.getLogger("lantern_bridge.news")

FILE = "news.json"
SCHEMA = 1


@dataclass(frozen=True, slots=True)
class New:
    id: str
    text: str  # English, translated by the page
    href: str
    link: str  # the words of the link (English)
    on: Callable[[Config], bool]  # whether it concerns this bridge, as it is set


NEWS = (
    New(
        "app_backups",
        "New: the consoles' apps can keep encrypted backups here. New accounts may use it; for those you already have, "
        "you choose.",
        "/admin/app-backups",
        "App backups",
        lambda config: config.app_backups.enabled,
    ),
    New(
        "telemetry",
        "New: people can share what their console says of itself with you (system, games, homebrew, play time). It is "
        "on, and nothing is sent before they agree. You can turn it off in the settings.",
        "/admin/telemetry",
        "Telemetry",
        lambda config: config.telemetry.enabled,
    ),
    New(
        "telemetry_history",
        "New: people can also choose to have the history of their console kept: what changed, by day. It is on, for "
        "12 months. You can change that or turn it off in the settings.",
        "/admin/telemetry",
        "Telemetry",
        lambda config: config.telemetry.enabled and config.telemetry.history,
    ),
    New(
        "telemetry_downloads",
        "New: people can also agree to have what their console downloads here counted, and to be chosen by it. Their "
        "apps ask them again; until then, nothing of it is read. The statistics can start from the day a version came.",
        "/admin/statistics/games",
        "Statistics",
        lambda config: (
            config.telemetry.enabled and config.account_pages.enabled and config.account_pages.activity_days > 0
        ),
    ),
    New(
        "rankings",
        "New: the apps can show everybody which games are the most played, rising, most installed and most "
        "downloaded here, counted from the people who agree. It is on, and a game needs 10 accounts to be in a list. "
        "If you want fewer, choose now: lowering the number later asks everybody again.",
        "/admin/statistics/rankings",
        "Rankings",
        lambda config: config.telemetry.enabled and config.telemetry.rankings,
    ),
    New(
        "rich_messages",
        "New: your messages can have a heading, lists, an image and buttons, and ask for an answer. It is on; an app "
        "that does not know them shows the text. You can turn it off in the settings.",
        "/admin/messages",
        "Messages",
        lambda config: config.messages.enabled and config.messages.rich,
    ),
    New(
        "targeted_messages",
        "New: you can write to the consoles you choose by what they share, those on an old system for example. It is "
        "on. Each person has to agree to it in their app first, and can stop it. You can turn it off in the settings.",
        "/admin/messages/consoles",
        "Choose the consoles",
        lambda config: config.messages.enabled and config.telemetry.enabled and config.telemetry.messages,
    ),
    New(
        "message_views",
        "New: people can choose to say which of your messages they saw. It is on, and nothing is said before they "
        "agree. You can turn it off in the settings.",
        "/admin/messages/sent",
        "Messages sent",
        lambda config: config.messages.enabled and config.messages.views,
    ),
    New(
        "kept_games",
        "New: a game the consoles take from a shop is now kept here, so it is read only once there; new updates are "
        "read at night, before anybody asks. All this takes a fifth of what is free on the disk at most. You can "
        "change that or turn it off in the settings.",
        "/admin/library/kept",
        "Kept games",
        lambda config: config.cache.enabled and any(isinstance(source, ShopSource) for source in config.sources),
    ),
    New(
        "homebrew_sources",
        "New: you can choose homebrew for the consoles from Bivouac, a list read again every day. Nothing is offered "
        "before you choose it, and the known risks are said first. You can turn the source off.",
        "/admin/homebrew",
        "Homebrew",
        lambda config: any(source.enabled for source in config.homebrew_sources),
    ),
)


class News:
    def __init__(self, state_dir: Path, first: bool) -> None:
        self.path = state_dir / FILE
        self._lock = threading.Lock()
        self._data = self._read()
        if first and self._data is not None and not self.path.exists():
            self.settle(one.id for one in NEWS)

    def _read(self) -> dict[str, Any] | None:
        """The file's document; None when it must not be written over."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"schema": SCHEMA, "settled": []}
        except (OSError, ValueError) as error:
            log.warning("%s cannot be read (%s): it is left as it is", FILE, type(error).__name__)
            return None
        schema = data.get("schema") if isinstance(data, dict) else None
        if isinstance(schema, bool) or not isinstance(schema, int) or not 1 <= schema <= SCHEMA:
            log.warning("%s is of another version: it is left as it is", FILE)
            return None
        if not isinstance(data.get("settled"), list):
            data["settled"] = []
        return dict(data)

    def waiting(self, config: Config) -> list[New]:
        with self._lock:
            if self._data is None:
                return []
            return [one for one in NEWS if one.id not in self._data["settled"] and one.on(config)]

    def settle(self, ids: Iterable[str]) -> None:
        """Said and read: these are not shown again, to anybody."""
        with self._lock:
            if self._data is None:
                return
            settled = self._data["settled"]
            known = {one.id for one in NEWS}
            if added := [i for i in dict.fromkeys(ids) if i in known and i not in settled]:
                settled.extend(added)
                self._write()

    def _write(self) -> None:
        tmp = self.path.with_name(f".{FILE}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self._data, handle, indent=2)
            tmp.replace(self.path)
        except OSError as error:
            log.warning("%s could not be written: %s", FILE, type(error).__name__)
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)
