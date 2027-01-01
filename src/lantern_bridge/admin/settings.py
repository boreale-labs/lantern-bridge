# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The settings, one page a topic: what each page holds, what its form changes, and what the first page says of it.

A `Topic` is a page: the menu, the search box of the pages, the list on the first page and the frame of the page itself
all read it. A `Field` is one setting: its label, the line under it, its key in ``config.toml`` and its bounds, so that
the page, the search, the check and the sentence "what changed" never disagree. To add a setting: a `Field` here, its
line in the function that reads the form, its control in ``templates/settings_<topic>.html``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from lantern.links import server_address, site_origin_ok

from lantern_bridge import rankings
from lantern_bridge import services as registry
from lantern_bridge import telemetry as shared
from lantern_bridge.api.rights import MEMBER_RIGHTS
from lantern_bridge.config import (
    ACTIVITY_DAYS,
    APP_BACKUP_LIMITS,
    CACHE_GIB,
    CHOSEN_A_DAY,
    GAME_SAVE_LIMITS,
    HISTORY_DAYS,
    INBOX_TEMPLATE,
    LIMIT_HOURS,
    LIMITS,
    LINE_MBPS,
    MESSAGE_LIMITS,
    NETWORK_NAME,
    NETWORK_RANGES,
    PASS_MOST,
    PLAY_TIME_LEVELS,
    QUEUE_BOUNDS,
    QUEUE_MODES,
    RANKING_ACCOUNTS,
    RANKINGS,
    SECOND_DAYS,
    SECOND_FOR,
    SERVICE_LEVELS,
    SITES_MOST,
    STATUS_READERS,
    SWITCHED,
    TELEMETRY_CHOICES,
    TELEMETRY_MAIN_USES,
    TELEMETRY_REFUSABLE,
    TELEMETRY_SECTIONS,
    About,
    BackupPlan,
    CachePlan,
    Config,
    ConfigError,
    FolderSource,
    LimitsPlan,
    QueuePlan,
    network_range,
    parse_about,
    parse_account_pages,
    parse_address,
    parse_api,
    parse_app_backups,
    parse_backup,
    parse_feeds,
    parse_inbox,
    parse_mail,
    parse_messages,
    parse_motd,
    parse_mqtt,
    parse_offline,
    parse_pickups,
    parse_requests,
    parse_saves,
    parse_sites,
    parse_telemetry,
    parse_two_factor,
)
from lantern_bridge.finding import plain, words
from lantern_bridge.pacing import renamed

HOUR = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")
ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True, slots=True)
class Field:
    name: str  # in the form; the control's id is `f-<name>`
    label: str
    key: str  # in config.toml, with its table
    hint: str = ""
    least: float = 0
    most: float = 0  # with `least`, the bounds of a number; of a text, how long it may be


@dataclass(frozen=True, slots=True)
class Topic:
    key: str
    label: str
    icon: str  # a name of _icons.html
    what: str  # one line, on the first page
    fields: tuple[Field, ...] = ()
    path: str = ""  # after /admin/; empty: config/<key>

    @property
    def href(self) -> str:
        return "/admin/" + (self.path or f"config/{self.key}")


class Refused(ConfigError):
    """What a form says cannot be kept: said beside the field, in words that tell how to put it right."""

    def __init__(self, field: str, text: str, **values: object) -> None:
        super().__init__(text)
        self.field, self.text, self.values = field, text, values


NUMBER = "Write a whole number from {least} to {most}."
ADDRESS = "Write an address that starts with http:// or https://, without a user or a password in it."
SECURE = "Write an address that starts with https://."
MAILBOX = "Write an e-mail address, such as bridge@example.org."
VARIABLE = "Write the name of an environment variable: letters, digits and _."

# What a change does at once and that taking it back does not mend: asked before it is saved.
OPENS = "Anyone who can reach this server will read the whole library, without pairing."
OLD_MESSAGES = "The messages older than that are erased."
VIEWS = "Who saw your messages is erased at once."
HISTORIES = "Every history of the consoles is erased at once."
OLDER = "What is older is erased at once."
OLD_ACTIVITY = "The activity of the accounts older than that is erased."
KEEPS = "Every event of the bridge is then kept for seven days, and some name an account or a console."
OUTSIDE = "A token then works from anywhere this server is reached, over HTTPS only."
CACHE_GOES = "The games kept here are deleted. The shops still have them."
OLD_ARCHIVES = "The oldest archives are deleted at the next backup."
OLD_TELEMETRY = "What consoles without news for longer said is erased."
#: The pages whose changes may erase something.
ERASING = ("access", "cache", "messages", "telemetry")

#: Who must use two-factor sign-in, in words.
SECOND_SAID = {
    "nobody": "Whoever wants to",
    "operators": "The administrators",
    "everyone": "The administrators and the accounts",
}

