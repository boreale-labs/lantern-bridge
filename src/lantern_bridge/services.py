# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The registry of the services: what the bridge does, under which name, what turns it off and where it shows.

Nine services, each with its parts; two levels at most. What cannot be turned off without taking the rest with it
(accounts and consoles, the pages, health, backups of the bridge, the network) is not a service and is not here.

A switch is read from the settings that already hold it: the registry adds no key to `config.toml`. A service with no
switch (`switched` is None) is always on. To add one: an entry here, in its place in the tree.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal

from lantern_bridge.config import Config

#: What a console's user can do about a service (SPEC.md § 5.12).
#: `consent`: used only once they agree, and turned off there. `switch`: on from the pairing, turned off there.
#: `imposed`: the server applies it, the console has no say. `none`: nothing of it is on the console.
Console = Literal["consent", "switch", "imposed", "none"]


@dataclass(frozen=True, slots=True)
class Service:
    key: str
    label: str  # English, translated by the page that shows it
    parent: str = ""  # the key of the service it is a part of; empty for a service
    needs: tuple[str, ...] = ()  # beside its parent: one of these has to be on
    console: Console = "none"
    switched: Callable[[Config], bool] | None = None
    level: Callable[[Config], str] | None = (
        None  # optional, proposed or required, for one the owner may ask of a pairing
    )
    pages: tuple[str, ...] = ()  # the keys of its pages: the tabs of admin/nav.py and of account/places.py


SERVICES: tuple[Service, ...] = (
    Service("games", "Games", console="switch", pages=("library", "cleanup", "games")),
    Service(
        "details",
        "Game details",
        "games",
        console="switch",
        switched=lambda c: c.atlas or c.nlib,
    ),
    Service(
        "requests",
        "Game requests",
        "games",
        console="switch",
        switched=lambda c: c.requests.enabled,
        pages=("requests",),
    ),
    Service(
        "pickups",
        "Games sent to a console",
        "games",
        console="switch",
        switched=lambda c: c.pickups.enabled,
        pages=("sent",),
    ),
    Service("wishes", "Wishes and follows", "games", console="switch", pages=("wishes", "upcoming", "follows")),
    Service("site-lists", "Lists of games sent to a site", "games", switched=lambda c: c.shares_lists),
    Service("inbox", "Arrivals", "games", switched=lambda c: c.inbox is not None, pages=("inbox",)),
    Service("cheats", "Cheats", "games", console="switch"),
    Service("homebrew", "Homebrew", console="switch", pages=("homebrew",)),
    Service("homebrew-lists", "Homebrew lists", "homebrew", console="switch"),
    Service("github", "GitHub releases", "homebrew", console="switch"),
    Service("downloads", "Downloads", needs=("games", "homebrew")),
    Service("cache", "Kept games", "downloads", switched=lambda c: c.cache.enabled, pages=("kept",)),
    Service(
        "queue",
        "Waiting line",
        "downloads",
        console="imposed",
        switched=lambda c: c.queue.mode != "off",
        pages=("queue",),
    ),
    Service("mirrors", "Mirrors", "downloads", console="switch", pages=("mirrors",)),
    Service(
        "offline",
        "While the bridge is down",
        "downloads",
        console="switch",
        switched=lambda c: c.offline.days > 0 or c.offline.peers,
    ),
    Service("backups", "Backups"),
    Service(
        "app_backups",
        "App backups",
        "backups",
        console="consent",
        switched=lambda c: c.app_backups.enabled,
        level=lambda c: c.app_backups.level,
        pages=("app-backups",),
    ),
    Service(
        "saves",
        "Game saves",
        "backups",
        console="consent",
        switched=lambda c: c.saves.enabled,
        level=lambda c: c.saves.level,
        pages=("game-saves",),
    ),
    Service("household", "Household"),
    Service("family", "Families", "household", pages=("family",)),
    Service("talk", "Messages and alerts"),
    Service(
        "messages",
        "Messages",
        "talk",
        console="consent",
        switched=lambda c: c.messages.enabled,
        pages=("messages", "messages-outbox", "messages-sent"),
    ),
    Service("push", "Browser notifications", "talk"),
    Service("mail", "E-mail", "talk", switched=lambda c: c.mail.enabled),
    Service("alerts", "Alerts to the operator", "talk", switched=lambda c: bool(c.notify)),
    Service("feeds", "RSS feeds", "talk", switched=lambda c: c.feeds.enabled, pages=("feeds",)),
    Service("sharing", "Sharing and statistics", pages=("statistics",)),
    Service(
        "telemetry",
        "Sharing with the server",
        "sharing",
        console="consent",
        switched=lambda c: c.telemetry.enabled,
        pages=("telemetry",),
    ),
    Service("history", "History", "sharing", needs=("telemetry",), switched=lambda c: c.telemetry.history),
    Service(
        "rankings",
        "Rankings",
        "sharing",
        needs=("telemetry",),
        console="switch",
        switched=lambda c: c.telemetry.rankings,
    ),
    Service("between", "Between bridges"),
    Service("bridges", "Linked bridges", "between", pages=("bridges",)),
    Service("companions", "Companion consoles", "between", console="switch"),
    Service("standby", "Standby", "between", pages=("standby",)),
    Service("connections", "Connections"),
    Service("mqtt", "Home Assistant (MQTT)", "connections", switched=lambda c: c.mqtt is not None),
    Service("webhooks", "Webhooks", "connections"),
    Service("api", "API", "connections", switched=lambda c: c.api.enabled),
    Service("metrics", "Metrics", "connections", switched=lambda c: c.metrics),
)

BY_KEY: Mapping[str, Service] = {service.key: service for service in SERVICES}

#: Those the owner may propose or require of a console before it pairs, in the order of the page Services.
LEVELLED = tuple(service for service in SERVICES if service.level is not None)
#: Those a console's user has to agree to before anything is taken.
CONSENTED = tuple(service for service in SERVICES if service.console == "consent")


def on(config: Config, key: str) -> bool:
    """Whether a service is on: its own switch, its parent's, and one of what it needs. A service that is off keeps the
    switches of its parts as they are, for when it comes back."""
    service = BY_KEY[key]
    return (
        (service.switched is None or service.switched(config))
        and (not service.parent or on(config, service.parent))
        and (not service.needs or any(on(config, needed) for needed in service.needs))
    )


def levels(config: Config) -> dict[str, str]:
    """What the owner proposes or requires of each service that has levels, on or not."""
    return {service.key: service.level(config) for service in LEVELLED if service.level is not None}
