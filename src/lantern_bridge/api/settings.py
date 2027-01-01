# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The settings through the API: read them, change them, make a backup.

What a change must be is said once, by the reader of the settings file (config.py) and the bounds of the pages
(admin/settings.py). It is saved as a page saves it (`Admin.change`): the same line in the journal, and the pages can
take it back.

**What is not here**, neither to read nor to change: who gets in and how (the access, the sign-in, the operators, the
API itself), and where the webhooks send. The pages ask who changes those for a password or a code again, which a
script cannot give.

**Where the bridge writes, calls or sends people** is only changed on the pages, and an answer never tells it: the
folders, the broker, the address of the alerts, the server of the e-mails and what its links start with, the addresses
of the presentation. A stolen token could otherwise send the passwords or the people elsewhere.

**What a change erases** is said again by the caller, in `confirm`.

None is open to a member's token.
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Iterator
from copy import deepcopy
from operator import attrgetter
from typing import TYPE_CHECKING, Annotated, Any, Literal, TypedDict

from fastapi import Request, Response
from lantern.server.http import ProblemError, bad_request
from lantern.server.pairing import slow_down
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from lantern_bridge import actions
from lantern_bridge.admin import settings as pages
from lantern_bridge.api import BASE
from lantern_bridge.api.routes import Asked, Document, Routes, stamp
from lantern_bridge.api.writing import Who, actor_of, not_written, settings_file
from lantern_bridge.backup import folder
from lantern_bridge.config import (
    HISTORY_DAYS,
    LIMIT_HOURS,
    NETWORK_RANGES,
    QUEUE_BOUNDS,
    Config,
    ConfigError,
    check,
)

if TYPE_CHECKING:
    from pathlib import Path

    from lantern_bridge.admin import Admin
    from lantern_bridge.runtime import Runtime


def _within(field: str, **more: Any) -> Any:
    """The bounds the pages give that number."""
    held = pages.FIELDS[field]
    return Field(None, ge=held.least, le=held.most, **more)


def _line(text: str) -> str:
    """A text of one line: names go in the headers of messages and in what the network is told."""
    if not text.isprintable():
        raise ValueError("must be one line of plain text")
    return text.strip()


Line = Annotated[str, AfterValidator(_line)]


# -- the documents ---------------------------------------------------------------------------------------


class Topic(BaseModel):
    """The settings of a topic. An answer has them all, but for an empty text; a request has those to change."""

    model_config = ConfigDict(extra="forbid")


class GeneralSettings(Topic):
    name: Line | None = Field(None, min_length=1, max_length=64, description="The name shown to devices.")
    motd: str | None = Field(None, max_length=500, description="The message the apps show; null for none.")
    announce: bool | None = Field(None, description="Whether the bridge says it is there on the local network.")
    update_check: bool | None = Field(None, description="Whether it looks for a newer release once a day.")
    developer: bool | None = Field(None, description="Whether the pages have the one for developers.")


class AboutSettings(Topic):
    provider: Line | None = Field(None, max_length=128, description="Who runs the server; null for nothing.")
    text: str | None = Field(None, max_length=2000, description="What it is; null for nothing.")


class SpeedSettings(Topic):
    hash_threads: int | None = _within("hash_threads", description="Files hashed at once; 0 lets the bridge choose.")
    remote_rate: float | None = _within(
        "remote_rate", description="MiB a second read over the network to hash; 0: no limit."
    )
    compress_threads: int | None = _within("compress_threads", description="For a conversion; 0: every core.")
    low_disk_mb: int | None = _within("low_disk_mb", description="Free MiB under which the health says to look.")
    line_mbps: int | None = _within("line_mbps", description="What the connection can send, in Mb/s; 0: unknown.")


class LimitHours(TypedDict):
    start: str
    end: str
    mbps: int


class LimitsSettings(Topic):
    total_mbps: int | None = _within("limit_total", description="All the consoles together, in Mb/s; 0: no limit.")
    hours: list[LimitHours] | None = Field(
        None,
        max_length=LIMIT_HOURS,
        description="The same at some hours, by the clock of the machine, such as from `18:00` to `23:00`.",
    )
    places: dict[str, int] | None = Field(
        None, max_length=NETWORK_RANGES, description="The consoles of a network together, by the name it was given."
    )
    account_mbps: int | None = _within("limit_account", description="The consoles of an account together; 0: no limit.")
    console_mbps: int | None = _within("limit_console", description="Each console; 0: no limit.")
    shops_mbps: int | None = _within("limit_shops", description="What is read at the shops; 0: no limit.")