#: Every page, in no order: `SUBJECTS` says where each one is found.
_ALL: tuple[Topic, ...] = (
    Topic(
        "connections",
        "Overview",
        "plug",
        "Everything this bridge talks to, how it does, and a try of each",
        (),
        "connections",
    ),
    Topic(
        "recipes",
        "Recipes",
        "copy",
        "Ready to paste in Home Assistant, Grafana, Homepage, Homarr and Uptime Kuma",
        (),
        "connections/recipes",
    ),
    Topic(
        "services",
        "Services",
        "plug",
        "What the apps may use beyond the games, and whether they are asked to",
        (
            Field("service_app_backups", "App backups", "app_backups.level"),
            Field("service_saves", "Game saves", "saves.level"),
            Field("service_play_time", "Shared play time", "play_time.level"),
        ),
    ),
    Topic(
        "general",
        "General",
        "settings",
        "The name of the bridge, its message, its updates",
        (
            Field("name", "Name shown to devices", "name", "Shown in the library list of the Lantern apps.", 1, 64),
            Field(
                "motd",
                "Message shown in the apps (optional)",
                "motd",
                "Anyone who reaches the server can read it, without pairing.",
                0,
                500,
            ),
            Field(
                "announce",
                "Announce on the local network",
                "announce",
                "Consoles and phones find this bridge without typing its address. "
                "Only its name and its identifier are said.",
            ),
            Field(
                "update_check",
                "Look for new versions",
                "update_check",
                "Reads GitHub's latest release once a day and says here when it is newer. Nothing is downloaded.",
            ),
            Field(
                "developer",
                "Developer mode",
                "developer",
                "Adds a page with the requests, the raw JSON and the timings, in Health and logs.",
            ),
        ),
    ),
    Topic(
        "about",
        "Presentation",
        "image",
        "The logo and the text the apps show before anyone pairs",
        (
            Field("icon", "Logo", "about.icon"),
            Field(
                "provider",
                "Provided by",
                "about.provider",
                "The person or the group behind this server. A nickname is enough.",
                0,
                128,
            ),
            Field("text", "Description", "about.text", "", 0, 2000),
            Field("website", "Website", "about.website", "An address that starts with https://.", 0, 2048),
            Field(
                "account_url",
                "Page where people manage their account",
                "about.account_url",
                "The /account page of this bridge, at the address people reach it by.",
                0,
                2048,
            ),
        ),
    ),
    Topic(
        "speed",
        "Speed and disk",
        "gauge",
        "How hard the bridge works, and the room it keeps free",
        (
            Field(
                "hash_threads",
                "Files checked at the same time",
                "hash_threads",
                "0 lets the bridge choose; take 1 or 2 for a hard disk or a network share. Checking a "
                "file reads it whole, to know what it is.",
                0,
                64,
            ),
            Field(
                "remote_rate",
                "Reading speed over the network (MiB/s)",
                "remote_rate",
                "So that network shares stay usable while their files are checked. 0: no limit.",
                0,
                1000,
            ),
            Field(
                "compress_threads",
                "Processor threads for a conversion",
                "compress_threads",
                "0 uses every core; write fewer to keep some for the rest.",
                0,
                64,
            ),
            Field(
                "low_disk_mb",
                "Warn below this free space (MiB)",
                "low_disk_mb",
                "On the disk where the bridge keeps its index: Home says when less than this is left.",
                20,
                10_000_000,
            ),
            Field(
                "line_mbps",
                "What your connection can send (Mb/s)",
                "line_mbps",
                "The upload speed of the server's line, or of its network port if everybody is at home. The "
                "page Network then says when it is full. It limits nothing; 0 means you do not know.",
                0,
                LINE_MBPS,
            ),
        ),
    ),
    Topic(
        "networks",
        "Networks",
        "wifi",
        "What you call the places the consoles download from",
        (
            Field(
                "networks",
                "Names of the networks",
                "networks",
                "A home, a club, a town: the page Network then says it instead of the addresses. Two ranges "
                "with the same name count as one network.",
            ),
        ),
    ),
    Topic(
        "offline",
        "While this bridge is down",
        "clock",
        "What the consoles still take from the mirrors, and for how long",
        (
            Field(
                "pass_days",
                "Days a pass is good",
                "offline.days",
                "Counted from the last visit of the console. 0 gives no pass: without this bridge, nobody "
                "starts a download.",
                0,
                PASS_MOST,
            ),
            Field(
                "pass_peers",
                "Consoles may give each other games",
                "offline.peers",
                "Between consoles of this server on the same network, with an app that can do it. Each person "
                "decides for their own console, and whoever is not of this server gets nothing.",
            ),
        ),
    ),
    Topic(
        "limits",
        "Limits",
        "gauge",
        "How fast the consoles may download, together and one by one",
        (
            Field(
                "limit_total",
                "All the consoles together (Mb/s)",
                "limits.total_mbps",
                "What you leave to the games on your connection. 0: no limit.",
                0,
                LINE_MBPS,
            ),
            Field(
                "limit_hours",
                "At some hours",
                "limits.hours",
                "All the consoles together, by the clock of this machine: the lowest limit wins. Empty the "
                "speed to take a line away.",
                1,
                LINE_MBPS,
            ),
            Field(
                "limit_places",
                "By place",
                "limits.places",
                "The consoles of a network that has a name, together. Empty: no limit.",
                1,
                LINE_MBPS,
            ),
            Field(
                "limit_account",
                "Each account (Mb/s)",
                "limits.account_mbps",
                "Its consoles together. 0: no limit.",
                0,
                LINE_MBPS,
            ),
            Field(
                "limit_console",
                "Each console (Mb/s)",
                "limits.console_mbps",
                "0: no limit. Under 80, even a Switch on Wi-Fi is slower than it could be.",
                0,
                LINE_MBPS,
            ),
            Field(
                "limit_shops",
                "Reading at the shops (Mb/s)",
                "limits.shops_mbps",
                "All the shops together, for the games the consoles ask for. 0: no limit.",
                0,
                LINE_MBPS,
            ),
        ),
    ),
    Topic(
        "queue",
        "Waiting line",
        "clock",
        "Whether consoles wait their turn when there are too many downloads",
        (
            Field(
                "queue_mode",
                "Consoles wait their turn",
                "queue.mode",
                "While there is room for everybody, there is no line and nobody sees anything of it.",
            ),
            Field(
                "queue_consoles",
                "Consoles that download at once",
                "queue.consoles",
                "The next one waits until one of them is done.",
                *QUEUE_BOUNDS["consoles"],
            ),
            Field(
                "queue_least_mbps",
                "Least speed of each console (Mb/s)",
                "queue.least_mbps",
                "Under that, the next one waits rather than slow the others down. At 32 Mb/s, a game of 8 GB takes "
                "about 35 minutes.",
                *QUEUE_BOUNDS["least_mbps"],
            ),
            Field(
                "queue_turn_minutes",
                "How long a turn lasts (minutes)",
                "queue.turn_minutes",
                "When others wait, a console that still has much to download goes behind them after that, then goes on "
                "where it was.",
                *QUEUE_BOUNDS["turn_minutes"],
            ),
            Field(
                "queue_passes_a_week",
                "Fast passes of each account, each week",
                "queue.passes_a_week",
                "With one, a person has their console go before the others, once. 0: only you give some.",
                *QUEUE_BOUNDS["passes_a_week"],
            ),
            Field(
                "queue_tell_place",
                "Tell each its place and about how long it waits",
                "queue.tell_place",
                "Turned off, they only know that they wait.",
            ),
            Field(
                "queue_keep_minutes",
                "A place is kept for (minutes)",
                "queue.keep_minutes",
                "When a console says nothing any more: asleep, or away.",
                *QUEUE_BOUNDS["keep_minutes"],
            ),
            Field(
                "queue_small_mib",
                "Files that never wait (MiB)",
                "queue.small_mib",
                "Up to this size, as many updates are. 0: every file waits.",
                *QUEUE_BOUNDS["small_mib"],
            ),
            Field(
                "queue_small_percent",
                "Speed kept for these files (%)",
                "queue.small_percent",
                "Of what the server can send, while others wait.",
                *QUEUE_BOUNDS["small_percent"],
            ),
            Field(
                "queue_pass_percent",
                "Turns that go to the fast passes, at most (%)",
                "queue.pass_percent",
                "So that those who have none move on too.",
                *QUEUE_BOUNDS["pass_percent"],
            ),
        ),
    ),
    Topic(
        "cache",
        "Kept games",
        "library",
        "What the consoles take from your shops: read there once, then sent from here",
        (
            Field(
                "cache",
                "Keep the games of the shops here",
                "cache.enabled",
                "A game a console asks for is read once at its shop, checked, then sent from here to "
                "everybody, even while it is arriving. The files of your folders are here already.",
            ),
            Field(
                "cache_gib",
                "The most room they take (GiB)",
                "cache.gib",
                "0 lets the bridge choose: a fifth of what is free. A tenth of the disk always stays free. "
                "When there is no room left, the games the fewest consoles asked for lately go first.",
                0,
                CACHE_GIB,
            ),
            Field(
                "cache_directory",
                "Folder (empty: next to the settings)",
                "cache.directory",
                "The whole path of a folder of this machine, on a fast disk. The bridge makes its own folder "
                "in it, and touches nothing else.",
            ),
            Field(
                "cache_ahead",
                "Take the new updates before anybody asks",
                "cache.ahead",
                "When an update comes for a game that three consoles or more have, it is read here at night, "
                "so that nobody waits for the shop.",
            ),
            Field(
                "cache_ahead_from",
                "Read ahead from (hour)",
                "cache.ahead_from",
                "The updates and the pinned games that are not here yet are read between these two hours, on "
                "the clock of this machine. The same hour twice: at any time. The speed is the one of Speed "
                "and disk.",
                0,
                23,
            ),
            Field("cache_ahead_to", "Until (hour)", "cache.ahead_to", "", 0, 23),
        ),
    ),
    Topic(
        "inbox",
        "Arrival folder",
        "library",
        "What you drop there is checked, named and filed in your library",
        (
            Field(
                "inbox",
                "Watch an arrival folder",
                "inbox.path",
                "For copies of your own cartridges and games. Nothing is ever deleted or written over: what cannot "
                "be filed is set aside, with the reason.",
            ),
            Field(
                "inbox_path",
                "The arrival folder",
                "inbox.path",
                "The whole path of a folder of this machine. Nothing else should watch it.",
            ),
            Field(
                "inbox_to",
                "File in",
                "inbox.to",
                "A folder of the library that is open to changes. On the same disk as the arrival folder, a file "
                "moves at once.",
            ),
            Field("inbox_mode", "What to do when a file is ready", "inbox.mode"),
            Field(
                "inbox_wait",
                "Seconds without a change before a file is taken for copied",
                "inbox.wait",
                "",
                30,
                3600,
            ),
            Field("inbox_template", "How files are named", "inbox.template", "", 0, 400),
        ),
    ),
    Topic(
        "atlas",
        "Game details",
        "library",
        "Genres, dates, players and covers, from Atlas",
        (
            Field(
                "atlas",
                "Complete the games with Atlas",
                "atlas",
                "Genres, developer, publisher, release date, players and tags. "
                "The bridge fetches one public file once a day.",
            ),
            Field(
                "atlas_images",
                "Covers and artworks",
                "atlas_images",
                "Takes the images Atlas names from IGDB once, then serves them from here: "
                "no console or phone ever calls IGDB.",
            ),
            Field("atlas_images_mib", "Largest size of the images (MiB)", "atlas_images_mib", "", 16, 10240),
            Field(
                "nlib",
                "Screenshots and description from the eShop",
                "nlib",
                "For the Switch games no library describes. The bridge asks Nlib (api.nlib.cc), a service that is not "
                "ours, one game at a time, then serves the screenshots from here: Nlib learns which games you have, "
                "no console or phone ever calls it. Turned off, what was read is removed.",
            ),
            Field("nlib_mib", "Largest size of the screenshots (MiB)", "nlib_mib", "", 16, 102400),
        ),
    ),
    Topic(
        "notifications",
        "Notifications",
        "bell",
        "On this device and on your phone",
        (
            Field(
                "notify",
                "Phone alerts (ntfy)",
                "notify",
                "The address of your ntfy topic: you get a message when a source stops answering or a "
                "new version of the bridge is out. No path and no title of your library is in it.",
                0,
                512,
            ),
        ),
    ),
    Topic(
        "mail",
        "E-mail",
        "mail",
        "What people get by e-mail: invitations, a forgotten password, a new sign-in",
        (
            Field("mail_enabled", "Write to people by e-mail", "mail.enabled"),
            Field("mail_way", "Service", "mail.way"),
            Field(
                "mail_key",
                "Key of Resend",
                "mail.key",
                "A key that can only send is enough. It is kept sealed on this server and never shown again.",
                0,
                512,
            ),
            Field(
                "mail_events",
                "Signing secret of the webhook",
                "mail.events",
                "Resend shows it on the page of the webhook; it starts with whsec_. It is kept sealed on this "
                "server and never shown again.",
                0,
                256,
            ),
            Field("mail_host", "Server", "mail.host", "Its name, such as smtp.example.org.", 0, 253),
            Field("mail_port", "Port of the server", "mail.port", "", 1, 65535),
            Field("mail_security", "Encryption", "mail.security"),
            Field("mail_user", "User of the server", "mail.user", "Empty when it asks for none.", 0, 254),
            Field(
                "mail_password",
                "Password of the server",
                "mail.password",
                "It is kept sealed on this server and never shown again.",
                0,
                512,
            ),
            Field(
                "mail_sender",
                "Sender's address",
                "mail.sender",
                "Its domain must be yours, and known to the service.",
                0,
                254,
            ),
            Field("mail_name", "Sender's name", "mail.name", "Empty: the name of the server.", 0, 64),
            Field(
                "mail_reply_to",
                "Address for the answers",
                "mail.reply_to",
                "Optional: where an answer goes. People see it.",
                0,
                254,
            ),
            Field(
                "mail_site",
                "Address of this server",
                "mail.site",
                "Where people open it, in https://: the links of the messages start with it.",
                0,
                256,
            ),
            Field(
                "mail_chosen_a_day",
                "Chosen messages a day, at most",
                "mail.chosen_a_day",
                "The notifications and summaries people ask for. The others wait for the next day, and the "
                "rest of your service's allowance stays free for links and security. 0: no limit.",
                0,
                CHOSEN_A_DAY,
            ),
        ),
    ),
    Topic(
        "integrations",
        "Integrations",
        "plug",
        "Home Assistant through MQTT, Prometheus",
        (
            Field(
                "host",
                "Host",
                "mqtt.host",
                "The name or address of the broker on your network. Empty: nothing is published.",
                0,
                253,
            ),
            Field("port", "Port", "mqtt.port", "Usually 1883, or 8883 with TLS.", 1, 65535),
            Field("tls", "Encrypt the connection (TLS)", "mqtt.tls"),
            Field("user", "User", "mqtt.user", "Leave empty for a broker that asks for no login.", 0, 128),
            Field(
                "password_env",
                "Password variable",
                "mqtt.password_env",
                "The name of an environment variable that holds the password, never the password itself.",
                0,
                128,
            ),
            Field(
                "prefix",
                "Topic prefix",
                "mqtt.prefix",
                "Topics start with this, then the bridge's id. Change it only to keep several bridges apart.",
                0,
                128,
            ),
            Field(
                "metrics",
                "Metrics for Prometheus",
                "metrics",
                "The address /metrics answers to the local network, in the Prometheus format.",
            ),
        ),
    ),
    Topic(
        "api",
        "API",
        "code",
        "For scripts and other tools, with tokens of limited rights",
        (
            Field(
                "api",
                "API",
                "api.enabled",
                "Scripts and other tools ask the bridge how it is and follow what happens, each with a token.",
            ),
            Field(
                "api_lan_only",
                "The API answers on the local network only",
                "api.lan_only",
                "Turned off, it also answers from outside, over HTTPS only.",
            ),
            Field(
                "api_member_rights",
                "What the tokens of the accounts may do",
                "api.member_rights",
                "Tick something, and whoever has an account makes tokens of their own, from their page. That "
                "token never does more than its account. Nothing ticked: they have none.",
            ),
        ),
    ),
    Topic(
        "webhooks",
        "Webhooks",
        "hook",
        "Tells Home Assistant, n8n or a script when something happens",
        path="config/webhooks",
    ),
    Topic(
        "feeds",
        "RSS feeds",
        "feed",
        "What people and administrators follow in a feed reader",
        (
            Field(
                "feeds",
                "RSS feeds",
                "feeds.enabled",
                "On their own page, people make feeds of what comes to the library and of the answers to their "
                "requests, for the feed reader they use. Administrators make one of what needs attention.",
            ),
        ),
    ),
    Topic(
        "access",
        "Access",
        "key",
        "Who reaches the library, these pages and the accounts' own",
        (
            Field(
                "public",
                "Open library",
                "public",
                "Anyone who reaches the server reads the library, without pairing.",
            ),
            Field(
                "admin_lan_only",
                "These pages answer on the local network only",
                "admin_lan_only",
                "From elsewhere, nobody can even try a password.",
            ),
            Field(
                "plain_http",
                "Accept consoles without HTTPS on the local network",
                "plain_http",
                "Whoever is on your network can then read what passes, and change what a console downloads and "
                "installs. HTTPS stays the safer way. Never from the internet.",
            ),
            Field(
                "account_pages",
                "Pages for the accounts",
                "account_pages.enabled",
                "At /account, a person you gave a link to sees their devices and approves a new one, "
                "from wherever the library answers, over HTTPS only.",
            ),
            Field(
                "activity_days",
                "Days an account's activity is kept, for its own page (0: nothing is kept)",
                "account_pages.activity_days",
                "",
                0,
                ACTIVITY_DAYS,
            ),
            Field(
                "status_page",
                "Who sees the status page",
                "status_page",
                "At /status, it says which services work and since when, without any address, file, version "
                "or name. The administrators always see it here, with the details.",
            ),
        ),
    ),
    Topic(
        "two-factor",
        "Two-factor sign-in",
        "health",
        "Who must type a code after their password",
        (
            Field(
                "second_for",
                "Who must use it",
                "two_factor.required",
                "Anyone can turn it on for themselves. A person who signs in with your single sign-on is not "
                "asked: that service checks them.",
            ),
            Field(
                "second_days",
                "Days given to set it up",
                "two_factor.days",
                "Counted from the day you save this. After that, nothing else opens before it is set up.",
                0,
                SECOND_DAYS,
            ),
        ),
    ),
    Topic("roles", "Roles", "key", "What each role opens, who holds it, and your own roles", (), "roles"),
    Topic("sessions", "Sessions", "devices", "Who is signed in now, and from where", (), "sessions"),
    Topic(
        "messages",
        "Messages",
        "messages",
        "What people and you may write to each other",
        (
            Field(
                "messages",
                "Messages",
                "messages.enabled",
                "People write to you from their Lantern app or their own page, and you answer or announce "
                "something to everyone.",
            ),
            Field(
                "messages_rich",
                "Rich messages",
                "messages.rich",
                "Your messages may have formatting, an image, buttons, a priority and a way to be shown.",
            ),
            Field(
                "messages_views",
                "Who saw a message",
                "messages.views",
                "People may choose to say which of your messages they saw.",
            ),
            Field("message_days", "Days a message is kept", "messages.days", "", 1, MESSAGE_LIMITS["days"]),
        ),
    ),
    Topic(
        "requests",
        "Game requests",
        "requests",
        "The games people may ask you for",
        (
            Field(
                "requests",
                "Game requests",
                "requests.enabled",
                "People ask for a game from their Lantern app, and see your answer there.",
            ),
        ),
    ),
    Topic(
        "pickups",
        "Games sent to a console",
        "transfer",
        "What people may have their own consoles download",
        (
            Field(
                "pickups",
                "Games sent to a console",
                "pickups.enabled",
                "People send a game from their pages to their consoles, which come for it at their next visit.",
            ),
        ),
    ),
    Topic(
        "sites",
        "Web sites",
        "site",
        "The sites people may send their list of games to",
        (
            Field(
                "sites",
                "Sharing with web sites",
                "sites.enabled",
                "A person who is signed in may send a site the list of the games they see here, for it to say "
                "which ones this server has. Their account may also keep the list of their games they made on that "
                "site, for their other devices. Each time, they press a button that names the site.",
            ),
            Field(
                "site_origins",
                "Sites allowed",
                "sites.origins",
                "One address a line. The lists go to these sites only.",
            ),
        ),
    ),
    Topic(
        "saves",
        "Game saves",
        "archive",
        "How much of the consoles' game saves is kept here",
        (
            Field(
                "save_size_mib",
                "Largest game save (MiB)",
                "saves.size_mib",
                "",
                1,
                GAME_SAVE_LIMITS["size_mib"],
            ),
            Field(
                "save_kept",
                "Saves kept of each game for one account",
                "saves.kept",
                "The oldest makes room for the new one.",
                1,
                GAME_SAVE_LIMITS["kept"],
            ),
            Field(
                "save_account_mib",
                "Space for the game saves of one account (MiB)",
                "saves.account_mib",
                "Once it is full, a new save is refused until some are erased.",
                1,
                GAME_SAVE_LIMITS["account_mib"],
            ),
        ),
    ),
    Topic(
        "app-backups",
        "App backups",
        "archive",
        "What the consoles' apps may keep here, encrypted",
        (
            Field(
                "app_backups",
                "App backups",
                "app_backups.enabled",
                "The consoles' apps may keep backups of their own data here, encrypted on the console: "
                "the bridge cannot read them.",
            ),
            Field(
                "app_backup_size_mib",
                "Largest backup (MiB)",
                "app_backups.size_mib",
                "",
                1,
                APP_BACKUP_LIMITS["size_mib"],
            ),
            Field(
                "app_backup_kept",
                "Backups kept of each app on each console",
                "app_backups.kept",
                "The oldest makes room for the new one.",
                1,
                APP_BACKUP_LIMITS["kept"],
            ),
            Field(
                "app_backup_device_mib",
                "Space for one console (MiB)",
                "app_backups.device_mib",
                "Once it is full, a new backup is refused until some are erased.",
                1,
                APP_BACKUP_LIMITS["device_mib"],
            ),
            Field(
                "app_backup_account_mib",
                "Space for one account (MiB)",
                "app_backups.account_mib",
                "Once it is full, a new backup is refused until some are erased.",
                1,
                APP_BACKUP_LIMITS["account_mib"],
            ),
            Field(
                "app_backup_account_kept",
                "Backups kept for one account",
                "app_backups.account_kept",
                "",
                1,
                APP_BACKUP_LIMITS["account_kept"],
            ),
        ),
    ),
    Topic(
        "telemetry",
        "Telemetry",
        "statistics",
        "What the consoles may say of themselves, once people agree",
        (
            Field(
                "telemetry",
                "Telemetry",
                "telemetry.enabled",
                "The apps may ask people to share what their console says of itself, for you to see it: "
                "nothing is sent before they agree.",
            ),
            Field(
                "telemetry_sections",
                "What people are asked for",
                "telemetry.sections",
                "What you untick is erased at once, for every console.",
            ),
            Field(
                "telemetry_days",
                "Days without news before a console's telemetry is erased",
                "telemetry.days",
                "",
                30,
                366,
            ),
            Field(
                "telemetry_messages",
                "Write to chosen consoles",
                "telemetry.messages",
                "The telemetry helps you choose who gets a message. Only the people who agreed to this "
                "too are included, and every such message says so.",
            ),
            Field(
                "telemetry_history",
                "History of the consoles",
                "telemetry.history",
                "People may also have the history of their console kept: what changed, by day, "
                "and the time played by week.",
            ),
            Field(
                "telemetry_history_days",
                "How long a history is kept",
                "telemetry.history_days",
                "Made shorter, what is older is erased at once. Made longer, each person keeps the old "
                "duration until they agree to the new one. Kept forever, a history stays until its owner "
                "stops it, even without news of the console.",
                *HISTORY_DAYS,
            ),
        ),
    ),
    Topic(
        "asks",
        "What this server asks for",
        "health",
        "What the apps offer already chosen, and what a console must share to use this server",
        (
            Field(
                "telemetry_asks",
                "What each choice is",
                "telemetry.required",
                "Refused: the app does not ask, and the bridge keeps nothing of it, even if an app sends it. Optional: "
                "the app asks, and the line starts at No. Proposed: the line starts at Yes, and says that "
                "this server proposes it. Required: a console whose user refuses it does not pair, and one that "
                "stops it later is held until its user agrees again.",
            ),
            Field(
                "telemetry_held_from",
                "The consoles already paired keep their access until",
                "telemetry.held_from",
                "Their apps ask for what is newly required and say this day. Past it, at midnight UTC, a console "
                "that has not agreed is held. Without a day, it is held at once.",
            ),
            Field(
                "app_backup_parts",
                "What an app's backup says it holds",
                "app_backups.parts",
                "The kinds of data in it, such as settings or parental controls, and the app's version: never a name, "
                "a count or a size. Refused: the app does not ask, and the bridge keeps none. Optional: the box starts "
                "unticked. Proposed: it starts ticked, and says that this server proposes it. Required: who refuses "
                "makes no new backup here, and the rest still works.",
            ),
        ),
    ),
    Topic(
        "rankings",
        "Rankings",
        "ranking",
        "The popular games of this server, shown in the apps",
        (
            Field(
                "telemetry_rankings",
                "Rankings",
                "telemetry.rankings",
                "The apps may show every account which games are popular on this server, counted from the "
                "people who agreed to it.",
            ),
            Field("telemetry_rankings_kinds", "Lists to show", "telemetry.rankings_kinds"),
            Field(
                "telemetry_rankings_accounts",
                "How many accounts a game needs to be in a list",
                "telemetry.rankings_accounts",
                "The apps tell each person this number before they agree. If you lower it, everybody is asked "
                "again, and whoever has not answered is not counted. If you raise it, nobody is asked and the "
                "lists are counted again at once.",
                *RANKING_ACCOUNTS,
            ),
        ),
    ),
    Topic(
        "backup",
        "Backup",
        "archive",
        "One now, or by itself every day or week",
        (
            Field("enabled", "Back up on a schedule", "backup.enabled"),
            Field("every", "How often", "backup.every"),
            Field("hour", "Hour (0 to 23)", "backup.hour", "By the clock of this machine.", 0, 23),
            Field("keep", "Archives to keep", "backup.keep", "The oldest ones are deleted.", 1, 365),
            Field("directory", "Folder (empty: backups next to the settings)", "backup.directory"),
            Field("apps_too", "Copy the apps' backups too", "backup.app_backups"),
        ),
    ),
    Topic(
        "transfer",
        "Export and import",
        "transfer",
        "The settings as one file, to keep or for another bridge",
    ),
)


