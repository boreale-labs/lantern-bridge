# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Figures, sizes, moments and rights as the pages write them, in the language of the reader.

What depends on where the reader is (the time zone) is only marked here: `moment`, `clock` and `day` give a ``<time>``
that app.js rewrites in the zone of the browser. Without the script the server's own time is read, with its zone.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime

from jinja2 import Environment, pass_context
from jinja2.runtime import Context
from lantern.server.accounts import parse_time
from markupsafe import Markup, escape

from lantern_bridge import mirroring, neighbours
from lantern_bridge.admin.presets import PRESETS
from lantern_bridge.finding import plain
from lantern_bridge.hook_store import OFF
from lantern_bridge.mirrors import WHY as MIRROR_WHY
from lantern_bridge.sources import lantern

#: What stands for a figure or a moment nobody knows.
NONE = "–"  # noqa: RUF001
_NARROW, _HARD = "\u202f", "\u00a0"
#: The mark of the decimals and the one between the thousands; English's for the languages that are not here.
_MARKS = {
    "fr": (",", _NARROW),
    "fr-CA": (",", _HARD),
    "de": (",", "."),
    "es": (",", "."),
    "it": (",", "."),
    "nl": (",", "."),
    "pt": (",", _HARD),
    "pt-BR": (",", "."),
    "ru": (",", _HARD),
}
_BYTES = ("B", "KiB", "MiB", "GiB", "TiB")
_UNITS = dict.fromkeys(("fr", "fr-CA"), ("o", "Kio", "Mio", "Gio", "Tio")) | {"ru": ("Б", "КиБ", "МиБ", "ГиБ", "ТиБ")}
#: Seconds, minutes, hours and days, shortened.
_SPANS = {
    "fr": ("s", "min", "h", "j"),
    "fr-CA": ("s", "min", "h", "j"),
    "de": ("s", "min", "h", "T."),
    "it": ("s", "min", "h", "g"),
    "ru": ("с", "мин", "ч", "д"),  # noqa: RUF001
    "ja": ("秒", "分", "時間", "日"),
    "ko": ("초", "분", "시간", "일"),
    "zh-Hans": ("秒", "分钟", "小时", "天"),
    "zh-Hant": ("秒", "分鐘", "小時", "天"),
}
_SHORT = ("s", "min", "h", "d")
_MILLI = {"ru": "мс", "ja": "ミリ秒", "ko": "밀리초", "zh-Hans": "毫秒", "zh-Hant": "毫秒"}


def number(count: float, lang: str = "en", decimals: int = 0) -> str:
    """A figure with the marks of the language: 12,480 or 1.5 in English."""
    point, thousands = _MARKS.get(lang, (".", ","))
    text = f"{count:,.{decimals}f}"
    return text.replace(",", "\0").replace(".", point).replace("\0", thousands)


def size(count: float, lang: str = "en") -> str:
    """A size to be read, not counted: 560 MiB, 1.7 GiB."""
    units = _UNITS.get(lang, _BYTES)
    at = 0
    while round(count, 1) >= 1024 and at < len(units) - 1:
        count, at = count / 1024, at + 1
    whole = at == 0 or count >= 100 or round(count, 1) == round(count)
    return f"{number(count, lang, 0 if whole else 1)}{_HARD}{units[at]}"


def duration(seconds: float, lang: str = "en") -> str:
    """How long something takes, or took."""
    s, m, h, d = _SPANS.get(lang, _SHORT)
    left = int(seconds)
    if left < 90:
        return f"{left}{_HARD}{s}"
    if left < 5400:
        return f"{left // 60}{_HARD}{m}"
    if left < 172800:
        minutes = left % 3600 // 60
        return f"{left // 3600}{_HARD}{h}" + (f" {minutes}{_HARD}{m}" if minutes else "")
    return f"{number(left // 86400, lang)}{_HARD}{d}"