def _of_queue(key: str, **more: Any) -> Any:
    least, most = QUEUE_BOUNDS[key]
    return Field(None, ge=least, le=most, **more)


class QueueSettings(Topic):
    mode: Literal["auto", "fixed", "off"] | None = Field(
        None,
        description="When consoles wait their turn: once the line is full (`auto`), past a number of them (`fixed`), "
        "or never (`off`).",
    )
    consoles: int | None = _of_queue("consoles", description="How many download at once, when it is `fixed`.")
    least_mbps: int | None = _of_queue(
        "least_mbps", description="What each console has at least, in Mb/s: under that, the next one waits."
    )
    turn_minutes: int | None = _of_queue(
        "turn_minutes", description="A turn that lasts longer, with much left to take, goes behind when others wait."
    )
    keep_minutes: int | None = _of_queue(
        "keep_minutes", description="How long a place is kept for a console that says nothing."
    )
    small_mib: int | None = _of_queue("small_mib", description="Files up to that size never wait.")
    small_percent: int | None = _of_queue(
        "small_percent", description="Of what the server can send, for those files while others wait."
    )
    passes_a_week: int | None = _of_queue(
        "passes_a_week", description="Fast passes each account may use by itself; 0: none."
    )
    pass_percent: int | None = _of_queue(
        "pass_percent", description="Of the turns, the most that go to the passes while others wait."
    )
    tell_place: bool | None = Field(None, description="Whether each is told its place and about how long.")


class CacheSettings(Topic):
    enabled: bool | None = Field(None, description="Whether the games of the shops and the slow folders are kept here.")
    gib: int | None = _within("cache_gib", description="The most room they take; 0 lets the bridge choose.")
    ahead: bool | None = Field(None, description="Whether the new updates are read before the consoles ask for them.")
    ahead_from: int | None = _within(
        "cache_ahead_from", description="The hour from which files are read ahead, on the clock of the machine."
    )
    ahead_to: int | None = _within(
        "cache_ahead_to", description="The hour at which that stops; the same as `ahead_from`: at any time."
    )


class AtlasSettings(Topic):
    enabled: bool | None = Field(None, description="Whether Atlas completes the games.")
    images: bool | None = Field(None, description="Whether its covers and artworks are served from here.")
    images_mib: int | None = _within("atlas_images_mib", description="The most room these images take.")
    nlib: bool | None = Field(
        None,
        description="Whether the eShop's description and screenshots of the Switch games are read at Nlib, "
        "a third party that then learns which games the library holds. Off by default.",
    )
    nlib_mib: int | None = _within("nlib_mib", description="The most room these screenshots take.")


class MailChange(Topic):
    chosen_a_day: int | None = _within(
        "mail_chosen_a_day", description="The most messages people chose to get that leave in a day; 0: no limit."
    )


class MailSettings(MailChange):
    enabled: bool = Field(description="Whether the bridge writes to people. Only the pages change it.")


class IntegrationsChange(Topic):
    metrics: bool | None = Field(None, description="Whether /metrics answers to the local network.")


class IntegrationsSettings(IntegrationsChange):
    mqtt: bool = Field(description="Whether a broker is told of the bridge. Only the pages change it.")
    ntfy: bool = Field(description="Whether alerts go to a phone. Only the pages change it.")


class FeedsSettings(Topic):
    enabled: bool | None = Field(None, description="Whether people may make RSS feeds.")


class MessagesSettings(Topic):
    enabled: bool | None = Field(None, description="Whether people and the administrators write to each other.")
    rich: bool | None = Field(None, description="Whether a message may have formatting, an image, buttons.")
    views: bool | None = Field(None, description="Whether people may say which messages they saw.")
    days: int | None = _within("message_days", description="A message is erased after.")


class RequestsSettings(Topic):
    enabled: bool | None = Field(None, description="Whether people may ask for games.")


class PickupsSettings(Topic):
    enabled: bool | None = Field(None, description="Whether people may send games to their own consoles.")