@dataclass(frozen=True, slots=True)
class Subject:
    """A few pages about one thing: a line of the first page and of the menu at the side, its pages as tabs."""

    label: str
    icon: str
    topics: tuple[Topic, ...]

    @property
    def href(self) -> str:
        return self.topics[0].href

    def strip(self, key: str, t: Callable[..., str]) -> list[tuple[str, str, bool, str]]:
        """The tabs as _parts.html draws them."""
        return [(t(x.label), x.href, x.key == key, "") for x in self.topics]


def _subject(label: str, icon: str, *keys: str) -> Subject:
    found = {topic.key: topic for topic in _ALL}
    return Subject(label, icon, tuple(found[key] for key in keys))


SUBJECTS: tuple[Subject, ...] = (
    _subject("General", "settings", "general", "about"),
    _subject("Services", "plug", "services"),
    _subject("Games", "library", "atlas", "inbox", "cache"),
    _subject("Speed and network", "gauge", "speed", "limits", "queue", "networks", "offline"),
    _subject("Connections", "plug", "connections", "integrations", "api", "webhooks", "feeds", "sites", "recipes"),
    _subject("Alerts and e-mail", "bell", "notifications", "mail"),
    _subject("Access and security", "key", "access", "two-factor", "roles", "sessions"),
    _subject("What people can do", "messages", "messages", "requests", "pickups", "saves"),
    _subject("What the consoles share", "statistics", "telemetry", "asks", "rankings", "app-backups"),
    _subject("Backup and transfer", "archive", "backup", "transfer"),
)