def playtime(seconds: float, lang: str = "en") -> str:
    """Time played: in hours however long it is, the minutes left out once they no longer matter."""
    _, m, h, _ = _SPANS.get(lang, _SHORT)
    hours, minutes = divmod(int(seconds) // 60, 60)
    if hours >= 10:
        return f"{number(hours, lang)}{_HARD}{h}"
    parts = ([f"{hours}{_HARD}{h}"] if hours else []) + ([f"{minutes}{_HARD}{m}"] if minutes or not hours else [])
    return " ".join(parts)


def roughly(minutes: int, lang: str = "en") -> str:
    """Time played, over a bar: in whole hours, or in minutes under one."""
    _, m, h, _ = _SPANS.get(lang, _SHORT)
    return f"{number(round(minutes / 60), lang)}{_HARD}{h}" if minutes >= 60 or not minutes else f"{minutes}{_HARD}{m}"


def zone(stamp: float) -> str:
    """The server's zone at that moment, as UTC+1: a name such as CET says less, and is not the same everywhere."""
    minutes = (time.localtime(stamp).tm_gmtoff or 0) // 60
    if not minutes:
        return "UTC"
    hours, rest = divmod(abs(minutes), 60)
    return f"UTC{'+' if minutes > 0 else '-'}{hours}" + (f":{rest:02d}" if rest else "")


_NEAR = 72000.0  # twenty hours: an hour said alone is read as the next one there is


def iso(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, UTC).isoformat(timespec="seconds")


def _time(kind: str, stamp: float, shown: str) -> Markup:
    return Markup('<time class="{}" datetime="{}">{}</time>').format(kind, iso(stamp), shown)


def when(stamp: float | datetime | None) -> Markup | str:
    """A moment. The script says how long ago it was for a day, then the date and the time in the reader's zone, and
    keeps the whole of it in the tooltip; without it, the server's time and its zone are read."""
    if not stamp:
        return NONE
    if isinstance(stamp, datetime):
        stamp = stamp.timestamp()
    return _time("ago", stamp, time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp)) + f" {zone(stamp)}")


def moment(text: str | None) -> Markup | str:
    """A moment of a store (`2026-12-21T18:00:00Z`), shown as `when` does."""
    found = parse_time(text)
    return when(found.timestamp()) if found is not None else NONE


def clock(stamp: float) -> Markup:
    """The time of a day that is already said, to the second."""
    return _time("clock", stamp, time.strftime("%H:%M:%S", time.localtime(stamp)))


def hour(stamp: float) -> Markup:
    return _time("hour", stamp, time.strftime("%H:%M", time.localtime(stamp)))


def due(stamp: float) -> Markup:
    """A moment to come that a sentence ends with: the hour alone when no other day can be meant."""
    near = abs(stamp - time.time()) < _NEAR
    return _time("due", stamp, time.strftime("%H:%M" if near else "%Y-%m-%d %H:%M", time.localtime(stamp)))


def day(stamp: float) -> Markup:
    """The day a moment is in."""
    return _time("day", stamp, time.strftime("%Y-%m-%d", time.localtime(stamp)))


#: The languages a game is played in, each in its own words, as a person looks for theirs.
_TONGUES = {
    "ar": "العربية",
    "de": "Deutsch",
    "en": "English",
    "en-GB": "English (UK)",
    "en-US": "English (US)",
    "es": "Español",
    "es-419": "Español (Latinoamérica)",
    "fr": "Français",
    "fr-CA": "Français (Canada)",
    "it": "Italiano",
    "ja": "日本語",
    "ko": "한국어",
    "nl": "Nederlands",
    "pl": "Polski",
    "pt": "Português",
    "pt-BR": "Português (Brasil)",
    "ru": "Русский",
    "th": "ไทย",
    "zh": "中文",
    "zh-Hans": "简体中文",
    "zh-Hant": "繁體中文",
}


def tongue(tag: str) -> str:
    """A language of a game, in its own words; its tag when it is not one of these."""
    return _TONGUES.get(tag) or _TONGUES.get(tag.partition("-")[0]) or tag


def percent(share: float, lang: str = "en", decimals: int = 0) -> str:
    """A share of a hundred: 67% in English, with a space before the mark where the language wants one."""
    return f"{number(share, lang, decimals)}{_HARD if lang.partition('-')[0] in ('fr', 'de', 'es', 'ru') else ''}%"


def part(share: float, lang: str = "en") -> str:
    """The same of a share of one: 0.67 is 67%. What there is a little of is not said to be nothing."""
    return ("<" if 0 < share < 0.005 else "") + percent(1 if 0 < share < 0.005 else share * 100, lang)


def milliseconds(seconds: float, lang: str = "en") -> str:
    """A short wait, counted in seconds: 120 ms, 1.4 s."""
    if seconds < 0.9995:
        return f"{number(max(1, round(seconds * 1000)), lang)}{_HARD}{_MILLI.get(lang, 'ms')}"
    return f"{number(seconds, lang, 1)}{_HARD}{_SPANS.get(lang, _SHORT)[0]}"


def tick(text: str) -> Markup:
    """A day under a chart (`2026-12-21`): the day and the month, as short as they can be."""
    return Markup('<time class="tickday" datetime="{}">{}</time>').format(text, text[5:])