class OfflineSettings(Topic):
    days: int | None = _within(
        "pass_days",
        description="How long the pass of a console is good, to take its games from a mirror while this bridge is "
        "down. It is also how long a right that was taken back may last at a mirror that does not reach it. 0: none.",
    )
    peers: bool | None = Field(None, description="Whether consoles of this server may give each other games.")


class AppBackupsSettings(Topic):
    enabled: bool | None = Field(None, description="Whether the consoles' apps may keep new backups here.")
    size_mib: int | None = _within("app_backup_size_mib", description="The largest one.")
    kept: int | None = _within("app_backup_kept", description="Of one app on one console.")
    device_mib: int | None = _within("app_backup_device_mib", description="For one console.")
    account_mib: int | None = _within("app_backup_account_mib", description="For one account.")
    account_kept: int | None = _within("app_backup_account_kept", description="For one account.")
    parts: Literal["refused", "optional", "proposed", "required"] | None = Field(
        None,
        description="What an app's backup says it holds, and its version: `refused` asks for none and erases what was "
        "kept of it; `required` takes no new backup that does not say it.",
    )
    level: Literal["optional", "proposed", "required"] | None = Field(
        None, description="Whether the apps are proposed or required to send them, before a console pairs."
    )


_Choice = Literal[
    "system",
    "apps",
    "homebrew",
    "play",
    "transfers",
    "view",
    "statistics",
    "messages",
    "rankings",
    "downloads",
    "history",
]


class TelemetrySettings(Topic):
    enabled: bool | None = Field(None, description="Whether people may be asked to share what their console says.")
    sections: list[Literal["system", "apps", "homebrew", "play", "transfers"]] | None = Field(
        None, min_length=1, description="What they are asked for."
    )
    days: int | None = _within("telemetry_days", description="Without news of a console, before it is erased.")
    messages: bool | None = Field(None, description="Whether it helps to choose who gets a message.")
    history: bool | None = Field(None, description="Whether people may have the history of their console kept.")
    history_days: int | None = Field(None, ge=0, le=HISTORY_DAYS[1], description="From 90 to 730, or 0 for no end.")
    required: list[_Choice] | None = Field(
        None,
        description="The sections and uses without which no console uses this server: one of `view`, `statistics`, "
        "`messages` and `rankings` at least, or none. An app that does not know of it can no longer pair. What "
        "this server does not offer is not asked for.",
    )
    proposed: list[_Choice] | None = Field(
        None, description="Those the apps may show already chosen, saying that this server proposes them."
    )
    refused: list[Literal["view", "statistics", "downloads"]] | None = Field(
        None,
        description="The uses this server does not make, so never asks for: what the consoles sent for them alone is "
        "erased.",
    )
    held_from: str | None = Field(
        None,
        max_length=40,
        description="A time with its zone: the consoles paired by then are held to what is required only from then. "
        "`null` holds them at once.",
    )


class RankingsSettings(Topic):
    enabled: bool | None = Field(None, description="Whether the apps show the popular games of this server.")
    lists: list[Literal["most-played", "rising", "most-installed", "most-downloaded"]] | None = Field(
        None, min_length=1, description="The lists that are made."
    )
    accounts: int | None = _within(
        "telemetry_rankings_accounts",
        description="How many accounts a game needs to be in one. Lowered, everybody is asked again.",
    )
    without: list[str] | None = Field(None, description="The title ids no list shows.")


class BackupSettings(Topic):
    enabled: bool | None = Field(None, description="Whether a backup is made by itself.")
    every: Literal["daily", "weekly"] | None = Field(None, description="Every day, or every Monday.")
    hour: int | None = _within("hour", description="By the clock of the machine.")
    keep: int | None = _within("keep", description="Archives kept; the oldest ones are deleted.")
    app_backups: bool | None = Field(
        None, description="Whether a complete copy holds the backups of the consoles' apps too."
    )


class SavesSettings(Topic):
    enabled: bool | None = Field(None, description="Whether new game saves are taken; those kept are still given.")
    level: Literal["optional", "proposed", "required"] | None = Field(
        None, description="Whether the apps are proposed or required to send them, before a console pairs."
    )


class PlayTimeSettings(Topic):
    enabled: bool | None = Field(None, description="Whether the consoles of one account share the time played.")
    level: Literal["optional", "proposed"] | None = Field(
        None, description="Whether the apps are proposed to share it, before a console pairs. It is never required."
    )


