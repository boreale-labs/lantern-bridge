# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The configuration file: TOML, versioned by an integer ``schema``.

A reader skips what it does not know and keeps it when it writes the file
back. A file written by a newer schema is refused and never rewritten.
"""

from __future__ import annotations

import os
import re
import tomllib
from copy import deepcopy
from dataclasses import dataclass, field, fields
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import tomli_w
from lantern.grants import mirror_ok
from lantern.http import plain_http_allowed
from lantern.links import site_origin_ok
from lantern.server import ServerAbout
from lantern.uid import check_uid, new_uid

from lantern_bridge import remote
from lantern_bridge.age import AgeError, checked_public
from lantern_bridge.api.rights import MEMBER_RIGHTS, ordered

SCHEMA = 1
DEFAULT_NAME = "Lantern bridge"
MOTD_LENGTH = 500  # characters of the message of the day


class ConfigError(ValueError):
    """The file cannot be used; the message says why and what to change."""


class ConfigSchemaError(ConfigError):
    """The file comes from a newer version; it is left exactly as it is."""


@dataclass(frozen=True, slots=True)
class FolderSource:
    """A folder of files, read in place (a read-only volume is the best way)."""

    id: str
    path: Path
    #: Off unless the settings say so: the bridge then never writes in the folder (a read-only volume is fine).
    #: On, the pages may delete a file of it and compress it.
    writable: bool = False
    #: The folder is far (a NAS over a slow network): its games go through the bridge's own disk, as a shop's do.
    slow: bool = False

    @property
    def location(self) -> str:
        return str(self.path)


@dataclass(frozen=True, slots=True)
class ShopSource:
    """A shop read over HTTP.

    The password is never in the file: ``password_env`` names the environment variable that holds it.
    """

    id: str
    url: str
    user: str | None = None
    password_env: str | None = None
    #: The environment variable that holds the shop's host-verification value (the `Hauth` header Tinfoil
    #: sends); only a shop that checks its host (behind HTTPS) needs it.
    hauth_env: str | None = None
    #: The key of the shop's certificate the bridge accepts instead of the usual check, and one it was told to refuse
    #: (the SHA-256 of each key, hex): see sources/certificates.py.
    pin_spki: str | None = None
    refuse_spki: str | None = None

    @property
    def server(self) -> tuple[str, str, int]:
        """This source and the server it names, which a decision on a certificate is kept for."""
        parts = urlsplit(self.url)
        return self.id, (parts.hostname or "").lower(), parts.port or (443 if parts.scheme.lower() == "https" else 80)

    @property
    def location(self) -> str:
        """The address as the pages show it: never with a login in it."""
        parts = urlsplit(self.url)
        if parts.username is None and parts.password is None:
            return self.url
        return parts._replace(netloc=parts.netloc.rsplit("@", 1)[-1]).geturl()


@dataclass(frozen=True, slots=True)
class TinfoilSource(ShopSource):
    """A Tinfoil shop: any server that answers a JSON index."""


@dataclass(frozen=True, slots=True)
class OwnfoilSource(ShopSource):
    """An Ownfoil: its GraphQL API lists the files and gives the sheets and the images."""


@dataclass(frozen=True, slots=True)
class Login:
    """A Lantern account's login on an AeroFoil (its saves and requests are that user's); the password
    is in the environment variable ``password_env``."""

    account: str
    user: str
    password_env: str


@dataclass(frozen=True, slots=True)
class AerofoilSource(ShopSource):
    """An AeroFoil: a Tinfoil shop that also keeps saves, cheats and requests (the CyberFoil functions).

    ``user`` and ``password_env`` are the service account (it reads the shop and the cheats, and keeps the
    saves of an account with no login); ``logins`` give each Lantern account its own AeroFoil user.
    """

    logins: tuple[Login, ...] = ()
    #: A PEM file with the private key AeroFoil's index is encrypted for (``lantern-bridge aerofoil-key`` makes
    #: it). Without it, the index must not be encrypted.
    index_key_file: str | None = None


@dataclass(frozen=True, slots=True)
class RommSource(ShopSource):
    """A RomM: its REST API lists the Switch files and gives the sheets and the covers.

    It is read with a client API token (rights ``roms.read`` and ``platforms.read``), never a user and a password;
    ``token_env`` names the environment variable that holds it. With ``files`` off, only its sheets and covers are
    read: the files come from another source, such as RomM's own folder mounted beside the bridge.
    """

    token_env: str | None = None
    files: bool = True


@dataclass(frozen=True, slots=True)
class LanternSource(ShopSource):
    """Another Lantern server, such as the bridge of a relative. The bridge is let in there as a console is: its token
    is in ``links.json``, sealed (`lantern_bridge.neighbours`), and nothing of it is here."""

    #: Where the consoles of that server reach this bridge, when it serves as its mirror (`lantern_bridge.mirroring`).
    mirror: str | None = None
    #: Whether a sealed copy of this bridge is left there (`lantern_bridge.standby`): "light", or "whole" with what the
    #: consoles' apps keep here.
    copies: str | None = None
    #: Whether it is somebody else's bridge. Its games come after all the others, are seen by whoever was chosen
    #: (`lantern_bridge.shares`), and are told of nowhere outside: no feed, no web site, no webhook.
    friend: bool = False
    #: The accounts of this bridge are copied there, and its consoles may go on with it (see `companions`).
    companion: bool = False


@dataclass(frozen=True, slots=True)
class StorageSource(ShopSource):
    """A folder of an S3, a WebDAV or an SFTP server, read without mounting it and never written to.

    ``user`` is the access key id (S3) or the user; the variable named by ``password_env`` holds the secret key, the
    password or, with ``key_file``, the key's passphrase. Nothing of the files is read before ``read`` is true: hashing
    them reads all of them once, which some storages bill.
    """

    #: The addresses of the house a person allowed (see addresses.py).
    agreed: tuple[str, ...] = ()
    read: bool = False


@dataclass(frozen=True, slots=True)
class S3Source(StorageSource):
    """S3 and what speaks like it; ``url`` is ``https://host/bucket[/folder]``."""

    region: str = "us-east-1"


@dataclass(frozen=True, slots=True)
class WebDavSource(StorageSource):
    """A folder of a WebDAV server, such as a Nextcloud."""


@dataclass(frozen=True, slots=True)
class SftpSource(StorageSource):
    """A folder of an SFTP server; ``host_key`` is its key, once a person compared it (``SHA256:…``)."""

    host_key: str | None = None
    key_file: str | None = None


Source = (
    FolderSource
    | TinfoilSource
    | OwnfoilSource
    | AerofoilSource
    | RommSource
    | LanternSource
    | S3Source
    | WebDavSource
    | SftpSource
)
#: What a copy left with another bridge holds.
COPIES = ("light", "whole")
#: The kinds of source, by the name they have in the file.
KINDS: dict[str, type[Source]] = {
    "folder": FolderSource,
    "tinfoil": TinfoilSource,
    "ownfoil": OwnfoilSource,
    "aerofoil": AerofoilSource,
    "romm": RommSource,
    "lantern": LanternSource,
    "s3": S3Source,
    "webdav": WebDavSource,
    "sftp": SftpSource,
}


def kind_of(source: Source) -> str:
    """The name of a source's kind, as the file has it."""
    return next(name for name, kind in KINDS.items() if type(source) is kind)


@dataclass(slots=True)
class Oidc:
    """An OpenID Connect provider the pages sign in with (authorization code with PKCE)."""

    issuer: str
    client_id: str
    #: Where the browser comes back to: this bridge's address as the browser sees it, no path.
    public_url: str
    #: The environment variable holding the client secret; None for a public client (PKCE alone).
    secret_env: str | None = None
    name_claim: str = "preferred_username"
    groups_claim: str = "groups"
    scopes: str = "openid profile email groups"
    #: The provider's name on the sign-in button; empty: a generic text.
    label: str = ""


@dataclass(slots=True)
class SignIn:
    """How the administration pages let people in besides the operators' own passwords (`[sign_in]`).

    A name (from the proxy's header, or the provider) and its groups become a role through `roles`; nobody whose
    groups match none gets in. Everything read is kept in `table` to be written back whole: the pages do not edit it.
    """

    local: bool = True
    logout_url: str | None = None
    roles: dict[str, str] = field(default_factory=dict)
    #: The headers a trusted proxy puts its user and groups in; None: the proxy mode is off.
    proxy_user_header: str | None = None
    proxy_groups_header: str = "Remote-Groups"
    oidc: Oidc | None = None
    table: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def external(self) -> bool:
        return self.proxy_user_header is not None or self.oidc is not None


@dataclass(slots=True)
class Mqtt:
    """The broker the bridge publishes its state on (and takes a few orders from). Absent: nothing is published."""

    host: str
    port: int = 1883
    user: str | None = None
    # The name of the environment variable that holds the password, as for a source.
    password_env: str | None = None
    prefix: str = "lantern-bridge"
    tls: bool = False
    # Everything this version does not know, kept to be written back.
    extra: dict[str, Any] = field(default_factory=dict, repr=False)

    def table(self) -> dict[str, Any]:
        table: dict[str, Any] = {
            **self.extra,
            "host": self.host,
            "port": self.port,
            "prefix": self.prefix,
            "tls": self.tls,
        }
        if self.user is not None:
            table["user"] = self.user
        if self.password_env is not None:
            table["password_env"] = self.password_env
        return table


@dataclass(frozen=True, slots=True)
class Offsite:
    """Where the sealed copies are sent, off this machine (`[backup.offsite]`, see offsite.py). The password or secret
    key is not here: it is typed in the pages and kept sealed beside the state, or named by `secret_env`."""

    kind: str  # "s3", "webdav" or "sftp"
    url: str
    user: str = ""
    region: str = "us-east-1"
    keep: int = 7
    pin: str | None = None  # the key of a certificate no authority vouches for, agreed to
    host_key: str | None = None  # the SFTP server's key, agreed to
    agreed: tuple[str, ...] = ()  # addresses of the house, agreed to
    secret_env: str | None = None
    extra: dict[str, Any] = field(default_factory=dict, repr=False, hash=False)

    def table(self) -> dict[str, Any]:
        table: dict[str, Any] = {**self.extra, "kind": self.kind, "url": self.url, "keep": self.keep}
        if self.user:
            table["user"] = self.user
        if self.region != "us-east-1":
            table["region"] = self.region
        for key, value in (("pin", self.pin), ("host_key", self.host_key), ("secret_env", self.secret_env)):
            if value is not None:
                table[key] = value
        if self.agreed:
            table["agreed"] = list(self.agreed)
        return table


@dataclass(slots=True)
class BackupPlan:
    """The scheduled backup (see backup.py). Off by default: it writes archives to a disk."""

    enabled: bool = False
    # "daily" or "weekly" (on Mondays), at `hour` o'clock of the machine's local time.
    every: str = "daily"
    hour: int = 3
    # How many archives are kept in the folder; the older ones are deleted after a good one is written.
    keep: int = 7
    # Where the archives go; None: `backups` beside the settings. A relative path is read from the settings' folder.
    directory: str | None = None
    # Everything this version does not know, kept to be written back.
    extra: dict[str, Any] = field(default_factory=dict, repr=False)
    # The public key (`age1…`) the archives are sealed for: they are then complete copies, accounts and pairings
    # included (see complete.py). None: the archives hold neither, and are not sealed.
    key: str | None = None
    # Whether a complete copy holds what the consoles' apps keep here, which may be large.
    app_backups: bool = True
    # Where the sealed copies also go, off this machine; None: nowhere.
    offsite: Offsite | None = None

    def table(self) -> dict[str, Any]:
        table: dict[str, Any] = {
            **self.extra,
            "enabled": self.enabled,
            "every": self.every,
            "hour": self.hour,
            "keep": self.keep,
        }
        if self.directory is not None:
            table["directory"] = self.directory
        if self.key is not None:
            table["key"] = self.key
        if not self.app_backups:
            table["app_backups"] = False
        if self.offsite is not None:
            table["offsite"] = self.offsite.table()
        return table


@dataclass(slots=True)
class AccountPages:
    """The pages of the accounts themselves, under `/account` (see the package `account`). They answer wherever the
    library does, over HTTPS, and only for an account an operator gave access to."""

    enabled: bool = True
    # Days an account's activity is kept for its own page, the titles it downloaded included. 0: nothing is.
    activity_days: int = 30
    # Everything this version does not know, kept to be written back.
    extra: dict[str, Any] = field(default_factory=dict, repr=False)

    def table(self) -> dict[str, Any]:
        return {**self.extra, "enabled": self.enabled, "activity_days": self.activity_days}


ACTIVITY_DAYS = 90  # at most


#: Who may have to sign in with a second factor after their password.
SECOND_FOR = ("nobody", "operators", "everyone")
SECOND_DAYS = 90  # of grace, at most


@dataclass(slots=True)
class TwoFactor:
    """Who must sign in with a second factor (`[two_factor]`). Anybody may turn theirs on, whatever this says."""

    required: str = "nobody"  # one of SECOND_FOR
    days: int = 14  # given to people to set it up when this is turned on
    starts: date | None = None  # the day it became, or becomes, compulsory; None: at once
    # Everything this version does not know, kept to be written back.
    extra: dict[str, Any] = field(default_factory=dict, repr=False)

    def table(self) -> dict[str, Any]:
        table = {**self.extra, "required": self.required, "days": self.days}
        if self.starts is not None:
            table["starts"] = self.starts.isoformat()
        return table


#: Who reads the status page, from the widest: whoever reaches the server, who signed in to an account, the operators.
STATUS_READERS = ("everyone", "accounts", "admins")


@dataclass(slots=True)
class ApiPlan:
    """The API for scripts and other tools, under `/api/bridge/v1` (see the package `api`). Off by default."""

    enabled: bool = False
    # True: it answers only where the administration pages may (`admin_allow`, `admin_hosts`). False: everywhere, over
    # HTTPS outside the local network.
    lan_only: bool = True
    # The rights the holder of an account may give to tokens of their own. Empty: members have no tokens.
    member_rights: tuple[str, ...] = ()
    # Everything this version does not know, kept to be written back.
    extra: dict[str, Any] = field(default_factory=dict, repr=False)

    def table(self) -> dict[str, Any]:
        return {
            **self.extra,
            "enabled": self.enabled,
            "lan_only": self.lan_only,
            "member_rights": list(self.member_rights),
        }