TOPICS: dict[str, Topic] = {topic.key: topic for subject in SUBJECTS for topic in subject.topics}
#: What only counts with a shop or a slow folder among the sources, and what only counts with the telemetry.
_FAR = frozenset({"cache", "remote_rate", "limit_shops"})
_COUNTED = frozenset(field.name for topic in ("rankings", "asks") for field in TOPICS[topic].fields) - {
    "app_backup_parts"  # of the apps' backups, whatever the telemetry does
}


def needless(config: Config, *, far: bool) -> frozenset[str]:
    """The pages and the fields that would change nothing as this bridge is set: they are not offered. Their addresses
    still answer, and what the file holds of them stays."""
    return (frozenset() if far else _FAR) | (frozenset() if config.telemetry.enabled else _COUNTED)


#: The topics that are pages of settings.py's own, under /admin/config.
PAGES = tuple(topic.key for topic in TOPICS.values() if not topic.path)
FIELDS: dict[str, Field] = {field.name: field for topic in TOPICS.values() for field in topic.fields}
_BY_KEY = {field.key: (topic, field) for topic in TOPICS.values() for field in topic.fields}
#: Changed from the statistics, not from a page of the settings: only its name is needed, for what changed.
_WITHOUT = Field("", "Games removed from the rankings", "telemetry.rankings_without")
_BY_KEY[_WITHOUT.key] = (Topic("", _WITHOUT.label, "", ""), _WITHOUT)
#: Set by the same control as what is required: only its name is needed too.
_PROPOSED = Field("", "Proposed", "telemetry.proposed")
_BY_KEY[_PROPOSED.key] = (TOPICS["asks"], _PROPOSED)
#: Set by the same control as the level of the game saves.
_SAVES_ON = Field("", "Game saves taken", "saves.enabled")
_BY_KEY[_SAVES_ON.key] = (TOPICS["services"], _SAVES_ON)
_PLAY_TIME_ON = Field("", "Shared play time on", "play_time.enabled")
_BY_KEY[_PLAY_TIME_ON.key] = (TOPICS["services"], _PLAY_TIME_ON)


# -- what the forms change ------------------------------------------------------------------------------------


def number(f: Mapping[str, str], name: str, now: int) -> int:
    """The number a field holds; `now` for a form that does not have the field."""
    if name not in f:
        return now
    field, said = FIELDS[name], f[name].strip()
    if not re.fullmatch(r"[0-9]{1,9}", said) or not field.least <= int(said) <= field.most:
        raise Refused(name, NUMBER, least=int(field.least), most=int(field.most))
    return int(said)


def _address(f: Mapping[str, str], name: str) -> str | None:
    try:
        return parse_address(f.get(name, "").strip(), name)
    except ConfigError as error:
        raise Refused(name, ADDRESS) from error


#: What the page Services offers of each service that has levels: `off` turns it off, the others are its level.
SERVICE_CHOICES = ("off", *SERVICE_LEVELS)


def service_said(on: bool, level: str) -> str:
    return level if on else "off"


def services_said(config: Config) -> dict[str, str]:
    """What the page Services shows as chosen for each service that has levels."""
    # Its own switch, not `registry.on`: what waits for a parent that is off is kept as it is when the page is saved
    said = {}
    for name, level in registry.levels(config).items():
        switched = registry.BY_KEY[name].switched
        said[name] = service_said(switched is None or switched(config), level)
    return said


def _kept(key: str) -> Callable[[Config, bool], None]:
    """How to write a switch of `[services]`."""

    def write(config: Config, on: bool) -> None:
        config.switch(key, on)

    return write


#: The plain switches the page Services changes itself, by the key of their service: how to write one.
_SWITCHES: dict[str, Callable[[Config, bool], None]] = {
    "requests": lambda c, on: setattr(c, "requests", replace(c.requests, enabled=on)),
    "pickups": lambda c, on: setattr(c, "pickups", replace(c.pickups, enabled=on)),
    "cache": lambda c, on: setattr(c, "cache", replace(c.cache, enabled=on)),
    "messages": lambda c, on: setattr(c, "messages", replace(c.messages, enabled=on)),
    "feeds": lambda c, on: setattr(c, "feeds", replace(c.feeds, enabled=on)),
    "telemetry": lambda c, on: setattr(c, "telemetry", replace(c.telemetry, enabled=on)),
    "history": lambda c, on: setattr(c, "telemetry", replace(c.telemetry, history=on)),
    "rankings": lambda c, on: setattr(c, "telemetry", replace(c.telemetry, rankings=on)),
    "metrics": lambda c, on: setattr(c, "metrics", on),
    **{key: _kept(key) for key in SWITCHED},
}