class Settings(Document):
    """The settings a token may read: what the file of the bridge holds."""

    general: GeneralSettings
    about: AboutSettings
    speed: SpeedSettings
    limits: LimitsSettings
    queue: QueueSettings
    cache: CacheSettings
    atlas: AtlasSettings
    mail: MailSettings
    integrations: IntegrationsSettings
    feeds: FeedsSettings
    messages: MessagesSettings
    requests: RequestsSettings
    pickups: PickupsSettings
    offline: OfflineSettings
    app_backups: AppBackupsSettings
    saves: SavesSettings
    play_time: PlayTimeSettings
    telemetry: TelemetrySettings
    rankings: RankingsSettings
    backup: BackupSettings


class SettingsChange(Asked):
    """The settings to change, by topic. What is not said stays as it is."""

    general: GeneralSettings | None = None
    about: AboutSettings | None = None
    speed: SpeedSettings | None = None
    limits: LimitsSettings | None = None
    queue: QueueSettings | None = None
    cache: CacheSettings | None = None
    atlas: AtlasSettings | None = None
    mail: MailChange | None = None
    integrations: IntegrationsChange | None = None
    feeds: FeedsSettings | None = None
    messages: MessagesSettings | None = None
    requests: RequestsSettings | None = None
    pickups: PickupsSettings | None = None
    offline: OfflineSettings | None = None
    app_backups: AppBackupsSettings | None = None
    saves: SavesSettings | None = None
    play_time: PlayTimeSettings | None = None
    telemetry: TelemetrySettings | None = None
    rankings: RankingsSettings | None = None
    backup: BackupSettings | None = None
    confirm: list[str] = Field([], max_length=20, description="What may be erased, as `erases` says it.")
    dry_run: bool = Field(False, description="Says what would change and be erased, and does nothing.")


class SettingsChanged(Document):
    changed: list[str] = Field(description="The settings that change, such as `messages.days`.")
    erases: list[str] = Field(
        description="What it erases: `messages`, `views`, `telemetry`, `telemetry_sections`, `histories`, "
        "`older_histories`, `cache`, `archives` or `app_backup_parts`. More may come."
    )
    dry_run: bool
    applied: bool = Field(
        description="Whether the bridge runs with them. False for a `dry_run`, and when it could not start with them: "
        "they are saved, it runs with the former ones, and the pages say why."
    )


class Backup(Document):
    """The backups the bridge keeps on its machine."""

    scheduled: bool = Field(description="Whether one is made by itself.")
    running: bool = Field(description="Whether one is being made now.")
    last: str | None = Field(None, description="When the newest was made. Absent: there is none.")
    kept: int = Field(description="How many there are.")
    complete: bool = Field(
        description="Whether they hold the accounts and the pairings too, sealed for the recovery key of the operator."
    )
    problem: str | None = Field(None, description="`failed`: the last try did. The logs of the bridge say why.")


# -- where each one is kept --------------------------------------------------------------------------------