#: What the sources say of themselves in the log's English, and the words the pages have for it.
_WHY = (
    # a call the bridge made itself (a notification): the code it got, or what kept it from getting one
    (re.compile(r"40[13]"), "This address refuses the login: check it."),
    (re.compile(r"\d{3}"), "This address answers with an error."),
    (re.compile(r"[A-Z]\w*(?:Error|Timeout)"), "This address does not answer."),
    (re.compile(r"the provider's configuration could not be read.*"), "This address does not answer."),
    (re.compile(r"the provider's configuration does not match.*"), "Its answer is not the one of this provider."),
    (re.compile(r"the shop answered 40[13]|the AeroFoil refused the login"), "It refuses the login: check it."),
    (re.compile(r"the shop answered \d+"), "It answers with an error."),
    (re.compile(r"(?:the shop|the server) took \d+ s to answer|read took \d+ s"), "It takes long to answer."),
    (re.compile(r"the shop cannot be (?:reached|read).*", re.DOTALL), "It does not answer."),
    (re.compile(r"the server cannot be reached.*", re.DOTALL), "It does not answer."),
    (re.compile(r"the server answered \d+|the server does not take .*"), "It answers with an error."),
    (re.compile(r"the server asked for time.*"), "It asks for time: the bridge comes back a little later."),
    (re.compile(r"the server's (?:answer cannot be read|list has no end).*"), "What it sends is not a list of games."),
    (re.compile(r"the (?:GraphQL answer|index|encrypted index) is not .*"), "What it sends is not a list of games."),
    (re.compile(r"the storage refused the login"), "It refuses the login: check it."),
    (re.compile(r"the storage cannot be reached.*", re.DOTALL), "It does not answer."),
    (re.compile(r"the storage asked for time.*"), "It asks for time: the bridge comes back a little later."),
    (re.compile(r"the storage answered an error.*"), "It answers with an error."),
    (re.compile(r"the folder or the file is not there"), "The folder is not there: check the address."),
    (re.compile(r"what the storage sends is not a list of files"), "What it sends is not a list of files."),
    (re.compile(r"the private key cannot be read"), "The private key cannot be read: check its file."),
    (re.compile(r"the storage has to be reached over https"), "Outside your network, it has to be reached over https."),
    (
        re.compile(r"the bridge does not call this address|this address is the one of this bridge"),
        "The bridge does not call this address.",
    ),
    (re.compile(r"the storage sends the bridge elsewhere"), "It sends the bridge to another address: give that one."),
)


#: What the bridge says itself of another Lantern server: a sentence each, which says all there is to say.
_SETTLED = {
    "this address is on your own network: allow it on the Sources page": (
        "This address is on your own network: the bridge waits until you allow it."
    ),
    "the key of the SFTP server is not known yet: check it on the Sources page": (
        "The key of this SFTP server is not known yet: compare its fingerprint, then trust it."
    ),
    "the key of the SFTP server changed: check it on the Sources page": (
        "The key of this SFTP server changed: compare its fingerprint before you trust it again."
    ),
    lantern.NOT_LINKED: "The bridge is not connected to this server yet.",
    lantern.OTHER_ADDRESS: "The address of this server changed: connect the bridge to it again.",
    lantern.OTHER_SERVER: "Another server answers at this address: connect the bridge to it again.",
    lantern.ITSELF: "This address is the one of this bridge.",
    lantern.OPEN_TO_ALL: "This bridge is open to everybody: it does not take the games of another server while it is.",
    lantern.NO_LONGER: "This server does not let the bridge in any more.",
    lantern.FROZEN: "The account this bridge has on this server is suspended.",
    lantern.NO_LIBRARY: "The account this bridge has on this server may not see its library.",
    lantern.SILENT: "Nothing was heard of this bridge for 30 days: its games are set aside until it answers.",
    lantern.NO_MIRRORS: "This server takes no mirror: it is not a bridge, or it is too old for that.",
    lantern.NO_COPIES: "This server keeps no copies: it is not a bridge, or it is too old for that.",
    mirroring.SAID_CLOCK: "The clock of this machine and the one of the server differ: set them right.",
    mirroring.SAID_NEWER: "This server is more recent than this bridge: update this bridge to be its mirror.",
    neighbours.REFUSED: "The code was refused over there, or it is too old: ask again.",
    neighbours.NOT_KEPT: "The connection could not be written: see the logs.",
    neighbours.CERTIFICATE: "The certificate of this server is not accepted: decide on it, then connect again.",
    neighbours.STOPPED: "",
}


def settled(error: str) -> bool:
    """Whether the words of `why` leave nothing out."""
    return error in _SETTLED


def sentence(error: str) -> str:
    """The English of the page for what is `settled`."""
    return _SETTLED[error]