#: What turning off each of these stops, said before it is saved. None of them erases anything.
STOPS = {
    "games": (
        "Consoles are no longer offered any game, and no source is read. Game requests, games sent to consoles, "
        "wishes, cheats, arrivals, linked bridges and mirrors stop with it. Your game files are not touched, and "
        "your choices are kept."
    ),
    "wishes": (
        "Wish lists, upcoming games and follows leave the pages, and their notices stop. Consoles stop syncing "
        "wishes and the list of installed games. Nothing is erased."
    ),
    "cheats": "Consoles are no longer given cheat codes, and none is read from AeroFoil any more. Nothing is erased.",
    "homebrew": (
        "Consoles are no longer offered any homebrew, and no list or repository is read. Your choices are kept."
    ),
    "homebrew-lists": "The homebrew of the lists leaves the consoles, and no list is read. Your choices are kept.",
    "github": "The apps taken from GitHub leave the consoles, and no repository is read. Your settings are kept.",
    "household": (
        "Family pages leave the accounts. Age limits and pauses already set stay: only you can lift a pause then. "
        "The play time the consoles share is erased."
    ),
    "family": (
        "Family pages leave the accounts. Age limits and pauses already set stay: only you can lift a pause then."
    ),
    "downloads": (
        "Games are no longer kept here (those kept are deleted, the shops still have them), no console waits its turn, "
        "no console is sent to a mirror or given a new pass, and this bridge stops serving as a mirror. Passes already "
        "given hold until they end. Your choices are kept."
    ),
    "mirrors": (
        "No console is sent to a mirror any more, and this bridge stops serving as one. Your mirrors and the copies "
        "held are kept, and passes already given hold until they end."
    ),
    "between": (
        "Linked bridges, companion consoles and standby stop: no games go or come, what is revoked here is no longer "
        "revoked on your other bridge, and no copy is left or taken. Nothing is erased."
    ),
    "bridges": (
        "The other bridges no longer get your games, and theirs leave your library. The links and your choices are "
        "kept."
    ),
    "companions": (
        "Your other bridge is no longer told of your accounts: what you revoke here is no longer revoked there, and "
        "the other way round. Consoles that already know it keep using it. Nothing is erased."
    ),
    "standby": (
        "No copy is left elsewhere or taken here any more, and the bridges that run here in the place of another stop. "
        "The copies already kept stay."
    ),
}

#: Turning rankings off from the page Services: they are counted, so nothing a person gave is lost.
RANKINGS_GO = "The rankings go at once. They are counted again once turned back on."


@dataclass(frozen=True, slots=True)
class ServiceRow:
    """A line of the page Services."""

    service: registry.Service
    kind: str  # `level`, `switch`, or `state`: only said here, and set elsewhere when it has a page
    on: bool  # as it works now, its parent and what it needs counted
    own: bool  # its own switch
    loses: str = ""  # what turning it off erases at once
    needs: str = ""  # the label of what it waits for, while that is off
    copies: int = 0  # the files held for another bridge that turning it off deletes too
    last_of: str = ""  # the other service Downloads needs: both off, Downloads goes too
    kept: int = 0  # the games kept here that go with Downloads then


@dataclass(frozen=True, slots=True)
class ServiceCard:
    service: registry.Service
    rows: tuple[ServiceRow, ...]
    head: ServiceRow | None = None  # its own switch, for a service that has one

    @property
    def on(self) -> int:
        return sum(row.on for row in self.rows)


def service_cards(config: Config, *, far: bool, histories: int, copies: int = 0, kept: int = 0) -> list[ServiceCard]:
    """The services with their parts, as the page Services draws them. `far`: a source is a shop or a slow folder;
    `histories`: how many histories of consoles are kept; `copies`: the files held for another bridge; `kept`: the
    games kept here, those copies apart."""

    def row(one: registry.Service) -> ServiceRow:
        own = one.switched is None or one.switched(config)
        waits = next((key for key in one.needs if not registry.on(config, key)), "")
        if one.parent and registry.BY_KEY[one.parent].switched and not registry.on(config, one.parent):
            waits = one.parent
        kind = "level" if one.level is not None else "switch" if one.plain else "state"
        if one.key == "cache" and not far:
            kind = "state"
        loses = {
            "cache": CACHE_GOES,
            "messages": VIEWS if config.messages.views else "",
            "telemetry": HISTORIES if histories and config.telemetry.history else "",
            "history": HISTORIES if histories else "",
            "rankings": RANKINGS_GO,
            **STOPS,
        }.get(one.key, "")
        needs = registry.BY_KEY[waits].label if waits else ""
        gone = copies if one.key in ("cache", "downloads") else 0
        # Downloads needs one of Games and Homebrew: turning off the last of them turns it off, and empties it
        other = {"games": "homebrew", "homebrew": "games"}.get(one.key, "")
        if not registry.on(config, "downloads"):
            other = ""
        shown = registry.on(config, one.key)
        return ServiceRow(one, kind, shown, own, loses, needs, gone, other, kept)

    return [
        ServiceCard(
            top,
            tuple(row(one) for one in registry.SERVICES if one.parent == top.key),
            row(top) if top.plain else None,
        )
        for top in registry.SERVICES
        if not top.parent
    ]


def _services(config: Config, f: Mapping[str, str]) -> None:
    # A switch that was not drawn, or was greyed out, keeps what it holds: `has_<key>` says it was there
    for key, write in _SWITCHES.items():
        if f"has_{key}" in f:
            write(config, f"on_{key}" in f)
    said = {name: f.get(f"service_{name}", now) for name, now in services_said(config).items()}
    for name, choice in said.items():
        if choice not in SERVICE_CHOICES:
            raise Refused(f"service_{name}", "Choose one of the four.")
    on = {name: choice != "off" for name, choice in said.items()}
    level = {name: choice if on[name] else "optional" for name, choice in said.items()}
    config.app_backups = replace(config.app_backups, enabled=on["app_backups"], level=level["app_backups"])
    config.saves = replace(config.saves, enabled=on["saves"], level=level["saves"])
    if level["play_time"] not in PLAY_TIME_LEVELS:
        raise Refused("service_play_time", "Choose one of the four.")
    config.play_time = replace(config.play_time, enabled=on["play_time"], level=level["play_time"])


def _general(config: Config, f: Mapping[str, str]) -> None:
    config.name = f.get("name", "").strip()
    if not config.name:
        raise Refused("name", "Write a name.")
    try:
        config.motd = parse_motd(f.get("motd"))
    except ConfigError as error:
        raise Refused(
            "motd", "Write a plain text of {most} characters at most.", most=int(FIELDS["motd"].most)
        ) from error
    config.announce, config.update_check, config.developer = "announce" in f, "update_check" in f, "developer" in f


def _about(config: Config, f: Mapping[str, str]) -> None:
    """What the server says of itself, but its logo, which is a file (see the page's own route)."""
    for name in ("website", "account_url"):
        if (said := f.get(name, "").strip()) and not said.startswith("https://"):
            raise Refused(name, SECURE)
    icon = config.about.icon
    config.about = parse_about(
        {**config.about.extra, **{k: f.get(k, "") for k in ("provider", "text", "website", "account_url")}}
    )
    config.about.icon = icon


def _speed(config: Config, f: Mapping[str, str]) -> None:
    config.hash_threads = number(f, "hash_threads", config.hash_threads)
    config.compress_threads = number(f, "compress_threads", config.compress_threads)
    config.low_disk_mb = number(f, "low_disk_mb", config.low_disk_mb)
    config.line_mbps = number(f, "line_mbps", config.line_mbps)
    if "remote_rate" in f:
        said, most = f["remote_rate"].strip().replace(",", "."), FIELDS["remote_rate"].most
        if not re.fullmatch(r"[0-9]{1,6}(\.[0-9]{1,6})?", said) or float(said) > most:
            raise Refused("remote_rate", "Write a number from {least} to {most}.", least=0, most=int(most))
        config.remote_rate = float(said)


def _networks(config: Config, f: Mapping[str, str]) -> None:
    """A line of the form is a range (`range-<n>`) and its name (`name-<n>`): without a name, it is left out."""
    if "range-0" not in f:
        return
    names: dict[str, str] = {}
    for key in (key for key in f if re.fullmatch(r"range-[0-9]{1,4}", key)):
        said, name = f[key].strip(), " ".join(f.get("name-" + key[6:], "").split())
        if not name:
            continue
        if len(name) > NETWORK_NAME or not name.isprintable():
            raise Refused("networks", "Write a name of {most} characters at most.", most=NETWORK_NAME)
        try:
            wide = network_range(said)
        except ValueError as error:
            raise Refused(
                "networks", "{name}: write addresses such as 192.168.20.0/24, or the address of a console.", name=name
            ) from error
        if names.setdefault(wide, name) != name:
            raise Refused("networks", "{range} has two names: keep one.", range=wide)
    if len(names) > NETWORK_RANGES:
        raise Refused("networks", "{most} networks can have a name at most.", most=NETWORK_RANGES)
    config.limits.places = renamed(config.limits.places, config.networks, names)
    config.networks = names


def _limits(config: Config, f: Mapping[str, str]) -> None:
    """The stretches of the day are lines of the form (`start-<n>`, `end-<n>`, `hours-<n>`), and so are the places
    (`place-<n>`, `places-<n>`): one without a speed is left out."""
    now = config.limits
    plan = LimitsPlan(hours=now.hours, places=now.places, extra=now.extra)
    for key in LIMITS:
        setattr(plan, key, number(f, "limit_" + key.removesuffix("_mbps"), getattr(now, key)))

    def speeds(table: str) -> list[tuple[str, int]]:
        """The lines that have a speed: their number, and it."""
        field, found = FIELDS["limit_" + table], []
        for key in f:
            if re.fullmatch(table + r"-[0-9]{1,3}", key) and (said := f[key].strip()) not in ("", "0"):
                if not re.fullmatch(r"[0-9]{1,9}", said) or not field.least <= int(said) <= field.most:
                    raise Refused(field.name, NUMBER, least=int(field.least), most=int(field.most))
                found.append((key.rpartition("-")[2], int(said)))
        return found

    if "hours-0" in f:
        plan.hours = []
        for n, mbps in speeds("hours"):
            start, end = f.get("start-" + n, "").strip(), f.get("end-" + n, "").strip()
            if not (HOUR.fullmatch(start) and HOUR.fullmatch(end)) or start == end:
                raise Refused("limit_hours", "Write when it starts and when it ends: two different times.")
            plan.hours.append({"start": start, "end": end, "mbps": mbps})
        if len(plan.hours) > LIMIT_HOURS:
            raise Refused("limit_hours", "{most} lines at most.", most=LIMIT_HOURS)
    if "places-0" in f:
        # Those of a network that lost its name are not on the page: they go
        plan.places = {f["place-" + n]: mbps for n, mbps in speeds("places") if "place-" + n in f}
    config.limits = plan