@dataclass(slots=True)
class FeedsPlan:
    """The feeds people follow in a feed reader, made on their own pages (see the package `feeds`). Off by default."""

    enabled: bool = False
    # Everything this version does not know, kept to be written back.
    extra: dict[str, Any] = field(default_factory=dict, repr=False)

    def table(self) -> dict[str, Any]:
        return {**self.extra, "enabled": self.enabled}


@dataclass(slots=True)
class Messages:
    """What people and the administrators write to each other (see messages.py), and its limits: they are said to the
    apps, which show them."""

    enabled: bool = True
    # What the administrators may add to a text: formatting, an image, buttons, a priority, how it is shown.
    # The apps are told of it only while it is on.
    rich: bool = True
    # Whether the people who agree may say which messages they saw. Off, what was said is erased with the agreements.
    views: bool = True
    days: int = 90  # a message is erased after
    kept: int = 500  # in each conversation, and as many announcements
    per_minute: int = 10  # what one account may write, all its devices together
    per_day: int = 100
    # Everything this version does not know, kept to be written back.
    extra: dict[str, Any] = field(default_factory=dict, repr=False)

    def table(self) -> dict[str, Any]:
        limits = {key: getattr(self, key) for key in MESSAGE_LIMITS}
        return {**self.extra, "enabled": self.enabled, "rich": self.rich, "views": self.views, **limits}


#: The most each limit may be; the least is 1.
MESSAGE_LIMITS = {"days": 365, "kept": 5000, "per_minute": 60, "per_day": 1000}


@dataclass(slots=True)
class GameSaves:
    """How much of the game saves the consoles send is kept (see game_saves.py)."""

    size_mib: int = 1024  # the largest one
    kept: int = 10  # of one game, per account: the oldest goes, never the latest of a console or of a diverged branch
    account_mib: int = 2048  # what one account keeps, all its games together: beyond, a new one is refused
    enabled: bool = True  # false: no new one; those kept are still given and erased
    level: str = "optional"  # whether the apps are asked to send them: one of SERVICE_LEVELS
    # Everything this version does not know, kept to be written back.
    extra: dict[str, Any] = field(default_factory=dict, repr=False)

    def table(self) -> dict[str, Any]:
        limits = {key: getattr(self, key) for key in GAME_SAVE_LIMITS}
        switches: dict[str, Any] = {} if self.enabled else {"enabled": False}
        if self.level != "optional":
            switches["level"] = self.level
        return {**self.extra, **switches, **limits}


#: What a server says of a service its apps may use (spec § 5.12): a proposed one is shown as made, a required one is
#: agreed to before a console pairs.
SERVICE_LEVELS = ("optional", "proposed", "required")
#: Shared play time is never required: a console refused over it would have no sense (spec § 28).
PLAY_TIME_LEVELS = SERVICE_LEVELS[:2]


@dataclass(frozen=True, slots=True)
class PlayTime:
    """The time played, shared by the consoles of one account (see shared_time.py): off until the owner turns it on."""

    enabled: bool = False
    level: str = "optional"  # one of PLAY_TIME_LEVELS
    extra: dict[str, Any] = field(default_factory=dict)

    def table(self) -> dict[str, Any]:
        switches: dict[str, Any] = {}
        if self.enabled:
            switches["enabled"] = True
        if self.level != "optional":
            switches["level"] = self.level
        return {**self.extra, **switches}


#: The most each limit may be; the least is 1.
GAME_SAVE_LIMITS = {"size_mib": 16_384, "kept": 100, "account_mib": 1_048_576}


@dataclass(slots=True)
class AppBackups:
    """What the consoles' apps keep of their own data, encrypted before it leaves them (see app_backups.py), and how
    much of it."""

    enabled: bool = True  # false: no new one; those kept are still given and erased
    size_mib: int = 8  # the largest one
    kept: int = 10  # of one app on one console: the oldest goes
    device_mib: int = 128  # what one console keeps, all its apps together
    account_mib: int = 256  # what one account keeps, all its consoles together
    account_kept: int = 200  # and how many
    parts: str = "optional"  # whether the apps say what a backup holds: one of APP_BACKUP_ASKS
    level: str = "optional"  # whether the apps are asked to send them: one of SERVICE_LEVELS
    # Everything this version does not know, kept to be written back.
    extra: dict[str, Any] = field(default_factory=dict, repr=False)

    def table(self) -> dict[str, Any]:
        limits = {key: getattr(self, key) for key in APP_BACKUP_LIMITS}
        level = {} if self.level == "optional" else {"level": self.level}
        return {**self.extra, "enabled": self.enabled, "parts": self.parts, **level, **limits}


#: The most each limit may be; the least is 1. 64 MiB for one backup is the specification's (§ 9.5).
APP_BACKUP_LIMITS = {
    "size_mib": 64,
    "kept": 100,
    "device_mib": 102_400,
    "account_mib": 102_400,
    "account_kept": 5000,
}

#: What a server may say of the kinds of data a backup holds (spec § 9.5): refused, it takes none and keeps none.
APP_BACKUP_ASKS = ("refused", "optional", "proposed", "required")


@dataclass
class GameRequestsPlan:
    """The games people may ask for (see game_requests.py)."""

    enabled: bool = True  # false: nobody can ask, and no page shows them; those kept wait, and go with their account
    # Everything this version does not know, kept to be written back.
    extra: dict[str, Any] = field(default_factory=dict, repr=False)

    def table(self) -> dict[str, Any]:
        return {**self.extra, "enabled": self.enabled}


@dataclass
class PickupsPlan:
    """The games people send to their own consoles (see pickups.py)."""

    enabled: bool = True  # false: nothing can be sent nor taken, and no page speaks of it; what waits is kept
    # Everything this version does not know, kept to be written back.
    extra: dict[str, Any] = field(default_factory=dict, repr=False)

    def table(self) -> dict[str, Any]:
        return {**self.extra, "enabled": self.enabled}


#: The most days a pass may last (SPEC.md § 27), and how many when nobody chose.
PASS_MOST, PASS_DAYS = 30, 7


@dataclass
class OfflinePlan:
    """The passes that let the consoles take their games from a mirror while this bridge is down (see passes.py)."""

    days: int = PASS_DAYS  # how long a pass is good, and what is withdrawn may last at a mirror cut off; 0: no pass
    peers: bool = False  # whether the consoles of this server may give each other games too
    # Everything this version does not know, kept to be written back.
    extra: dict[str, Any] = field(default_factory=dict, repr=False)

    def table(self) -> dict[str, Any]:
        return {**self.extra, "days": self.days, "peers": self.peers}


#: The site whose games' pages may say that this server has a game (Atlas): the one the list starts with.
ATLAS_SITE = "https://atlas.boreale.dev"
SITES_MOST = 20


@dataclass
class SitesPlan:
    """The web sites a person may send the list of the games they see here to (spec § 24.2)."""

    enabled: bool | None = None  # None: nobody chose, so as the library itself: open to everyone, or not
    origins: tuple[str, ...] = (ATLAS_SITE,)
    # Everything this version does not know, kept to be written back.
    extra: dict[str, Any] = field(default_factory=dict, repr=False)

    def table(self) -> dict[str, Any]:
        said = {} if self.enabled is None else {"enabled": self.enabled}
        return {**self.extra, **said, "origins": list(self.origins)}


#: How the e-mail leaves: Resend's API, or any server that speaks SMTP.
MAIL_WAYS = ("resend", "smtp")
#: How the connection to an SMTP server is protected: from its first byte, by STARTTLS, or not at all.
MAIL_SECURITY = ("tls", "starttls", "none")
#: An address as the bridge writes to it: ASCII, the domain of another alphabet in its `xn--` form.
_MAILBOX = re.compile(
    r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
    r"@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z][A-Za-z0-9-]{0,61}[A-Za-z0-9]"
)
_HOST_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,251}[A-Za-z0-9])?|\[?[0-9A-Fa-f:]{2,45}\]?")


def parse_mailbox(raw: str) -> str | None:
    """An e-mail address, tidied; None for what is not one the bridge writes to."""
    local, at, domain = raw.strip().rpartition("@")
    try:
        domain = domain.encode("idna").decode() if at and not domain.isascii() else domain
    except UnicodeError:
        return None
    address = f"{local}@{domain.lower()}"
    return address if len(address) <= 254 and len(local) <= 64 and _MAILBOX.fullmatch(address) else None


#: The most `mail.chosen_a_day` may be.
CHOSEN_A_DAY = 100_000


@dataclass
class MailPlan:
    """E-mail (see the package `mail`). Off by default. The key of Resend and the password of an SMTP server are not
    here: the pages take them, and they are kept sealed."""

    enabled: bool = False
    way: str = "resend"
    sender: str = ""  # the address the messages come from
    name: str = ""  # the name beside it; empty: the bridge's
    reply_to: str = ""
    # Where people reach the bridge, for the links of the messages: never taken from a request, whose sender could
    # then make a link lead elsewhere.
    site: str = ""
    host: str = ""
    port: int = 587
    security: str = "starttls"
    user: str = ""
    # How many of the messages people choose to get may leave a day; 0: all. Resend's free plan takes 100 a day: the
    # rest is for the links and what concerns security.
    chosen_a_day: int = 80
    # Everything this version does not know, kept to be written back.
    extra: dict[str, Any] = field(default_factory=dict, repr=False)

    def table(self) -> dict[str, Any]:
        return {
            **self.extra,
            **{k: getattr(self, k) for k in ("enabled", "way", "sender", "name", "reply_to", "site")},
            **{k: getattr(self, k) for k in ("host", "port", "security", "user", "chosen_a_day")},
        }


def parse_mail(raw: object) -> MailPlan:
    if raw is None:
        return MailPlan()
    if not isinstance(raw, dict):
        raise ConfigError("`mail` must be a table")
    plan = MailPlan()
    for key in (
        "enabled",
        "way",
        "sender",
        "name",
        "reply_to",
        "site",
        "host",
        "port",
        "security",
        "user",
        "chosen_a_day",
    ):
        value = raw.get(key, getattr(plan, key))
        if type(value) is not type(getattr(plan, key)):
            raise ConfigError(f"`mail.{key}` is not of the right kind")
        setattr(plan, key, value.strip() if isinstance(value, str) else value)
    plan.extra = {k: v for k, v in raw.items() if not hasattr(plan, k)}
    if plan.way not in MAIL_WAYS:
        raise ConfigError('`mail.way` must be "resend" or "smtp"')
    if plan.security not in MAIL_SECURITY:
        raise ConfigError('`mail.security` must be "tls", "starttls" or "none"')
    if not 1 <= plan.port <= 65535:
        raise ConfigError("`mail.port` must be a port number (1 to 65535)")
    if not 0 <= plan.chosen_a_day <= CHOSEN_A_DAY:
        raise ConfigError(f"`mail.chosen_a_day` must be between 0 and {CHOSEN_A_DAY}")
    if len(plan.name) > 64 or not (plan.name.isprintable() or not plan.name):
        raise ConfigError("`mail.name` must be a line of 64 characters at most")
    if len(plan.user) > 254 or not (plan.user.isprintable() or not plan.user):
        raise ConfigError("`mail.user` must be a line of 254 characters at most")
    for key in ("sender", "reply_to"):
        if said := getattr(plan, key):
            if (address := parse_mailbox(said)) is None:
                raise ConfigError(f"`mail.{key}` must be an e-mail address")
            setattr(plan, key, address)
    if plan.site:
        plan.site = _https_url(plan.site, "mail.site", path_ok=False)
    if plan.host and not _HOST_NAME.fullmatch(plan.host):
        raise ConfigError("`mail.host` must be the name or the address of a server")
    if plan.user and plan.security == "none":
        raise ConfigError('`mail.security` cannot be "none" with a user: the password would travel in clear')
    if plan.enabled and not (plan.sender and plan.site and (plan.way == "resend" or plan.host)):
        raise ConfigError("`mail` needs `sender`, `site` and, for SMTP, `host`")
    return plan


#: What a console may say of itself (Lantern spec § 5.10); the bridge asks for all of it unless told otherwise.
TELEMETRY_SECTIONS = ("system", "apps", "homebrew", "play", "transfers")
#: What a server may do with them, and the four of which a document needs one (SPEC.md § 5.10).
TELEMETRY_USES = ("view", "statistics", "messages", "rankings", "downloads", "history")
TELEMETRY_MAIN_USES = TELEMETRY_USES[:4]
#: The uses the owner can only refuse by `telemetry.refused`: the others have a switch of their own.
TELEMETRY_REFUSABLE = ("view", "statistics", "downloads")
#: What the owner may propose or require: a section or a use, in the order the pages show them.
TELEMETRY_CHOICES = TELEMETRY_SECTIONS + TELEMETRY_USES
#: How long a console's history may be kept, in days; 0 keeps it without an end.
HISTORY_DAYS = (90, 730)
#: The rankings of games (rankings.py), and how many accounts a game may be asked to have before it is in one.
RANKINGS = ("most-played", "rising", "most-installed", "most-downloaded")
RANKING_ACCOUNTS = (1, 1000)


