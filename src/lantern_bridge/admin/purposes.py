# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What a new bridge is for: the first question of the setup guide, before anything is asked of it.

Each answer is a switch of the registry (services.py), so nothing here holds a state of its own: the page Services
shows the same choices afterwards, with every part of them.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, replace

from lantern_bridge import services as registry
from lantern_bridge.config import Config


@dataclass(frozen=True, slots=True)
class Purpose:
    key: str  # a key of the registry
    label: str  # English, translated by the page; that of the registry
    about: str  # likewise
    icon: str  # a name of _icons.html


def _purpose(key: str, icon: str, label: str = "", about: str = "") -> Purpose:
    service = registry.BY_KEY[key]
    return Purpose(key, label or service.label, about or service.about, icon)


#: What the guide asks, in the order it asks. What follows from these (downloads) or wants another machine (between
#: bridges, connections) is not asked: it is on the page Services.
PURPOSES = (
    _purpose("games", "library", about="Your library, read from folders or a server you have"),
    _purpose("homebrew", "homebrew"),
    _purpose("saves", "save"),
    _purpose("app_backups", "archive"),
    _purpose("play_time", "clock", about="The consoles of one account share the time they played"),
    _purpose("family", "accounts"),
    _purpose("messages", "messages"),
    _purpose("telemetry", "statistics", "Sharing and statistics", "What the consoles say of themselves"),
)


def chosen(config: Config) -> list[Purpose]:
    """Those that are on, as they work now."""
    return [one for one in PURPOSES if registry.on(config, one.key)]


def apply(config: Config, picked: Collection[str]) -> None:
    """Turns on what was picked and off what was not, and notes that the question was answered."""
    for key in ("games", "homebrew", "family"):
        config.switch(key, key in picked)
    # the head of the two: on as soon as one of its parts is wanted
    config.switch("household", "family" in picked or "play_time" in picked)
    saves, apps, shared = "saves" in picked, "app_backups" in picked, "play_time" in picked
    # a service that is off is asked of nobody
    config.saves = replace(config.saves, enabled=saves, level=config.saves.level if saves else "optional")
    config.app_backups = replace(
        config.app_backups, enabled=apps, level=config.app_backups.level if apps else "optional"
    )
    config.play_time = replace(config.play_time, enabled=shared, level=config.play_time.level if shared else "optional")
    config.messages = replace(config.messages, enabled="messages" in picked)
    config.telemetry = replace(config.telemetry, enabled="telemetry" in picked)
    config.note_chosen()