def _atlas(config: Config, f: Mapping[str, str]) -> None:
    config.atlas, config.atlas_images = "atlas" in f, "atlas_images" in f
    config.atlas_images_mib = number(f, "atlas_images_mib", config.atlas_images_mib)
    config.nlib = "nlib" in f
    config.nlib_mib = number(f, "nlib_mib", config.nlib_mib)


def _notifications(config: Config, f: Mapping[str, str]) -> None:
    config.notify = _address(f, "notify")


def _mail(config: Config, f: Mapping[str, str]) -> None:
    now = config.mail
    raw = {
        **now.extra,
        "enabled": "mail_enabled" in f,
        "way": f.get("mail_way", now.way),
        "security": f.get("mail_security", now.security),
        "port": number(f, "mail_port", now.port),
        "chosen_a_day": number(f, "mail_chosen_a_day", now.chosen_a_day),
    }
    for key, wrong in (
        ("sender", MAILBOX),
        ("reply_to", MAILBOX),
        ("site", SECURE),
        ("host", "Write the name or the address of the server."),
        ("user", ""),
        ("name", ""),
    ):
        raw[key] = f.get(f"mail_{key}", "").strip()
        try:
            parse_mail({key: raw[key]})
        except ConfigError as error:
            raise Refused(f"mail_{key}", wrong or "This text is too long, or holds what cannot be shown.") from error
    if raw["enabled"]:
        for key in ("sender", "site", *(("host",) if raw["way"] == "smtp" else ())):
            if not raw[key]:
                raise Refused(f"mail_{key}", "Fill this in to turn the e-mails on.")
    if raw["user"] and raw["security"] == "none":
        raise Refused("mail_security", "Choose an encryption: the password would travel in clear.")
    config.mail = parse_mail(raw)


def _integrations(config: Config, f: Mapping[str, str]) -> None:
    config.metrics = "metrics" in f
    host = f.get("host", "").strip()
    old = config.mqtt
    if not host:
        if old is None and any(f.get(name, "").strip() for name in ("user", "password_env")):
            raise Refused("host", "Write the address of the broker too.")
        config.mqtt = None  # no host: nothing is published
        return
    port = number(f, "port", old.port if old else 1883)
    user, env = f.get("user", "").strip(), f.get("password_env", "").strip()
    if env and not ENV_NAME.match(env):
        raise Refused("password_env", VARIABLE)
    if bool(user) != bool(env):
        if user:
            raise Refused("password_env", "Name the variable that holds the password of this user, or empty the user.")
        raise Refused("user", "Write the user this password is for, or empty the variable.")
    raw = {
        **(old.extra if old else {}),
        "host": host,
        "port": port,
        "prefix": f.get("prefix", "").strip() or "lantern-bridge",
        "tls": "tls" in f,
        **({"user": user, "password_env": env} if user else {}),
    }
    try:
        config.mqtt = parse_mqtt(raw)
    except ConfigError as error:  # what is left to refuse
        raise Refused("prefix", "Write a topic without + or #, and without a / at either end.") from error


def _api(config: Config, f: Mapping[str, str]) -> None:
    config.api = parse_api(
        {
            **config.api.extra,
            "enabled": "api" in f,
            "lan_only": "api_lan_only" in f,
            "member_rights": [right for right in MEMBER_RIGHTS if f"api_member.{right}" in f],
        }
    )


def _feeds(config: Config, f: Mapping[str, str]) -> None:
    config.feeds = parse_feeds({**config.feeds.table(), "enabled": "feeds" in f})


def _access(config: Config, f: Mapping[str, str]) -> None:
    config.public, config.admin_lan_only = "public" in f, "admin_lan_only" in f
    config.plain_http = "plain_http" in f
    config.account_pages = parse_account_pages(
        {
            **config.account_pages.extra,
            "enabled": "account_pages" in f,
            "activity_days": number(f, "activity_days", config.account_pages.activity_days),
        }
    )
    if f.get("status_page") in STATUS_READERS:
        config.status_page = f["status_page"]
    if not config.account_pages.enabled and config.status_page == "accounts":
        config.status_page = "admins"  # nobody can sign in to an account any more: never open to more people by itself


def _two_factor(config: Config, f: Mapping[str, str]) -> None:
    now = config.two_factor
    required = f.get("second_for", now.required)
    if required not in SECOND_FOR:
        required = now.required
    days = number(f, "second_days", now.days)
    table = {**now.table(), "required": required, "days": days}
    if required == "nobody":
        table.pop("starts", None)
    elif (required, days) != (now.required, now.days):  # the same form again does not push the day back
        table["starts"] = (date.today() + timedelta(days=days)).isoformat()
    config.two_factor = parse_two_factor(table)


def _messages(config: Config, f: Mapping[str, str]) -> None:
    config.messages = parse_messages(
        {
            **config.messages.table(),
            "enabled": "messages" in f,
            "rich": "messages_rich" in f,
            "views": "messages_views" in f,
            "days": number(f, "message_days", config.messages.days),
        }
    )


def _queue(config: Config, f: Mapping[str, str]) -> None:
    now = config.queue
    said = {key: number(f, f"queue_{key}", getattr(now, key)) for key in QUEUE_BOUNDS}
    mode = f.get("queue_mode", now.mode)
    config.queue = QueuePlan(
        mode=mode if mode in QUEUE_MODES else now.mode, tell_place="queue_tell_place" in f, extra=now.extra, **said
    )


def _requests(config: Config, f: Mapping[str, str]) -> None:
    config.requests = parse_requests({**config.requests.table(), "enabled": "requests" in f})


def _pickups(config: Config, f: Mapping[str, str]) -> None:
    config.pickups = parse_pickups({**config.pickups.table(), "enabled": "pickups" in f})


def _saves(config: Config, f: Mapping[str, str]) -> None:
    limits = {k: number(f, f"save_{k}", getattr(config.saves, k)) for k in GAME_SAVE_LIMITS}
    if limits["account_mib"] < limits["size_mib"]:
        raise Refused(
            "save_account_mib", "Write {least} at least: the largest save has to fit.", least=limits["size_mib"]
        )
    config.saves = parse_saves({**config.saves.table(), **limits})


def _offline(config: Config, f: Mapping[str, str]) -> None:
    config.offline = parse_offline(
        {**config.offline.table(), "days": number(f, "pass_days", config.offline.days), "peers": "pass_peers" in f}
    )


def _sites(config: Config, f: Mapping[str, str]) -> None:
    now, on = config.sites, "sites" in f
    lines = [line.strip() for line in f.get("site_origins", "\n".join(now.origins)).splitlines()]
    # as a browser writes it, whatever way it was typed; http is only this very machine, for a test
    found = [line if site_origin_ok(line) else server_address(line) for line in lines if line]
    origins = [origin for origin in found if origin is not None]
    if len(origins) < len(found) or (on and not origins):
        raise Refused("site_origins", "Write the address of a site on each line, such as https://games.example.org.")
    if len(origins) > SITES_MOST:
        raise Refused("site_origins", "{most} sites at most.", most=SITES_MOST)
    # what nobody chose stays so when the form gives it back
    enabled = now.enabled if on == config.shares_lists else on
    config.sites = parse_sites({**now.table(), "origins": origins, **({} if enabled is None else {"enabled": enabled})})


def _app_backups(config: Config, f: Mapping[str, str]) -> None:
    limits = {k: number(f, f"app_backup_{k}", getattr(config.app_backups, k)) for k in APP_BACKUP_LIMITS}
    if limits["size_mib"] > limits["device_mib"]:
        raise Refused(
            "app_backup_device_mib", "Write {least} at least: the largest backup has to fit.", least=limits["size_mib"]
        )
    if limits["device_mib"] > limits["account_mib"]:
        raise Refused(
            "app_backup_account_mib", "Write {least} at least: the space of one console.", least=limits["device_mib"]
        )
    config.app_backups = parse_app_backups({**config.app_backups.table(), "enabled": "app_backups" in f, **limits})


def _telemetry(config: Config, f: Mapping[str, str]) -> None:
    now, on = config.telemetry, "telemetry" in f
    sections = [s for s in TELEMETRY_SECTIONS if f"telemetry_{s}" in f]
    if on and not sections:
        raise Refused("telemetry_sections", "Choose at least one of them, or turn the telemetry off.")
    days = f.get("telemetry_history_days", "")
    config.telemetry = parse_telemetry(
        {
            **now.table(),
            "enabled": on,
            "sections": sections or list(now.sections),
            "days": number(f, "telemetry_days", now.days),
            "messages": "telemetry_messages" in f,
            "history": "telemetry_history" in f,
            "history_days": int(days) if re.fullmatch(r"[0-9]{1,4}", days) else now.history_days,
        }
    )


#: The four things a choice of telemetry may be, as the form says them.
ASKS = ("refused", "optional", "proposed", "required")
#: What each choice is, in a few words, beside its name.
ASK_HINTS = {
    "system": "Model, system version and custom firmware",
    "apps": "The games installed, and their versions",
    "homebrew": "The homebrew installed",
    "play": "The time played, by game and by week",
    "transfers": "How fast it downloads from here",
    "view": "You read the page of each console, with its account",
    "statistics": "It is counted in the statistics",
    "messages": "It may be chosen for a message by what it shares",
    "rankings": "Its games count in the lists every account sees",
    "downloads": "What it downloaded here is read with the rest",
    "history": "What changed is kept day by day",
}


@dataclass(frozen=True, slots=True)
class Ask:
    choice: str
    label: str
    hint: str
    now: str  # of ASKS
    main: bool  # one of the uses a document needs