@dataclass(slots=True)
class TelemetryPlan:
    """What the consoles may say of themselves, each only once its user agreed (see telemetry.py)."""

    enabled: bool = True  # false: nothing is taken any more; what is kept can still be erased
    sections: tuple[str, ...] = TELEMETRY_SECTIONS  # a section taken out is erased at once
    days: int = 180  # without news of a console, before what it sent is erased
    messages: bool = True  # whether a message may go to the consoles chosen by what they share (see targeting.py)
    history: bool = True  # whether a person may also have what changed on their console kept; false erases it
    history_days: int = 365  # how long; 0: without an end, and then `days` does not erase that console either
    rankings: bool = True  # whether the games of those who agree make lists that every account sees; false erases them
    rankings_accounts: int = 10  # how many accounts a game needs to be in one; a lower number is agreed to again
    rankings_kinds: tuple[str, ...] = RANKINGS  # the lists given
    rankings_without: tuple[str, ...] = ()  # the title ids that no list shows
    # What this server asks for (SPEC.md § 5.10, "What a server asks for"): nothing unless its owner says so.
    required: tuple[str, ...] = ()  # the sections and uses without which no console uses this server
    proposed: tuple[str, ...] = ()  # those the apps may show already chosen, saying that the server proposes them
    held_from: str | None = None  # a time in UTC: the consoles paired by then are held to `required` only from then
    refused: tuple[str, ...] = ()  # those of TELEMETRY_REFUSABLE this server does not make, so never asks for
    # Everything this version does not know, kept to be written back.
    extra: dict[str, Any] = field(default_factory=dict, repr=False)

    def table(self) -> dict[str, Any]:
        asks: dict[str, Any] = {}
        if self.required:
            asks["required"] = list(self.required)
        if self.proposed:
            asks["proposed"] = list(self.proposed)
        if self.held_from:
            asks["held_from"] = self.held_from
        if self.refused:
            asks["refused"] = list(self.refused)
        return {
            **self.extra,
            **asks,
            "enabled": self.enabled,
            "sections": list(self.sections),
            "days": self.days,
            "messages": self.messages,
            "history": self.history,
            "history_days": self.history_days,
            "rankings": self.rankings,
            "rankings_accounts": self.rankings_accounts,
            "rankings_kinds": list(self.rankings_kinds),
            "rankings_without": list(self.rankings_without),
        }


@dataclass(slots=True)
class About:
    """What the server says of itself to anyone who reaches it, before any pairing (see about.py). Nothing unless the
    operator saves it."""

    provider: str | None = None
    text: str | None = None
    website: str | None = None
    # Where people manage their account: the bridge's own `/account`, or another page.
    account_url: str | None = None
    # The file of the logo; a relative path is read from the settings' folder.
    icon: str | None = None
    # Everything this version does not know, kept to be written back.
    extra: dict[str, Any] = field(default_factory=dict, repr=False)

    def table(self) -> dict[str, Any]:
        return {**self.extra, **{k: v for k in ABOUT_KEYS if (v := getattr(self, k)) is not None}}


ABOUT_KEYS = ("provider", "text", "website", "account_url", "icon")


def parse_about(raw: object) -> About:
    """The `[about]` table. An empty value is none; the limits are the specification's (SPEC.md § 4.2)."""
    if raw is None:
        return About()
    if not isinstance(raw, dict):
        raise ConfigError("`about` must be a table")
    found: dict[str, str | None] = {}
    for key in ABOUT_KEYS:
        value = raw.get(key)
        if value is not None and (not isinstance(value, str) or "\0" in value):
            raise ConfigError(f"`about.{key}` must be a text")
        found[key] = (value.replace("\r\n", "\n").strip() or None) if value is not None else None
    try:
        ServerAbout(**{k: v for k, v in found.items() if k != "icon"})  # type: ignore[arg-type]
    except ValueError as error:
        raise ConfigError(str(error)) from error
    return About(**found, extra={k: v for k, v in raw.items() if k not in ABOUT_KEYS})


def parse_messages(raw: object) -> Messages:
    if raw is None:
        return Messages()
    if not isinstance(raw, dict):
        raise ConfigError("`messages` must be a table")
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError("`messages.enabled` must be true or false")
    rich = raw.get("rich", True)
    if not isinstance(rich, bool):
        raise ConfigError("`messages.rich` must be true or false")
    views = raw.get("views", True)
    if not isinstance(views, bool):
        raise ConfigError("`messages.views` must be true or false")
    limits: dict[str, int] = {}
    for key, most in MESSAGE_LIMITS.items():
        value = raw.get(key, getattr(Messages(), key))
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= most:
            raise ConfigError(f"`messages.{key}` must be a number from 1 to {most}")
        limits[key] = value
    extra = {k: v for k, v in raw.items() if k not in ("enabled", "rich", "views", *MESSAGE_LIMITS)}
    return Messages(enabled, rich, views, **limits, extra=extra)


def parse_saves(raw: object) -> GameSaves:
    if raw is None:
        return GameSaves()
    if not isinstance(raw, dict):
        raise ConfigError("`saves` must be a table")
    limits = {}
    for key, most in GAME_SAVE_LIMITS.items():
        value = raw.get(key, getattr(GameSaves(), key))
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= most:
            raise ConfigError(f"`saves.{key}` must be a number from 1 to {most}")
        limits[key] = value
    if limits["size_mib"] > limits["account_mib"]:
        raise ConfigError("`saves`: one save fits in what its account keeps")
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError("`saves.enabled` must be true or false")
    level = raw.get("level", "optional")
    if level not in SERVICE_LEVELS:
        raise ConfigError(f"`saves.level` must be one of {', '.join(SERVICE_LEVELS)}")
    extra = {k: v for k, v in raw.items() if k not in ("enabled", "level") and k not in GAME_SAVE_LIMITS}
    return GameSaves(**limits, enabled=enabled, level=level, extra=extra)


def parse_play_time(raw: object) -> PlayTime:
    if raw is None:
        return PlayTime()
    if not isinstance(raw, dict):
        raise ConfigError("`play_time` must be a table")
    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ConfigError("`play_time.enabled` must be true or false")
    level = raw.get("level", "optional")
    if level not in PLAY_TIME_LEVELS:
        raise ConfigError(f"`play_time.level` must be one of {', '.join(PLAY_TIME_LEVELS)}")
    extra = {k: v for k, v in raw.items() if k not in ("enabled", "level")}
    return PlayTime(enabled, level, extra)


def parse_app_backups(raw: object) -> AppBackups:
    if raw is None:
        return AppBackups()
    if not isinstance(raw, dict):
        raise ConfigError("`app_backups` must be a table")
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError("`app_backups.enabled` must be true or false")
    limits: dict[str, int] = {}
    for key, most in APP_BACKUP_LIMITS.items():
        value = raw.get(key, getattr(AppBackups(), key))
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= most:
            raise ConfigError(f"`app_backups.{key}` must be a number from 1 to {most}")
        limits[key] = value
    parts = raw.get("parts", AppBackups().parts)
    if parts not in APP_BACKUP_ASKS:
        raise ConfigError(f"`app_backups.parts` must be one of {', '.join(APP_BACKUP_ASKS)}")
    if not limits["size_mib"] <= limits["device_mib"] <= limits["account_mib"]:
        raise ConfigError("`app_backups`: one backup fits in what a console keeps, and a console in its account")
    level = raw.get("level", "optional")
    if level not in SERVICE_LEVELS:
        raise ConfigError(f"`app_backups.level` must be one of {', '.join(SERVICE_LEVELS)}")
    extra = {k: v for k, v in raw.items() if k not in ("enabled", "parts", "level") and k not in APP_BACKUP_LIMITS}
    return AppBackups(enabled, **limits, parts=parts, level=level, extra=extra)


def parse_requests(raw: object) -> GameRequestsPlan:
    if raw is None:
        return GameRequestsPlan()
    if not isinstance(raw, dict):
        raise ConfigError("`requests` must be a table")
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError("`requests.enabled` must be true or false")
    return GameRequestsPlan(enabled, extra={k: v for k, v in raw.items() if k != "enabled"})


def parse_pickups(raw: object) -> PickupsPlan:
    if raw is None:
        return PickupsPlan()
    if not isinstance(raw, dict):
        raise ConfigError("`pickups` must be a table")
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError("`pickups.enabled` must be true or false")
    return PickupsPlan(enabled, extra={k: v for k, v in raw.items() if k != "enabled"})


def parse_offline(raw: object) -> OfflinePlan:
    if raw is None:
        return OfflinePlan()
    if not isinstance(raw, dict):
        raise ConfigError("`offline` must be a table")
    days, peers = raw.get("days", PASS_DAYS), raw.get("peers", False)
    if isinstance(days, bool) or not isinstance(days, int) or not 0 <= days <= PASS_MOST:
        raise ConfigError(f"`offline.days` must be a whole number from 0 to {PASS_MOST}")
    if not isinstance(peers, bool):
        raise ConfigError("`offline.peers` must be true or false")
    return OfflinePlan(days, peers, extra={k: v for k, v in raw.items() if k not in ("days", "peers")})


def parse_sites(raw: object) -> SitesPlan:
    if raw is None:
        return SitesPlan()
    if not isinstance(raw, dict):
        raise ConfigError("`sites` must be a table")
    enabled, origins = raw.get("enabled"), raw.get("origins", [ATLAS_SITE])
    if enabled is not None and not isinstance(enabled, bool):
        raise ConfigError("`sites.enabled` must be true or false")
    if not isinstance(origins, list) or not all(isinstance(o, str) and site_origin_ok(o) for o in origins):
        raise ConfigError("`sites.origins` must be a list of addresses such as https://games.example.org")
    if len(origins) > SITES_MOST:
        raise ConfigError(f"`sites.origins` holds {SITES_MOST} addresses at most")
    extra = {k: v for k, v in raw.items() if k not in ("enabled", "origins")}
    return SitesPlan(enabled, tuple(dict.fromkeys(origins)), extra)


def parse_telemetry(raw: object) -> TelemetryPlan:
    if raw is None:
        return TelemetryPlan()
    if not isinstance(raw, dict):
        raise ConfigError("`telemetry` must be a table")
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError("`telemetry.enabled` must be true or false")
    sections = raw.get("sections", list(TELEMETRY_SECTIONS))
    if not isinstance(sections, list) or not sections or any(s not in TELEMETRY_SECTIONS for s in sections):
        raise ConfigError(f"`telemetry.sections` must list one or more of {', '.join(TELEMETRY_SECTIONS)}")
    days = raw.get("days", TelemetryPlan().days)
    if isinstance(days, bool) or not isinstance(days, int) or not 30 <= days <= 366:
        raise ConfigError("`telemetry.days` must be a number from 30 to 366")
    messages = raw.get("messages", True)
    if not isinstance(messages, bool):
        raise ConfigError("`telemetry.messages` must be true or false")
    history = raw.get("history", True)
    if not isinstance(history, bool):
        raise ConfigError("`telemetry.history` must be true or false")
    kept, (least, most) = raw.get("history_days", TelemetryPlan().history_days), HISTORY_DAYS
    if isinstance(kept, bool) or not isinstance(kept, int) or not (kept == 0 or least <= kept <= most):
        raise ConfigError(f"`telemetry.history_days` must be a number from {least} to {most}, or 0 for no end")
    rankings = raw.get("rankings", True)
    if not isinstance(rankings, bool):
        raise ConfigError("`telemetry.rankings` must be true or false")
    accounts, (fewest, top) = raw.get("rankings_accounts", TelemetryPlan().rankings_accounts), RANKING_ACCOUNTS
    if isinstance(accounts, bool) or not isinstance(accounts, int) or not fewest <= accounts <= top:
        raise ConfigError(f"`telemetry.rankings_accounts` must be a number from {fewest} to {top}")
    kinds = raw.get("rankings_kinds", list(RANKINGS))
    if not isinstance(kinds, list) or not kinds or any(k not in RANKINGS for k in kinds):
        raise ConfigError(f"`telemetry.rankings_kinds` must list one or more of {', '.join(RANKINGS)}")
    without = raw.get("rankings_without", [])
    if not isinstance(without, list) or not all(isinstance(t, str) and _TITLE_ID.fullmatch(t) for t in without):
        raise ConfigError("`telemetry.rankings_without` must list title ids, of 16 hexadecimal digits")
    required, proposed = (_choices(raw, name) for name in ("required", "proposed"))
    if set(required) & set(proposed):
        raise ConfigError("`telemetry.required` and `telemetry.proposed` must not name the same choice")
    if required and not set(required) & set(TELEMETRY_MAIN_USES):
        raise ConfigError(f"`telemetry.required` must name one of {', '.join(TELEMETRY_MAIN_USES)} at least")
    refused = _choices(raw, "refused")
    if set(refused) - set(TELEMETRY_REFUSABLE):
        raise ConfigError(f"`telemetry.refused` must list some of {', '.join(TELEMETRY_REFUSABLE)}")
    known = {f.name for f in fields(TelemetryPlan)} - {"extra"}
    extra = {k: v for k, v in raw.items() if k not in known}
    return TelemetryPlan(
        enabled,
        tuple(s for s in TELEMETRY_SECTIONS if s in sections),
        days,
        messages,
        history,
        kept,
        rankings,
        accounts,
        tuple(k for k in RANKINGS if k in kinds),
        tuple(dict.fromkeys(t.upper() for t in without)),
        required,
        proposed,
        _held_from(raw.get("held_from")),
        refused,
        extra=extra,
    )


def _choices(raw: dict[str, Any], name: str) -> tuple[str, ...]:
    said = raw.get(name, [])
    if not isinstance(said, list) or any(c not in TELEMETRY_CHOICES for c in said):
        raise ConfigError(f"`telemetry.{name}` must list some of {', '.join(TELEMETRY_CHOICES)}")
    return tuple(c for c in TELEMETRY_CHOICES if c in said)


def _held_from(said: object) -> str | None:
    """`telemetry.held_from` as the file keeps it, a time in UTC to the second; None without one."""
    if said is None or said == "":
        return None
    when = said if isinstance(said, datetime) else None
    if isinstance(said, str):
        try:
            when = datetime.fromisoformat(said)
        except ValueError:
            when = None
    if when is None or when.tzinfo is None:
        raise ConfigError("`telemetry.held_from` must be a time with its zone, such as 2027-03-01T00:00:00Z")
    return f"{when.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}"


def parse_account_pages(raw: object) -> AccountPages:
    if raw is None:
        return AccountPages()
    if not isinstance(raw, dict):
        raise ConfigError("`account_pages` must be a table")
    enabled, days = raw.get("enabled", True), raw.get("activity_days", 30)
    if not isinstance(enabled, bool):
        raise ConfigError("`account_pages.enabled` must be true or false")
    if isinstance(days, bool) or not isinstance(days, int) or not 0 <= days <= ACTIVITY_DAYS:
        raise ConfigError(f"`account_pages.activity_days` must be a number of days from 0 to {ACTIVITY_DAYS}")
    return AccountPages(enabled, days, {k: v for k, v in raw.items() if k not in {"enabled", "activity_days"}})


