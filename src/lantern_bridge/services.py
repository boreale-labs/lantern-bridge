# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The registry of the services: what the bridge does, under which name, what turns it off and where it shows.

Nine services, each with its parts; two levels at most. What cannot be turned off without taking the rest with it
(accounts and consoles, the pages, health, backups of the bridge, the network) is not a service and is not here.

A switch is read from the settings that already hold it; a service that has none of its own is kept in the table
`[services]` of `config.toml` (`Config.offers`). A service with no switch (`switched` is None) is always on. To add one:
an entry here, in its place in the tree.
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
    about: str = ""  # a line under its name on the page Services, in English like the label
    set_at: str = ""  # where the administration sets it, after /admin/; empty when it has no page of its own
    wire: str = ""  # its name in the protocol, when it is not its key
    required: bool = True  # whether the owner may require it, for one that has levels
    plain: bool = False  # its switch is a yes or a no, which the page Services changes itself


SERVICES: tuple[Service, ...] = (
    Service(
        "games",
        "Games",
        console="switch",
        pages=("library", "cleanup", "games"),
        about="The library and what goes with it",
        set_at="library",
        switched=lambda c: c.offers("games"),
        plain=True,
    ),
    Service(
        "details",
        "Game details",
        "games",
        console="switch",
        switched=lambda c: c.atlas or c.nlib,
        about="Descriptions and pictures from Atlas and the eShop",
        set_at="config/atlas",
    ),
    Service(
        "requests",
        "Game requests",
        "games",
        console="switch",
        switched=lambda c: c.requests.enabled,
        pages=("requests",),
        about="People ask for a game that is not here",
        set_at="config/requests",
        plain=True,
    ),
    Service(
        "pickups",
        "Games sent to a console",
        "games",
        console="switch",
        switched=lambda c: c.pickups.enabled,
        pages=("sent",),
        about="Choose a game from your account for a console to take",
        set_at="config/pickups",
        plain=True,
    ),
    Service(
        "wishes",
        "Wishes and follows",
        "games",
        console="switch",
        pages=("wishes", "upcoming", "follows"),
        about="Wish lists, upcoming games and what people follow",
        switched=lambda c: c.offers("wishes"),
        plain=True,
    ),
    Service(
        "site-lists",
        "Lists of games sent to a site",
        "games",
        switched=lambda c: c.shares_lists,
        about="A site shows what a person has here",
        set_at="config/sites",
    ),
    Service(
        "inbox",
        "Arrivals",
        "games",
        switched=lambda c: c.inbox is not None,
        pages=("inbox",),
        about="Files what is dropped in a folder",
        set_at="config/inbox",
    ),
    Service(
        "cheats",
        "Cheats",
        "games",
        console="switch",
        about="Cheat codes read from AeroFoil",
        switched=lambda c: c.offers("cheats"),
        plain=True,
    ),
    Service(
        "homebrew",
        "Homebrew",
        console="switch",
        pages=("homebrew",),
        about="Homebrew apps, from the lists you choose",
        set_at="homebrew",
        switched=lambda c: c.offers("homebrew"),
        plain=True,
    ),
    Service(
        "homebrew-lists",
        "Homebrew lists",
        "homebrew",
        console="switch",
        about="Bivouac and other lists",
        set_at="homebrew",
        switched=lambda c: c.offers("homebrew-lists"),
        plain=True,
    ),
    Service(
        "github",
        "GitHub releases",
        "homebrew",
        console="switch",
        about="Apps taken from their GitHub releases",
        set_at="homebrew",
        switched=lambda c: c.offers("github"),
        plain=True,
    ),
    Service(
        "downloads",
        "Downloads",
        needs=("games", "homebrew"),
        about="How the games reach the consoles",
        switched=lambda c: c.offers("downloads"),
        plain=True,
    ),
    Service(
        "cache",
        "Kept games",
        "downloads",
        switched=lambda c: c.cache.enabled,
        pages=("kept",),
        about="Games from a shop or a slow folder are kept on this machine",
        set_at="config/cache",
        plain=True,
    ),
    Service(
        "queue",
        "Waiting line",
        "downloads",
        console="imposed",
        switched=lambda c: c.queue.mode != "off",
        pages=("queue",),
        about="Consoles take turns when the connection is full",
        set_at="config/queue",
    ),
    Service(
        "mirrors",
        "Mirrors",
        "downloads",
        console="switch",
        pages=("mirrors",),
        about="Other machines give copies of the games",
        needs=("games",),
        set_at="mirrors",
        switched=lambda c: c.offers("mirrors"),
        plain=True,
    ),
    Service(
        "offline",
        "While the bridge is down",
        "downloads",
        console="switch",
        switched=lambda c: c.offline.days > 0 or c.offline.peers,
        about="Passes for mirrors, and downloads between consoles",
        set_at="config/offline",
    ),
    Service("backups", "Backups", about="What the consoles keep on this server"),
    Service(
        "app_backups",
        "App backups",
        "backups",
        console="consent",
        switched=lambda c: c.app_backups.enabled,
        level=lambda c: c.app_backups.level,
        pages=("app-backups",),
        about="What the apps keep of their own data, encrypted on the console",
        set_at="config/app-backups",
    ),
    Service(
        "saves",
        "Game saves",
        "backups",
        console="consent",
        switched=lambda c: c.saves.enabled,
        level=lambda c: c.saves.level,
        pages=("game-saves",),
        about="Backups of the saves of the games",
        set_at="config/saves",
    ),
    Service(
        "household",
        "Household",
        about="The people who live together",
        switched=lambda c: c.offers("household"),
        plain=True,
    ),
    Service(
        "family",
        "Families",
        "household",
        pages=("family",),
        about="Parents set the age limit, pauses and requests",
        set_at="accounts",
        switched=lambda c: c.offers("family"),
        plain=True,
    ),
    Service(
        "play_time",
        "Shared play time",
        "household",
        console="consent",
        switched=lambda c: c.play_time.enabled,
        level=lambda c: c.play_time.level,
        wire="groups",
        required=False,
        about="The consoles of one account share the time played, sealed: this bridge cannot read it",
    ),
    Service("talk", "Messages and alerts", about="What the bridge tells people, and you"),
    Service(
        "messages",
        "Messages",
        "talk",
        console="consent",
        switched=lambda c: c.messages.enabled,
        pages=("messages", "messages-outbox", "messages-sent"),
        about="What you write to the people of this server",
        set_at="config/messages",
        plain=True,
    ),
    Service("push", "Browser notifications", "talk", about="Each person turns them on in their browser"),
    Service(
        "mail",
        "E-mail",
        "talk",
        switched=lambda c: c.mail.enabled,
        about="E-mails to the accounts",
        set_at="config/mail",
    ),
    Service(
        "alerts",
        "Alerts to the operator",
        "talk",
        switched=lambda c: bool(c.notify),
        about="A notice to you when a source fails or a release comes out",
        set_at="config/notifications",
    ),
    Service(
        "feeds",
        "RSS feeds",
        "talk",
        switched=lambda c: c.feeds.enabled,
        pages=("feeds",),
        about="What is new, in a feed reader",
        set_at="config/feeds",
        plain=True,
    ),
    Service("sharing", "Sharing and statistics", pages=("statistics",), about="What the consoles say of themselves"),
    Service(
        "telemetry",
        "Sharing with the server",
        "sharing",
        console="consent",
        switched=lambda c: c.telemetry.enabled,
        pages=("telemetry",),
        about="What a console says of itself, asked for line by line",
        set_at="config/telemetry",
        plain=True,
    ),
    Service(
        "history",
        "History",
        "sharing",
        needs=("telemetry",),
        switched=lambda c: c.telemetry.history,
        about="How each console changed over time",
        set_at="config/telemetry",
        plain=True,
    ),
    Service(
        "rankings",
        "Rankings",
        "sharing",
        needs=("telemetry",),
        console="switch",
        switched=lambda c: c.telemetry.rankings,
        about="The popular games of this server, shown in the apps",
        set_at="config/rankings",
        plain=True,
    ),
    Service(
        "between",
        "Between bridges",
        about="Bridges that work together",
        switched=lambda c: c.offers("between"),
        plain=True,
    ),
    Service(
        "bridges",
        "Linked bridges",
        "between",
        pages=("bridges",),
        about="Another bridge gets your games, or gives you its own",
        needs=("games",),
        set_at="bridges",
        switched=lambda c: c.offers("bridges"),
        plain=True,
    ),
    Service(
        "companions",
        "Companion consoles",
        "between",
        console="switch",
        pages=("bridges",),
        about="Your consoles go on with another bridge of yours",
        set_at="bridges",
        switched=lambda c: c.offers("companions"),
        plain=True,
    ),
    Service(
        "standby",
        "Standby",
        "between",
        pages=("standby",),
        about="Another bridge can take over from this one",
        set_at="standby",
        switched=lambda c: c.offers("standby"),
        plain=True,
    ),
    Service("connections", "Connections", about="Other programs that talk with the bridge", set_at="connections"),
    Service(
        "mqtt",
        "Home Assistant (MQTT)",
        "connections",
        switched=lambda c: c.mqtt is not None,
        about="The state of the bridge in Home Assistant",
        set_at="config/integrations",
    ),
    Service(
        "webhooks",
        "Webhooks",
        "connections",
        about="A call to an address when something changes",
        set_at="config/webhooks",
    ),
    Service(
        "api",
        "API",
        "connections",
        switched=lambda c: c.api.enabled,
        about="Programs and scripts act with a token",
        set_at="config/api",
    ),
    Service(
        "metrics",
        "Metrics",
        "connections",
        switched=lambda c: c.metrics,
        about="Counters for Prometheus",
        set_at="config/integrations",
        plain=True,
    ),
)

BY_KEY: Mapping[str, Service] = {service.key: service for service in SERVICES}
#: By the name the protocol gives it (`asks.services`, `agreed_services`).
BY_WIRE: Mapping[str, Service] = {service.wire or service.key: service for service in SERVICES}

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


def hidden_pages(config: Config) -> frozenset[str]:
    """The keys of the pages of the services that are off: they leave the menus. Their addresses still answer. A page
    that two services share stays while one of them is on."""
    kept = {page for service in SERVICES if on(config, service.key) for page in service.pages}
    return frozenset(page for service in SERVICES for page in service.pages) - kept