def ask_rows(config: Config, typed: Mapping[str, str] | None = None) -> tuple[list[Ask], list[Ask]]:
    """The lines of the page: the sections, then the uses; `typed`, what a refused form held."""

    def row(choice: str) -> Ask:
        now = said_now(config, choice)
        if typed is not None:
            now = typed.get(f"ask_{choice}", now)
        label = shared.SECTION_NAMES.get(choice) or shared.USE_NAMES[choice]
        return Ask(choice, label, ASK_HINTS[choice], now if now in ASKS else "optional", choice in TELEMETRY_MAIN_USES)

    lines = ask_choices(config)
    sections = [row(c) for c in lines if c in TELEMETRY_SECTIONS]
    return sections, [row(c) for c in lines if c not in TELEMETRY_SECTIONS]


def ask_choices(config: Config) -> tuple[str, ...]:
    """What has a line on the page: what this server offers, or could if it were not refused."""
    plan = config.telemetry
    days = config.account_pages.activity_days if config.account_pages.enabled else 0
    everything = replace(plan, sections=TELEMETRY_SECTIONS, rankings=True, refused=())
    cannot = set()
    if not config.messages.enabled:
        cannot.add("messages")
    if days <= 0:
        cannot.add("downloads")
    if not rankings.given(everything, days):
        cannot.add("rankings")
    return tuple(c for c in TELEMETRY_CHOICES if c not in cannot)


def said_now(config: Config, choice: str) -> str:
    if config.telemetry.enabled and choice not in asking(config):
        return "refused"
    required, proposed = asked(config)
    return "required" if choice in required else "proposed" if choice in proposed else "optional"


def newly_refused(before: Config, f: Mapping[str, str]) -> list[str]:
    """What a form of this page stops asking for: what the consoles sent of it goes."""
    return [c for c in asking(before) if f.get(f"ask_{c}") == "refused"]


def ask_gone(config: Config) -> list[str]:
    """What the file requires or proposes that is no longer asked for, because the server stopped offering it."""
    required, proposed = asked(config)
    plan = config.telemetry
    return [c for c in (*plan.required, *plan.proposed) if c not in required and c not in proposed]


def asking(config: Config) -> tuple[str, ...]:
    """The sections and the uses this server offers, which its owner may propose or require: none with the telemetry
    off."""
    plan = config.telemetry
    days = config.account_pages.activity_days if config.account_pages.enabled else 0
    uses = shared.offered(plan, messages=config.messages.enabled, activity_days=days)
    return (*plan.sections, *uses) if plan.enabled else ()


def asked(config: Config) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """What is required and proposed now, as the apps are told (`telemetry.asked`)."""
    offered = asking(config)
    return shared.asked(config.telemetry, [c for c in offered if c not in config.telemetry.sections])


def _asks(config: Config, f: Mapping[str, str]) -> None:
    parts = f.get("ask_app_backups", config.app_backups.parts)
    if parts not in ASKS:
        raise Refused("app_backup_parts", "Choose one of the four.")
    config.app_backups = replace(config.app_backups, parts=parts)
    if not config.telemetry.enabled:  # every line of the telemetry is greyed out
        return
    offered = asking(config)
    said = {c: f.get(f"ask_{c}", said_now(config, c) if c not in offered else "optional") for c in ask_choices(config)}
    if not set(said.values()) <= set(ASKS):
        raise Refused("telemetry_asks", "Choose one of the four for each line.")
    _refusals(config, said, offered)
    required = [choice for choice, what in said.items() if what == "required"]
    if required and not set(required) & set(TELEMETRY_MAIN_USES):
        raise Refused(
            "telemetry_asks",
            "Also require one of these: See each console, Statistics, Write to chosen consoles or Rankings. A console "
            "shares nothing unless its user agrees to one of them.",
        )
    day = f.get("telemetry_held_from", "").strip()
    try:
        until = date.fromisoformat(day) if day and required else None
    except ValueError:
        raise Refused("telemetry_held_from", "Write a day, such as 2027-03-01.") from None
    kept = {k: v for k, v in config.telemetry.table().items() if k not in ("required", "proposed", "held_from")}
    config.telemetry = parse_telemetry(
        {
            **kept,
            "required": required,
            "proposed": [choice for choice, what in said.items() if what == "proposed"],
            "held_from": f"{until.isoformat()}T00:00:00Z" if until is not None else None,
        }
    )


def _refusals(config: Config, said: Mapping[str, str], offered: Sequence[str]) -> None:
    """Turns the lines refused, or taken back, into the settings that hold them. A line that stays as it was leaves its
    setting alone."""
    plan = config.telemetry
    turned = {c: what != "refused" for c, what in said.items() if (what != "refused") != (c in offered)}
    if not turned:
        return
    sections = [s for s in TELEMETRY_SECTIONS if turned.get(s, s in plan.sections)]
    if not sections:
        raise Refused(
            "telemetry_asks", "Keep at least one of what a console says, or turn the telemetry off on its page."
        )
    refused = [u for u in TELEMETRY_REFUSABLE if not turned.get(u, u not in plan.refused)]
    switches = {name: turned.get(name, getattr(plan, name)) for name in ("messages", "history", "rankings")}
    table = {k: v for k, v in plan.table().items() if k != "refused"}
    config.telemetry = parse_telemetry({**table, **switches, "sections": sections, "refused": refused})
    offered = asking(config)
    if not offered or not set(offered) & set(TELEMETRY_MAIN_USES):
        raise Refused(
            "telemetry_asks",
            "Keep one of these: See each console, Statistics, Write to chosen consoles or Rankings. Or turn the "
            "telemetry off on its page.",
        )
    if said.get("rankings", "refused") != "refused" and "rankings" not in offered:
        raise Refused("telemetry_asks", "Rankings read Games or Play time: keep one of them.")


#: The numbers of accounts offered for the rankings: for whom, what it lets others guess, and `wait` for a risky one.
LEVELS = (
    (
        1,
        "Household",
        "Anyone can guess who plays what: one person is enough for a game to appear. Only for people who know each "
        "other.",
        "wait",
    ),
    (3, "Friends", "One can sometimes guess who plays, above all in a small group.", "wait"),
    (5, "Group", "It is hard to guess who plays.", ""),
    (10, "Public", "The safest of these: advised when the users do not know each other.", ""),
)


def _rankings(config: Config, f: Mapping[str, str]) -> None:
    now, on = config.telemetry, "telemetry_rankings" in f
    kinds = [k for k in RANKINGS if f"telemetry_ranking_{k}" in f]
    if on and not kinds:
        raise Refused("telemetry_rankings_kinds", "Choose at least one ranking, or turn them off.")
    name = "telemetry_rankings_accounts"
    said = f.get(name, str(now.rankings_accounts))  # one of those offered, or `other` and the one typed
    said = f.get("telemetry_rankings_other", "") if said == "other" else said
    config.telemetry = parse_telemetry(
        {
            **now.table(),
            "rankings": on,
            "rankings_kinds": kinds or list(now.rankings_kinds),
            "rankings_accounts": number({name: said}, name, now.rankings_accounts),
        }
    )


def _cache(config: Config, f: Mapping[str, str]) -> None:
    now, where = config.cache, f.get("cache_directory", config.cache.directory or "").strip()
    if where and ("\0" in where or not Path(where).is_absolute()):
        raise Refused("cache_directory", "Write the whole path of a folder, such as /data/games.")
    hours = number(f, "cache_ahead_from", now.ahead_from), number(f, "cache_ahead_to", now.ahead_to)
    room = number(f, "cache_gib", now.gib)
    config.cache = CachePlan("cache" in f, room, where or None, now.extra, "cache_ahead" in f, *hours)


#: The ways of naming offered on the page of the arrival folder.
NAMINGS = (
    ("A folder for each game", INBOX_TEMPLATE),
    ("All in one folder", "{name} [{app_id}][v{version}].{ext}"),
    ("As RomM expects", "roms/switch/{name}/{name} [{app_id}][v{version}].{ext}"),
)


def _inbox(config: Config, f: Mapping[str, str]) -> None:
    now = config.inbox
    if "inbox" not in f:
        config.inbox = None
        return
    path, to = f.get("inbox_path", "").strip(), f.get("inbox_to", "")
    if not path or "\0" in path or not Path(path).is_absolute():
        raise Refused("inbox_path", "Write the whole path of a folder, such as /data/games.")
    if not any(isinstance(s, FolderSource) and s.id == to and s.writable for s in config.sources):
        raise Refused("inbox_to", "Choose a folder of the library that is open to changes.")
    table: dict[str, Any] = {
        **(now.extra if now is not None else {}),
        "path": path,
        "to": to,
        "wait": number(f, "inbox_wait", now.wait if now is not None else 120),
        "mode": f.get("inbox_mode", "auto"),
    }
    try:
        parse_inbox(table, config.sources)
    except ConfigError as error:
        raise Refused(
            "inbox_path", "The arrival folder and the folders of the library must not contain one another."
        ) from error
    try:
        config.inbox = parse_inbox({**table, "template": f.get("inbox_template", "").strip()}, config.sources)
    except ConfigError as error:
        raise Refused(
            "inbox_template",
            "The file name must keep the id of the game, its version and its extension, as in the examples.",
        ) from error


def _backup(config: Config, f: Mapping[str, str]) -> None:
    now = config.backup
    config.backup = parse_backup(
        BackupPlan(
            enabled="enabled" in f,
            every=f.get("every", now.every),
            hour=number(f, "hour", now.hour),
            keep=number(f, "keep", now.keep),
            directory=f.get("directory", "").strip() or None,
            extra=now.extra,
            key=now.key,  # a gesture of its own changes it
            app_backups="apps_too" in f if now.key is not None else now.app_backups,
            offsite=now.offsite,  # a form of its own changes it
        ).table()
    )