def parse_two_factor(raw: object) -> TwoFactor:
    if raw is None:
        return TwoFactor()
    if not isinstance(raw, dict):
        raise ConfigError("`two_factor` must be a table")
    required, days, starts = raw.get("required", "nobody"), raw.get("days", 14), raw.get("starts")
    if required not in SECOND_FOR:
        raise ConfigError('`two_factor.required` must be "nobody", "operators" or "everyone"')
    if isinstance(days, bool) or not isinstance(days, int) or not 0 <= days <= SECOND_DAYS:
        raise ConfigError(f"`two_factor.days` must be a number of days from 0 to {SECOND_DAYS}")
    try:
        day = date.fromisoformat(starts) if isinstance(starts, str) else starts
    except ValueError:
        day = starts
    if day is not None and type(day) is not date:
        raise ConfigError("`two_factor.starts` must be a day, like 2027-01-31")
    return TwoFactor(required, days, day, {k: v for k, v in raw.items() if k not in {"required", "days", "starts"}})


def parse_api(raw: object) -> ApiPlan:
    if raw is None:
        return ApiPlan()
    if not isinstance(raw, dict):
        raise ConfigError("`api` must be a table")
    enabled, lan_only = raw.get("enabled", False), raw.get("lan_only", True)
    for key, value in (("enabled", enabled), ("lan_only", lan_only)):
        if not isinstance(value, bool):
            raise ConfigError(f"`api.{key}` must be true or false")
    rights = parse_list(raw.get("member_rights"), "api.member_rights")
    # The name it had before one right for each action. To remove, with `rename_api_rights`, after the first release.
    rights = ["requests.ask" if right == "requests.write" else right for right in rights]
    if unknown := sorted(set(rights) - set(MEMBER_RIGHTS)):
        raise ConfigError(f"`api.member_rights` takes {', '.join(MEMBER_RIGHTS)}, not {', '.join(unknown)}")
    known = {"enabled", "lan_only", "member_rights"}
    return ApiPlan(enabled, lan_only, ordered(rights), {k: v for k, v in raw.items() if k not in known})


@dataclass(slots=True)
class CachePlan:
    """The games of the shops kept on the bridge's own disk (`[cache]`)."""

    enabled: bool = True
    gib: int = 0  # the room they may take; 0: a fifth of what is free
    directory: str | None = None  # None: `cache` in the state folder
    extra: dict[str, Any] = field(default_factory=dict)
    ahead: bool = True  # the updates many consoles will ask for are read before they do
    # What is read before anybody asks is between these hours of the machine's local time; the same twice: at any hour.
    ahead_from: int = 1
    ahead_to: int = 7

    def table(self) -> dict[str, Any]:
        table = {
            **self.extra,
            "enabled": self.enabled,
            "gib": self.gib,
            "ahead": self.ahead,
            "ahead_from": self.ahead_from,
            "ahead_to": self.ahead_to,
        }
        if self.directory is not None:
            table["directory"] = self.directory
        return table


#: The fastest line one may declare, in Mb/s.
LINE_MBPS = 1_000_000
#: The longest name of a network, in characters, and how many ranges of addresses may have one.
NETWORK_NAME, NETWORK_RANGES = 40, 200
#: The most room the games of the shops may be given, in GiB.
CACHE_GIB = 1_000_000


def parse_cache(raw: object) -> CachePlan:
    if raw is None:
        return CachePlan()
    if not isinstance(raw, dict):
        raise ConfigError("`cache` must be a table")
    enabled, gib, directory = raw.get("enabled", True), raw.get("gib", 0), raw.get("directory")
    if not isinstance(enabled, bool):
        raise ConfigError("`cache.enabled` must be true or false")
    if isinstance(gib, bool) or not isinstance(gib, int) or not 0 <= gib <= CACHE_GIB:
        raise ConfigError(f"`cache.gib` must be a whole number from 0 to {CACHE_GIB}")
    if directory is not None and (
        not isinstance(directory, str) or "\0" in directory or not Path(directory.strip()).is_absolute()
    ):
        raise ConfigError("`cache.directory` must be the whole path of a folder")
    ahead, hours = raw.get("ahead", True), (raw.get("ahead_from", 1), raw.get("ahead_to", 7))
    if not isinstance(ahead, bool):
        raise ConfigError("`cache.ahead` must be true or false")
    for key, hour in zip(("ahead_from", "ahead_to"), hours, strict=True):
        if isinstance(hour, bool) or not isinstance(hour, int) or not 0 <= hour <= 23:
            raise ConfigError(f"`cache.{key}` must be an hour from 0 to 23")
    known = {"enabled", "gib", "directory", "ahead", "ahead_from", "ahead_to"}
    extra = {k: v for k, v in raw.items() if k not in known}
    return CachePlan(enabled, gib, directory.strip() if isinstance(directory, str) else None, extra, ahead, *hours)


@dataclass(slots=True)
class LimitsPlan:
    """How fast the consoles may take their games (`[limits]`), in Mb/s; 0: no limit. None of them by default."""

    total_mbps: int = 0  # all of them together
    account_mbps: int = 0  # the consoles of an account together
    console_mbps: int = 0
    shops_mbps: int = 0  # what is read at the shops while consoles download
    # `{"start": "18:00", "end": "23:00", "mbps": 160}`: all of them together, by the clock of the machine.
    hours: list[dict[str, Any]] = field(default_factory=list)
    places: dict[str, int] = field(default_factory=dict)  # by the name of a network
    extra: dict[str, Any] = field(default_factory=dict)

    def table(self) -> dict[str, Any]:
        table = dict(self.extra) | {key: getattr(self, key) for key in LIMITS if getattr(self, key)}
        if self.hours:
            table["hours"] = [dict(one) for one in self.hours]
        if self.places:
            table["places"] = dict(self.places)
        return table


LIMITS = ("total_mbps", "account_mbps", "console_mbps", "shops_mbps")
#: Bytes a second in one Mb/s.
MBPS = 125_000
#: The most stretches of the day with a limit of their own.
LIMIT_HOURS = 12