def why(error: str, tr: Callable[..., str]) -> str:
    """Why a source is not read, in the language of the page; empty when only its own words can say it."""
    if error in _SETTLED:
        return tr(_SETTLED[error]) if _SETTLED[error] else ""
    return next((tr(text) for pattern, text in _WHY if pattern.fullmatch(error)), "")


def date(text: str) -> Markup:
    """A day of the calendar (`2026-12-21`), the same one wherever the reader is."""
    return Markup('<time class="date" datetime="{}">{}</time>').format(text, text)


#: What the journal says of each kind of event.
EVENTS = {
    "started": "Bridge started",
    "scan": "Files changed",
    "source_down": "Source down",
    "source_up": "Source back",
    "source_degraded": "Source degraded",
    "source_recovered": "Source recovered",
    "update": "Newer version out",
    "settings": "Settings saved",
    "paired": "Device paired",
    "pairing_refused": "Pairing refused",
    "plain_console": "A console came without HTTPS",
    "revoked": "Device revoked",
    "bridge_invited": "Another bridge invited",
    "bridge_shared": "Share with another bridge changed",
    "bridge_volume": "Volume of another bridge changed",
    "bridge_asked": "Game asked of another bridge",
    "bridge_answered": "Another bridge answered a request",
    "bridge_readers": "Readers of another bridge's games changed",
    "bridge_cut": "Link with another bridge cut",
    "companion_invited": "Console invited to another bridge",
    "accounts_accepted": "Accounts of the main bridge accepted",
    "accounts_refused": "Accounts of a bridge refused",
    "accounts_stopped": "Accounts of the main bridge copied no more",
    "accounts_joined": "Account joined with the one of the main bridge",
    "mirror_accepted": "Mirror accepted",
    "mirror_paused": "Mirror paused",
    "mirror_refused": "Mirror refused",
    "mirror_removed": "Mirror forgotten",
    "mirror_changed": "Mirror changed",
    "mirror_emptied": "Mirror told to copy everything again",
    "mirror_down": "Mirror down",
    "mirror_up": "Mirror back",
    "copies_accepted": "Copies of a bridge accepted",
    "copies_refused": "Copies of a bridge refused",
    "copies_forgotten": "Bridge that left copies forgotten",
    "stood_in": "Started in the place of a bridge",
    "stand_in_started": "Stand-in started again",
    "stand_in_stopped": "Stand-in stopped",
    "stand_in_erased": "Stand-in erased",
    "stands_in": "Started on another machine",
    "superseded": "Closed: another machine took over",
    "asked_back": "Asked to come back",
    "came_back": "Came back to this machine",
    "opened_anyway": "Opened as it was",
    "stray_taken": "Taken back from before",
    "maintenance_planned": "Maintenance planned",
    "maintenance_changed": "Maintenance changed",
    "maintenance_started": "Maintenance started",
    "maintenance_ended": "Maintenance over",
    "maintenance_cancelled": "Maintenance called off",
    "queue_pass": "Fast pass given",
    "queue_moved": "Place in the waiting line changed",
    "queue_removed": "Place in the waiting line taken away",
    "queue_rank": "Turn in the waiting line changed",
    "restored": "Backup restored",
    "backup_done": "Backup made",
    "backup_sent": "Backup sent away",
    "backup_failed": "Backup failed",
    "webhook_off": "Webhook turned off",
    "connection_down": "Connection lost",
    "connection_up": "Connection back",
    "index_rebuilt": "Index rebuilt",
    "index_corrupt": "Index damaged",
    "deleted": "File deleted",
    "inbox_filed": "Arrival filed",
    "inbox_aside": "Arrival set aside",
    "inbox_undone": "Filing undone",
    "converted": "File converted",
    "read_again": "Reading asked for",
    "homebrew_chosen": "Homebrew offered",
    "homebrew_left_out": "Homebrew no longer offered",
    "homebrew_held": "Homebrew withdrawn: a serious risk is known",
    "homebrew_version": "New version of a homebrew",
    "homebrew_waiting": "Homebrew update waiting for approval",
    "homebrew_failing": "Homebrew that cannot be fetched",
    "rehash": "Files to hash again",
    "pinned": "Game pinned",
    "unpinned": "Game no longer pinned",
    "read_ahead": "Reading ahead asked for",
    "converting": "Conversion asked for",
    "conversion_cancelled": "Conversion cancelled",
    "associated": "Game chosen by hand",
    "sheet_edited": "Sheet of a game changed",
    "association_removed": "Choice of a game removed",
    "association_lost": "Choice dropped: the file was replaced",
    "association_conflict": "A file contradicts the choice",
    "signin_blocked": "Sign-ins blocked",
    "signin_denied": "Sign-in refused",
    "session_ended": "Session ended",
    "roles_changed": "Roles changed",
    "operator_added": "Administrator added",
    "operator_changed": "Administrator changed",
    "operator_removed": "Administrator removed",
    "role_added": "Role added",
    "role_changed": "Role changed",
    "role_removed": "Role removed",
    "token_created": "API token created",
    "token_revoked": "API token revoked",
    "token_narrowed": "API token narrowed",
    "token_refused": "API token refused",
    "feed_created": "RSS feed created",
    "feed_deleted": "RSS feed deleted",
    "password_changed": "Password changed",
    "account_tied": "Account tied to a single sign-on",
    "account_untied": "Account no longer tied to a single sign-on",
    "second_on": "Two-factor sign-in turned on",
    "second_off": "Two-factor sign-in turned off",
    "second_reset": "Two-factor sign-in reset",
    "recovery_used": "Recovery code used",
    "recovery_renewed": "New recovery codes",
    "passkey_added": "Passkey added",
    "passkey_removed": "Passkey removed",
    "account_added": "Account added",
    "account_changed": "Account changed",
    "account_deleted": "Account deleted",
    "device_changed": "Device changed",
    "mail_stopped": "E-mails to an account stopped",
    "mail_resumed": "E-mails to an account resumed",
    "requested": "New game request",
    "request_answered": "Game request answered",
    "message": "New message",
    "message_scheduled": "Message planned",
    "message_stopped": "Planned message stopped",
    "message_missed": "Message that did not leave",
    "message_sent": "Message sent",
    "message_answered": "New answer",
    "sending_ended": "A message to chosen consoles no longer goes on",
    "mailing_stopped": "E-mails of a message stopped",
}
#: The journal's filters: every kind above is in one of them, and in one only.
FAMILIES = (
    (
        "files",
        "Files",
        (
            "scan",
            "source_down",
            "source_up",
            "source_degraded",
            "source_recovered",
            "index_rebuilt",
            "index_corrupt",
            "deleted",
            "inbox_filed",
            "inbox_aside",
            "inbox_undone",
            "converted",
            "read_again",
            "homebrew_chosen",
            "homebrew_left_out",
            "homebrew_held",
            "homebrew_version",
            "homebrew_waiting",
            "homebrew_failing",
            "rehash",
            "pinned",
            "unpinned",
            "read_ahead",
            "converting",
            "conversion_cancelled",
            "sheet_edited",
            "associated",
            "association_removed",
            "association_lost",
            "association_conflict",
        ),
    ),
    (
        "consoles",
        "Consoles",
        (
            "paired",
            "pairing_refused",
            "plain_console",
            "revoked",
            "device_changed",
            "queue_pass",
            "queue_moved",
            "queue_removed",
            "queue_rank",
        ),
    ),
    (
        "accounts",
        "Accounts",
        (
            "account_added",
            "account_changed",
            "account_deleted",
            "mail_stopped",
            "mail_resumed",
            "requested",
            "request_answered",
        ),
    ),
    (
        "messages",
        "Messages",
        (
            "message",
            "message_scheduled",
            "message_stopped",
            "message_missed",
            "message_sent",
            "message_answered",
            "sending_ended",
            "mailing_stopped",
        ),
    ),
    (
        "sign-ins",
        "Sign-ins",
        (
            "signin_blocked",
            "signin_denied",
            "session_ended",
            "roles_changed",
            "operator_added",
            "operator_changed",
            "operator_removed",
            "role_added",
            "role_changed",
            "role_removed",
            "token_created",
            "token_revoked",
            "token_narrowed",
            "token_refused",
            "feed_created",
            "feed_deleted",
            "password_changed",
            "account_tied",
            "account_untied",
            "second_on",
            "second_off",
            "second_reset",
            "recovery_used",
            "recovery_renewed",
            "passkey_added",
            "passkey_removed",
        ),
    ),
    (
        "bridge",
        "Bridge",
        (
            "started",
            "update",
            "settings",
            "bridge_invited",
            "bridge_shared",
            "bridge_volume",
            "bridge_asked",
            "bridge_answered",
            "bridge_readers",
            "bridge_cut",
            "companion_invited",
            "accounts_accepted",
            "accounts_refused",
            "accounts_stopped",
            "accounts_joined",
            "mirror_accepted",
            "mirror_paused",
            "mirror_refused",
            "mirror_removed",
            "mirror_changed",
            "mirror_emptied",
            "mirror_down",
            "mirror_up",
            "copies_accepted",
            "copies_refused",
            "copies_forgotten",
            "stood_in",
            "stand_in_started",
            "stand_in_stopped",
            "stand_in_erased",
            "stands_in",
            "superseded",
            "asked_back",
            "came_back",
            "opened_anyway",
            "stray_taken",
            "maintenance_planned",
            "maintenance_changed",
            "maintenance_started",
            "maintenance_ended",
            "maintenance_cancelled",
            "restored",
            "backup_done",
            "backup_sent",
            "backup_failed",
            "webhook_off",
            "connection_down",
            "connection_up",
        ),
    ),
)
#: The kinds whose subject is the id of a title, and those whose subject is an account.
OF_A_TITLE = frozenset(
    (
        "deleted",
        "inbox_filed",
        "inbox_aside",
        "inbox_undone",
        "converted",
        "rehash",
        "pinned",
        "unpinned",
        "converting",
        "conversion_cancelled",
        "sheet_edited",
        "associated",
        "association_removed",
        "association_lost",
        "association_conflict",
    )
)
OF_AN_ACCOUNT = frozenset(FAMILIES[1][2] + FAMILIES[2][2] + FAMILIES[3][2])
#: The details the bridge writes itself, and how they are read. Anything else is a name or a value, given as it is.
_SAID = {
    "active": "active",
    "frozen": "frozen",
    "suspended": "suspended",
    "the game was added": "the game was added",
    "declined": "declined",
    "announcement": "to an announcement",
    "a trial": "a trial",
    **{text: text for text in OFF.values()},  # why a webhook was turned off
    "to everyone": "to everyone",
    "cut half-way": "stopped before everyone had it",
    "too many wrong passwords": "too many wrong passwords",
    "too many wrong passwords (accounts' pages)": "too many wrong passwords (accounts' pages)",
    "too many wrong codes": "too many wrong codes",
    "own pages: two-factor reset": "two-factor sign-in reset",
    "own pages: passkeys reset": "passkeys removed",
    "own pages: two-factor and passkeys reset": "two-factor sign-in reset and passkeys removed",
    "own pages: no access": "can no longer open their own pages",
    "own pages: first-access link": "link given to open their own pages",
    "its address takes no mail": "its address takes no mail",
    "a message was called spam": "a message was called spam",
    "their family set the age limit": "their family set the age limit",
    "paused by their family": "paused by their family",
    "their family lifted the pause": "their family lifted the pause",
    "invitation made": "invitation made",
    "invitation revoked": "invitation revoked",
    "the folder cannot be read": "the folder cannot be read",
    "stopped": "stopped",
    "its day came": "its day came",
    "it can no longer be sent": "it can no longer be sent",
    "turned off in the settings": "turned off in the settings",
    **{text: text for text in MIRROR_WHY.values()},  # why no console is sent to a mirror
    "to consoles chosen by telemetry": "to the consoles you chose",
    "to consoles that came to be chosen": "to consoles that came later",
}
#: What each right lets one do, in a word or two; the pages of the people say it at length (account/pages.py).
RIGHTS = {
    "library": "Library",
    "saves": "Saves",
    "cheats": "Cheats",
    "requests": "Game requests",
    "sync.read": "Sync, reading",
    "sync.write": "Sync, writing",
    "account": "Their account and activity",
    "messages": "Messages",
    "app_backups": "App backups",
    "pickups": "Sending games to their consoles",
    "groups": "Shared play time",
    "cheats.write": "Writing cheats",
    "admin": "Administration from an app",
}