#: The settings a token may change, and where `Config` has each: its key in the file.
KEYS = {
    "general.name": "name",
    "general.motd": "motd",
    "general.announce": "announce",
    "general.update_check": "update_check",
    "general.developer": "developer",
    "about.provider": "about.provider",
    "about.text": "about.text",
    "speed.hash_threads": "hash_threads",
    "speed.remote_rate": "remote_rate",
    "speed.compress_threads": "compress_threads",
    "speed.low_disk_mb": "low_disk_mb",
    "speed.line_mbps": "line_mbps",
    "limits.total_mbps": "limits.total_mbps",
    "limits.hours": "limits.hours",
    "limits.places": "limits.places",
    "limits.account_mbps": "limits.account_mbps",
    "limits.console_mbps": "limits.console_mbps",
    "limits.shops_mbps": "limits.shops_mbps",
    "queue.mode": "queue.mode",
    "queue.consoles": "queue.consoles",
    "queue.least_mbps": "queue.least_mbps",
    "queue.turn_minutes": "queue.turn_minutes",
    "queue.keep_minutes": "queue.keep_minutes",
    "queue.small_mib": "queue.small_mib",
    "queue.small_percent": "queue.small_percent",
    "queue.passes_a_week": "queue.passes_a_week",
    "queue.pass_percent": "queue.pass_percent",
    "queue.tell_place": "queue.tell_place",
    "cache.enabled": "cache.enabled",
    "cache.gib": "cache.gib",
    "cache.ahead": "cache.ahead",
    "cache.ahead_from": "cache.ahead_from",
    "cache.ahead_to": "cache.ahead_to",
    "atlas.enabled": "atlas",
    "atlas.images": "atlas_images",
    "atlas.images_mib": "atlas_images_mib",
    "atlas.nlib": "nlib",
    "atlas.nlib_mib": "nlib_mib",
    "mail.chosen_a_day": "mail.chosen_a_day",
    "integrations.metrics": "metrics",
    "feeds.enabled": "feeds.enabled",
    "messages.enabled": "messages.enabled",
    "messages.rich": "messages.rich",
    "messages.views": "messages.views",
    "messages.days": "messages.days",
    "requests.enabled": "requests.enabled",
    "pickups.enabled": "pickups.enabled",
    "offline.days": "offline.days",
    "offline.peers": "offline.peers",
    "app_backups.enabled": "app_backups.enabled",
    "app_backups.size_mib": "app_backups.size_mib",
    "app_backups.kept": "app_backups.kept",
    "app_backups.device_mib": "app_backups.device_mib",
    "app_backups.account_mib": "app_backups.account_mib",
    "app_backups.account_kept": "app_backups.account_kept",
    "app_backups.parts": "app_backups.parts",
    "app_backups.level": "app_backups.level",
    "saves.enabled": "saves.enabled",
    "saves.level": "saves.level",
    "play_time.enabled": "play_time.enabled",
    "play_time.level": "play_time.level",
    "telemetry.enabled": "telemetry.enabled",
    "telemetry.sections": "telemetry.sections",
    "telemetry.days": "telemetry.days",
    "telemetry.messages": "telemetry.messages",
    "telemetry.history": "telemetry.history",
    "telemetry.history_days": "telemetry.history_days",
    "telemetry.required": "telemetry.required",
    "telemetry.proposed": "telemetry.proposed",
    "telemetry.held_from": "telemetry.held_from",
    "telemetry.refused": "telemetry.refused",
    "rankings.enabled": "telemetry.rankings",
    "rankings.lists": "telemetry.rankings_kinds",
    "rankings.accounts": "telemetry.rankings_accounts",
    "rankings.without": "telemetry.rankings_without",
    "backup.enabled": "backup.enabled",
    "backup.every": "backup.every",
    "backup.hour": "backup.hour",
    "backup.keep": "backup.keep",
    "backup.app_backups": "backup.app_backups",
}
#: The texts that may be none.
_OPTIONAL = ("general.motd", "about.provider", "about.text", "telemetry.held_from")


def _values(config: Config) -> dict[str, Any]:
    return {name: attrgetter(key)(config) for name, key in KEYS.items()}


def shown(config: Config) -> Settings:
    said: dict[str, dict[str, Any]] = {
        "mail": {"enabled": config.mail.enabled},
        "integrations": {"mqtt": config.mqtt is not None, "ntfy": config.notify is not None},
    }
    for name, value in _values(config).items():
        topic, _, field = name.partition(".")
        said.setdefault(topic, {})[field] = list(value) if isinstance(value, tuple) else value
    # The file may hold what a page would refuse, such as a longer name: it is told as it is.
    kinds = {topic: Settings.model_fields[topic].annotation for topic in said}
    return Settings(**{topic: kind.model_construct(**said[topic]) for topic, kind in kinds.items() if kind})


def _given(asked: SettingsChange) -> Iterator[tuple[str, Any]]:
    """The settings a request names, with what it wants of each."""
    for topic, fields in asked.model_dump(exclude_unset=True, exclude={"confirm", "dry_run"}).items():
        for field, value in (fields or {}).items():
            name = f"{topic}.{field}"
            if value is None and name not in _OPTIONAL:
                raise bad_request(f"{name} cannot be null.")
            yield name, tuple(value) if isinstance(value, list) else value


def _put(config: Config, asked: SettingsChange) -> None:
    for name, value in _given(asked):
        table, _, field = KEYS[name].rpartition(".")
        setattr(attrgetter(table)(config) if table else config, field, value)