def parse_limits(raw: object) -> LimitsPlan:
    if raw is None:
        return LimitsPlan()
    if not isinstance(raw, dict):
        raise ConfigError("`limits` must be a table")

    def mbps(value: object, key: str, least: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or not least <= value <= LINE_MBPS:
            raise ConfigError(f"`limits.{key}` must be a whole number from {least} to {LINE_MBPS}")
        return value

    plan = LimitsPlan()
    for key in LIMITS:
        setattr(plan, key, mbps(raw.get(key, 0), key, 0))
    hours, places = raw.get("hours", []), raw.get("places", {})
    if not isinstance(hours, list) or not all(isinstance(one, dict) for one in hours) or len(hours) > LIMIT_HOURS:
        raise ConfigError(f"`limits.hours` must be a list of {LIMIT_HOURS} tables at most")
    for one in hours:
        times = [one.get("start"), one.get("end")]
        if not all(isinstance(t, str) and re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", t) for t in times):
            raise ConfigError("`limits.hours` takes a `start` and an `end` such as 18:00")
        if times[0] == times[1]:
            raise ConfigError("`limits.hours`: a `start` and its `end` must differ")
        plan.hours.append({"start": times[0], "end": times[1], "mbps": mbps(one.get("mbps"), "hours.mbps", 1)})
    if not isinstance(places, dict):
        raise ConfigError("`limits.places` must be a table: the name of a network, and its limit")
    plan.places = {str(name): mbps(value, f"places.{name}", 1) for name, value in places.items()}
    plan.extra = {k: v for k, v in raw.items() if k not in {*LIMITS, "hours", "places"}}
    return plan


@dataclass(slots=True)
class QueuePlan:
    """The waiting line (`[queue]`, line.py): some consoles download well while the others wait their turn."""

    mode: str = "auto"  # one of QUEUE_MODES
    consoles: int = 20  # at once, in the mode "fixed"
    least_mbps: int = 32  # what each console has at least, in Mb/s: under that, the next one waits
    turn_minutes: int = 20  # after which a console with much left goes behind, when others wait
    keep_minutes: int = 15  # a place is kept for a console that says nothing
    small_mib: int = 256  # files up to that size never wait
    small_percent: int = 10  # of what the server can send, for them while others wait
    passes_a_week: int = 0  # fast passes each account may use by itself
    pass_percent: int = 50  # of the turns, the most that go to the passes while others wait
    tell_place: bool = True  # each console is told its place and about how long
    extra: dict[str, Any] = field(default_factory=dict)

    def table(self) -> dict[str, Any]:
        usual = QueuePlan()
        keys = ("mode", *QUEUE_BOUNDS, "tell_place")
        return dict(self.extra) | {key: getattr(self, key) for key in keys if getattr(self, key) != getattr(usual, key)}


#: `auto`: the line opens when the server's line is full; `fixed`: past a number of consoles; `off`: never.
QUEUE_MODES = ("auto", "fixed", "off")
QUEUE_BOUNDS = {
    "consoles": (1, 10_000),
    "least_mbps": (1, 1000),
    "turn_minutes": (5, 1440),
    "keep_minutes": (5, 1440),
    "small_mib": (0, 4096),
    "small_percent": (1, 50),
    "passes_a_week": (0, 1000),
    "pass_percent": (25, 67),
}


def parse_queue(raw: object) -> QueuePlan:
    if raw is None:
        return QueuePlan()
    if not isinstance(raw, dict):
        raise ConfigError("`queue` must be a table")
    plan = QueuePlan()
    plan.mode = raw.get("mode", plan.mode)
    if plan.mode not in QUEUE_MODES:
        raise ConfigError('`queue.mode` must be "auto", "fixed" or "off"')
    for key, (least, most) in QUEUE_BOUNDS.items():
        value = raw.get(key, getattr(plan, key))
        if isinstance(value, bool) or not isinstance(value, int) or not least <= value <= most:
            raise ConfigError(f"`queue.{key}` must be a whole number from {least} to {most}")
        setattr(plan, key, value)
    plan.tell_place = raw.get("tell_place", True)
    if not isinstance(plan.tell_place, bool):
        raise ConfigError("`queue.tell_place` must be true or false")
    plan.extra = {k: v for k, v in raw.items() if k not in {"mode", *QUEUE_BOUNDS, "tell_place"}}
    return plan


def parse_feeds(raw: object) -> FeedsPlan:
    if raw is None:
        return FeedsPlan()
    if not isinstance(raw, dict):
        raise ConfigError("`feeds` must be a table")
    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ConfigError("`feeds.enabled` must be true or false")
    return FeedsPlan(enabled, {k: v for k, v in raw.items() if k != "enabled"})


#: The services whose switch is kept in `[services]`.
SWITCHED = (
    *("games", "wishes", "cheats", "homebrew", "homebrew-lists", "github"),
    *("downloads", "mirrors"),
    *("household", "family"),
    *("between", "bridges", "companions", "standby"),
)


def parse_switches(raw: object) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError("`services` must be a table")
    for key in SWITCHED:
        if not isinstance(raw.get(key, True), bool):
            raise ConfigError(f"`services.{key}` must be true or false")
    if not isinstance(raw.get("chosen", False), bool):
        raise ConfigError("`services.chosen` must be true or false")
    return dict(raw)


BACKUP_EVERY = ("daily", "weekly")


def parse_offsite(raw: object) -> Offsite | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ConfigError("`backup.offsite` must be a table")
    kind = raw.get("kind")
    if kind not in remote.KINDS:
        raise ConfigError('`backup.offsite.kind` must be "s3", "webdav" or "sftp"')
    try:
        url = remote.checked_url(kind, str(raw.get("url", "")))
    except ValueError as error:
        forms = {"s3": "https://host/bucket/folder", "webdav": "https://host/folder", "sftp": "sftp://host/folder"}
        raise ConfigError(f"`backup.offsite.url` must be {forms[kind]}, with no user or password in it") from error
    texts: dict[str, str | None] = {}
    for key in ("user", "region", "pin", "host_key", "secret_env"):
        value = raw.get(key)
        if value is not None and (not isinstance(value, str) or any(c in value for c in "\r\n\0")):
            raise ConfigError(f"`backup.offsite.{key}` must be a text")
        texts[key] = value.strip() if value and value.strip() else None
    keep = raw.get("keep", 7)
    if isinstance(keep, bool) or not isinstance(keep, int) or not 1 <= keep <= 365:
        raise ConfigError("`backup.offsite.keep` must be a number of copies from 1 to 365")
    agreed = raw.get("agreed", [])
    if not isinstance(agreed, list) or not all(isinstance(a, str) for a in agreed):
        raise ConfigError("`backup.offsite.agreed` must be a list of addresses")
    known = {"kind", "url", "user", "region", "keep", "pin", "host_key", "agreed", "secret_env"}
    return Offsite(
        kind,
        url,
        texts["user"] or "",
        texts["region"] or "us-east-1",
        keep,
        texts["pin"],
        texts["host_key"],
        tuple(agreed),
        texts["secret_env"],
        {k: v for k, v in raw.items() if k not in known},
    )


def parse_backup(raw: object) -> BackupPlan:
    if raw is None:
        return BackupPlan()
    if not isinstance(raw, dict):
        raise ConfigError("`backup` must be a table")
    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ConfigError("`backup.enabled` must be true or false")
    every = raw.get("every", "daily")
    if every not in BACKUP_EVERY:
        raise ConfigError('`backup.every` must be "daily" or "weekly"')
    hour = raw.get("hour", 3)
    if isinstance(hour, bool) or not isinstance(hour, int) or not 0 <= hour <= 23:
        raise ConfigError("`backup.hour` must be an hour from 0 to 23")
    keep = raw.get("keep", 7)
    if isinstance(keep, bool) or not isinstance(keep, int) or not 1 <= keep <= 365:
        raise ConfigError("`backup.keep` must be a number of archives from 1 to 365")
    directory = raw.get("directory")
    if directory is not None and (not isinstance(directory, str) or not directory.strip() or "\0" in directory):
        raise ConfigError("`backup.directory` must be a folder")
    key = raw.get("key")
    if key is not None:
        try:
            key = checked_public(key if isinstance(key, str) else "")
        except AgeError as error:
            raise ConfigError("`backup.key` must be the public recovery key (age1…)") from error
    app_backups = raw.get("app_backups", True)
    if not isinstance(app_backups, bool):
        raise ConfigError("`backup.app_backups` must be true or false")
    known = {"enabled", "every", "hour", "keep", "directory", "key", "app_backups", "offsite"}
    return BackupPlan(
        enabled,
        every,
        hour,
        keep,
        directory.strip() if isinstance(directory, str) else None,
        {k: v for k, v in raw.items() if k not in known},
        key,
        app_backups,
        parse_offsite(raw.get("offsite")),
    )


@dataclass(frozen=True, slots=True)
class HomebrewRepo:
    """A GitHub repository whose releases are served as homebrew (see releases.py)."""

    repo: str  # owner/name
    asset: str | None = None  # a pattern naming the asset to serve, when the release has several
    kind: str | None = None  # app, game, port, emulator, tool, overlay, sysmodule or theme
    prerelease: bool = False  # True: the latest release counts even when it is marked as a pre-release
    approve: bool = False  # True: a new version waits for a person before the consoles get it


#: The homebrew source every bridge starts with (https://github.com/boreale-labs/Bivouac).
BIVOUAC = "https://boreale-labs.github.io/Bivouac/api/1/source.json"
HOMEBREW_MODES = ("chosen", "all")


@dataclass(frozen=True, slots=True)
class HomebrewSource:
    """A homebrew source in the open format (see open_source.py), read once a day and known by its address."""

    url: str
    enabled: bool = True  # False: it stays in the list, and is neither read nor served
    mode: str = "chosen"  # chosen: what an administrator ticked; all: everything `level` and `risky` let through
    level: str = "trail"  # with `all`, the lowest level served, or "" for any
    risky: bool = False  # with `all`: also the homebrew with a known risk
    consoles: tuple[str, ...] = ()  # switch, switch2; none: both
    local: bool = False  # its host is a machine of this network: agreed to when it was added

    def table(self) -> dict[str, Any]:
        """As the settings file says it: what is not the default."""
        table: dict[str, Any] = {"url": self.url}
        for key in ("enabled", "mode", "level", "risky", "local"):
            if getattr(self, key) != type(self).__dataclass_fields__[key].default:
                table[key] = getattr(self, key)
        if self.consoles:
            table["consoles"] = list(self.consoles)
        return table


#: Where a file of the arrival folder is filed, under the destination folder (`InboxPlan.template`).
INBOX_TEMPLATE = "{name}/{name} [{app_id}][v{version}].{ext}"
_INBOX_FIELDS = ("name", "title_id", "app_id", "version", "type", "console", "ext")


@dataclass(frozen=True, slots=True)
class InboxPlan:
    """The arrival folder (`[inbox]`, inbox.py): what a person drops in `path` is checked, named and filed in `to`, a
    folder source open to changes. Off without the table."""

    path: Path
    to: str
    #: Seconds a file stays unchanged before it is taken for copied.
    wait: int = 120
    template: str = INBOX_TEMPLATE
    #: `auto` files what is ready; `ask` shows what would be done and waits for a click.
    mode: str = "auto"
    #: The keys of the table this version does not know, kept to be written back.
    extra: dict[str, Any] = field(default_factory=dict)

    def table(self) -> dict[str, Any]:
        table = {**self.extra, "path": str(self.path), "to": self.to}
        if self.wait != 120:
            table["wait"] = self.wait
        if self.template != INBOX_TEMPLATE:
            table["template"] = self.template
        if self.mode != "auto":
            table["mode"] = self.mode
        return table


def _inbox_template(raw: object) -> str:
    if not isinstance(raw, str) or len(raw) > 400:
        raise ConfigError("`inbox.template` must be a path of at most 400 characters")
    parts = raw.split("/")
    if "\\" in raw or any(part in ("", ".", "..") or part.startswith(".") for part in parts):
        raise ConfigError("`inbox.template` must be a relative path, without `..`, `\\` or hidden names")
    rest = raw
    for name in _INBOX_FIELDS:
        rest = rest.replace("{" + name + "}", "")
    if "{" in rest or "}" in rest:
        raise ConfigError("`inbox.template` knows {" + "}, {".join(_INBOX_FIELDS) + "}")
    last = parts[-1]
    if "[{app_id}]" not in last or "[v{version}]" not in last or not last.endswith(".{ext}"):
        raise ConfigError("the name `inbox.template` gives a file needs [{app_id}], [v{version}] and ends in .{ext}")
    return raw


def _within(one: Path, other: Path) -> bool:
    """Whether a folder is the other or lies under it, by their names."""
    a, b = (Path(os.path.normcase(os.path.abspath(p))) for p in (one, other))
    return a.is_relative_to(b)


def parse_inbox(raw: object, sources: list[Source]) -> InboxPlan | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ConfigError("`inbox` must be a table")
    path, to, wait = raw.get("path"), raw.get("to"), raw.get("wait", 120)
    if not isinstance(path, str) or not os.path.isabs(path):
        raise ConfigError("`inbox.path` must be the full path of a folder")
    folders = {s.id: s for s in sources if isinstance(s, FolderSource)}
    target = folders.get(to) if isinstance(to, str) else None
    if target is None or not target.writable:
        raise ConfigError("`inbox.to` must be the id of a folder source with `writable = true`")
    for source in folders.values():
        if _within(Path(path), source.path) or _within(source.path, Path(path)):
            raise ConfigError(f"`inbox.path` and the folder of source {source.id!r} must not contain one another")
    if isinstance(wait, bool) or not isinstance(wait, int) or not 30 <= wait <= 3600:
        raise ConfigError("`inbox.wait` must be a number of seconds from 30 to 3600")
    mode = raw.get("mode", "auto")
    if mode not in ("auto", "ask"):
        raise ConfigError("`inbox.mode` must be `auto` or `ask`")
    extra = {k: v for k, v in raw.items() if k not in ("path", "to", "wait", "template", "mode")}
    template = _inbox_template(raw.get("template", INBOX_TEMPLATE))
    return InboxPlan(Path(path), target.id, wait, template, mode, extra)


@dataclass(slots=True)
class Config:
    uid: str
    name: str = DEFAULT_NAME
    # Megabytes per second read from a shop that is hashed over the network (0: no limit).
    remote_rate: float = 10.0
    # False: every route that serves the library needs a paired device. True: anyone who can reach the server reads it.
    public: bool = False
    # True: the administration pages answer only to addresses of the local network (and the machine itself).
    admin_lan_only: bool = True
    # Lantern in plain HTTP on the local network (spec § 2.6): off until the owner asks.
    plain_http: bool = False
    # True: the administration pages add a developer page (requests, raw JSON, timings). Off by default.
    developer: bool = False
    # True: titles get their genres, developer and publisher from Atlas (a public file fetched once a day).
    atlas: bool = True
    # True: the covers and artworks Atlas names are taken from IGDB once by the bridge and served from its own
    # origin (the client never calls IGDB). Needs `atlas`. The images stay in a folder of at most this many MiB.
    atlas_images: bool = True
    atlas_images_mib: int = 512
    # True: the bridge asks Nlib (api.nlib.cc) for the eShop's description and screenshots of each Switch game it
    # serves and no source describes, one game at a time, and serves them from its own origin. Off by default: a
    # third party then learns which games the library holds. The screenshots stay in a folder of at most this
    # many MiB; with the setting off the folder is removed.
    nlib: bool = False
    nlib_mib: int = 1024
    # True: /metrics answers, in the Prometheus text format, to addresses of the local network. Off by default.
    metrics: bool = False
    # Networks (`192.168.1.0/24`) the administration pages answer to, instead of every private address. Empty: the
    # private and loopback addresses. Loopback always may.
    admin_allow: list[str] = field(default_factory=list)
    # Names the administration pages answer to (the `Host` header). Empty: addresses, one-word names and local ones.
    admin_hosts: list[str] = field(default_factory=list)
    # Reverse proxies whose `X-Forwarded-For` and `X-Forwarded-Proto` are believed, as networks.
    trusted_proxies: list[str] = field(default_factory=list)
    # The key of the HTTPS certificate the proxy serves, whose short fingerprint the approval page shows next to the
    # code (spec § 5.3): the PEM file, read again each time, or the SHA-256 of the key (hex). One or the other.
    tls_certificate: str | None = None
    tls_spki: str | None = None
    # A message for people, which the Lantern apps show in their catalog (the handshake's `motd`). None: no message.
    motd: str | None = None
    # What the server says of itself (its provider, a text, a logo, addresses): nothing by default.
    about: About = field(default_factory=About)
    mqtt: Mqtt | None = None
    # The scheduled backup: off by default.
    backup: BackupPlan = field(default_factory=BackupPlan)
    # The games of the shops, kept here once a console asked for them: on by default.
    cache: CachePlan = field(default_factory=CachePlan)
    # The accounts' own pages.
    account_pages: AccountPages = field(default_factory=AccountPages)
    two_factor: TwoFactor = field(default_factory=TwoFactor)
    # Who reads the status page of the services (one of STATUS_READERS). The operators always do.
    status_page: str = "accounts"
    # The API for scripts and other tools: off by default.
    api: ApiPlan = field(default_factory=ApiPlan)
    feeds: FeedsPlan = field(default_factory=FeedsPlan)
    # `[services]`: the services turned off that have no settings of their own, by their key (see services.py).
    # One that is not named is on. What this version does not know is kept to be written back.
    switches: dict[str, Any] = field(default_factory=dict)
    messages: Messages = field(default_factory=Messages)
    saves: GameSaves = field(default_factory=GameSaves)
    app_backups: AppBackups = field(default_factory=AppBackups)
    play_time: PlayTime = field(default_factory=PlayTime)
    # What people may ask for.
    requests: GameRequestsPlan = field(default_factory=GameRequestsPlan)
    # What people may send to their own consoles.
    pickups: PickupsPlan = field(default_factory=PickupsPlan)
    # What the consoles may still take while this bridge is down.
    offline: OfflinePlan = field(default_factory=OfflinePlan)
    # The web sites a person may send their list of games to.
    sites: SitesPlan = field(default_factory=SitesPlan)
    telemetry: TelemetryPlan = field(default_factory=TelemetryPlan)
    # E-mail: off by default.
    mail: MailPlan = field(default_factory=MailPlan)
    # Sign-in through a trusted proxy or an OpenID Connect provider; None: the operators' passwords only.
    sign_in: SignIn | None = None
    # Megabytes free on the volume of the state below which the health says to look (it fails below 20).
    low_disk_mb: int = 500
    # What the server's own connection can send, in Mb/s, for the page of the network; 0: unknown. It limits nothing.
    line_mbps: int = 0
    # What the operator calls the networks the consoles download from, by range (`192.168.20.0/24` -> `Club`).
    networks: dict[str, str] = field(default_factory=dict)
    # How fast the consoles may take their games: as fast as they can by default.
    limits: LimitsPlan = field(default_factory=LimitsPlan)
    # When some of them wait their turn: by itself, once the line is full.
    queue: QueuePlan = field(default_factory=QueuePlan)
    # Files hashed at once, from the folders (0: the machine decides, see `hashing.workers`). Hashing is the SHA-256
    # of OpenSSL, which already uses the processor's own instructions; more files at once use more cores.
    hash_threads: int = 0
    # Threads nsz compresses with (0: its own choice, every logical core for a block compression).
    compress_threads: int = 0
    # True: the bridge reads GitHub's latest release once a day and says on the overview when newer. On by default.
    update_check: bool = True
    # True: the bridge answers the network's "who is there" (a datagram on UDP 47115 and DNS-SD `_lantern._tcp`, spec
    # § 4.1) so a console or a phone finds it without typing an address. On by default; it says only the name and uid.
    announce: bool = True
    # The HTTPS port clients are told to use: the reverse proxy's, not the one the bridge listens on.
    announce_port: int = 443
    # An address that gets a short text when something needs a person (a source down or back, a newer release): an
    # ntfy topic, a Gotify or Home Assistant notify hook, any tool that takes a POST. None: no call.
    notify: str | None = None
    sources: list[Source] = field(default_factory=list)
    # The arrival folder: off without it.
    inbox: InboxPlan | None = None
    # GitHub repositories whose releases are served as homebrew, and the environment variable holding a GitHub token
    # (optional: without it GitHub allows 60 reads an hour, with it 5 000).
    homebrew: list[HomebrewRepo] = field(default_factory=list)
    # The homebrew sources read once a day, each offering what the administrators choose of it. Bivouac is always one.
    homebrew_sources: list[HomebrewSource] = field(default_factory=lambda: [HomebrewSource(BIVOUAC)])
    github_token_env: str | None = None
    # Everything this version does not know, kept to be written back.
    _extra: dict[str, Any] = field(default_factory=dict, repr=False)
    _extra_sources: dict[str, dict[str, Any]] = field(default_factory=dict, repr=False)

    @property
    def shares_lists(self) -> bool:
        """Whether people may send a web site their list of games: as the operator chose, else only when the library
        is open to everyone anyway."""
        return self.public if self.sites.enabled is None else self.sites.enabled

    def left(self, key: str) -> Any:
        """What the file holds under a key this version no longer has, for what replaces it; None when it does not."""
        return self._extra.get(key)

    def drop(self, key: str) -> None:
        """That key leaves the file the next time it is written."""
        self._extra.pop(key, None)

    def offers(self, key: str) -> bool:
        """Whether the switch of `[services]` leaves a service on."""
        return self.switches.get(key, True) is not False

    @property
    def chosen(self) -> bool:
        """Whether somebody said what this bridge is for, in the setup guide (`services.chosen`)."""
        return self.switches.get("chosen") is True

    def note_chosen(self) -> None:
        self.switches = {**self.switches, "chosen": True}

    def switch(self, key: str, on: bool) -> None:
        self.switches = {k: v for k, v in self.switches.items() if k != key} | ({} if on else {key: False})

    def to_toml(self) -> str:
        data = deepcopy(self._extra)
        data["schema"] = SCHEMA
        data["uid"] = self.uid
        data["name"] = self.name
        data["remote_rate"] = self.remote_rate
        data["public"] = self.public
        data["admin_lan_only"] = self.admin_lan_only
        if self.plain_http:
            data["plain_http"] = True
        data["developer"] = self.developer
        data["atlas"] = self.atlas
        data["atlas_images"] = self.atlas_images
        data["atlas_images_mib"] = self.atlas_images_mib
        data["nlib"] = self.nlib
        data["nlib_mib"] = self.nlib_mib
        data["metrics"] = self.metrics
        data["status_page"] = self.status_page
        data["update_check"] = self.update_check
        data["announce"] = self.announce
        data["announce_port"] = self.announce_port
        data["low_disk_mb"] = self.low_disk_mb
        if self.line_mbps:
            data["line_mbps"] = self.line_mbps
        if self.networks:
            names = dict.fromkeys(self.networks.values())
            data["networks"] = [{"name": n, "ranges": [r for r, of in self.networks.items() if of == n]} for n in names]
        if self.limits != LimitsPlan():
            data["limits"] = self.limits.table()
        if queue := self.queue.table():
            data["queue"] = queue
        if self.hash_threads:
            data["hash_threads"] = self.hash_threads
        if self.compress_threads:
            data["compress_threads"] = self.compress_threads
        for key in ("admin_allow", "admin_hosts", "trusted_proxies"):
            if getattr(self, key):
                data[key] = list(getattr(self, key))
        for key in ("tls_certificate", "tls_spki", "motd"):
            if getattr(self, key) is not None:
                data[key] = getattr(self, key)
        if about := self.about.table():
            data["about"] = about
        if self.mqtt is not None:
            data["mqtt"] = self.mqtt.table()
        if self.backup != BackupPlan():
            data["backup"] = self.backup.table()
        data["cache"] = self.cache.table()
        data["account_pages"] = self.account_pages.table()
        if self.two_factor != TwoFactor():
            data["two_factor"] = self.two_factor.table()
        if self.api != ApiPlan():
            data["api"] = self.api.table()
        if self.feeds != FeedsPlan():
            data["feeds"] = self.feeds.table()
        if self.switches:
            data["services"] = dict(self.switches)
        data["messages"] = self.messages.table()
        if self.saves != GameSaves():
            data["saves"] = self.saves.table()
        data["app_backups"] = self.app_backups.table()
        if play_time := self.play_time.table():
            data["play_time"] = play_time
        data["requests"] = self.requests.table()
        data["pickups"] = self.pickups.table()
        data["offline"] = self.offline.table()
        if self.sites != SitesPlan():
            data["sites"] = self.sites.table()
        data["telemetry"] = self.telemetry.table()
        if self.mail != MailPlan():
            data["mail"] = self.mail.table()
        if self.sign_in is not None:
            data["sign_in"] = deepcopy(self.sign_in.table)
        if self.notify is not None:
            data["notify"] = self.notify
        if self.github_token_env is not None:
            data["github_token_env"] = self.github_token_env
        if self.homebrew:
            data["homebrew"] = [
                {
                    "repo": r.repo,
                    **({"asset": r.asset} if r.asset else {}),
                    **({"kind": r.kind} if r.kind else {}),
                    **({"prerelease": True} if r.prerelease else {}),
                    **({"approve": True} if r.approve else {}),
                }
                for r in self.homebrew
            ]
        if self.homebrew_sources != [HomebrewSource(BIVOUAC)]:
            data["homebrew_sources"] = [one.table() for one in self.homebrew_sources]
        if self.inbox is not None:
            data["inbox"] = self.inbox.table()
        data["sources"] = [{**self._extra_sources.get(s.id, {}), **_source_table(s)} for s in self.sources]
        return tomli_w.dumps(data)


def _source_table(source: Source) -> dict[str, Any]:
    if isinstance(source, FolderSource):
        folder: dict[str, Any] = {"id": source.id, "kind": "folder", "path": str(source.path)}
        if source.writable:
            folder["writable"] = True
        if source.slow:
            folder["slow"] = True
        return folder
    table: dict[str, Any] = {"id": source.id, "kind": kind_of(source), "url": source.url}
    if isinstance(source, RommSource) and source.token_env is not None:
        table["token_env"] = source.token_env
    if isinstance(source, RommSource) and not source.files:
        table["files"] = False
    if source.user is not None:
        table["user"] = source.user
    if source.password_env is not None:
        table["password_env"] = source.password_env
    if source.hauth_env is not None:
        table["hauth_env"] = source.hauth_env
    if source.pin_spki is not None:
        table["pin_spki"] = source.pin_spki
    if source.refuse_spki is not None:
        table["refuse_spki"] = source.refuse_spki
    if isinstance(source, LanternSource) and source.mirror is not None:
        table["mirror"] = source.mirror
    if isinstance(source, LanternSource) and source.copies is not None:
        table["copies"] = source.copies
    if isinstance(source, LanternSource) and source.friend:
        table["friend"] = True
    if isinstance(source, LanternSource) and source.companion:
        table["companion"] = True
    if isinstance(source, S3Source) and source.region != "us-east-1":
        table["region"] = source.region
    if isinstance(source, SftpSource):
        if source.host_key is not None:
            table["host_key"] = source.host_key
        if source.key_file is not None:
            table["key_file"] = source.key_file
    if isinstance(source, StorageSource):
        if source.agreed:
            table["agreed"] = list(source.agreed)
        if source.read:
            table["read"] = True
    if isinstance(source, AerofoilSource) and source.index_key_file is not None:
        table["index_key_file"] = source.index_key_file
    if isinstance(source, AerofoilSource) and source.logins:
        table["logins"] = [
            {"account": x.account, "user": x.user, "password_env": x.password_env} for x in source.logins
        ]
    return table


def parse_list(raw: object, key: str, *, networks: bool = False) -> list[str]:
    """A list of texts: names, or (with `networks`) addresses and networks such as `192.168.1.0/24`."""
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(item, str) and item.strip() for item in raw):
        raise ConfigError(f"`{key}` must be a list of texts")
    items = [item.strip() for item in raw]
    if networks:
        from ipaddress import ip_network

        for item in items:
            try:
                ip_network(item, strict=False)
            except ValueError as error:
                raise ConfigError(f"`{key}`: {item!r} is not an address or a network (like 192.168.1.0/24)") from error
    return items


def network_range(text: str) -> str:
    """A range of addresses as the measurements see it: an address, or less than a /24 (/64 in IPv6), stands for the
    whole of it. ValueError when it is none."""
    from ipaddress import ip_network

    wide = ip_network(text.strip(), strict=False)
    least = 24 if wide.version == 4 else 64
    return str(wide if wide.prefixlen <= least else wide.supernet(new_prefix=least))


def parse_named_networks(raw: object) -> dict[str, str]:
    """`[[networks]]`: a `name` and its `ranges` -> the name of each range."""
    if raw is None:
        return {}
    if not isinstance(raw, list) or not all(isinstance(one, dict) for one in raw):
        raise ConfigError("`networks` must be a list of tables, each with a `name` and its `ranges`")
    names: dict[str, str] = {}
    for one in raw:
        name = one.get("name")
        if not isinstance(name, str) or not name.strip().isprintable() or not 0 < len(name.strip()) <= NETWORK_NAME:
            raise ConfigError(f"`networks`: a `name` must be a plain text of 1 to {NETWORK_NAME} characters")
        for item in parse_list(one.get("ranges"), "networks.ranges", networks=True):
            if (wide := network_range(item)) in names and names[wide] != name.strip():
                raise ConfigError(f"`networks`: {wide} has two names")
            names[wide] = name.strip()
    if len(names) > NETWORK_RANGES:
        raise ConfigError(f"`networks` holds {NETWORK_RANGES} ranges at most")
    return names


def parse_motd(raw: object) -> str | None:
    """The message of the day, tidied on one line, or None (an empty text is none)."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ConfigError("`motd` must be a text")
    text = " ".join(raw.split())
    if len(text) > MOTD_LENGTH or not text.isprintable():
        raise ConfigError(f"`motd` must be a plain text of {MOTD_LENGTH} characters at most")
    return text or None


NOT_A_MIRROR = "The address of a mirror is https, or http to an address of a private network."


def parse_tls(certificate: object, spki: object) -> tuple[str | None, str | None]:
    """Where the server's TLS key is read (`tls_certificate`, `tls_spki`)."""
    if certificate is not None and spki is not None:
        raise ConfigError("`tls_certificate` and `tls_spki` say the same thing: keep one")
    if certificate is not None and (not isinstance(certificate, str) or not Path(certificate).is_absolute()):
        raise ConfigError("`tls_certificate` must be the full path of a PEM file")
    if spki is not None:
        spki = parse_spki(spki, "`tls_spki`")
    return certificate, spki


def parse_spki(raw: object, what: str) -> str:
    """The SHA-256 of a certificate's key, in hexadecimal (colons are fine)."""
    spki = raw.replace(":", "").strip().lower() if isinstance(raw, str) else ""
    if not re.fullmatch(r"[0-9a-f]{64}", spki):
        raise ConfigError(f"{what} must be the SHA-256 of the key, 64 hexadecimal digits")
    return spki


def mirror_address(raw: object) -> str:
    """Where consoles reach this machine as a mirror: https, or http at an address of a private network."""
    address = raw.strip() if isinstance(raw, str) else ""
    try:
        parts = urlsplit(address)
        fine = len(address) <= 400 and mirror_ok(address) and not (parts.query or parts.fragment)
    except ValueError:
        fine = False
    if not fine:
        raise ConfigError(NOT_A_MIRROR)
    return f"{parts.scheme.lower()}://{parts.netloc}{parts.path.rstrip('/')}/"


def _certificate_keys(sid: str, raw: dict[str, Any]) -> tuple[str | None, str | None]:
    """The pinned and the refused key of a shop (`pin_spki`, `refuse_spki`)."""
    pin, refuse = (
        parse_spki(raw[key], f"source {sid!r}: `{key}`") if raw.get(key) is not None else None
        for key in ("pin_spki", "refuse_spki")
    )
    if (pin or refuse) and urlsplit(str(raw.get("url"))).scheme.lower() != "https":
        raise ConfigError(f"source {sid!r}: `pin_spki` and `refuse_spki` need an https address")
    if pin is not None and pin == refuse:
        raise ConfigError(f"source {sid!r}: the same key is pinned and refused")
    return pin, refuse


def parse_address(raw: object, key: str) -> str | None:
    """The address that gets a POST, or None (an empty text is none)."""
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str):
        raise ConfigError(f"`{key}` must be an address")
    parsed = urlsplit(raw.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ConfigError(f"`{key}` must be an http or https address")
    if parsed.username or parsed.password:
        raise ConfigError(f"no credentials in the `{key}` address: put a secret in its path if the service wants one")
    return raw.strip()


def parse_mqtt(raw: object) -> Mqtt | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ConfigError("`mqtt` must be a table")
    host, port, prefix, tls = (
        raw.get("host"),
        raw.get("port", 1883),
        raw.get("prefix", "lantern-bridge"),
        raw.get("tls", False),
    )
    if not isinstance(host, str) or not host.strip():
        raise ConfigError("`mqtt.host` is required")
    if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
        raise ConfigError("`mqtt.port` must be a port number")
    if (
        not isinstance(prefix, str)
        or not prefix.strip("/")
        or any(c in prefix for c in "+#")
        or prefix != prefix.strip("/")
    ):
        raise ConfigError("`mqtt.prefix` must be a topic without wildcards or slashes at its ends")
    if not isinstance(tls, bool):
        raise ConfigError("`mqtt.tls` must be true or false")
    user, env = raw.get("user"), raw.get("password_env")
    for key, value in (("user", user), ("password_env", env)):
        if value is not None and (not isinstance(value, str) or not value):
            raise ConfigError(f"`mqtt.{key}` must be a non-empty string")
    if (user is None) != (env is None):
        raise ConfigError("`mqtt.user` and `mqtt.password_env` go together")
    own = {"host", "port", "user", "password_env", "prefix", "tls"}
    return Mqtt(host.strip(), port, user, env, prefix, tls, {k: v for k, v in raw.items() if k not in own})


_TITLE_ID = re.compile(r"^[0-9A-Fa-f]{16}$")
_HEADER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,63}$")
_CLAIM = re.compile(r"^[A-Za-z0-9_:./-]{1,64}$")
_ENV = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _text(table: dict[str, Any], key: str, where: str, default: str | None = None) -> str | None:
    value = table.get(key, default)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"`{where}.{key}` must be a non-empty string")
    return value.strip()