#: Lantern's fixed list of genres (SPEC.md § 7.1), as the pages write them. A source may give any other word: it is
#: shown as it is.
GENRES = {
    "platformer": "Platformer",
    "rpg": "Role-playing",
    "shooter": "Shooter",
    "fighting": "Fighting",
    "racing": "Racing",
    "sports": "Sports",
    "strategy": "Strategy",
    "simulation": "Simulation",
    "puzzle": "Puzzle",
    "music": "Music",
    "party": "Party",
    "education": "Education",
    "adventure": "Adventure",
    "action": "Action",
}


@pass_context
def genre(context: Context, key: str) -> str:
    """`{{ "rpg" | genre }}`: a genre in the reader's language."""
    return str(context["_"](GENRES[key])) if key in GENRES else key


@pass_context
def genres(context: Context, keys: Iterable[str]) -> list[tuple[str, str]]:
    """Genres to choose from, each with its name in the reader's language, in the order of these names."""
    return sorted(((key, genre(context, key)) for key in keys), key=lambda one: plain(one[1]))


#: IGDB's themes, as Atlas gives them, and as the pages write them; any other word is shown as it is.
THEMES = {
    "Action": "Action",
    "Fantasy": "Fantasy",
    "Science fiction": "Science fiction",
    "Horror": "Horror",
    "Thriller": "Thriller",
    "Survival": "Survival",
    "Historical": "Historical",
    "Stealth": "Stealth",
    "Comedy": "Comedy",
    "Business": "Business",
    "Drama": "Drama",
    "Non-fiction": "Non-fiction",
    "Sandbox": "Sandbox",
    "Educational": "Educational",
    "Kids": "For children",
    "Open world": "Open world",
    "Warfare": "Warfare",
    "Party": "Party",
    "4X (explore, expand, exploit, and exterminate)": "4X strategy",
    "Erotic": "Erotic",
    "Mystery": "Mystery",
    "Romance": "Romance",
}