def changed(config: Config, asked: SettingsChange) -> Config:
    """These settings with those of the request, as the file would give them back."""
    after = deepcopy(config)
    _put(after, asked)
    try:
        return check(after)
    except ConfigError as error:  # the file was read a moment ago: it is about what was given
        raise bad_request(str(error)) from None


def _confirmed(erases: Collection[str], confirm: Collection[str]) -> None:
    if missing := [what for what in erases if what not in confirm]:
        raise ProblemError(
            409, "to_confirm", f"This erases for good what `confirm` does not name: {', '.join(missing)}."
        )


# -- the routes --------------------------------------------------------------------------------------------


def add_routes(routes: Routes, runtime: Runtime, admin: Admin) -> None:
    """Every route of this file."""

    @routes.add("GET", "/settings", "settings.read", Settings)
    def get_settings() -> Settings:
        """The settings.

        By topic, as on the pages. Who gets in and how is not there, nor any address, folder, key or password.
        """
        return shown(settings_file(admin))

    # In the server's own loop, as the pages do (`Admin.change`).

    @routes.add("PATCH", "/settings", "settings.write", SettingsChanged, heavy=True)
    async def change_settings(request: Request, asked: SettingsChange) -> SettingsChanged:
        """Changes settings.

        Only those given, all of them or none. What erases something is refused (409, `to_confirm`) until `confirm`
        names it; `dry_run` says what that would be. The bridge takes the change at once, and the streams of events
        start again. The same settings given again change nothing.
        """
        histories = len(await asyncio.to_thread(admin.kept_histories)) if asked.telemetry is not None else 0
        # Nothing waits between here and the writing of the file: no other change comes in between.
        before = settings_file(admin)
        after = changed(before, asked)
        was, now = _values(before), _values(after)
        names = [name for name in KEYS if was[name] != now[name]]
        erases = pages.lost(before, after, histories)
        said = SettingsChanged(changed=names, erases=erases, dry_run=asked.dry_run, applied=not asked.dry_run)
        if asked.dry_run or not names:
            return said
        _confirmed(erases, asked.confirm)
        _writable(before, after, admin.config_path)

        try:
            await admin.change(
                lambda config: _put(config, asked), Who(actor_of(request), "token", admin.client(request)), "saved"
            )
        except (ConfigError, OSError) as error:
            not_written(error)
        said.applied = getattr(admin.reloader, "error", None) is None
        return said

    @routes.add("GET", "/backup", "status.read", Backup)
    def get_backup() -> Backup:
        """The backups kept on the machine of the bridge.

        Those of the schedule and those asked for here. An archive is downloaded from the pages, and nowhere else.
        """
        return _backup(runtime)

    @routes.add("POST", "/backup", "backup.run", Backup, status=202)
    def make_backup(request: Request, response: Response) -> Backup:
        """Makes a backup now.

        In the folder of the scheduled ones, whether or not there is a schedule. It is read back before it is kept,
        then the oldest beyond `backup.keep` are deleted: one every ten minutes at most (429). `GET /backup` says when
        it is done. Asked for again while it is being made, it is the same one.
        """
        if wait := actions.make_backup(runtime, actor=actor_of(request)):
            raise slow_down(wait, "The last backup was made less than ten minutes ago.")
        response.headers["Location"] = f"{BASE}/backup"
        return _backup(runtime)


def _writable(before: Config, after: Config, path: Path) -> None:
    """A folder that cannot be written to is said now, as on the pages, not the day it is needed."""
    for name, on, was, where in (
        ("cache", after.cache.enabled, before.cache.enabled, after.cache.directory),
        ("backup", after.backup.enabled, before.backup.enabled, folder(after.backup, path)),
    ):
        if on and not was and where is not None and actions.unwritable(where):
            raise ProblemError(409, "conflict", f"The bridge cannot write in the folder of {name}.")


def _backup(runtime: Runtime) -> Backup:
    held = runtime.archiver
    running = held.running  # first: one that ends meanwhile is then told as running, never as missing
    last = held.last()
    return Backup(
        scheduled=runtime.backups is not None,
        running=running,
        last=stamp(last) if last is not None else None,
        kept=held.count(),
        complete=held.plan.key is not None,
        problem="failed" if held.error else None,
    )