def _https_url(value: str, name: str, *, path_ok: bool) -> str:
    """An https address (http only for the machine itself, for a test); no query, no fragment."""
    parts = urlsplit(value)
    local = parts.hostname in ("localhost", "127.0.0.1", "::1")
    if parts.scheme not in ("https", "http") or not parts.hostname or (parts.scheme == "http" and not local):
        raise ConfigError(f"`{name}` must be an https address")
    if parts.query or parts.fragment or parts.username or parts.password or (parts.path.strip("/") and not path_ok):
        raise ConfigError(f"`{name}` must not carry a query, a fragment, a login{'' if path_ok else ' or a path'}")
    return value.rstrip("/")


def parse_sign_in(raw: object, trusted_proxies: list[str]) -> SignIn | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ConfigError("`sign_in` must be a table")
    local = raw.get("local", True)
    if not isinstance(local, bool):
        raise ConfigError("`sign_in.local` must be true or false")
    logout = _text(raw, "logout_url", "sign_in")
    if logout is not None:
        logout = _https_url(logout, "sign_in.logout_url", path_ok=True)
    roles = raw.get("roles", {})
    if not isinstance(roles, dict) or any(
        not isinstance(x, str) or not x or "," in x for pair in roles.items() for x in pair
    ):
        # a role made in the pages is not known here: a name no role has lets nobody in
        raise ConfigError("`sign_in.roles` maps a group name to the name of a role")
    sign_in = SignIn(local=local, logout_url=logout, roles=dict(roles), table=deepcopy(raw))
    proxy = raw.get("proxy")
    if proxy is not None:
        if not isinstance(proxy, dict) or not isinstance(proxy.get("enabled", False), bool):
            raise ConfigError("`sign_in.proxy` must be a table with `enabled` true or false")
        if proxy.get("enabled", False):
            user, groups = (
                _text(proxy, "user_header", "sign_in.proxy", "Remote-User"),
                _text(proxy, "groups_header", "sign_in.proxy", "Remote-Groups"),
            )
            if not (user and groups and _HEADER.match(user) and _HEADER.match(groups)):
                raise ConfigError("`sign_in.proxy` headers must be header names")
            if not trusted_proxies:
                raise ConfigError("`sign_in.proxy` needs `trusted_proxies`: the headers are only believed from them")
            sign_in.proxy_user_header, sign_in.proxy_groups_header = user, groups
    oidc = raw.get("oidc")
    if oidc is not None:
        if not isinstance(oidc, dict) or not isinstance(oidc.get("enabled", False), bool):
            raise ConfigError("`sign_in.oidc` must be a table with `enabled` true or false")
        if oidc.get("enabled", False):
            issuer, client_id = _text(oidc, "issuer", "sign_in.oidc"), _text(oidc, "client_id", "sign_in.oidc")
            public_url = _text(oidc, "public_url", "sign_in.oidc")
            if not (issuer and client_id and public_url):
                raise ConfigError("`sign_in.oidc` needs `issuer`, `client_id` and `public_url`")
            secret = _text(oidc, "secret_env", "sign_in.oidc")
            if secret is not None and not _ENV.match(secret):
                raise ConfigError("`sign_in.oidc.secret_env` must name an environment variable")
            name_claim = _text(oidc, "name_claim", "sign_in.oidc", "preferred_username") or ""
            groups_claim = _text(oidc, "groups_claim", "sign_in.oidc", "groups") or ""
            scopes = _text(oidc, "scopes", "sign_in.oidc", "openid profile email groups") or ""
            if not (_CLAIM.match(name_claim) and _CLAIM.match(groups_claim)) or "openid" not in scopes.split():
                raise ConfigError("`sign_in.oidc` claims are names, and `scopes` holds `openid`")
            sign_in.oidc = Oidc(
                _https_url(issuer, "sign_in.oidc.issuer", path_ok=True),
                client_id,
                _https_url(public_url, "sign_in.oidc.public_url", path_ok=False),
                secret,
                name_claim,
                groups_claim,
                scopes,
                ((_text(oidc, "label", "sign_in.oidc") if "label" in oidc else None) or "")[:40],
            )
    if sign_in.external and not roles:
        raise ConfigError("`sign_in.roles` must name the groups that may sign in")
    if not local and not sign_in.external:
        raise ConfigError("`sign_in.local = false` needs the proxy or OIDC on: nobody could sign in")
    return sign_in