@pass_context
def theme(context: Context, key: str) -> str:
    """`{{ "Horror" | theme }}`: a theme in the reader's language."""
    return str(context["_"](THEMES[key])) if key in THEMES else key


@pass_context
def themes(context: Context, keys: Iterable[str]) -> list[tuple[str, str]]:
    """Themes to choose from, each with its name in the reader's language, in the order of these names."""
    return sorted(((key, theme(context, key)) for key in keys), key=lambda one: plain(one[1]))


#: Where a place goes, and who always goes first or last (line.py).
_TURNS = {
    "first": "first in the line",
    "fast": "always before the others",
    "last": "after the others",
    "usual": "like everybody",
}
#: Who an operator named to look after an account (people.py).
_FAMILY = {
    "looked after by: ": "looked after by {name}",
    "no longer looked after by: ": "no longer looked after by {name}",
}
_FILES = re.compile(r"\+(\d+) ~(\d+) -(\d+)")
_COUNTED = (
    (re.compile(r"(\d+) session(?:\(s\))?"), "{count} session", "{count} sessions"),
    (re.compile(r"(\d+) files?"), "{count} file", "{count} files"),
    (re.compile(r"app backups erased: (\d+)"), "{count} app backup erased", "{count} app backups erased"),
)
_REACHED = re.compile(r"(.+), accounts: (\d+)(?:, then to those that come later, until (\d{4}-\d\d-\d\d))?")
_MAILED = re.compile(r"(?:(.+), )?by e-mail: (\d+)(?: of (\d+))?")
_PLANNED = re.compile(r"(?:(.+), )?for (\d{4}-\d\d-\d\d) (\d\d:\d\d) UTC")