#: What the form of each page does to the settings. A form has every field of its page: a box it does not hold is off.
EDITS: dict[str, Callable[[Config, Mapping[str, str]], None]] = {
    "services": _services,
    "general": _general,
    "about": _about,
    "speed": _speed,
    "networks": _networks,
    "limits": _limits,
    "queue": _queue,
    "cache": _cache,
    "inbox": _inbox,
    "atlas": _atlas,
    "notifications": _notifications,
    "mail": _mail,
    "integrations": _integrations,
    "api": _api,
    "feeds": _feeds,
    "access": _access,
    "two-factor": _two_factor,
    "messages": _messages,
    "requests": _requests,
    "pickups": _pickups,
    "saves": _saves,
    "offline": _offline,
    "sites": _sites,
    "app-backups": _app_backups,
    "telemetry": _telemetry,
    "asks": _asks,
    "rankings": _rankings,
    "backup": _backup,
}


# -- what the pages say -----------------------------------------------------------------------------------------


def states(
    config: Config,
    *,
    roles: int = 0,
    sessions: int,
    failed: bool,
    t: Callable[..., str],
    n: Callable[..., str],
    webhooks: int = 0,
    stuck: bool = False,
    connections: tuple[str, str] | None = None,
) -> dict[str, tuple[str, str]]:
    """How each topic stands, in a few words, and `wait` when it needs a look. `failed`: the last backup did; `stuck`:
    one of the webhooks waits for somebody; `connections`: how they all are (connections_page.py)."""

    def switch(on: bool) -> tuple[str, str]:
        return (t("on") if on else t("off"), "")

    threads = config.hash_threads
    days = config.account_pages.activity_days if config.account_pages.enabled else 0
    room = t("{count} GiB at most", count=config.cache.gib) if config.cache.gib else t("Automatic")
    linked = [name for name, on in (("MQTT", config.mqtt is not None), ("Prometheus", config.metrics)) if on]
    limits = sum(map(bool, config.limits.table().values()))
    every = t("Every day") if config.backup.every == "daily" else t("Every week (Monday)")
    used = [registry.on(config, one.key) for one in registry.CONSENTED]
    said = {
        "services": (n("{count} service on", "{count} services on", sum(used)), ""),
        "general": (config.name, ""),
        "about": (t("Nothing published") if config.about == About() else config.about.provider or t("Published"), ""),
        "speed": (n("{count} file at once", "{count} files at once", threads) if threads else t("Automatic"), ""),
        "networks": (n("{count} name", "{count} names", len(set(config.networks.values()))), "")
        if config.networks
        else (t("No name yet"), ""),
        "limits": (n("{count} limit", "{count} limits", limits), "") if limits else (t("As fast as they can"), ""),
        "queue": {
            "auto": (t("When the connection is full"), ""),
            "fixed": (n("Past {count} console", "Past {count} consoles", config.queue.consoles), ""),
        }.get(config.queue.mode, switch(False)),
        "cache": (room, "") if config.cache.enabled else switch(False),
        "atlas": switch(config.atlas),
        "inbox": switch(registry.on(config, "inbox")),
        "notifications": switch(bool(config.notify)),
        "mail": switch(config.mail.enabled),
        "webhooks": (n("{count} webhook", "{count} webhooks", webhooks), "") if webhooks else switch(False),
        "integrations": (", ".join(linked), "") if linked else switch(False),
        "api": switch(config.api.enabled),
        "feeds": switch(config.feeds.enabled),
        "access": (t("public, without pairing"), "wait") if config.public else (t("paired consoles only"), ""),
        "two-factor": (t(SECOND_SAID[config.two_factor.required]), ""),
        "roles": (n("{count} role of yours", "{count} roles of yours", roles), "")
        if roles
        else (t("The four built-in ones"), ""),
        "sessions": (n("{count} open", "{count} open", sessions), ""),
        "messages": switch(config.messages.enabled),
        "requests": switch(registry.on(config, "requests")),
        "pickups": switch(registry.on(config, "pickups")),
        "saves": (t("{size} MiB per account", size=config.saves.account_mib), "")
        if config.saves.enabled
        else switch(False),
        "offline": (n("{count} day", "{count} days", config.offline.days), "")
        if config.offline.days
        else switch(False),
        "sites": (n("{count} site", "{count} sites", len(config.sites.origins)), "")
        if config.shares_lists
        else switch(False),
        "app-backups": switch(config.app_backups.enabled),
        "telemetry": switch(config.telemetry.enabled),
        "asks": _asks_said(config, t, n),
        "rankings": switch(config.telemetry.enabled and bool(rankings.given(config.telemetry, days))),
        "backup": (every, "") if config.backup.enabled else switch(False),
    }
    if failed:
        said["backup"] = (t("the last one failed"), "wait")
    if connections is not None:
        said["connections"] = connections
    if stuck:
        said["webhooks"] = (t("to check"), "wait")
    return said


def _asks_said(config: Config, t: Callable[..., str], n: Callable[..., str]) -> tuple[str, str]:
    required, proposed = asked(config)
    apps = config.app_backups.parts
    if required or apps == "required":
        return n("{count} choice required", "{count} choices required", len(required) + (apps == "required")), ""
    if proposed or apps == "proposed":
        return n("{count} choice proposed", "{count} choices proposed", len(proposed) + (apps == "proposed")), ""
    return t("Everything is optional"), ""


@dataclass(frozen=True, slots=True)
class Found:
    topic: Topic
    field: Field | None  # None: the page itself

    @property
    def href(self) -> str:
        return self.topic.href + (f"#f-{self.field.name}" if self.field is not None else "")


def search(
    asked: str, topics: Sequence[Topic], t: Callable[..., str], hidden: frozenset[str] = frozenset()
) -> list[Found]:
    """The settings whose words, in the reader's language or in English, or whose key in the file hold every word of
    `asked`: those whose name says it first, then those whose explanation does. `hidden`: see `needless`."""
    sought = words(asked)
    whole = " ".join(sought)
    if not sought:
        return []

    def every() -> Iterator[tuple[int, Found]]:
        for topic in topics:
            if whole in (plain(t(topic.label)), plain(topic.label)):
                yield 0, Found(topic, None)
            for field in (
                None,
                *(x for x in topic.fields if x.label != topic.label and x.name not in hidden),
            ):  # a page's own switch is the page
                if field is None and whole in (plain(t(topic.label)), plain(topic.label)):
                    continue
                one = field or topic
                about = field.hint if field is not None else topic.what
                name = plain(" ".join((t(one.label), one.label, one.key)))
                more = plain(" ".join((name, t(topic.label), topic.label, t(about) if about else "", about)))
                if all(w in name for w in sought):
                    yield 1, Found(topic, field)
                elif all(w in more for w in sought):
                    yield 2, Found(topic, field)

    return [found for _, found in sorted(every(), key=lambda pair: pair[0])]


#: What a change of the settings may erase at once, or open to everyone, in words.
LOSSES = {
    "opens": OPENS,
    "messages": OLD_MESSAGES,
    "views": VIEWS,
    "telemetry_sections": "Part of what the consoles said is erased at once.",
    "histories": HISTORIES,
    "older_histories": OLDER,
    "activity": OLD_ACTIVITY,
    "telemetry": OLD_TELEMETRY,
    "cache": CACHE_GOES,
    "archives": OLD_ARCHIVES,
    "app_backup_parts": "What the app backups said they hold is erased at once.",
}


def lost(before: Config, after: Config, histories: int) -> list[str]:
    """What going from these settings to those erases, or opens: keys of `LOSSES`. `histories`: how many are kept."""

    def seen(config: Config) -> bool:
        return config.messages.enabled and config.messages.views

    was, now = before.telemetry, after.telemetry
    shorter = 0 < now.history_days < (was.history_days or now.history_days + 1)
    told = {
        "opens": after.public and not before.public,
        "messages": after.messages.days < before.messages.days,
        "views": seen(before) and not seen(after),
        "telemetry_sections": set(was.sections) > set(now.sections) or set(now.refused) > set(was.refused),
        "histories": histories and was.enabled and was.history and not (now.enabled and now.history),
        "older_histories": histories and now.enabled and now.history and shorter,
        "activity": after.account_pages.activity_days < before.account_pages.activity_days,
        "telemetry": now.days < was.days,
        "cache": before.cache.enabled and (not after.cache.enabled or after.cache.directory != before.cache.directory),
        "archives": after.backup.keep < before.backup.keep,
        "app_backup_parts": before.app_backups.parts != "refused" and after.app_backups.parts == "refused",
    }
    return [key for key in LOSSES if told[key]]


def losses(before: Config, after: Config, histories: int) -> list[str]:
    """What an import erases at once, or opens to everyone, in words."""
    return [LOSSES[key] for key in lost(before, after, histories)]


@dataclass(frozen=True, slots=True)
class Change:
    label: str
    was: str = ""
    now: str = ""
    note: str = ""  # of a text, whose value is not said
    code: bool = False  # a key no page has: shown as the file writes it


def readable(lines: Sequence[str], t: Callable[..., str]) -> list[Change]:
    """What `config.changes` answers, in the words of the pages."""

    def word(value: str) -> str:
        return {"true": t("on"), "false": t("off")}.get(value, value)

    out = []
    for line in lines:
        key, _, values = line.partition(": ")
        was, _, now = values.partition(" -> ")
        source = re.fullmatch(r"sources\.([^. ]+) (added|removed)", key)
        if source is not None:
            text = "Source added: {id}" if source[2] == "added" else "Source removed: {id}"
            out.append(Change(t(text, id=source[1])))
        elif key in _BY_KEY:
            topic, field = _BY_KEY[key]
            label = t(field.label)
            name = label if field.label == topic.label else f"{t(topic.label)}: {label}"
            out.append(Change(name, word(was), word(now), "" if now else t("changed")))
        else:
            out.append(Change(key, word(was), word(now), "" if now else t("changed"), code=True))
    return out