def _logins(sid: str, raw: dict[str, Any]) -> tuple[Login, ...]:
    rows = raw.get("logins", [])
    if not isinstance(rows, list):
        raise ConfigError(f"source {sid!r}: `logins` must be a list of tables")
    out: list[Login] = []
    for row in rows:
        fields = [row.get(k) if isinstance(row, dict) else None for k in ("account", "user", "password_env")]
        if not all(isinstance(f, str) and f for f in fields):
            raise ConfigError(f"source {sid!r}: a login needs `account`, `user` and `password_env`")
        if any(x.account == fields[0] for x in out):
            raise ConfigError(f"source {sid!r}: the account {fields[0]!r} has two logins")
        out.append(Login(*fields))  # type: ignore[arg-type]
    return tuple(out)


def _parse_url(sid: str, url: object, instead: str = "`user` and `password_env`") -> str:
    if not isinstance(url, str) or not url:
        raise ConfigError(f"source {sid!r}: `url` is required")
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ConfigError(f"source {sid!r}: `url` must be an http or https address")
    if parsed.username or parsed.password:
        raise ConfigError(f"source {sid!r}: no credentials in the `url`: use {instead}")
    return url


def storage_source(sid: str, kind: str, raw: dict[str, Any]) -> S3Source | WebDavSource | SftpSource:
    """A source read from an S3, a WebDAV or an SFTP server."""
    texts: dict[str, str | None] = {}
    for key in ("user", "password_env", "region", "host_key", "key_file"):
        value = raw.get(key)
        if value is not None and (not isinstance(value, str) or not value.strip() or any(c in value for c in "\r\n\0")):
            raise ConfigError(f"source {sid!r}: `{key}` must be a non-empty string")
        texts[key] = value.strip() if value else None
    try:
        url = remote.checked_url(kind, str(raw.get("url") or ""))
    except ValueError as error:
        forms = {"s3": "https://host/bucket/folder", "webdav": "https://host/folder", "sftp": "sftp://host/folder"}
        raise ConfigError(f"source {sid!r}: `url` must be {forms[kind]}, with no user or password in it") from error
    agreed = raw.get("agreed", [])
    if not isinstance(agreed, list) or not all(isinstance(a, str) for a in agreed):
        raise ConfigError(f"source {sid!r}: `agreed` must be a list of addresses")
    read = raw.get("read", False)
    if not isinstance(read, bool):
        raise ConfigError(f"source {sid!r}: `read` must be true or false")
    user, env = texts["user"], texts["password_env"]
    if kind == remote.S3 and (user is None or env is None):
        raise ConfigError(f"source {sid!r}: an S3 is read with `user` (the access key id) and `password_env`")
    if kind == remote.SFTP and (user is None or (env is None and texts["key_file"] is None)):
        raise ConfigError(f"source {sid!r}: an SFTP server is read with `user`, and `password_env` or `key_file`")
    common: dict[str, Any] = {
        "id": sid,
        "url": url,
        "user": user,
        "password_env": env,
        "agreed": tuple(agreed),
        "read": read,
    }
    if kind == remote.SFTP:
        return SftpSource(**common, host_key=texts["host_key"], key_file=texts["key_file"])
    pin, refuse = _certificate_keys(sid, raw)
    if kind == remote.S3:
        return S3Source(**common, pin_spki=pin, refuse_spki=refuse, region=texts["region"] or "us-east-1")
    return WebDavSource(**common, pin_spki=pin, refuse_spki=refuse)


_SHOP_KEYS = {"id", "kind", "url", "user", "password_env", "hauth_env", "pin_spki", "refuse_spki"}


def _parse(data: dict[str, Any]) -> Config:
    schema = data.get("schema", SCHEMA)
    if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1:
        raise ConfigError("`schema` must be a positive integer")
    if schema > SCHEMA:
        raise ConfigSchemaError(
            f"the configuration has schema {schema}, this version reads up to {SCHEMA}: update lantern-bridge"
        )
    known = {
        "schema",
        "uid",
        "name",
        "remote_rate",
        "public",
        "admin_lan_only",
        "plain_http",
        "developer",
        "atlas",
        "atlas_images",
        "atlas_images_mib",
        "nlib",
        "nlib_mib",
        "metrics",
        "update_check",
        "announce",
        "announce_port",
        "low_disk_mb",
        "line_mbps",
        "networks",
        "limits",
        "queue",
        "hash_threads",
        "compress_threads",
        "homebrew",
        "homebrew_sources",
        "github_token_env",
        "admin_allow",
        "admin_hosts",
        "trusted_proxies",
        "tls_certificate",
        "tls_spki",
        "motd",
        "about",
        "mqtt",
        "backup",
        "cache",
        "account_pages",
        "two_factor",
        "status_page",
        "api",
        "feeds",
        "services",
        "messages",
        "saves",
        "app_backups",
        "play_time",
        "requests",
        "pickups",
        "offline",
        "sites",
        "telemetry",
        "mail",
        "sign_in",
        "notify",
        "sources",
        "inbox",
    }
    extra = {k: v for k, v in data.items() if k not in known}
    uid = data.get("uid")
    name = data.get("name", DEFAULT_NAME)
    if not isinstance(name, str) or not name.strip():
        raise ConfigError("`name` must be a non-empty string")
    rate = data.get("remote_rate", 10.0)
    if isinstance(rate, bool) or not isinstance(rate, (int, float)) or rate < 0:
        raise ConfigError("`remote_rate` must be a number of megabytes per second, 0 or more")
    public = data.get("public", False)
    if not isinstance(public, bool):
        raise ConfigError("`public` must be true or false")
    plain_http = data.get("plain_http", False)
    if not isinstance(plain_http, bool):
        raise ConfigError("`plain_http` must be true or false")
    lan_only = data.get("admin_lan_only", True)
    if not isinstance(lan_only, bool):
        raise ConfigError("`admin_lan_only` must be true or false")
    developer = data.get("developer", False)
    if not isinstance(developer, bool):
        raise ConfigError("`developer` must be true or false")
    atlas = data.get("atlas", True)
    if not isinstance(atlas, bool):
        raise ConfigError("`atlas` must be true or false")
    atlas_images = data.get("atlas_images", True)
    if not isinstance(atlas_images, bool):
        raise ConfigError("`atlas_images` must be true or false")
    atlas_images_mib = data.get("atlas_images_mib", 512)
    if (
        not isinstance(atlas_images_mib, int)
        or isinstance(atlas_images_mib, bool)
        or not 16 <= atlas_images_mib <= 10240
    ):
        raise ConfigError("`atlas_images_mib` must be a whole number between 16 and 10240")
    nlib = data.get("nlib", False)
    if not isinstance(nlib, bool):
        raise ConfigError("`nlib` must be true or false")
    nlib_mib = data.get("nlib_mib", 1024)
    if not isinstance(nlib_mib, int) or isinstance(nlib_mib, bool) or not 16 <= nlib_mib <= 102400:
        raise ConfigError("`nlib_mib` must be a whole number between 16 and 102400")
    metrics = data.get("metrics", False)
    if not isinstance(metrics, bool):
        raise ConfigError("`metrics` must be true or false")
    low_disk = data.get("low_disk_mb", 500)
    if isinstance(low_disk, bool) or not isinstance(low_disk, int) or not 20 <= low_disk <= 10_000_000:
        raise ConfigError("`low_disk_mb` must be a number of megabytes, 20 or more")
    line = data.get("line_mbps", 0)
    if isinstance(line, bool) or not isinstance(line, int) or not 0 <= line <= LINE_MBPS:
        raise ConfigError(f"`line_mbps` must be a whole number from 0 to {LINE_MBPS}")
    threads: dict[str, int] = {}
    for key in ("hash_threads", "compress_threads"):
        count = data.get(key, 0)
        if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= 64:
            raise ConfigError(f"`{key}` must be a number of threads from 0 (automatic) to 64")
        threads[key] = count
    homebrew = _homebrew(data.get("homebrew"))
    homebrew_sources = _homebrew_sources(data.get("homebrew_sources"))
    token_env = data.get("github_token_env")
    if token_env is not None and (not isinstance(token_env, str) or not token_env.strip()):
        raise ConfigError("`github_token_env` must name an environment variable")
    update_check = data.get("update_check", True)
    if not isinstance(update_check, bool):
        raise ConfigError("`update_check` must be true or false")
    announce = data.get("announce", True)
    if not isinstance(announce, bool):
        raise ConfigError("`announce` must be true or false")
    announce_port = data.get("announce_port", 443)
    if not isinstance(announce_port, int) or isinstance(announce_port, bool) or not 1 <= announce_port <= 65535:
        raise ConfigError("`announce_port` must be a port number (1 to 65535)")
    admin_allow = parse_list(data.get("admin_allow"), "admin_allow", networks=True)
    admin_hosts = parse_list(data.get("admin_hosts"), "admin_hosts")
    trusted_proxies = parse_list(data.get("trusted_proxies"), "trusted_proxies", networks=True)
    tls_certificate, tls_spki = parse_tls(data.get("tls_certificate"), data.get("tls_spki"))
    motd = parse_motd(data.get("motd"))
    about = parse_about(data.get("about"))
    mqtt = parse_mqtt(data.get("mqtt"))
    backup = parse_backup(data.get("backup"))
    account_pages = parse_account_pages(data.get("account_pages"))
    two_factor = parse_two_factor(data.get("two_factor"))
    status_page = data.get("status_page", "accounts")
    if status_page not in STATUS_READERS:
        raise ConfigError('`status_page` must be "everyone", "accounts" or "admins"')
    api = parse_api(data.get("api"))
    feeds = parse_feeds(data.get("feeds"))
    switches = parse_switches(data.get("services"))
    messages = parse_messages(data.get("messages"))
    saves = parse_saves(data.get("saves"))
    app_backups = parse_app_backups(data.get("app_backups"))
    play_time = parse_play_time(data.get("play_time"))
    requests = parse_requests(data.get("requests"))
    pickups = parse_pickups(data.get("pickups"))
    offline = parse_offline(data.get("offline"))
    sites = parse_sites(data.get("sites"))
    telemetry = parse_telemetry(data.get("telemetry"))
    mail = parse_mail(data.get("mail"))
    sign_in = parse_sign_in(data.get("sign_in"), trusted_proxies)
    notify = parse_address(data.get("notify"), "notify")
    sources: list[Source] = []
    extra_sources: dict[str, dict[str, Any]] = {}
    raw_sources = data.get("sources", [])
    if not isinstance(raw_sources, list):
        raise ConfigError("`sources` must be a list of tables")
    for raw in raw_sources:
        if not isinstance(raw, dict):
            raise ConfigError("each source must be a table")
        sid, kind, path = raw.get("id"), raw.get("kind"), raw.get("path")
        if not isinstance(sid, str) or not sid or not all(c.isalnum() or c in "-_" for c in sid):
            raise ConfigError("a source needs an `id` of letters, digits, `-` and `_`")
        if sid in extra_sources:
            raise ConfigError(f"source id {sid!r} is used twice")
        if kind == "folder":
            if not isinstance(path, str) or not path:
                raise ConfigError(f"source {sid!r}: `path` is required")
            writable = raw.get("writable", False)
            if not isinstance(writable, bool):
                raise ConfigError(f"source {sid!r}: `writable` must be true or false")
            slow = raw.get("slow", False)
            if not isinstance(slow, bool):
                raise ConfigError(f"source {sid!r}: `slow` must be true or false")
            sources.append(FolderSource(id=sid, path=Path(path), writable=writable, slow=slow))
            own = {"id", "kind", "path", "writable", "slow"}
        elif kind == "romm":
            if raw.get("user") is not None or raw.get("password_env") is not None:
                raise ConfigError(
                    f"source {sid!r}: a RomM is read with a token (`token_env`), not with `user` and `password_env`"
                )
            token = raw.get("token_env")
            if token is not None and (not isinstance(token, str) or not token):
                raise ConfigError(f"source {sid!r}: `token_env` must be a non-empty string")
            files = raw.get("files", True)
            if not isinstance(files, bool):
                raise ConfigError(f"source {sid!r}: `files` must be true or false")
            pin, refuse = _certificate_keys(sid, raw)
            url = _parse_url(sid, raw.get("url"), "`token_env`")
            sources.append(RommSource(id=sid, url=url, pin_spki=pin, refuse_spki=refuse, token_env=token, files=files))
            own = {"id", "kind", "url", "token_env", "files", "pin_spki", "refuse_spki"}
        elif kind == "lantern":
            if any(raw.get(key) is not None for key in ("user", "password_env", "token_env", "hauth_env")):
                raise ConfigError(f"source {sid!r}: a Lantern server lets the bridge in by a code, from the pages")
            url = _parse_url(sid, raw.get("url"), "the pages")
            if not plain_http_allowed(url):
                raise ConfigError(f"source {sid!r}: a Lantern server is reached over https")
            pin, refuse = _certificate_keys(sid, raw)
            mirror = raw.get("mirror")
            if mirror is not None:
                try:
                    mirror = mirror_address(mirror)
                except ConfigError as error:
                    raise ConfigError(f"source {sid!r}: {error}") from None
            copies = raw.get("copies")
            if copies is not None and copies not in COPIES:
                raise ConfigError(f"source {sid!r}: `copies` must be one of {', '.join(COPIES)}")
            friend = raw.get("friend", False)
            if not isinstance(friend, bool):
                raise ConfigError(f"source {sid!r}: `friend` must be true or false")
            if friend and (mirror is not None or copies is not None):
                raise ConfigError(f"source {sid!r}: a friend's bridge has no mirror here, and no copy of this one")
            companion = raw.get("companion", False)
            if not isinstance(companion, bool):
                raise ConfigError(f"source {sid!r}: `companion` must be true or false")
            if friend and companion:
                raise ConfigError(f"source {sid!r}: the accounts of this bridge are not copied to a friend's")
            sources.append(
                LanternSource(
                    id=sid,
                    url=url,
                    pin_spki=pin,
                    refuse_spki=refuse,
                    mirror=mirror,
                    copies=copies,
                    friend=friend,
                    companion=companion,
                )
            )
            own = {"id", "kind", "url", "pin_spki", "refuse_spki", "mirror", "copies", "friend", "companion"}
        elif kind in remote.KINDS:
            sources.append(storage_source(sid, kind, raw))
            own = {"id", "kind", "url", "user", "password_env", "agreed", "read"}
            own |= {"s3": {"region", "pin_spki", "refuse_spki"}, "webdav": {"pin_spki", "refuse_spki"}}.get(
                kind, {"host_key", "key_file"}
            )
        elif kind in ("tinfoil", "ownfoil", "aerofoil"):
            user, env = raw.get("user"), raw.get("password_env")
            for key, value in (("user", user), ("password_env", env)):
                if value is not None and (not isinstance(value, str) or not value):
                    raise ConfigError(f"source {sid!r}: `{key}` must be a non-empty string")
            if (user is None) != (env is None):
                raise ConfigError(f"source {sid!r}: `user` and `password_env` go together")
            hauth = raw.get("hauth_env")
            if hauth is not None and (not isinstance(hauth, str) or not hauth):
                raise ConfigError(f"source {sid!r}: `hauth_env` must be a non-empty string")
            url = _parse_url(sid, raw.get("url"))
            pin, refuse = _certificate_keys(sid, raw)
            if kind == "aerofoil":
                key_file = raw.get("index_key_file")
                if key_file is not None and (not isinstance(key_file, str) or not key_file):
                    raise ConfigError(f"source {sid!r}: `index_key_file` must be a non-empty string")
                sources.append(
                    AerofoilSource(
                        id=sid,
                        url=url,
                        user=user,
                        password_env=env,
                        hauth_env=hauth,
                        pin_spki=pin,
                        refuse_spki=refuse,
                        logins=_logins(sid, raw),
                        index_key_file=key_file,
                    )
                )
                own = _SHOP_KEYS | {"logins", "index_key_file"}
            else:
                shop = OwnfoilSource if kind == "ownfoil" else TinfoilSource
                sources.append(
                    shop(
                        id=sid,
                        url=url,
                        user=user,
                        password_env=env,
                        hauth_env=hauth,
                        pin_spki=pin,
                        refuse_spki=refuse,
                    )
                )
                own = _SHOP_KEYS
        else:
            raise ConfigError(f"source {sid!r}: kind {kind!r} is not supported by this version")
        extra_sources[sid] = {k: v for k, v in raw.items() if k not in own}
    try:
        uid = check_uid(uid) if uid is not None else new_uid()
    except ValueError as error:
        raise ConfigError(f"`uid`: {error}") from error
    return Config(
        uid=uid,
        name=name,
        remote_rate=float(rate),
        public=public,
        admin_lan_only=lan_only,
        plain_http=plain_http,
        developer=developer,
        atlas=atlas,
        atlas_images=atlas_images,
        atlas_images_mib=atlas_images_mib,
        nlib=nlib,
        nlib_mib=nlib_mib,
        metrics=metrics,
        mqtt=mqtt,
        backup=backup,
        cache=parse_cache(data.get("cache")),
        account_pages=account_pages,
        two_factor=two_factor,
        status_page=status_page,
        api=api,
        feeds=feeds,
        switches=switches,
        messages=messages,
        saves=saves,
        app_backups=app_backups,
        play_time=play_time,
        requests=requests,
        pickups=pickups,
        offline=offline,
        sites=sites,
        telemetry=telemetry,
        mail=mail,
        sign_in=sign_in,
        update_check=update_check,
        announce=announce,
        announce_port=announce_port,
        low_disk_mb=low_disk,
        line_mbps=line,
        networks=parse_named_networks(data.get("networks")),
        limits=parse_limits(data.get("limits")),
        queue=parse_queue(data.get("queue")),
        homebrew=homebrew,
        homebrew_sources=homebrew_sources,
        github_token_env=token_env.strip() if isinstance(token_env, str) else None,
        hash_threads=threads["hash_threads"],
        compress_threads=threads["compress_threads"],
        admin_allow=admin_allow,
        admin_hosts=admin_hosts,
        trusted_proxies=trusted_proxies,
        tls_certificate=tls_certificate,
        tls_spki=tls_spki,
        motd=motd,
        about=about,
        notify=notify,
        sources=sources,
        inbox=parse_inbox(data.get("inbox"), sources),
        _extra=extra,
        _extra_sources=extra_sources,
    )