def files_found(detail: str) -> int:
    """How many files a scan found, from the detail of its event."""
    found = _FILES.fullmatch(detail)
    return sum(map(int, found.groups())) if found else 0


def happened(kind: str, detail: str, tr: Callable[..., str], tn: Callable[..., str]) -> str:
    """The detail of an event in the words of the reader. The journal keeps it short and in English: what a scan found
    as `+16 ~0 -2`, a right by its scope, a state by its name. A name or a value is given as it is."""
    if kind == "scan" and (found := _FILES.fullmatch(detail)):
        added, changed, removed = map(int, found.groups())
        told = [
            tn("{count} file added", "{count} files added", added) if added else "",
            tn("{count} file changed", "{count} files changed", changed) if changed else "",
            tn("{count} file removed", "{count} files removed", removed) if removed else "",
        ]
        return ", ".join(t for t in told if t)
    if kind == "device_changed":  # `Living room: suspended`: the name comes first, and is somebody's
        name, mark, state = detail.rpartition(": ")
        return f"{name}: {tr(state)}" if mark and state in ("active", "suspended") else detail
    if kind in ("queue_moved", "queue_rank"):  # `Living room: first`, or the rank alone
        name, mark, where = detail.rpartition(": ")
        return f"{name}{mark}{tr(_TURNS[where])}" if where in _TURNS else detail
    if kind in ("paired", "pairing_refused", "plain_console", "revoked", "queue_pass", "queue_removed", "message"):
        return detail  # the name of a device
    if kind == "token_refused":  # `right library.read`, `address 192.0.2.9`
        why, _, what = detail.partition(" ")
        said = {"right": "without the right {name}", "limit": "outside its limits: {name}"}.get(
            why, "from the address {name}"
        )
        return tr(said, name=what)
    if kind in ("message_missed", "connection_down"):  # why, in a sentence that a page gives too
        return tr(detail)
    if (planned := _PLANNED.fullmatch(detail)) and (planned[1] is None or planned[1] in _SAID):
        leaves = moment(f"{planned[2]}T{planned[3]}:00Z")
        return Markup("{} · {}").format(tr(_SAID[planned[1]]), leaves) if planned[1] else leaves
    for mark, text in _FAMILY.items():
        if detail.startswith(mark):
            return tr(text, name=detail.removeprefix(mark))
    given = detail.removeprefix("right added: ")
    if given != detail:
        return tr(RIGHTS.get(given, given))
    for pattern, one, other in _COUNTED:
        if match := pattern.fullmatch(detail):
            return tn(one, other, int(match[1]))
    if mailed := _MAILED.fullmatch(detail):
        if mailed[3]:
            return tr("{n} of {total} sent", n=mailed[2], total=mailed[3])
        by = tr("by e-mail: {count}", count=mailed[2])
        return Markup("{} · {}").format(happened(kind, mailed[1], tr, tn), by) if mailed[1] else by
    if (reached := _REACHED.fullmatch(detail)) and reached[1] in _SAID:
        accounts = tn("{count} account", "{count} accounts", int(reached[2]))
        told_to = Markup("{} · {}").format(tr(_SAID[reached[1]]), accounts)
        if reached[3]:
            told_to += Markup(" · ") + escape(tr("goes on until {day}")).format(day=date(reached[3]))
        return told_to
    return tr(_SAID[detail]) if detail in _SAID else detail


def rights(scopes: Iterable[str], tr: Callable[..., str]) -> str:
    """What these scopes allow, in as few words as it takes: the library alone, everything, or everything but two
    things (a console paired before a right existed), and otherwise the list."""

    def named(found: Iterable[str]) -> str:
        return ", ".join(tr(RIGHTS[s]) if s in RIGHTS else s for s in found)

    held, full = list(scopes), PRESETS["full"]
    missing, more = [s for s in full if s not in held], [s for s in held if s not in full]
    if not held:
        return tr("None")
    if len(missing) > 3 or len(missing) >= len(full) - 1:
        return named(held)
    text = tr("Everything but: {rights}", rights=named(missing)) if missing else tr("Everything a player needs")
    return f"{text} + {named(more)}" if more else text


def version(code: int, name: str | None, tr: Callable[..., str]) -> str:
    """A version as a person reads it: the one the game writes, else how many updates came before it (the code goes up
    by 65536 with each), else the code. Empty for the game as it came out, whose package did not say."""
    if name:
        return name
    if not code:
        return ""
    return tr("update {number}", number=code // 65536) if code % 65536 == 0 else f"v{code}"


_CODE = re.compile(r"v(\d+)")


@pass_context
def spoken_version(context: Context, text: str | None) -> str:
    """The version of a game as a console or the library gives it, where a bare code (`v196608`) is said in words."""
    held = _CODE.fullmatch(text or "")
    if held is None:
        return text or ""
    tr = context["_"]
    return version(int(held[1]), None, tr) or str(tr("first version"))


#: The first that its User-Agent names: most of them also name Chrome and Safari, whose pages they stand for.
_BROWSERS = (
    ("Edg", "Edge"),
    ("OPR/", "Opera"),
    ("SamsungBrowser/", "Samsung Internet"),
    ("Firefox/", "Firefox"),
    ("FxiOS/", "Firefox"),
    ("CriOS/", "Chrome"),
    ("Chrome/", "Chrome"),
    ("Safari/", "Safari"),
)
_SYSTEMS = (
    ("iPhone", "iPhone"),
    ("iPad", "iPad"),
    ("Android", "Android"),
    ("Windows", "Windows"),
    ("CrOS", "ChromeOS"),
    ("Mac OS X", "macOS"),
    ("Linux", "Linux"),
)


def browser(agent: str | None) -> str:
    """The browser and the system a User-Agent names ("Firefox, Windows"); its start for one that names neither."""
    said = agent or ""
    named = [next((name for mark, name in known if mark in said), "") for known in (_BROWSERS, _SYSTEMS)]
    return ", ".join(name for name in named if name) or said[:60]


def install(env: Environment) -> None:
    """The filters of the pages. Those that write a figure read the language of the page (`lang`)."""

    def spoken(write: Callable[..., str]) -> Callable[..., str]:
        @pass_context
        def shown(context: Context, value: float, *more: int) -> str:
            return write(value, context.get("lang", "en"), *more)

        return shown

    env.filters.update(
        tongue=tongue,
        genre=genre,
        genres=genres,
        theme=theme,
        themes=themes,
        number=spoken(number),
        size=spoken(size),
        duration=spoken(duration),
        playtime=spoken(playtime),
        when=when,
        browser=browser,
        stamp=moment,
        clock=clock,
        hour=hour,
        due=due,
        day=day,
        date=date,
        tick=tick,
        percent=spoken(percent),
        part=spoken(part),
        milliseconds=spoken(milliseconds),
        iso=iso,
        version=spoken_version,
    )