def check(config: Config) -> Config:
    """The configuration as the file would give it back: raises ConfigError for what a reader would refuse
    (a bad address, two sources of one name…), and gives the values a reader normalises."""
    try:
        return _parse(tomllib.loads(config.to_toml()))
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(str(error)) from error


def _homebrew(raw: object) -> list[HomebrewRepo]:
    from lantern_bridge.releases import KINDS, ReleaseError, parse_repo

    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(row, dict) for row in raw):
        raise ConfigError("`homebrew` must be a list of tables (`[[homebrew]]`)")
    repos: list[HomebrewRepo] = []
    for row in raw:
        try:
            name = parse_repo(str(row.get("repo", "")))
        except ReleaseError as error:
            raise ConfigError(f"homebrew: {error}") from error
        if name.lower() in {r.repo.lower() for r in repos}:
            raise ConfigError(f"homebrew: {name} is there twice")
        asset, kind, pre = row.get("asset"), row.get("kind"), row.get("prerelease", False)
        if asset is not None and (not isinstance(asset, str) or not asset.strip() or len(asset) > 200):
            raise ConfigError(f"homebrew {name}: `asset` must be a name or a pattern such as `*.nro`")
        if kind is not None and kind not in KINDS:
            raise ConfigError(f"homebrew {name}: `kind` must be one of {', '.join(KINDS)}")
        if not isinstance(pre, bool):
            raise ConfigError(f"homebrew {name}: `prerelease` must be true or false")
        approve = row.get("approve", False)
        if not isinstance(approve, bool):
            raise ConfigError(f"homebrew {name}: `approve` must be true or false")
        repos.append(HomebrewRepo(name, asset.strip() if asset else None, kind, pre, approve))
    return repos


def _homebrew_sources(raw: object) -> list[HomebrewSource]:
    """The sources of the settings, Bivouac among them: it is turned off, never forgotten."""
    from lantern_bridge.open_source import CONSOLES, LEVELS, SourceError, typed

    if raw is None:
        return [HomebrewSource(BIVOUAC)]
    if not isinstance(raw, list) or not all(isinstance(row, dict) for row in raw):
        raise ConfigError("`homebrew_sources` must be a list of tables (`[[homebrew_sources]]`)")
    found: list[HomebrewSource] = []
    for row in raw:
        try:
            url = typed(str(row.get("url", "")))
        except SourceError as error:
            raise ConfigError(f"homebrew_sources: {error}") from error
        if url in {one.url for one in found}:
            raise ConfigError(f"homebrew_sources: {url} is there twice")
        mode, level, consoles = row.get("mode", "chosen"), row.get("level", "trail"), row.get("consoles", [])
        for key in ("enabled", "risky", "local"):
            if not isinstance(row.get(key, False), bool):
                raise ConfigError(f"homebrew_sources {url}: `{key}` must be true or false")
        if mode not in HOMEBREW_MODES:
            raise ConfigError(f"homebrew_sources {url}: `mode` must be one of {', '.join(HOMEBREW_MODES)}")
        if level not in ("", *LEVELS):
            raise ConfigError(f"homebrew_sources {url}: `level` must be one of {', '.join(LEVELS)}, or empty")
        if not isinstance(consoles, list) or not all(one in CONSOLES for one in consoles):
            raise ConfigError(f"homebrew_sources {url}: `consoles` must be a list of {', '.join(CONSOLES)}")
        chosen = tuple(one for one in CONSOLES if one in consoles)
        enabled, risky, local = row.get("enabled", True), row.get("risky", False), row.get("local", False)
        found.append(HomebrewSource(url, enabled, mode, level, risky, chosen, local))
    if not any(one.url == BIVOUAC for one in found):
        found.append(HomebrewSource(BIVOUAC))
    return sorted(found, key=lambda one: one.url != BIVOUAC)  # the others in the order of the file


def parse_text(text: str, uid: str | None = None) -> Config:
    """Settings given as text (an exported file): ConfigError for what a reader would refuse.

    With `uid`, the file's own identity is ignored and this one is used (a bridge keeps its own).
    """
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"not valid TOML ({error})") from error
    if uid is not None:
        data["uid"] = uid
    return _parse(data)


def load(path: Path) -> Config:
    """Read the file; a missing file gives the defaults with a new uid (not written)."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return Config(uid=new_uid())
    try:
        data = tomllib.loads(raw.decode())
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ConfigError(f"{path}: not valid TOML ({error})") from error
    return _parse(data)


def rename_api_rights(path: Path) -> bool:
    """Writes the settings again when they still name a right of the API that changed its name, so that the old one
    is gone from the file; whether it did. To remove after the first release."""
    try:
        said = tomllib.loads(path.read_bytes().decode()).get("api", {})
    except FileNotFoundError:
        return False
    if "requests.write" not in (said.get("member_rights") or ()):
        return False
    save(path, load(path))
    return True


def save(path: Path, config: Config) -> None:
    """Write the file atomically, 0600; refuse to replace a file of a newer schema."""
    if path.exists():
        load(path)  # raises ConfigSchemaError for a newer file, which stays untouched
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(config.to_toml())
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def load_or_create(path: Path) -> Config:
    """Read the file, writing it first when absent so the uid never changes."""
    if not path.exists():
        save(path, config := Config(uid=new_uid()))
        return config
    config = load(path)
    if "uid" not in tomllib.loads(path.read_text(encoding="utf-8")):
        save(path, config)  # a file written by hand without a uid gets one, once
    return config


def _flat(config: Config) -> dict[str, Any]:
    """The settings as `key: value` lines of one level, the sources under their id (`sources.shop.url`)."""
    data = tomllib.loads(config.to_toml())
    flat: dict[str, Any] = {}
    for key, value in data.items():
        if key == "sources":
            for row in value:
                for name, item in row.items():
                    flat[f"sources.{row.get('id')}.{name}"] = item
        elif isinstance(value, dict):
            for name, item in value.items():
                flat[f"{key}.{name}"] = item
        else:
            flat[key] = value
    return flat


def changes(before: Config, after: Config) -> list[str]:
    """What differs between two settings, for the journal: the names of the settings that changed.

    A switch or a number says what it went from and to (``public: false -> true``); a text (an address, a path, a
    name) is only named, and so is a source that comes or goes, because a value may hold what is private.
    """
    old, new = _flat(before), _flat(after)
    added = {k.split(".")[1] for k in new if k.startswith("sources.")} - {
        k.split(".")[1] for k in old if k.startswith("sources.")
    }
    gone = {k.split(".")[1] for k in old if k.startswith("sources.")} - {
        k.split(".")[1] for k in new if k.startswith("sources.")
    }
    lines = [f"sources.{sid} added" for sid in sorted(added)] + [f"sources.{sid} removed" for sid in sorted(gone)]
    for key in sorted(old.keys() | new.keys()):
        parts = key.split(".")
        if key == "schema" or (parts[0] == "sources" and parts[1] in added | gone):
            continue
        if old.get(key) == new.get(key):
            continue
        a, b = old.get(key), new.get(key)
        scalar = all(isinstance(x, bool | int | float) for x in (a, b) if x is not None)
        if scalar and a is not None and b is not None:
            lines.append(f"{key}: {str(a).lower()} -> {str(b).lower()}")
        else:
            lines.append(key)
    return lines
