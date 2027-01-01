# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The administration pages, under ``/admin/``: server-rendered HTML and a little script.

Nothing is loaded from elsewhere (scripts and styles are served from here, a
policy forbids the rest), no cookie but the session, no referrer for other sites.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import csv
import dataclasses
import hashlib
import io
import ipaddress
import json
import logging
import math
import os
import platform
import re
import secrets
import sqlite3
import tempfile
import threading
import time
import unicodedata
from collections.abc import AsyncIterator, Callable, Collection, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from functools import partial
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from zlib import crc32

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from jinja2 import Environment, PackageLoader, select_autoescape
from lantern import ratings
from lantern import signatures as sig
from lantern._base import DocumentError
from lantern.models import AppBackup, Title
from lantern.server import LanternApp
from lantern.server.accounts import ACCOUNT_NAME, UNSET, Device, Invitation, User, parse_time, typed_code
from lantern.server.http import ProblemError, ServerResponse
from lantern.server.messages import StoredMessage
from lantern.server.pairing import CODE_SYMBOLS, Limiter
from lantern.spki import short
from lantern.telemetry import week_of
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from lantern_bridge import (
    SPEC_DRAFT,
    __version__,
    about,
    actions,
    age,
    associations,
    backup,
    build,
    cleanup,
    closing,
    complete,
    composer,
    console_history,
    effects,
    fleet,
    folders,
    health,
    keeping,
    links,
    moving,
    multipart,
    nearby,
    notice_pages,
    offsite,
    outbox,
    pairing_state,
    passkeys,
    people,
    play_time,
    qr,
    rankings,
    releases,
    reminders,
    remote,
    sealing,
    secure_address,
    selfcheck,
    shared_time,
    sheet_edits,
    sheet_images,
    speeds,
    suspending,
    targeting,
    telemetry,
    tls,
    views,
)
from lantern_bridge import services as registry
from lantern_bridge.account import game
from lantern_bridge.account.errors import PeopleSchemaError
from lantern_bridge.actions import Refused as NotDone
from lantern_bridge.admin import (
    answers,
    attention,
    bridges,
    compiled,
    connections_page,
    console,
    family_page,
    feeds,
    health_page,
    home,
    homebrew_page,
    hooks,
    inbox_page,
    maintenance_page,
    mirrors,
    nav,
    neighbour,
    netguard,
    network_page,
    offsite_page,
    opening,
    outgoing,
    passing,
    presets,
    purposes,
    queue_page,
    recipes,
    role_pages,
    settings,
    shore,
    signin,
    standby,
    title_page,
    tokens,
    wishes,
    words,
)
from lantern_bridge.admin.auth import MIN_LENGTH, OUTSIDE, Office, Session
from lantern_bridge.admin.find import find as find_everywhere
from lantern_bridge.admin.i18n import COOKIE as LANG_COOKIE
from lantern_bridge.admin.i18n import HTML_LANG, LANGUAGES, NAMES, counter, flag, marked, pick, translator
from lantern_bridge.admin.listing import Column, Listing, arrange
from lantern_bridge.admin.opening import Load
from lantern_bridge.admin.permissions import TOKEN_RIGHTS, confirmed, holds, may
from lantern_bridge.admin.roles import BEYOND, JOINED, UNWRITABLE, Granted, covers
from lantern_bridge.admin.settings import ENV_NAME
from lantern_bridge.admin.watching import requests as waiting_requests
from lantern_bridge.api import BASE as API_BASE
from lantern_bridge.api.tokens import LIFETIMES, TokenError, TokensOff, TokenStore
from lantern_bridge.app_backups import PART_NAMES, app_names
from lantern_bridge.arrivals import Arrival, Arrivals
from lantern_bridge.catalog import (
    FIRST_DOWN,
    KINDS,
    SORTS,
    TRENDING,
    Catalog,
    TitleInfo,
    figured,
    search,
)
from lantern_bridge.compress import CONVERSIONS
from lantern_bridge.conditions import RuleError, dumps, version_key
from lantern_bridge.config import (
    ATLAS_SITE,
    INBOX_TEMPLATE,
    NETWORK_NAME,
    NOT_A_MIRROR,
    About,
    AerofoilSource,
    Config,
    ConfigError,
    FolderSource,
    HomebrewRepo,
    LanternSource,
    Login,
    RommSource,
    SftpSource,
    ShopSource,
    Source,
    StorageSource,
    changes,
    check,
    kind_of,
    load,
    parse_mailbox,
    parse_telemetry,
    parse_text,
    save,
    storage_source,
)
from lantern_bridge.config import KINDS as SOURCE_KINDS
from lantern_bridge.connections import SIGNIN
from lantern_bridge.delivery import Delivery
from lantern_bridge.downloads import USE as DOWNLOADS
from lantern_bridge.downloads import Downloads
from lantern_bridge.finding import plain
from lantern_bridge.game_requests import DECLINED, DONE, OPEN, REASON_BYTES
from lantern_bridge.hashing import sha_instructions, workers
from lantern_bridge.history import MAX_EVENTS, Event
from lantern_bridge.identify import build as build_identity
from lantern_bridge.identify import console_of
from lantern_bridge.logs import LEVELS, LogRing
from lantern_bridge.mail import FAILS as MAIL_FAILS
from lantern_bridge.mail import domain as mail_domain
from lantern_bridge.mail import returns as mail_returns
from lantern_bridge.mail import texts as mail_texts
from lantern_bridge.mail import ways as mail_ways
from lantern_bridge.mail.mailings import Mailing
from lantern_bridge.maintenance import (
    Keeper,
    MaintenanceError,
    MaintenanceMoved,
    MaintenanceOff,
    spread,
)
from lantern_bridge.message_templates import PLACE
from lantern_bridge.messages import BridgeMessages, Conversation, Desk, refusal
from lantern_bridge.notice_mail import person_of_operator
from lantern_bridge.outbox import Item, OutboxError
from lantern_bridge.passkey_pages import card as passkey_card
from lantern_bridge.passkey_pages import mount as mount_passkeys
from lantern_bridge.rows import known_facts
from lantern_bridge.runtime import Ignored, Runtime
from lantern_bridge.second import STEP_SECONDS, Step
from lantern_bridge.second_pages import COOKIE as STEP_COOKIE
from lantern_bridge.second_pages import LATE, Person, Side
from lantern_bridge.second_pages import mount as mount_second
from lantern_bridge.sendings import MOST, SPANS, Sending, mark_of
from lantern_bridge.sources.certificates import Guard, Standing
from lantern_bridge.sources.romm import Romm
from lantern_bridge.sources.storage import AGREEMENTS, Storage
from lantern_bridge.suspending import messages_open
from lantern_bridge.traffic import Client, Crossing

if TYPE_CHECKING:
    from lantern_bridge.account.pages import Space
    from lantern_bridge.account.store import PersonSession
    from lantern_bridge.notice_events import Events

log = logging.getLogger("lantern_bridge.admin")

_BODY_LIMIT = 8192
_SHEET_LIMIT = 64 * 1024  # a summary and a description of 4 KiB each, as a form sends them
_SHEET_FORM = re.compile(r"/admin/library/[^/]+/sheet")
#: The most the form of a sheet weighs with its images.
_SHEET_UPLOAD = 40 << 20
_SHEET_UNWRITTEN = "The sheet cannot be written."
#: Why an image is refused, in the words of the page.
_IMAGE_PROBLEMS = {
    "type": "This is not a PNG, a JPEG or a GIF.",
    "broken": "This file is damaged or cut short.",
    "size": "An image is 8 MiB at most.",
    "dimensions": "An image is 4096 pixels a side at most.",
    "full": "The images put here already take 512 MiB together: take some off first.",
    "together": "The images are too large together: send 40 MiB at most at a time.",
    "shots": "A game has 8 screenshots at most.",
}
_TOO_QUIET = "A quiet message tells nobody it is there: choose another priority, or leave the e-mail out."
#: The answer to a game names the request of each person who asked for it: some 17 bytes each, so more than 7,000.
_ANSWER_LIMIT = 128 << 10
#: The forms that may bring an image for a message.
_COMPOSER = re.compile(r"/admin/messages/(new|preview|draft|mail|consoles|outbox/erase|with/[^/]+)")
_COOKIE = "lb_session"
_THEME_COOKIE = "lb_theme"
#: The account this browser last tried a message on: its operator's own, most likely.
_TRIAL_COOKIE = "lb_trial"
_OIDC_COOKIE = "lb_oidc"
#: The code of the device to approve, kept while its operator signs in (never an address, so it leads nowhere else).
_PAIR_COOKIE = "lb_pair"
_PAIR_CODE = re.compile(r"[2-9A-HJ-NP-Z]{8,32}")
_LOCKED = (
    "The administration pages are off: people.json or admin.json comes from a newer version of lantern-bridge or "
    "cannot be read. Update lantern-bridge, or restore the file."
)
_ELSEWHERE = "The administration pages answer on the local network only."
_OTHER_NAME = "The administration pages do not answer to this name."
OLD_FORM = "The form is out of date: go back and try again."
NO_ROLE = "This account opens no page of the administration: somebody who runs the bridge gives it a role first."
#: The cookie of an account's session (`account.store.COOKIE`, which reads this package).
ACCOUNT_COOKIE = "lb_signed"
#: What a page says when it cannot be shown: by the reason given, else by the HTTP status, else the last one.
_REFUSALS: dict[str | int, tuple[str, str]] = {
    OLD_FORM: (
        "This form is out of date",
        "Nothing was changed. Go back, load the page again and try once more.",
    ),
    _ELSEWHERE: ("Not from here", "The administration pages answer on the local network only."),
    _OTHER_NAME: (
        "Not at this address",
        "The administration pages do not answer to this name. Use the server's usual address, or add this name to "
        "admin_hosts in the settings file.",
    ),
    links.NOT_SHARED: (
        "Not shared with this site",
        "This server does not share its lists of games with that site. The person who runs it chooses the sites in "
        "the settings. Nothing was sent.",
    ),
    links.NOT_KEPT: (
        "Not kept for this site",
        "This server keeps no list for that site. The person who runs it chooses the sites in the settings. Nothing "
        "was changed.",
    ),
    400: ("This link does not work", "Its address is not complete, or was changed. Nothing was done."),
    closing.CLOSED: (
        "This server is closed",
        "Another one took its place. If it does not answer here soon, tell the person who runs it.",
    ),
    404: ("This page does not exist", "The address may be wrong, or what it showed is gone."),
    405: ("This page does not open this way", "It only answers a button of another page. Start again from the home."),
    503: ("These pages are off for now", "The person who runs the server finds why in its logs."),
    500: ("Something went wrong", "The bridge could not make this page. Its logs say why."),
}
_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self'; font-src 'self'; manifest-src 'self'; worker-src 'self'; form-action 'self'; base-uri 'none'; "
    "frame-ancestors 'none'",
    # Nothing for other sites. Not "no-referrer": a browser then sends "Origin: null" with our own forms, and over
    # http it has no "Sec-Fetch-Site" either, so the sign-in form of a local network would be refused.
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
}
_USER_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.")
_HOST = re.compile(r"[A-Za-z0-9._:\[\]-]{1,255}")
#: The bridge's own site: where the guide sends for what it cannot do itself.
_SITE = "https://bridge.lantern.boreale.dev/"
#: The dot on the tab's icon, by how much it matters.
_DOTS = {"bad": "#ff5a4f", "wait": "#ffc23d", "info": "#33bbff"}
_STATIC = {
    "app.css": "text/css",
    "app.js": "text/javascript",
    "console.css": "text/css",
    "editor.css": "text/css",
    "editor.js": "text/javascript",
    "maintenance.js": "text/javascript",
    "pairing.js": "text/javascript",
    "code.js": "text/javascript",
    "qr-code.js": "text/javascript",
    "qr-decode.js": "text/javascript",
    "passkeys.js": "text/javascript",
    "push.js": "text/javascript",
    "share.js": "text/javascript",
    "site-list.js": "text/javascript",
    "covers.js": "text/javascript",
    "library.js": "text/javascript",
    "sky.js": "text/javascript",
    "slide.js": "text/javascript",
    "title.css": "text/css",
    "title.js": "text/javascript",
    "people.css": "text/css",
    "deck.css": "text/css",
    "mine.css": "text/css",
    "watch.css": "text/css",
    "inbox.js": "text/javascript",
    "watch.js": "text/javascript",
    "theme.js": "text/javascript",
    "suspension.js": "text/javascript",
    "when.js": "text/javascript",
    "bridge.svg": "image/svg+xml",
    "still.svg": "image/svg+xml",
    "icon-192.png": "image/png",
    "icon-512.png": "image/png",
    "grafana-dashboard.json": "application/json",
    "night.webp": "image/webp",
    "night-phone.webp": "image/webp",
    "dawn.webp": "image/webp",
    "dawn-phone.webp": "image/webp",
    "manifest.webmanifest": "application/manifest+json",
    "sora.woff2": "font/woff2",
    "figtree.woff2": "font/woff2",
    "jetbrains-mono.woff2": "font/woff2",
    "twemoji-flags.woff2": "font/woff2",
}
_NOT_THE_SAME = "The consoles are not the same any more: look at the list again, then send."
#: What a settings page says after it saved (a fixed word in the address, never a text).
#: Where a sign-in leads when its address says so (`?to=`).
_AHEAD = {"start": "/start", "password": "/me"}
#: What was typed as a recovery key is not one.
BAD_KEY = "This is not a recovery key, or a letter of it is wrong."
_NOT_KEPT = "This could not be saved: the disk of the server does not take it."
_CLEANUP_PAGE = 50
_DONE = {
    "kept_aside": "It will not be proposed again.",
    "proposed_again": "It is proposed again.",
    "player_tied": "Your player account is ready.",
    "sheet_saved": "The sheet is saved.",
    "sheet_same": "Nothing changed.",
    "player_untied": "Your player account is no longer tied to yours.",
    "work_begun": "The server is in maintenance.",
    "work_planned": "The maintenance is planned.",
    "work_changed": "The maintenance is changed.",
    "work_longer": "It lasts 30 minutes longer.",
    "work_over": "The maintenance is over: the consoles come back.",
    "work_off": "The maintenance is called off.",
    "work_moved": "The maintenance changed meanwhile: look at it again.",
    "code_sent": "A code is on its way to this address. Type it below.",
    "email_removed": "Your address is erased.",
    "copy_key": "The recovery key is set. The first complete copy is being made.",
    "copy_now": "A complete copy is being made.",
    "atlas_asked": "Atlas is being read again. What was here stays until the new data is read.",
    "atlas_images_asked": "The covers and artworks are being taken again. Each stays until its new copy is here.",
    "copy_opens": "The last copy was restored in a scratch folder with your key: all of it is there.",
    "copy_sending": "The last copy is being sent.",
    "copy_away_opens": (
        "The copy sent away was fetched and restored in a scratch folder with your key: it is all there."
    ),
    "copy_away_off": "The copies no longer leave this machine. Those already there were left there.",
    "second_off": "Two-factor sign-in is off.",
    "second_reset": "Two-factor sign-in is reset: they sign in with their password alone, and are told so.",
    "passkeys_reset": "Done: they sign in with their password alone, and are told so.",
    "passkey_added": "Passkey added. Next time, sign in with it.",
    "passkey_renamed": "Passkey renamed.",
    "passkey_removed": "Passkey removed: it opens nothing any more.",
    "saved": "Saved.",
    "added": "Source added.",
    "connecting": "The server is being asked to let the bridge in.",
    **bridges.DONE,
    **passing.DONE,
    **mirrors.DONE,
    **standby.DONE,
    **queue_page.DONE,
    **queue_page.FAILED,
    "removed": "Source removed.",
    "moved": "Source moved.",
    "tied": "Login tied.",
    "untied": "Login removed.",
    "queued": "Hashing again: these files go first.",
    "deleted": "The file was deleted from the disk.",
    "converting": "Queued: the conversion starts when the ones before it are done.",
    "ended": "The session was ended.",
    "token_revoked": "The token is revoked: it opens nothing any more.",
    "token_narrowed": "The token is narrowed.",
    "feed_deleted": "The feed is deleted: nothing answers at its address any more.",
    "roles_changed": "Roles changed.",
    "password_set": "Password set. Their sessions are closed.",
    "role_added": "Role added.",
    "role_changed": "Role changed.",
    "role_removed": "Role removed.",
    "password_changed": "Password changed.",
    "account_made": "Your account is made, and tied to your single sign-on. Your rights have not changed.",
    "account_added": "Account added.",
    "account_changed": "Account changed.",
    "account_deleted": "Account deleted.",
    "mailed": "The message is on its way.",
    "mail_resumed": "Messages go to this address again.",
    "mail_tested": "The service took the test message: look at where it arrives.",
    "mail_forgotten": "The e-mails are off, and the key is forgotten.",
    "invitation_revoked": "Invitation revoked: its code no longer works.",
    "device_changed": "Device changed.",
    "devices_changed": "The selected consoles were changed.",
    "devices_revoked": "The selected consoles were revoked.",
    "accounts_changed": "The selected accounts were changed.",
    "done": "Done.",
    "paired": "Approved: the device connects by itself in a few seconds.",
    "refused": "Refused: the device was told.",
    "gone": "This request has expired or was already answered. Start again on the device.",
    "scan": "Reading the sources again.",
    "notified": "Sent: look at your phone.",
    "undone": "The previous settings are back.",
    "undone_erased": "The previous settings are back. What was erased does not come back.",
    "ended_others": "The other sessions were ended.",
    "imported": "The settings were imported.",
    "homebrew_added": "The repository is added: its latest release is read in a moment.",
    "homebrew_removed": "The repository is removed.",
    "homebrew_checking": "Reading GitHub again.",
    "homebrew_accepted": "Accepted: the repository is read again in a moment.",
    "homebrew_source_added": "The source is added: choose what the consoles see of it.",
    "homebrew_source_set": "The settings of the source are saved.",
    "homebrew_source_removed": "The source is removed.",
    "homebrew_source_checking": "Reading the source again.",
    "homebrew_left_out": "The consoles no longer see it.",
    "homebrew_approve": "The consoles are offered the new version.",
    "homebrew_asks_set": "Saved.",
    "homebrew_back": "The consoles are offered the version before.",
    "homebrew_follow": "New versions are followed again.",
    "request_added": "Marked as added: whoever asked can see it.",
    "request_declined": "Declined: whoever asked can see your answer.",
    "request_gone": "This request was already answered or withdrawn.",
    "message_sent": "Message sent.",
    "goes_on": "It goes on: see below whom it reached so far.",
    "sending_stopped": "Stopped: nobody else receives it.",
    "mailing_stopped": "Stopped: nobody else gets the e-mail.",
    "scheduled": "It is planned: see below when it leaves.",
    "stopped": "Nobody received it. It is a draft again.",
    "too_late": "Too late: this message has left.",
    "draft_kept": "Draft kept.",
    "draft_erased": "Draft erased.",
    "draft_gone": "This draft no longer exists: it was sent or erased.",
    "template_removed": "Template removed.",
    "templates_restored": "The first templates are back.",
    "message_settled": "Settled: this conversation no longer waits for an answer.",
    "app_backup_rights": "Right given. The devices already paired have to pair again to get it.",
    "play_time_rights": "Right given. The devices already paired have to pair again to get it.",
    "app_backups_erased": "The app backups of this account were erased.",
    "telemetry_erased": "What the consoles sent was erased.",
    "ranking_removed": "Removed: no list shows this game any more.",
    "ranking_restored": "Put back: the lists may show this game again.",
    "message_rights": "Right given. The devices already paired have to pair again to get it.",
    "associated": "Associated: the file joins the library once it is hashed.",
    "dissociated": "Removed: the file goes back to the ignored files at the next read of its source.",
    "pinned": "Pinned: it stays here, and what is missing of it is read in the hours of the settings.",
    "unpinned": "No longer pinned: it stays while consoles ask for it.",
    "read_ahead": "What is missing is being read now.",
    "certificate_once": "Trusted until the bridge restarts: the shop is being read.",
    "certificate_pin": "This key is pinned: the shop is being read.",
    "certificate_refuse": "Refused: the bridge sends nothing to this shop.",
    "certificate_forget": "Forgotten: the usual check applies again.",
}


#: The kinds of the journal, in the order of its filter.
def _in_family(kinds: frozenset[str], event: Event) -> bool:
    return event.kind in kinds


_FAMILIES = {key: (label, frozenset(kinds)) for key, label, kinds in words.FAMILIES}


#: Makes the pages that read every console (`apart`).
_PAGES = ThreadPoolExecutor(1, thread_name_prefix="pages")


def _suspension_form(found: User | Device, typed: Mapping[str, str] | None) -> dict[str, object]:
    """What the fields of a suspension hold: what was typed when it was refused, else the suspension there is."""
    if typed is None:
        return suspending.as_form(suspending.shown(found))
    return {
        "reason": typed.get("reason", ""),
        "at": typed.get("at", ""),
        "when": typed.get("when", ""),
        "messages": bool(typed.get("messages")),
    }


def _attachment(extension: str) -> dict[str, str]:
    return {"Content-Disposition": f'attachment; filename="lantern-bridge-journal.{extension}"'}


def iso_time(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).isoformat(timespec="seconds")


def _log_safe(value: object) -> str:
    """A value from a request, flattened to one line so it cannot forge a log entry."""
    return str(value).replace("\r", " ").replace("\n", " ")


def _csv_safe(value: str) -> str:
    """A spreadsheet runs a cell that starts with = + - @ as a formula: a quote in front keeps it text."""
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


#: What the live stream may follow: the pages' fragments and the state. Each is asked again as the same session.
#: Live streams one session may keep open at once (a page opens one per block it follows).
_STREAMS_PER_SESSION = 8
#: What a list says when what was ticked "all of them" is not the same any more.
_MOVED = "The list has changed since: nothing was done. Look at it again, then choose."
_BULK = 200  # titles one bulk action or one selection export takes
#: What the address of the library page may say.
_ASKED = ("q", "type", "source", "state", "genre", "console", "theme", "press", "buzz", "sheet", "sort", "dir", "view")
_BUSY, _IDLE, _SETTLE, _BEAT = (
    1.0,
    5.0,
    0.25,
    15.0,
)  # seconds: look again while busy, while idle, after a change; keep-alive
_FOLLOWED = (
    "/admin",
    "/admin/",
    "/admin/activity",
    "/admin/connections",
    "/admin/config/atlas",
    "/admin/activity/traffic",
    "/admin/activity/network",
    "/admin/activity/queue",
    "/admin/library/kept",
    "/admin/library/arrivals",
    "/admin/bridges",
    "/admin/mirrors",
    "/admin/standby",
    "/admin/maintenance",
    "/admin/start",
    "/admin/status",
    "/admin/api/state",
    "/admin/api/badges",
    "/admin/tasks",
    "/admin/sources",
    "/admin/requests",
    "/admin/messages",
    "/admin/messages/sent",
    "/admin/messages/outbox",
    hooks.PATH,
)
#: What becomes of an invitation, or of a webhook, followed on its own page.
_ONE = re.compile(r"/admin/(invitations/i_|config/webhooks/wh_|messages/sent/|bridges/(to|from)/)[A-Za-z0-9._-]{1,64}")


def picture(found: ServerResponse | None) -> Response:
    """An image the SDK gives, as a page's own: with the pages' headers, and never kept by a cache on the way."""
    if found is None or found.status != 200:
        return Response("No such image.", 404, headers=_HEADERS)
    return Response(b"".join(found.iter_body()), media_type=found.headers.get("Content-Type"), headers=_HEADERS)


async def _ask(request: Request, target: str) -> str | None:
    """The body that `target` would answer to this very request (same cookies, same checks), or None if it fails."""
    path, _, query = target.partition("?")
    scope = {
        key: request.scope[key]
        for key in ("type", "asgi", "http_version", "scheme", "server", "client", "root_path", "headers")
        if key in request.scope
    }
    scope.update(method="GET", path=path, raw_path=path.encode(), query_string=query.encode(), replay=True)
    answer: dict[str, Any] = {"body": b"", "status": 0}

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            answer["status"] = message["status"]
        elif message["type"] == "http.response.body":
            answer["body"] += message.get("body", b"")

    await request.app(scope, receive, send)
    return answer["body"].decode("utf-8", "replace") if answer["status"] == 200 else None


async def apart[T](make: Callable[[], T]) -> T:
    """Makes what takes longer the more consoles there are, out of the loop that serves these consoles. One at a time:
    several at once would not be ready sooner, and would leave the consoles less of the processor."""
    return await asyncio.get_running_loop().run_in_executor(_PAGES, make)


def _owners(config: Config) -> tuple[Any, ...]:
    """What only the owner may change (`permissions.py`)."""
    pages = (config.public, config.admin_lan_only, config.account_pages, config.status_page)
    return (*pages, config.two_factor)


def is_local(host: str | None) -> bool:
    """Whether an address is the machine itself or on a private network."""
    try:
        address = ipaddress.ip_address((host or "").split("%")[0])
    except ValueError:
        return False
    return address.is_loopback or address.is_private or address.is_link_local


def pair_code(typed: str | None) -> str:
    """A pairing or invitation code as it was typed (case, spaces and dashes do not count); empty for anything else."""
    code = typed_code((typed or "")[:128])
    return code if _PAIR_CODE.fullmatch(code) else ""


def _grouped(code: str) -> str:
    return "-".join(code[i : i + 4] for i in range(0, len(code), 4))


def is_loopback(host: str | None) -> bool:
    try:
        return ipaddress.ip_address((host or "").split("%")[0]).is_loopback
    except ValueError:
        return False


def _estimate_text(size: int, expected: int, lang: str) -> str:
    """A result's expected size and how it compares with the source ("170.2 MiB, -30 %")."""
    change = round((expected / size - 1) * 100) if size else 0
    return f"{words.size(expected, lang)}, {'-' if change < 0 else '+'}{abs(change)} %"


#: The fields of a title's sheet, as the "where it comes from" card names them.
_SHEET_FIELDS = {
    "name": "Name",
    "summary": "Summary",
    "description": "Description",
    "developer": "Developer",
    "publisher": "Publisher",
    "release": "Release",
    "genres": "Genres",
    "tags": "Tags",
    "players": "Players",
    "languages": "Languages",
    "icon": "Icon",
    "banner": "Banner",
    "screenshots": "Screenshots",
    "ratings": "Age ratings",
    "atlas": "Wikidata item",
}


def _sheet_said(title: Title, field: str) -> str:
    """A field of a sheet as the form of the changed sheets writes it; empty when the sheet does not say it."""
    value = getattr(title, field)
    if not value:
        return ""
    if field == "ratings":
        return ", ".join(f"{r.system} {r.rating}" for r in value)
    if field == "players":
        return sheet_edits.written(field, (value.min, value.max))
    return value if isinstance(value, str) else ", ".join(value)


#: The ratings one may choose for a game: by board, each with the age it is read as.
_RATING_CHOICES = tuple(
    (
        system,
        tuple(
            (
                f"{system}:{rating}",
                f"{system} {rating}" + ("" if rating.removesuffix("+") == str(age) else f" · {age}+"),
            )
            for rating, age in scale.items()
        ),
    )
    for system, scale in ratings.AGES.items()
)


class Admin:
    def __init__(
        self,
        config: Config,
        runtime: Runtime,
        lantern: LanternApp,
        ring: LogRing,
        store: Office,
        *,
        config_path: Path,
    ) -> None:
        self.config, self.runtime, self.lantern, self.ring, self.store = config, runtime, lantern, ring, store
        self.config_path = config_path
        accounts = lantern.accounts
        self.tokens: TokenStore | None = getattr(accounts, "tokens", None)  # those of the API, also while it is off
        self.space: Space | None = None  # the accounts' own pages, once mounted (see account/pages.py)
        self.second: Side  # the pages of an operator's second factor, set by `mount`
        self.events: Events  # set by the application: what people are told of
        self.delivery: Delivery  # set by the application when messages are on: how they leave
        self.reloader: Any = None  # the server that swaps itself for a new one when the settings change
        self.networks = netguard.parse_networks(config.admin_allow)
        self.proxies = netguard.parse_networks(nearby.proxies_of(config))
        self.sign_in = config.sign_in
        self.oidc: signin.OidcSignIn | None = None
        if self.sign_in is not None and self.sign_in.oidc is not None:
            oidc = self.sign_in.oidc
            client_key = os.environ.get(oidc.secret_env) if oidc.secret_env else None
            if oidc.secret_env and not client_key:
                log.warning("single sign-on: the variable the settings name for the client's key is not set")
            self.oidc = signin.OidcSignIn(oidc, client_key, noted=partial(runtime.connections.note, SIGNIN))
        self.attempts = Limiter(5, 300.0)  # wrong passwords, per address
        self.typed = Limiter(5, 600.0)  # codes that confirm the address of an operator, per operator
        self.trials = Limiter(20, 600.0)  # tries of a connection, for all the operators
        self.mails = Limiter(10, 3600.0)  # messages an operator sends to one person, and test ones
        self.codes = Limiter(10, 600.0)  # pairing codes that name no device, per address (spec § 5.2)
        self.pairs = pairing_state.Followed()  # the pairings a page follows to their end, for the accounts' pages too
        self.starts = Limiter(
            20, 300.0
        )  # single sign-on attempts begun, per address: they take a place in a short table
        self.accounts = Limiter(30, 900.0)  # and per name, wide enough that a stranger cannot lock the real one out
        self.folders = folders.Finder(runtime.state_dir)  # those the setup guide offers
        self.streams: dict[str, int] = {}  # open /admin/live streams, per session
        self.env = Environment(
            loader=PackageLoader("lantern_bridge.admin", "templates"),
            autoescape=select_autoescape(["html"]),
            bytecode_cache=compiled.KEPT,
        )
        words.install(self.env)
        self.env.globals["agreed_names"] = pairing_state.names
        self.env.globals["service_names"] = pairing_state.service_names
        self.env.globals["plain_on"] = lambda: self.config.plain_http
        self.env.globals["games_on"] = lambda: self.runtime.games_on
        self.env.globals["came_plain"] = lambda device: device in self.runtime.plain.consoles
        self.env.globals["tone_of"] = lambda name: crc32(name.encode()) % 12  # one of app.css's colours
        self.env.globals["still"] = {"top": opening.STILL, "looks": opening.looks()}

    # -- state ---------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        runtime, index = self.runtime, self.runtime.index
        counts, by_source = index.counts(), index.counts_by_source()
        pending_bytes = index.pending_bytes()
        stats = runtime.stats
        rate = stats.hashed_bytes / stats.hashing_seconds if stats.hashing_seconds > 0 else 0.0
        apps, titles = runtime.projection.served()
        sources = []
        for source in self.config.sources:
            seen = stats.sources.get(source.id)
            c = by_source.get(source.id, {"hashed": 0, "pending": 0})
            sources.append(
                {
                    "id": source.id,
                    "path": source.location,
                    "reachable": seen.reachable if seen else None,
                    "scanned": seen.scanned if seen else None,
                    "error": seen.error if seen else None,
                    "degraded": seen.degraded if seen else False,
                    "latency": seen.latency if seen else None,
                    "certificate": held.state if (held := self.standing(source)) else None,
                    "free": seen.free if seen else None,
                    "hashed": c["hashed"],
                    "pending": c["pending"],
                }
            )
        return {
            "hashed": counts["hashed"],
            "pending": counts["pending"],
            "total": counts["hashed"] + counts["pending"],
            "pending_bytes": pending_bytes,
            "rate": rate,
            "eta": (pending_bytes / rate) if rate > 0 and counts["pending"] else None,
            "games_on": runtime.games_on,
            "apps": apps,
            "titles": titles,
            "sources": sources,
            "waiting": len(pairing_state.listed(self.lantern.desk)),
        }

    def lines(self, state: dict[str, Any], lang: str) -> list[home.Line]:
        """The state of the bridge, as the home page says it."""
        return home.lines(
            self.runtime, state, build.label(), lambda n: words.size(n, lang), lambda s: words.duration(s, lang)
        )

    def standing(self, source: Source) -> Standing | None:
        """Where a source stands with its certificate: None for a folder, and for a shop the usual check accepts."""
        return self.runtime.certificate(source) if isinstance(source, ShopSource) else None

    def kept_histories(self) -> list[int]:
        """The size of each history of a console the bridge keeps."""
        records = self.lantern.telemetry
        return [e.history_size for e in records.entries() if e.since is not None] if records is not None else []

    # -- settings file -------------------------------------------------------

    def file(self) -> Config:
        """The settings as the file has them (the running ones when there is no file yet)."""
        return load(self.config_path) if self.config_path.exists() else deepcopy(self.config)

    @property
    def previous_path(self) -> Path:
        return self.config_path.with_name(self.config_path.name + ".previous")

    def write(self, config: Config) -> list[str]:
        """Checks, then writes and answers what changed (see `config.changes`); ConfigError for what the reader
        would refuse.

        The file it replaces is kept beside it (`.previous`, one level) so that the pages can take the last change
        back. Writing the same settings again keeps nothing new.
        """
        checked = check(config)
        done: list[str] = changes(self.config, checked)  # no file yet: the running settings are what changes
        if self.config_path.exists():
            try:
                before = load(self.config_path)
            except ConfigError:
                before = None  # a file the reader refuses is not worth keeping: save() says why
            if before is not None:
                done = changes(before, checked)
            if before is not None and before.to_toml() != checked.to_toml():
                keep = self.previous_path
                fd = os.open(keep, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(before.to_toml())
        save(self.config_path, checked)
        self._prune_icons(checked)
        return done

    def _prune_icons(self, config: Config) -> None:
        """Deletes the logos neither these settings nor those the pages can bring back name."""
        try:
            before = load(self.previous_path).about.icon if self.previous_path.exists() else None
        except (ConfigError, OSError):
            return  # not known: nothing is deleted
        about.prune(self.config_path, (config.about.icon, before))

    def audit(self, session: Any, done: list[str], how: str) -> None:
        """Puts in the journal who changed the settings, from where, and what (never a value that may be private)."""
        who = f"{session.name} ({session.role})"
        where = f" from {session.address}" if session.address else ""
        what = ", ".join(done) if done else how
        self.runtime.history.event("settings", subject=who[:64], detail=f"{how}{where}: {what}", actor=session.name)

    def undo(self) -> list[str]:
        """Brings the settings from before the last change back (and that change becomes the one to take back)."""
        if not self.previous_path.exists():
            raise ConfigError("There is nothing to undo.")
        return self.write(load(self.previous_path))

    async def change(self, edit: Callable[[Config], str | None], who: Any, how: str) -> None:
        """Changes the settings with `edit` (it says what is wrong, if anything), notes it in the journal and puts them
        into effect. `who` has a name, a role and an address. ConfigError or OSError when nothing was changed. Only
        from the server's own loop: nothing comes between reading the file and writing it."""
        config = self.file()
        if (text := edit(config)) is not None:
            raise ConfigError(text)
        done = self.write(config)
        log.info("settings changed: %s", how)
        self.audit(who, done, how)
        await self.apply()

    async def drop_login(self, who: Any, account: str) -> None:
        """An AeroFoil login tied to a deleted account goes with it, so that no name of a secret stays behind. `who`,
        and from where: as `change`."""
        try:
            config = self.file()
            aero = self.aerofoil(config)
            if aero is None or not any(x.account == account for x in aero.logins):
                return
            kept = tuple(x for x in aero.logins if x.account != account)
            config.sources[config.sources.index(aero)] = dataclasses.replace(aero, logins=kept)
            self.audit(who, self.write(config), "login removed with its account")
            await self.apply()
        except (ConfigError, OSError) as error:
            log.warning("the AeroFoil login of a deleted account could not be removed: %s", type(error).__name__)

    async def apply(self) -> None:
        """Puts the settings file just written into effect, without a restart (see reload.py)."""
        if self.reloader is not None:
            await self.reloader.reload()

    def restart_needed(self) -> bool:
        try:
            return self.file().to_toml() != self.config.to_toml()
        except ConfigError:
            return True

    def aerofoil(self, config: Config) -> AerofoilSource | None:
        return next((s for s in config.sources if isinstance(s, AerofoilSource)), None)

    def consoles_that_sent(self) -> int:
        """How many consoles have something of their telemetry kept here."""
        records = self.lantern.telemetry
        return len({e.console for e in records.entries()}) if records is not None else 0

    def consoles(self) -> list[Device]:
        """The consoles of people: another bridge or a mirror is none."""
        accounts: Any = self.lantern.accounts
        found: list[Device] = accounts.consoles() if accounts is not None else []
        return found

    # -- plumbing ------------------------------------------------------------

    def lang(self, request: Request) -> str:
        return pick(request.cookies.get(LANG_COOKIE), request.headers.get("accept-language"))

    def tr(self, request: Request) -> Any:
        return translator(self.lang(request))

    def shelf(self) -> composer.Shelf:
        """What a message's button may open."""
        return composer.Shelf(self.lantern, self.runtime.projection, self.runtime.browser.catalog)

    def role_names(self, tr: Callable[..., str], session: Session | None) -> dict[str, str]:
        """What the pages call each role: the built-in ones, those made here, and the one of who reads."""
        names = {
            "owner": tr("owner"),
            "admin": tr("administrator"),
            "manager": tr("manager"),
            "observer": tr("read-only"),
        }
        names |= {role.name: role.name for role in self.store.roles.custom()}
        if session is not None and session.role not in names:  # several roles of a single sign-on
            names[session.role] = ", ".join(names.get(n, n) for n in session.role.split(JOINED))
        return names

    def was_named(self, session: Session | None) -> str:
        """The name this person signed in with before the accounts became one, while they have not typed the new one."""
        if session is None or session.source != "local":
            return ""
        with contextlib.suppress(PeopleSchemaError, OSError):
            return next((old for old, new in self.store.people.renamed().items() if new == session.name), "")
        return ""

    def page(
        self, request: Request, template: str, session: Session | None = None, status: int = 200, **ctx: Any
    ) -> HTMLResponse:
        lang = self.lang(request)
        tr = translator(lang)
        menu = self.menu(session.role if session else None, tr, ctx.get("active", ""))
        # one's own pages, in the same menu, wherever they can be opened from here
        waits: dict[str, int] = {}
        places, user = None, session.user if session is not None and session.source == "local" else None
        if user is not None and self.space is not None and self.personal(request):
            places, waits = self.space.own(user, tr)
        html = self.env.get_template(template).render(
            session=session,
            menu=nav.joined(menu, places, tr),
            finds=menu.pages + (places.pages if places else []),
            personal=places is not None,
            waits=waits,
            request_path=request.url.path,
            can=(lambda path, method="GET": may(session.role, method, path)) if session else (lambda *_: False),
            version=build.label(),
            draft=SPEC_DRAFT,
            name=self.config.name,
            developer=self.config.developer,
            was_named=self.was_named(session),
            no_account=session is not None
            and session.source != "local"
            and request.url.path.rstrip("/") == "/admin"
            and self.space is not None,
            reload_error=getattr(self.reloader, "error", None),
            untold=self.events.notices.store.unseen(self.events.operator(session)) if session else 0,
            mark=partial(nav.total, self.badges(session.role) if session else {}),
            server_key=tls.server_key(self.config) or self.runtime.serving_key.found,
            key_read_at=self.runtime.serving_key.host if self.runtime.serving_key.found else "",
            fingerprint=lambda key: sig.short_fingerprint(key) if key else "",
            preset_labels={
                "full": tr("Full"),
                "child": tr("Child"),
                "guest": tr("Guest"),
                "custom": tr("Custom"),
            },
            roles=self.role_names(tr, session),
            lang=lang,
            theme="light" if request.cookies.get(_THEME_COOKIE) == "light" else "dark",
            mode=request.cookies.get(_THEME_COOKIE)
            if request.cookies.get(_THEME_COOKIE) in ("light", "dark")
            else "auto",
            htmllang=HTML_LANG[lang],
            lang_flag=flag(lang),
            lang_code=lang.split("-")[0].upper()
            if lang in ("en", "fr", "de", "es", "it", "nl", "pt", "ru", "ja", "ko")
            else lang.upper(),
            languages=[(code, NAMES[code], flag(code)) for code in LANGUAGES],
            here=request.url.path if request.url.path.startswith("/admin") else "/admin/",
            rights=lambda scopes: words.rights(scopes, tr),
            asks_on=self.runtime.asks is not None,
            right_names=words.RIGHTS,
            version_of=lambda code, name=None: words.version(code, name, tr),
            _=tr,
            _n=counter(lang),
            _h=marked(lang),
            reason=lambda error: words.why(error, tr),
            settled=words.settled,
            happened=lambda event: words.happened(event.kind, event.detail, tr, counter(lang)),
            leaving=self.leaving(session, tr),
            work=maintenance_page.bar(self.runtime.maintenance) if session else None,
            back_over=self.back_over(),
            **(self.second.notices(self.second.person(session)) if session is not None else {}),
            **ctx,
        )
        return HTMLResponse(html, status_code=status, headers=_HEADERS)

    def menu(self, role: str | None, tr: Callable[..., str], active: str = "") -> nav.Menu:
        """What a role opens of the administration, for its menu."""
        off = set(registry.hidden_pages(self.config))
        # What people already saved here stays within reach, and the page being shown keeps its tab
        store = self.space.accounts.app_backups if self.space is not None else None
        if store is not None and any(True for _ in store.held()):
            off.discard("app-backups")
        return nav.build(
            role,
            self.config.developer,
            tr,
            far=bool(self.runtime.far),
            line=active == "queue" or (self.runtime.line is not None and self.runtime.line.matters),
            off=off - {active},
        )

    def personal(self, request: Request) -> bool:
        """Whether one's own pages can be opened from where this request comes."""
        return self.space is not None and self.space.offered(request)

    def back_over(self) -> float:
        """Over how many seconds the consoles come back after a maintenance."""
        return spread(keeper.consoles()) if (keeper := self.runtime.maintenance) is not None else 0

    def behind(self, path: str) -> tuple[str, str] | None:
        """The title (or homebrew) and the part of it a transfer's address leads to, when it is a file's."""
        from lantern_bridge.accounts import BridgeAccounts  # here: that module reads this package

        accounts = self.lantern.accounts
        _, address, ident = path.rpartition("/files/")
        found = accounts.behind(self.runtime, ident) if address and isinstance(accounts, BridgeAccounts) else None
        return found[:2] if found is not None else None

    def loads(self, crossings: Sequence[Crossing], names: Mapping[str, str], *, named: bool = True) -> list[Load]:
        """The first files on their way, as the drawing of the bridge shows them. `names`: the consoles, by key."""
        titles, out = self.runtime.browser.catalog().titles, []
        for one in crossings[: opening.SHOWN]:
            behind = self.behind(one.path)
            title = titles.get(behind[0]) if behind is not None else None
            ident, name = (title.title_id, title.name) if title is not None else ("", "")
            if behind is not None and behind[1] == "homebrew":
                brews = self.runtime.projection.library.homebrew(())
                name = next((entry.name for entry in brews if entry.id == behind[0]), "")
            to = names.get(one.key) or one.client
            share = min(one.sent / one.size, 1.0)
            out.append(Load(str(one.id), ident, name, to if named else "", share))
        return out

    def leaving(self, session: Session | None, tr: Callable[..., str]) -> list[outgoing.Row]:
        """What this operator just sent and can still stop: every page says so."""
        store = self.runtime.messages
        return outgoing.rows(store.outbox.held(session.name), tr) if session is not None and store is not None else []

    def home(self, request: Request, state: str) -> HTMLResponse:
        """The page at the root, for a person who opens the bridge's address in a browser: no figure, no version,
        nothing the protocol's own routes do not already say. `state`: how the services are together, in the words of
        their page. Self-contained, so it needs no file the local-network guard would refuse to a stranger; its one
        style block is allowed by its hash."""
        lang = self.lang(request)
        html = self.env.get_template("home.html").render(
            scene=dataclasses.replace(opening.STILL, dark=state == "down"),
            lang=HTML_LANG[lang],
            name=self.config.name,
            state=state,
            admin=self.reachable(request),
            _=translator(lang),
            account=self.space is not None and self.space.offered(request),
            services=self.space is not None and self.space.open_status,
            address=self.address(request),
        )
        return self.alone(html)

    def refusal(self, request: Request, status: int, detail: str = "") -> Response:
        """Why a page is not shown, as a page: in the frame of who is signed in, or alone. A script, or anything that
        does not ask for a page, gets the plain words."""
        if "text/html" not in request.headers.get("accept", ""):
            return Response(detail or str(status), status, headers=_HEADERS, media_type="text/plain")
        t = self.tr(request)
        title, text = _REFUSALS.get(detail) or _REFUSALS.get(status) or _REFUSALS[500]
        said = {"title": t(title), "text": t(text)}
        if status == 500:  # what failed may be what draws the frame: the page alone asks for nothing
            pass
        elif request.url.path.startswith("/account"):
            who = self.space.signed(request) if self.space is not None and self.space.offered(request) else None
            if self.space is not None and who is not None:
                return self.space.page(request, "shared/refused.html", who, status, said=said, onward="/account")
        elif self.welcome(request) and (session := self.session(request)) is not None:
            return self.page(request, "refused.html", session, status, active="", said=said, onward="/admin/")
        lang = self.lang(request)
        html = self.env.get_template("refusal.html").render(
            lang=HTML_LANG[lang],
            theme=request.cookies.get(_THEME_COOKIE) if request.cookies.get(_THEME_COOKIE) in ("light", "dark") else "",
            name=self.config.name,
            said=said,
            onward="/",
            _=t,
        )
        return self.alone(html, status)

    def onward(
        self, request: Request, target: str, title: str = "Sign in", referrer: str = "no-referrer"
    ) -> HTMLResponse:
        """A page that leads on by itself, for where a redirect would lose a strict cookie."""
        lang = self.lang(request)
        t = translator(lang)
        html = self.env.get_template("onward.html").render(
            lang=HTML_LANG[lang], name=self.config.name, target=target, title=t(title), referrer=referrer, _=t
        )
        return self.alone(html)

    @staticmethod
    def alone(html: str, status: int = 200) -> HTMLResponse:
        """A page that asks for no other file: its one style block is allowed by its hash."""
        style = re.search(r"<style>(.*?)</style>", html, re.S)
        digest = base64.b64encode(hashlib.sha256((style.group(1) if style else "").encode()).digest()).decode()
        headers = {
            **_HEADERS,
            "Content-Security-Policy": f"default-src 'none'; style-src 'sha256-{digest}'; base-uri 'none'; "
            "form-action 'none'; frame-ancestors 'none'",
        }
        return HTMLResponse(html, status_code=status, headers=headers)

    def change_password(self, request: Request) -> Response:
        """The page that changes a password. A person signs in first when they have to, and lands there."""
        ways = [("/account/login?to=password", "My account")] if self.space and self.space.offered(request) else []
        local = self.sign_in is None or self.sign_in.local
        if local and self.reachable(request) and self.welcome(request):
            ways.append(("/admin/login?to=password", "The administration"))
        if not ways:
            raise HTTPException(404)
        if len(ways) == 1:
            return RedirectResponse(ways[0][0], status_code=303, headers=_HEADERS)
        lang = self.lang(request)
        t = translator(lang)
        html = self.env.get_template("change_password.html").render(
            lang=HTML_LANG[lang], name=self.config.name, ways=[(href, t(label)) for href, label in ways], _=t
        )
        return self.alone(html)

    def title_link(self, request: Request) -> Response:
        """Where a web site's link to a game leads (spec § 24.1). It does nothing and looks nothing up: whoever has no
        session is told the same whatever the game. The visit comes from another site, so the strict cookie is not in
        it: this page of our own leads on, and the cookie goes with that."""
        if self.space is None or not self.config.account_pages.enabled or self.space.people.locked is not None:
            raise HTTPException(404)
        asked = links.read_title(request.url.query)
        if asked is None:
            return self.refusal(request, 400)
        return self.onward(request, f"{links.PAGE}?{links.title_query(*asked)}", "The game you chose", "same-origin")

    def share_link(self, request: Request) -> Response:
        """Where a web site asks for a person's list of games (spec § 24.2): it leads on as `title_link` does, unless
        the person who runs the server did not choose that site."""
        if self.space is None or not self.config.account_pages.enabled or self.space.people.locked is not None:
            raise HTTPException(404)
        asked = links.read_share_link(request.url.query)
        if asked is None:
            return self.refusal(request, 400)
        if not links.shares(self.config, asked.origin):
            return self.refusal(request, 403, links.NOT_SHARED)
        target = f"{links.SHARE_PAGE}?{links.share_query(asked)}"
        return self.onward(request, target, "Share your list of games", "same-origin")

    async def image(self, title_id: str, kind: str) -> Response:
        """An image of a title's sheet (icon, banner or shot-N), read from what the library serves."""
        projection = self.runtime.projection
        sheet = projection.title(title_id.upper())
        shots = sheet.screenshots or [] if sheet is not None else []
        picked = None
        if sheet is not None and kind in ("icon", "banner"):
            picked = sheet.icon if kind == "icon" else sheet.banner
        elif sheet is not None and kind.startswith("shot-") and kind[5:].isdigit() and int(kind[5:]) < len(shots):
            picked = shots[int(kind[5:])]
        ref = projection.library.media(picked.url.rsplit("/", 1)[-1]) if picked is not None else None
        data = ref.data if ref is not None else None
        if ref is not None and data is None and ref.path and ref.size <= sheet_images.MAX_IMAGE:  # kept in a file
            try:
                data = await asyncio.to_thread(Path(ref.path).read_bytes)
            except OSError:
                data = None
        if ref is None or data is None:
            return Response("No such image.", 404, headers=_HEADERS)
        return Response(
            data,
            media_type=ref.content_type,
            headers={**_HEADERS, "Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"},
        )

    def passkey_endpoints(self, request: Request) -> Response:
        """Where a password manager sends a person who adds or looks after their passkeys: the page that changes a
        password shows them too."""
        at = self.site(request)
        if self.space is not None and self.space.offered(request):
            root = "/account"
        elif (self.sign_in is None or self.sign_in.local) and self.reachable(request) and self.welcome(request):
            root = "/admin"
        else:
            raise HTTPException(404)
        if at is None:
            raise HTTPException(404)
        page = f"{at.origin}{root}/login?to=password"
        return JSONResponse({"enroll": page, "manage": page}, headers={"Cache-Control": "no-store"})

    def code_field(self, request: Request) -> dict[str, Any]:
        """What the field of a device's code needs (_code_form.html): how long this server's codes are, the other
        address it is known by, and what was typed."""
        public = urlsplit(self.oidc.oidc.public_url).netloc if self.oidc is not None else ""
        return {
            "symbols": CODE_SYMBOLS,
            "hosts": public,
            "typed": _grouped(pair_code(request.query_params.get("code"))),
        }

    def pair(self, request: Request) -> Response:
        """`/pair`, where a device's QR code leads: the code and the server's key, to compare with the device before
        any password is typed, and the ways on: the person's own account, which approves for itself, and the
        administration, which signs in and approves for anybody. A page, not a
        redirect (spec § 2.4), which also lets the strict session cookie go with the next click. It approves nothing,
        and never says whether a code is a good one."""
        invitation = pair_code(request.query_params.get("invitation"))
        here = self.welcome(request)
        code = pair_code(request.query_params.get("code"))
        lang = self.lang(request)
        html = self.env.get_template("pair_public.html").render(
            lang=HTML_LANG[lang],
            name=self.config.name,
            code=_grouped(invitation or code),
            invitation=bool(invitation),
            address=self.address(request),
            onward="/admin/pair" + (f"?code={code}" if code else "") if here else None,
            account="/account/pair" + (f"?code={code}" if code else "")
            if self.space is not None and self.space.offered(request)
            else None,
            server_key=tls.server_key(self.config),
            _=translator(lang),
        )
        return self.alone(html)

    def diagnostic(self) -> dict[str, Any]:
        """What helps to understand a bridge from far away, with no secret: no password, no address's login,
        no token; a variable's name and whether it is set, never its value."""
        import lantern

        state = self.state()
        sources = []
        for source in self.config.sources:
            row: dict[str, Any] = {"id": source.id, "kind": kind_of(source)}
            if isinstance(source, ShopSource):
                # the host only: a shop's path may hold the secret it wants, and this file is meant to be shared
                parts = urlsplit(source.url)
                row["address"] = f"{parts.scheme}://{parts.hostname}{f':{parts.port}' if parts.port else ''}/"
                row["user_set"] = source.user is not None
                row["certificate"] = held.state if (held := self.standing(source)) else None
                row["password_env"] = source.password_env
                row["password_set"] = source.password_env in os.environ if source.password_env else None
                if isinstance(source, LanternSource):
                    now = neighbour.standing(self.runtime, source)
                    row["connected"] = now is not None and now.state == "on"
                    row["version"] = now.version if now is not None else None
                if isinstance(source, RommSource):
                    row["token_env"] = source.token_env
                    row["files"] = source.files
                    row["token_set"] = bool(source.token_env and os.environ.get(source.token_env))
                    row["version"] = shop.version if (shop := self.runtime.shops.get(source.id)) else None
            if isinstance(source, AerofoilSource):
                row["logins"] = len(source.logins)
            sources.append(row)
        return {
            "schema": 1,
            "generated": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "bridge": __version__,
            "channel": build.channel(),
            "revision": build.revision(),
            "lantern_sdk": getattr(lantern, "__version__", None),
            "draft": SPEC_DRAFT,
            "python": platform.python_version(),
            "system": f"{platform.system()} {platform.machine()}",
            "uptime_seconds": int(time.time() - self.runtime.stats.started),
            "public": self.config.public,
            "admin_lan_only": self.config.admin_lan_only,
            "remote_rate": self.config.remote_rate,
            "sources": sources,
            "state": {k: v for k, v in state.items() if k != "sources"},
            "source_states": [
                {**{k: v for k, v in row.items() if k not in ("path", "error")}, "failed": bool(row["error"])}
                for row in state["sources"]
            ],
            "restart_needed": self.restart_needed(),
            "recent_problems": [
                {"time": line.time, "level": line.level}  # not the message: it names files and addresses
                for line in self.ring.since(0, "WARNING", limit=200)
            ],
        }

    def badges(self, role: str | None = "admin") -> dict[str, dict[str, Any]]:
        """What the menu marks with a dot: where something needs a look, or is going on. Each entry is a count and a
        level (bad: broken, wait: worth a look, info: going on). An entry of the menu sums its pages (`nav.total`)."""
        runtime = self.runtime
        found: dict[str, dict[str, Any]] = {}

        def put(key: str, count: int, level: str) -> None:
            if count > 0:
                found[key] = {"n": count, "level": level}

        pairings = pairing_state.listed(self.lantern.desk)
        look = [i for i in attention.collect(runtime, pairings, self.restart_needed()) if i.level != attention.INFO]
        put("overview", len(look), "bad" if any(i.level == attention.BAD for i in look) else "wait")
        put("activity", len(runtime.traffic.active), "info")
        put("library", len(runtime.browser.catalog().flagged()), "wait")
        put("inbox", sum(runtime.arrivals_waiting()), "wait")
        put("pairings", len(pairings), "wait")
        down = sum(1 for state in runtime.stats.sources.values() if state.reachable is False)
        slow = sum(1 for state in runtime.stats.sources.values() if state.degraded)
        put("sources", down or slow, "bad" if down else "wait")
        service = runtime.homebrew_sources
        risky, unread = (len(service.held()), len(service.failing())) if service is not None else (0, 0)
        risky += sum(bool(row.get("held")) for row in (runtime.releases.status() if runtime.releases else []))
        wrong = sum(1 for row in (runtime.releases.status() if runtime.releases else []) if row["error"])
        ask = len(service.waiting()) if service is not None else 0
        ask += sum(bool(row.get("waiting")) for row in (runtime.releases.status() if runtime.releases else []))
        put("homebrew", wrong + risky + unread + ask, "bad" if wrong or risky else "wait")
        jobs = runtime.compressor.jobs() if runtime.compressor is not None else []
        failed = sum(1 for j in jobs if j.state == "failed" and time.time() - j.finished < 3600)
        busy = sum(1 for j in jobs if j.state in ("queued", "running"))
        put("tasks", failed or busy, "bad" if failed else "info")
        put("mirrors", len(runtime.mirrors.waiting()) if runtime.mirrors is not None else 0, "wait")
        put("standby", len(attention.standby_items(runtime)), "wait")
        put("bridges", len(attention.bridge_items(runtime)), "wait")
        put("requests", waiting_requests(runtime), "info")
        put("messages", runtime.messages.waiting() if runtime.messages is not None else 0, "wait")
        put("messages-outbox", len(runtime.messages.outbox.missed()) if runtime.messages is not None else 0, "wait")
        # Only the pages the role may open carry a dot
        where = {"overview": "", "messages-outbox": "messages/outbox", "inbox": "library/arrivals"}
        return {k: v for k, v in found.items() if may(role, "GET", f"/admin/{where.get(k, k)}")}

    def report(self, full: bool = False) -> str:
        """The bridge's state as text to paste in a support request. Without `full` it holds no password, no
        token, no address and no path, and none of the messages of the log (they name files)."""
        import lantern

        state = self.state()
        config, runtime = self.config, self.runtime
        chunks = runtime.chunk_reader.standing()
        out = [
            f"lantern-bridge {build.label()} · Lantern draft {SPEC_DRAFT} · SDK {getattr(lantern, '__version__', '?')}",
            f"Python {platform.python_version()} on {platform.system()} {platform.machine()}"
            f" · up {words.duration(time.time() - runtime.stats.started)}",
            "",
            "Access: "
            + ("public (no pairing)" if config.public else "devices pair first")
            + f" · administration {'on the local network only' if config.admin_lan_only else 'open to any address'}"
            + (" · developer mode" if config.developer else ""),
            f"Library: {state['titles']} titles, {state['apps']} apps"
            f" · {state['hashed']} of {state['total']} files hashed",
            f"Chunk indexes: {chunks.known} files · {chunks.left} to read again ({words.size(chunks.left_bytes)})"
            f" · {chunks.far} in far sources, left alone until they are kept here",
            f"Processor: {os.cpu_count() or '?'} cores · SHA-256 on {sha_instructions()}"
            f" · {workers(config.hash_threads)} file(s) hashed at once"
            f"{'' if config.hash_threads else ' (automatic)'}"
            f" · conversions on {config.compress_threads or 'every core'}"
            f"{'' if config.compress_threads else ' (automatic)'}",
            "",
            f"Sources ({len(config.sources)}):",
        ]
        by_id = {row["id"]: row for row in state["sources"]}
        for source in config.sources:
            row = by_id.get(source.id, {})
            kind = kind_of(source)
            seen = (
                "degraded (slow or unstable)"
                if row.get("degraded")
                else "reachable"
                if row.get("reachable")
                else "NOT reachable"
                if row.get("reachable") is False
                else "not read yet"
            )
            where = ""
            if full:
                where = " · " + (
                    re.sub(r"//[^/@]*@", "//", source.url) if isinstance(source, ShopSource) else str(source.path)
                )
            out.append(
                f"- {source.id}: {kind}, {seen}, {row.get('hashed', 0)} hashed, {row.get('pending', 0)} waiting{where}"
            )
            shop = self.runtime.shops.get(source.id)
            if shop is not None and shop.version is not None:
                out[-1] += f" · {shop.version}{' (older than the bridge reads)' if shop.outdated else ''}"
            if row.get("error") and full:
                out.append(f"    last error: {row['error']}")
        sent = self.runtime.webhooks.store.destinations() if self.runtime.webhooks is not None else []
        out += ["", "Integrations:"]
        out.append(
            "- MQTT: "
            + (
                f"on ({config.mqtt.host}:{config.mqtt.port})"
                if full and config.mqtt
                else "on"
                if config.mqtt
                else "off"
            )
        )
        out.append(f"- webhooks: {len(sent) or 'off'} · notifications: {'set' if config.notify else 'off'}")
        out.append(
            f"- Atlas: {'on' if config.atlas else 'off'} · update check: {'on' if config.update_check else 'off'}"
            f" · metrics: {'on' if config.metrics else 'off'}"
            f" · announce: {'on' if config.announce else 'off'}"
            f" · accounts with a role: {len(self.store.people.holders())}"
        )
        out += ["", "Health:"]
        for found in health.run(runtime):
            out.append(f"- {found.status}: {found.name}" + (f" — {found.detail}" if full and found.detail else ""))
        problem = getattr(self.reloader, "error", None)
        out.append("")
        out.append(
            "Settings: "
            + ("the last change was NOT applied" + (f": {problem}" if full else "") if problem else "applied")
        )
        warnings = self.ring.since(0, "WARNING", limit=200)
        out.append("")
        out.append(f"Warnings and errors since the start: {len(warnings)}")
        if full:
            for line in warnings[-20:]:
                out.append(f"- {time.strftime('%H:%M:%S', time.localtime(line.time))} {line.level} {line.message}")
        return "\n".join(out) + "\n"

    def cookie(self, response: Response, request: Request, token: str | None) -> None:
        if token is None:
            response.delete_cookie(_COOKIE, path="/admin")
            return
        response.set_cookie(
            _COOKIE,
            token,
            max_age=8 * 3600,
            path="/admin",
            httponly=True,
            samesite="strict",
            secure=self.secure(request),
        )

    def peer(self, request: Request) -> str | None:
        return request.client.host if request.client else None

    def client(self, request: Request) -> str:
        """The address of the client: behind a trusted proxy, the one it forwards."""
        return netguard.client_address(self.peer(request), request.headers.getlist("x-forwarded-for"), self.proxies)

    def secure(self, request: Request) -> bool:
        """Whether the browser speaks HTTPS (itself, or through a trusted proxy that ends it)."""
        return netguard.is_https(
            request.url.scheme, self.peer(request), request.headers.get("x-forwarded-proto"), self.proxies
        )

    def address(self, request: Request) -> str:
        """The address of this server as the request names it, to be typed on a console; empty for one that only this
        very machine understands (`localhost`)."""
        if self.oidc is not None:
            return self.oidc.oidc.public_url
        host = request.headers.get("host", "")
        try:
            name = urlsplit(f"//{host}").hostname or ""
        except ValueError:
            return ""
        if not _HOST.fullmatch(host) or not name or is_loopback(name) or name.split(".")[-1] == "localhost":
            return ""
        return f"{'https' if self.secure(request) else 'http'}://{host}"

    def asked_of(self, invitation: Invitation) -> str:
        """What the link of an invitation asks `/pair` for."""
        asked = {"invitation": invitation.code}
        if (spki := tls.server_spki(self.config)) is not None:
            asked["spki"] = spki
        return urlencode(asked)

    def site(self, request: Request) -> passkeys.Site | None:
        """Where a passkey made or used on this page serves; None where no browser takes one. The names are those the
        request came by; the address the single sign-on comes back to is the server's too, whatever a proxy calls it."""
        trusted = netguard.within(self.peer(request), self.proxies)
        names = [request.headers.get("x-forwarded-host", "").split(",")[0] if trusted else ""]
        names.append(request.headers.get("host", ""))
        known = [(self.secure(request), name) for name in names if name]
        if self.oidc is not None:
            known.append((True, urlsplit(self.oidc.oidc.public_url).netloc))
        return passkeys.site(known, request.headers.get("origin"))

    def own_form(self, request: Request) -> bool:
        """Whether a form without a session (sign-in, preferences) comes from one of our own pages."""
        trusted = netguard.within(self.peer(request), self.proxies)
        return netguard.same_site_request(
            request.headers.get("sec-fetch-site"),
            request.headers.get("origin"),
            request.headers.get("host"),
            request.headers.get("x-forwarded-host") if trusted else None,
        )

    def welcome(self, request: Request) -> bool:
        """Whether the administration answers this request at all, before anybody signs in."""
        return (
            self.store.locked is None
            and self.allowed(request)
            and netguard.host_ok(request.headers.get("host"), self.config.admin_hosts)
        )

    def allowed(self, request: Request) -> bool:
        return not self.config.admin_lan_only or self.reachable(request)

    def reachable(self, request: Request) -> bool:
        """Whether the client is on the local network (or in `admin_allow`), behind a trusted proxy included."""
        address = self.client(request)
        if self.networks:
            return is_loopback(address) or netguard.within(address, self.networks)
        return is_local(address)

    async def form(self, request: Request) -> dict[str, str]:
        limit, path = _BODY_LIMIT, request.url.path
        if path == "/admin/config/about":
            limit = about.FORM_LIMIT
        elif path in ("/admin/requests", "/admin/config/api/new", "/admin/config/api/limit"):
            limit = _ANSWER_LIMIT  # a box for each of hundreds of requests, or of accounts
        elif _COMPOSER.fullmatch(path) is not None:
            limit = composer.FORM_LIMIT
        elif _SHEET_FORM.fullmatch(path) is not None:
            limit = _SHEET_LIMIT
            kind = request.headers.get("content-type", "")
            if kind.startswith("multipart/form-data"):
                return await self.upload(request, kind)
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > limit:
                return {}
        return {k: v[0] for k, v in parse_qs(body.decode("utf-8", "replace")).items()}

    async def upload(self, request: Request, content_type: str) -> dict[str, str]:
        """The form of a sheet that brings images: its fields, and its files in `request.state.files`. Past the limit,
        what follows is read and let go, and `request.state.too_big` says so: the fields, sent first, are still
        read."""
        body = bytearray()
        request.state.too_big = False
        async for chunk in request.stream():
            room = _SHEET_UPLOAD - len(body)
            request.state.too_big = request.state.too_big or len(chunk) > room
            body += chunk[:room]
        fields, files = multipart.read(bytes(body), content_type)
        request.state.files = files
        return fields

    def token(self, request: Request) -> str | None:
        """The cookie that holds the session of this request: the account's, or the one opened from outside."""
        if self.store.session(request.cookies.get(_COOKIE), touch=False) is not None or self.space is None:
            return request.cookies.get(_COOKIE)
        return self.space.token(request)

    def session_of(self, found: PersonSession, user: User) -> Session | None:
        """The session of an account as the administration reads it; None when neither the account nor the groups of
        its person hold a role, or when it is not active. What its roles give is read again at each request: one
        taken away is gone at the next."""
        granted = self.store.people.granted_with(user, found.extra)
        if granted is None or user.frozen:
            return None
        return Session(
            user.name,
            found.csrf,
            found.expires,
            seen=found.seen,
            role=granted,
            address=found.address,
            agent=found.agent,
            signed=found.signed,
            source="local",
            gate=found.gate,
            user=user,
            way=found.source,
        )

    def session(self, request: Request) -> Session | None:
        # a block asking again by itself (the replay of a live stream) is not someone using the page
        touch = not request.scope.get("replay")
        token = request.cookies.get(_COOKIE)
        found = self.store.session(token, touch=touch)
        if found is None and self.space is not None:
            who = self.space.signed(request, touch=touch)
            if who is None:
                return None
            return self.session_of(*who)
        if found is not None and found.source == "proxy":
            # The proxy is asked again at every request: its user and groups are what counts, not what they were.
            identity = self.proxy_identity(request)
            role = (
                signin.role_for(identity.groups, self.sign_in.roles, self.store.roles)
                if identity and self.sign_in
                else None
            )
            if identity is None or identity.name != found.name or role is None:
                self.store.logout(token)
                return None
            found.role, found.given = role, role.names
        return found

    def group_roles(self, identity: signin.Identity) -> tuple[str, ...]:
        """The roles the groups of somebody from outside give, by name; none when no group of theirs counts."""
        if self.sign_in is None:
            return ()
        role = signin.role_for(identity.groups, self.sign_in.roles, self.store.roles)
        return role.names if role is not None else ()

    def still_said(self, request: Request, found: PersonSession, user: User) -> bool:
        """Whether the trusted proxy still names the person it named when this session of an account opened. It is
        asked at every request of the administration: its groups are what counts now, not what they were."""
        identity = self.proxy_identity(request)
        if identity is None or not found.outside or identity.name != found.outside:
            return False
        given = self.group_roles(identity)
        if given != found.extra:
            found.extra = given
            with contextlib.suppress(PeopleSchemaError, OSError):
                self.store.people.vouch(user, given)
        return True

    def proxy_identity(self, request: Request) -> signin.Identity | None:
        """Who the trusted proxy says is there; None unless the request comes from it and the proxy mode is on."""
        if self.sign_in is None or not netguard.within(self.peer(request), self.proxies):
            return None
        return signin.proxy_identity(self.sign_in, request.headers)


def mount(app: FastAPI, admin: Admin) -> None:
    async def local_only(request: Request) -> None:
        # A dependency of the router, not a middleware: the protocol's own routes (and their streams) are untouched.
        if admin.store.locked is not None:  # admin.json of a newer version, or unreadable: nothing is read or written
            raise HTTPException(503, _LOCKED)
        if not admin.allowed(request):
            raise HTTPException(403, _ELSEWHERE)
        if not netguard.host_ok(request.headers.get("host"), admin.config.admin_hosts):
            raise HTTPException(400, _OTHER_NAME)

    router = APIRouter(prefix="/admin", dependencies=[Depends(local_only)])
    network_past, speeds_told = network_page.Reader(), speeds.Reader()
    static = resources.files("lantern_bridge.admin") / "static"

    def redirect(path: str, request: Request, token: str | bool | None = False) -> RedirectResponse:
        response = RedirectResponse("/admin" + path, status_code=303, headers=_HEADERS)
        if token is not False:
            admin.cookie(response, request, token if isinstance(token, str) else None)
        return response

    @router.get("/static/bridge-{level}.svg")
    async def marked_icon(level: str) -> Response:
        """The tab's icon with a dot: red when something is broken, amber when it is worth a look, blue when it goes
        on."""
        colour = _DOTS.get(level)
        if colour is None:
            return Response(status_code=404)
        dot = f'<circle cx="192" cy="64" r="56" fill="#0b1424"/><circle cx="192" cy="64" r="40" fill="{colour}"/></svg>'
        svg = (static / "bridge.svg").read_text(encoding="utf-8").replace("</svg>", dot)
        return Response(svg, media_type="image/svg+xml", headers={**_HEADERS, "Cache-Control": "max-age=3600"})

    @router.get("/static/{name}")
    async def asset(name: str) -> Response:
        kind = _STATIC.get(name)
        if kind is None:
            return Response(status_code=404)
        return Response(
            (static / name).read_bytes(), media_type=kind, headers={**_HEADERS, "Cache-Control": "max-age=3600"}
        )

    @router.get("/static/logos/{name}.svg")
    async def drawing(name: str) -> Response:
        """A logo the bridge comes with, as the presentation's form shows it."""
        if name not in about.LOGOS:
            return Response(status_code=404)
        return Response(
            about.logo(name, "svg"), media_type="image/svg+xml", headers={**_HEADERS, "Cache-Control": "max-age=3600"}
        )

    @router.get("/sw.js")
    async def worker() -> Response:
        """The service worker, at the root of the pages so that it covers them all (it caches nothing)."""
        return Response(
            (static / "sw.js").read_bytes(),
            media_type="text/javascript",
            headers={**_HEADERS, "Cache-Control": "no-cache"},
        )

    @router.post("/lang")
    async def language(request: Request) -> Response:
        if not admin.own_form(request):
            return admin.refusal(request, 403, OLD_FORM)
        fields = await admin.form(request)
        target = fields.get("next", "")
        back = target if target.startswith("/admin") and "//" not in target and "\\" not in target else "/admin/"
        response = RedirectResponse(back, status_code=303, headers=_HEADERS)
        if fields.get("lang") in LANGUAGES:
            response.set_cookie(
                LANG_COOKIE,
                fields["lang"],
                max_age=365 * 86400,
                path="/admin",
                samesite="strict",
                httponly=True,
                secure=admin.secure(request),
            )
        return response

    @router.post("/theme")
    async def theme(request: Request) -> Response:
        """Automatic follows the browser's own preference (the page script reads it); light and dark are a choice of
        this browser, kept in a cookie. Without the script the pages are dark."""
        if not admin.own_form(request):
            return admin.refusal(request, 403, OLD_FORM)
        fields = await admin.form(request)
        target = fields.get("next", "")
        back = target if target.startswith("/admin") and "//" not in target and "\\" not in target else "/admin/"
        response = RedirectResponse(back, status_code=303, headers=_HEADERS)
        if fields.get("theme") in ("light", "dark"):
            response.set_cookie(
                _THEME_COOKIE,
                fields["theme"],
                max_age=365 * 86400,
                path="/admin",
                samesite="strict",
                httponly=True,
                secure=admin.secure(request),
            )
        else:
            response.delete_cookie(_THEME_COOKIE, path="/admin")
        return response

    def setup_page(
        request: Request, typed: Mapping[str, str] | None = None, status: int = 200, wrong: str = "", error: str = ""
    ) -> Response:
        """`wrong`: the field the `error` is about; none for an error about the whole form."""
        return admin.page(
            request,
            "setup.html",
            status=status,
            typed=typed or {},
            wrong=wrong,
            error=admin.tr(request)(error) if error else None,
            container=folders.in_container(),
        )

    @router.get("/setup")
    async def setup_form(request: Request) -> Response:
        if admin.store.setup_code() is None:
            return redirect("/login", request)
        return setup_page(request)

    @router.post("/setup")
    async def setup_post(request: Request) -> Response:
        if not admin.own_form(request):
            return admin.refusal(request, 403, OLD_FORM)
        fields = await admin.form(request)
        key = admin.client(request)
        if wait := admin.attempts.wait(key):
            text = admin.tr(request)("Too many tries: wait {wait} s.", wait=f"{wait:.0f}")
            return setup_page(request, fields, 429, error=text)
        accounts = admin.lantern.accounts
        if accounts is None or admin.space is None:
            raise HTTPException(503, _LOCKED)
        found = await asyncio.to_thread(
            admin.store.create, fields.get("code", ""), fields.get("name", ""), fields.get("password", ""), accounts
        )
        if found is not None:
            wrong, error = found
            if wrong == "code":  # the only field worth guessing
                admin.attempts.record(key)
            return setup_page(request, fields, 400, wrong, error)
        name = fields["name"].strip()
        log.info("administrator %s created", name)
        admin.runtime.history.event("account_added", name, actor=name)
        admin.runtime.history.event("roles_changed", name, "owner", actor=name)
        user = accounts.user(name)
        if user is None or (admin.sign_in is not None and not admin.sign_in.local):  # a password opens nothing here
            return redirect("/login", request)
        ahead = after_sign_in(request)
        return let_in(request, user, "/start" if ahead == "/" else ahead)

    def login_page(
        request: Request, status: int = 200, error: str | None = None, note: str | None = None, name: str = ""
    ) -> Response:
        config = admin.sign_in
        if error is None and request.query_params.get("late"):
            status, error = 401, admin.tr(request)(LATE)
        return admin.page(
            request,
            "login.html",
            status=status,
            error=error,
            note=note,
            typed=name[:64],
            pairing=bool(pair_code(request.cookies.get(_PAIR_COOKIE))),
            local=config is None or config.local,
            passkey=side.passkey_sign_in(request),
            ahead=to if (to := request.query_params.get("to", "")) in _AHEAD else "",
            oidc=admin.oidc is not None,
            oidc_label=config.oidc.label if config is not None and config.oidc is not None else "",
        )

    def after_sign_in(request: Request) -> str:
        """The page a sign-in leads to: the device whose QR code brought the operator here, the setup guide when they
        asked for it (over the address it told them to open), else the overview."""
        code = pair_code(request.cookies.get(_PAIR_COOKIE))
        return f"/pair?code={code}" if code else _AHEAD.get(request.query_params.get("to", ""), "/")

    def open_session(request: Request, identity: signin.Identity, role: str, source: str) -> str:
        """Opens the session of somebody a trusted proxy or a single sign-on names, and whom no account is tied to:
        the value of its cookie."""
        issuer = admin.oidc.oidc.issuer if admin.oidc is not None else ""
        token, _ = admin.store.login(
            identity.name,
            role,
            address=admin.client(request),
            agent=request.headers.get("user-agent", ""),
            source=source,
            subject=(issuer, identity.subject) if source == "oidc" and identity.subject else None,
        )
        return token

    def account_of(identity: signin.Identity, source: str) -> User | bool | None:
        """The account this person from outside is tied to: by what the provider calls them for good, or by the name
        the proxy gives, never by a name that is also an account's. None when they are tied to none; False when the
        account they were tied to is gone."""
        people, accounts = admin.store.people, admin.lantern.accounts
        if source == "oidc":
            tied = people.tied(admin.oidc.oidc.issuer, identity.subject) if admin.oidc and identity.subject else None
        else:
            tied = people.proxied(identity.name)
        if tied is None:
            return None
        user = accounts.user(tied[0]) if accounts is not None else None
        return user if user is not None and user.created == tied[1] else False

    def from_outside(request: Request, identity: signin.Identity, source: str) -> Response:
        """Lets in somebody a trusted proxy (`proxy`) or a provider (`oidc`) names. Tied to an account, they get its
        one session, with its roles and those their groups give now. Tied to none, a session of their own with the
        role of their groups, as before the accounts became one: nothing has to be done for them to get in."""
        given = admin.group_roles(identity)
        user = account_of(identity, source)
        if user is None:
            role = admin.store.roles.combine(given)
            if role is None:
                return denied(request, identity.name)
            return signed_in(request, open_session(request, identity, role, source))
        way = "sso" if source == "oidc" else "proxy"
        if user is False or isinstance(user, bool):
            return denied(request, identity.name)
        if (closed := no_role(request, user, given)) is not None:
            admin.runtime.history.event("signin_denied", user.name)
            return closed
        ahead, outside = after_sign_in(request), identity.name if way == "proxy" else ""
        if side.asks_more(user, outside=True):
            step = side.ask_code(request, user, user.name, way, ahead=ahead, extra=given, outside=outside)
            response = admin.onward(request, "/admin/login/code")
            side.cookie(response, request, STEP_COOKIE, step)
            response.delete_cookie(_OIDC_COOKIE, path="/admin/login/oidc")
            return response
        return let_in(request, user, ahead, way, extra=given, outside=outside)

    def signed_in(request: Request, token: str) -> Response:
        """A page that leads to the overview, not a redirect: a session cookie is strict, and a redirect that follows
        a visit from another site would be sent without it, to the sign-in page, for ever."""
        response = admin.onward(request, "/admin" + after_sign_in(request))
        admin.cookie(response, request, token)
        response.delete_cookie(_OIDC_COOKIE, path="/admin/login/oidc")
        response.delete_cookie(_PAIR_COOKIE, path="/admin")
        return response

    def denied(request: Request, name: str) -> Response:
        admin.runtime.history.event("signin_denied", name[:64])
        log.warning("a single sign-on user was refused: no group of theirs opens the pages")
        return login_page(request, 403, admin.tr(request)(signin.DENIED))

    @router.get("/login")
    async def login_form(request: Request) -> Response:
        if not admin.store.configured:
            return redirect("/setup", request)
        if admin.sign_in is not None and admin.sign_in.proxy_user_header is not None:
            if admin.session(request) is not None:
                return redirect("/", request)
            identity = admin.proxy_identity(request) if not request.query_params.get("out") else None
            if identity is not None:
                return from_outside(request, identity, "proxy")
        if request.query_params.get("to") == "password" and admin.session(request) is not None:
            return redirect("/me", request)
        note = admin.tr(request)("You are signed out.") if request.query_params.get("out") else None
        return login_page(request, note=note)

    @router.get("/login/oidc")
    async def login_oidc(request: Request) -> Response:
        if admin.oidc is None:
            raise HTTPException(404)
        key = admin.client(request)
        if wait := admin.starts.wait(key):  # the table of attempts is small: one address cannot fill it
            return login_page(request, 429, admin.tr(request)("Too many tries: wait {wait} s.", wait=f"{wait:.0f}"))
        admin.starts.record(key)
        try:
            url, binder = await asyncio.to_thread(admin.oidc.start)
        except signin.SignInError as error:
            log.warning("single sign-on could not start: %s", error)
            return login_page(request, 502, admin.tr(request)(error.text))
        response = RedirectResponse(url, status_code=303, headers=_HEADERS)
        response.set_cookie(
            _OIDC_COOKIE,
            binder,
            max_age=signin.ATTEMPT_SECONDS,
            path="/admin/login/oidc",
            httponly=True,
            samesite="lax",  # sent when the provider sends the browser back
            secure=admin.secure(request),
        )
        return response

    @router.get("/login/oidc/callback")
    async def login_oidc_back(request: Request) -> Response:
        if admin.oidc is None or admin.sign_in is None:
            raise HTTPException(404)
        query, t = request.query_params, admin.tr(request)
        code, state = query.get("code", ""), query.get("state", "")
        if query.get("error") or not code or not state:
            log.warning("single sign-on was not completed (the provider answered %s)", query.get("error", "no code"))
            return login_page(request, 400, t(signin.FAILED))
        try:
            identity = await asyncio.to_thread(admin.oidc.finish, code, state, request.cookies.get(_OIDC_COOKIE))
        except signin.SignInError as error:
            log.warning("single sign-on failed: %s", error)
            return login_page(request, 400, t(error.text))
        return from_outside(request, identity, "oidc")

    @router.post("/login")
    async def login_post(request: Request) -> Response:
        if not admin.own_form(request):
            return admin.refusal(request, 403, OLD_FORM)
        if admin.sign_in is not None and not admin.sign_in.local:
            return login_page(request, 403, admin.tr(request)("Signing in with a password is turned off."))
        fields = await admin.form(request)
        key = admin.client(request)
        who = "name:" + fields.get("name", "").strip().lower()
        if wait := max(admin.attempts.wait(key), admin.accounts.wait(who)):
            text = admin.tr(request)("Too many tries: wait {wait} s.", wait=f"{wait:.0f}")
            return login_page(request, 429, text, name=fields.get("name", ""))
        accounts, name = admin.lantern.accounts, fields.get("name", "").strip()[:128]
        user = accounts.user(name) if accounts is not None else None
        people = admin.store.people
        known = await asyncio.to_thread(people.check, user, fields.get("password", ""))
        if not known and accounts is not None and (now := people.renamed().get(name)):
            # The administrator whose name went to a player at the upgrade still types the old one: their password
            # opens their own account, and every page says the new name until they type it.
            moved = accounts.user(now)
            if known := await asyncio.to_thread(people.check, moved, fields.get("password", "")):
                user = moved
        elif known and user is not None:
            await asyncio.to_thread(people.arrived, user)
        if not known or user is None:
            admin.attempts.record(key)
            admin.accounts.record(who)
            log.warning("a sign-in failed from %s", key)
            if max(admin.attempts.wait(key), admin.accounts.wait(who)):  # this very failure shut the door
                log.warning("sign-ins are blocked for a while (from %s)", key)
                admin.runtime.history.event("signin_blocked", detail="too many wrong passwords")
            text = admin.tr(request)("Wrong name or password.")
            return login_page(request, 401, text, name=fields.get("name", ""))
        if (closed := no_role(request, user)) is not None:
            return closed
        if side.asks_more(user):
            step = side.ask_code(request, user, user.name, "password", ahead=after_sign_in(request))
            response = redirect("/login/code", request)
            side.cookie(response, request, STEP_COOKIE, step)
            return response
        return let_in(request, user, after_sign_in(request))

    def no_role(request: Request, user: User, extra: tuple[str, ...] = ()) -> Response | None:
        """The page told to an account that proved who it is and holds no role, or is frozen: it opens nothing here.
        `extra`: the roles the groups of its person give."""
        if admin.store.people.granted_with(user, extra) is not None and not user.frozen:
            return None
        log.warning("an account with no role tried the administration")
        return login_page(request, 403, admin.tr(request)(NO_ROLE), name=user.name)

    def let_in(
        request: Request,
        user: User,
        ahead: str,
        source: str = "password",
        *,
        extra: tuple[str, ...] = (),
        outside: str = "",
    ) -> Response:
        """Opens the one session of an account, the same on every page, and leads on. From outside (`sso`, `proxy`),
        by a page that leads on by itself: the cookie is strict, and a redirect that follows a visit from the
        provider would be sent without it. `extra`: the roles the groups of this person give the session."""
        if admin.space is None:
            raise HTTPException(503, _LOCKED)
        if source in OUTSIDE:
            response: Response = admin.onward(request, "/admin" + ahead)
            response.delete_cookie(_OIDC_COOKIE, path="/admin/login/oidc")
            with contextlib.suppress(PeopleSchemaError, OSError):
                admin.store.people.vouch(user, extra)
        else:
            response = redirect(ahead, request)
        found = admin.space.enter(response, request, user, source, extra=extra, outside=outside)
        admin.cookie(response, request, None)  # a session opened from outside before ends here
        admin.store.logout(request.cookies.get(_COOKIE))
        response.delete_cookie(_PAIR_COOKIE, path="/admin")
        session = admin.session_of(found, user)
        if session is not None and admin.store.opened is not None:
            admin.store.opened(session)
        return response

    def after_code(request: Request, user: User, step: Step) -> Response:
        if (closed := no_role(request, user, step.extra)) is not None:
            return closed
        source = step.source or "password"
        return let_in(request, user, step.ahead or "/", source, extra=step.extra, outside=step.outside)

    def person_of_session(session: Session) -> Person:
        local = session.source == "local"
        return Person(
            session.user if local else None,  # an account of the bridge may have the very name of somebody from outside
            session.name,
            session.csrf,
            session.gate,
            password=local and admin.store.people.access(session.user).password,
            outside=session.outside,
            asked=session.source == "proxy" or session.way == "proxy",
        )

    def step_cookie(response: Response, request: Request, name: str, value: str | None) -> None:
        if value is None:
            response.delete_cookie(name, path="/admin/login")
        else:
            response.set_cookie(
                name,
                value,
                max_age=STEP_SECONDS,
                path="/admin/login",
                httponly=True,
                samesite="strict",
                secure=admin.secure(request),
            )

    def tries(request: Request, name: str) -> float:
        return max(admin.attempts.wait(admin.client(request)), admin.accounts.wait("name:" + name.lower()))

    def missed(request: Request, name: str) -> None:
        admin.attempts.record(admin.client(request))
        admin.accounts.record("name:" + name.lower())

    async def proves(user: User | None, password: str) -> bool:
        return await asyncio.to_thread(admin.store.people.check, user, password)

    async def authed(request: Request) -> tuple[Session | None, dict[str, str], Response | None]:
        """The session, the form of a POST, and the response to give instead when the request is refused."""
        if not admin.store.configured:
            return None, {}, redirect("/setup", request)
        session = admin.session(request)
        if session is None:
            return None, {}, redirect("/login", request)
        if not may(session.role, request.method, request.url.path):
            return None, {}, admin.page(request, "observer.html", session, status=403, active="")
        fields: dict[str, str] = {}
        if request.method == "POST":
            fields = await admin.form(request)
            if not secrets.compare_digest(fields.get("csrf", "").encode(), session.csrf.encode()):
                return None, {}, admin.refusal(request, 403, OLD_FORM)
        path = request.url.path
        if side.must(side.person(session)) and not path.startswith(
            ("/admin/me/two-factor", "/admin/me/passkeys", "/admin/logout")
        ):
            return None, {}, redirect("/me/two-factor", request)  # nothing else opens before
        if request.method == "POST" and confirmed(path):
            fields, held = await side.checked(request, session, fields)
            if held is not None:
                return None, {}, held
        return session, fields, None

    def way_in_changed(user: User | None, what: str) -> None:
        """One account, one way in: its person is told wherever they chose to be, here and on their own pages."""
        if user is None:
            return
        if (told := getattr(admin.space, "second", None)) is not None:
            told.changed(user, what)
        else:
            admin.events.way_in(admin.events.operator_of(user), what)

    def find_account(name: str) -> User | None:
        accounts = admin.lantern.accounts
        return accounts.user(name) if accounts is not None else None

    side = admin.second = Side(
        kind="operator",
        kind_of=lambda who: "operator" if admin.store.people.roles_of(who) else "account",
        root="/admin",
        base="/admin/me/two-factor",
        keys="/admin/me/passkeys",
        home="/admin/me",
        session_cookie=ACCOUNT_COOKIE,
        store=admin.store.people,
        server=lambda: admin.config.name,
        plan=lambda: admin.config.two_factor,
        authed=authed,
        person=person_of_session,
        find=find_account,
        show=lambda request, session, template, status=200, **ctx: admin.page(
            request, template, session, status, active="", **ctx
        ),
        redirect=lambda path: RedirectResponse("/admin" + path, status_code=303, headers=_HEADERS),
        cookie=step_cookie,
        own_form=admin.own_form,
        form=admin.form,
        old_form=lambda request: admin.refusal(request, 403, OLD_FORM),
        unsafe=lambda request: None,
        enter=after_code,
        spend=tries,
        proves=proves,
        miss=missed,
        tr=admin.tr,
        event=admin.runtime.history.event,
        changed=way_in_changed,
        again=lambda: "/admin/login/oidc" if admin.oidc is not None else None,
        site=admin.site,
        local=lambda: admin.sign_in is None or admin.sign_in.local,
        address=admin.client,
        ahead=after_sign_in,
        sign_in_page=login_page,
        home_page=lambda request, session, status, error: me_page(request, session, status, error),  # noqa: PLW0108 (defined below)
    )
    mount_second(router, side)
    mount_passkeys(router, side)

    def open_sessions(request: Request | None = None) -> list[dict[str, Any]]:
        """Every session that reaches the administration: those of the accounts with a role, and those opened from
        outside."""
        current = admin.token(request) if request is not None else None
        rows = [*admin.store.people.listing(current), *admin.store.listing(current)]
        return sorted(rows, key=lambda r: -r["signed"])

    @router.get("/sessions")
    async def sessions_page(request: Request) -> Response:
        """The open sessions of the administration pages, with a way to end them."""
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        return admin.page(
            request,
            "sessions.html",
            session,
            **frame(request, session, "sessions"),
            rows=open_sessions(request),
            message=admin.tr(request)(_DONE[request.query_params["m"]])
            if request.query_params.get("m") in _DONE
            else None,
        )

    @router.post("/sessions/others/end")
    async def sessions_end_others(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        current = admin.token(request)
        ended = admin.store.revoke_others(current) + admin.store.people.revoke_others(current)
        if ended:
            log.info("%d other administration session(s) ended from the pages", ended)
            admin.runtime.history.event("session_ended", detail=f"{ended} session(s)", actor=session.name)
        return redirect("/sessions?m=ended_others", request)

    @router.post("/sessions/{sid}/end")
    async def session_end(sid: str, request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        held = {row["id"] for row in open_sessions()}
        if sid not in held or not (admin.store.revoke(sid) or admin.store.people.revoke(sid)):
            return Response("No such session.", 404, headers=_HEADERS)
        admin.runtime.history.event("session_ended", detail="1 session", actor=session.name)
        log.info("an administration session was ended from the pages")
        # Ending your own is signing out: the cookie no longer opens anything, so the next page is the sign-in.
        return redirect("/sessions?m=ended", request)

    # -- the roles and one's own account ---------------------------------------

    def held(session: Session) -> Granted:
        """What who asks holds, as the guards read it: nothing when their role is no role any more."""
        return admin.store.roles.resolve(session.role) or Granted((), ())

    def roles_page(
        request: Request,
        session: Session,
        status: int = 200,
        error: str | None = None,
        *,
        message: str | None = None,
        of: str = "",
        typed: dict[str, str] | None = None,
    ) -> Response:
        """`of`: the role a refusal is about ("" : the new one, whose fields are `typed`)."""
        store, mine = admin.store.roles, held(session)
        start = store.resolve(request.query_params.get("from"))
        return admin.page(
            request,
            "roles.html",
            session,
            status=status,
            **frame(request, session, "roles"),
            listed=store.every(),
            custom=store.custom(),
            holders={r.name: role_holders(r.name) for r in store.every()},
            groups={r.name: sorted(g for g, n in sign_in_roles().items() if n == r.name) for r in store.every()},
            editable={r.name: not r.builtin and covers(mine, store.resolve(r.name)) for r in store.every()},
            mine=mine.permissions,
            writable=store.writable,
            unwritable=UNWRITABLE,
            areas=role_pages.AREAS,
            copied=set(start.permissions) if start is not None else set(),
            of=of,
            typed=typed,
            error=error,
            message=message,
        )

    def role_holders(role: str) -> list[str]:
        return sorted((name for name, _, held, _ in admin.store.people.holders() if role in held), key=str.casefold)

    def sign_in_roles() -> dict[str, str]:
        return admin.sign_in.roles if admin.sign_in is not None else {}

    def roles_refused(
        request: Request, session: Session, problem: str, *, of: str = "", typed: dict[str, str] | None = None
    ) -> Response:
        status = 403 if problem == BEYOND else 400
        return roles_page(request, session, status, admin.tr(request)(problem), of=of, typed=typed)

    def roles_done(request: Request, session: Session, event: str, name: str) -> Response:
        log.info("role %s: %s", _log_safe(name), event.removeprefix("role_"))
        admin.runtime.history.event(event, name, actor=session.name)
        return redirect(f"/roles?m={event}", request)

    def permissions_of(fields: dict[str, str]) -> list[str]:
        return [key.removeprefix("perm.") for key in fields if key.startswith("perm.")]

    @router.get("/roles")
    async def roles_get(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        key = request.query_params.get("m")
        return roles_page(request, session, message=admin.tr(request)(_DONE[key]) if key in _DONE else None)

    @router.post("/roles")
    async def roles_add(request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        name = fields.get("name", "").strip()
        if problem := admin.store.roles.create(name, permissions_of(fields), by=held(session)):
            return roles_refused(request, session, problem, typed=fields)
        return roles_done(request, session, "role_added", name)

    @router.post("/roles/edit")
    async def roles_edit(request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        name = fields.get("name", "")
        if problem := admin.store.roles.update(name, permissions_of(fields), by=held(session)):
            return roles_refused(request, session, problem, of=name)
        return roles_done(request, session, "role_changed", name)

    @router.post("/roles/remove")
    async def roles_remove(request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        name, t = fields.get("name", ""), admin.tr(request)
        if holders := role_holders(name):
            text = t("{names} has this role: give them another one first.", names=", ".join(holders))
            return roles_page(request, session, 400, text, of=name)
        if name in sign_in_roles().values():
            text = t("Your single sign-on gives this role: change `sign_in.roles` in config.toml first.")
            return roles_page(request, session, 400, text, of=name)
        if problem := admin.store.roles.delete(name, by=held(session)):
            return roles_refused(request, session, problem, of=name)
        return roles_done(request, session, "role_removed", name)

    def me_page(
        request: Request, session: Session, status: int = 200, error: str | None = None, message: str | None = None
    ) -> Response:
        own = passkey_card(side, request, session)
        mail, who = admin.runtime.mail, person_of_operator(admin.events.operator(session))
        own |= {"writes": mail is not None and mail.on, "mailbox": None, "awaited": None}
        if mail is not None:
            own["mailbox"] = mail.mailbox(who)
            with contextlib.suppress(sqlite3.Error):
                own["awaited"] = mail.store.awaited(who, "code", time.time())
        shown = {"error": error, "message": message, "feeds_on": admin.config.feeds.enabled, **own}
        accounts = admin.lantern.accounts
        if session.source != "local" and accounts is not None and admin.space is not None:
            free = ACCOUNT_NAME.match(session.name) and not people.twin(accounts, session.name)
            shown["own_account"] = {"suggested": session.name if free else ""}
        elif session.user is not None:
            shown["has_password"] = admin.store.people.access(session.user).password
        return admin.page(request, "me.html", session, status=status, active="", **shown)

    @router.post("/me/account")
    async def me_account(request: Request) -> Response:
        """Somebody a trusted proxy or a single sign-on names makes their account, tied to them: from then on they
        have its one session. Their rights are those of their groups, as before."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        accounts, t = admin.lantern.accounts, admin.tr(request)
        if session.source == "local" or accounts is None or admin.space is None:
            return redirect("/me", request)
        how: dict[str, Any] = {"proxy": session.name}
        if session.source == "oidc":
            if session.subject is None:
                return me_page(request, session, 409, error=t(signin.FAILED))
            how = {"sso": (*session.subject, session.name)}
        made = partial(people.own_account, accounts, admin.runtime, fields.get("name", "").strip(), **how)
        try:
            user = await asyncio.to_thread(made, actor=session.name)
        except NotDone as error:
            return me_page(request, session, 409 if error.code == "tied" else 400, error=t(error.text))
        # what the bridge kept under the name from outside is the account's from now on, and nothing is left behind
        await asyncio.to_thread(
            moving.follow, admin.runtime.state_dir, (session.name, session.source), (user.name, user.created)
        )
        with contextlib.suppress(sqlite3.Error):
            admin.events.notices.store.unvouch(session.name, session.source)
        way = "proxy" if session.source == "proxy" else "sso"
        outside = session.name if way == "proxy" else ""
        return let_in(request, user, "/me?m=account_made", way, extra=session.given, outside=outside)

    @router.get("/me")
    async def me_get(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        key = request.query_params.get("m")
        if own_pages(request, session):
            # One account, one page about it: the address from before leads there, and what a way in has to say
            # to the Security page, where the password, the passkeys and the second factor are
            to = "/account/me" if key not in _DONE else f"/account/security?m={key}"
            return RedirectResponse(to, status_code=303, headers=_HEADERS)
        return me_page(request, session, message=admin.tr(request)(_DONE[key]) if key in _DONE else None)

    @router.get("/me/alerts")
    async def me_alerts(request: Request) -> Response:
        """Where somebody who runs the bridge is told of it: an address of their own, and a feed."""
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        key = request.query_params.get("m")
        return me_page(request, session, message=admin.tr(request)(_DONE[key]) if key in _DONE else None)

    def own_pages(request: Request, session: Session) -> bool:
        """Whether the person of this session has their own pages, and can open them from here."""
        return session.user is not None and session.source == "local" and admin.personal(request)

    def alerts(request: Request, session: Session) -> str:
        return "/me/alerts" if own_pages(request, session) else "/me"

    @router.post("/me")
    async def me_post(request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        t = admin.tr(request)
        if session.source != "local" or session.user is None:
            return me_page(request, session, 403, error=t("Your password is managed by your single sign-on."))
        key, who = admin.client(request), "name:" + session.name.lower()
        if wait := max(admin.attempts.wait(key), admin.accounts.wait(who)):  # a stolen session cannot guess it
            return me_page(request, session, 429, error=t("Too many tries: wait {wait} s.", wait=f"{wait:.0f}"))
        if fields.get("password", "") != fields.get("again", ""):
            return me_page(request, session, 400, error=t("The two new passwords differ."))
        people = admin.store.people
        if not await asyncio.to_thread(people.check, session.user, fields.get("current", "")):
            admin.attempts.record(key)
            admin.accounts.record(who)
            return me_page(request, session, 400, error=t("The current password is not right."))
        typed, kept = fields.get("password", ""), admin.token(request)
        problem = await asyncio.to_thread(people.set_password, session.user, typed, kept)
        if problem is not None:
            return me_page(request, session, 400, error=t(problem))
        log.info("operator %s changed their password", session.name)
        admin.runtime.history.event("password_changed", session.name, actor=session.name)
        return redirect("/me?m=password_changed", request)

    @router.post("/me/email")
    async def me_email(request: Request) -> Response:
        """Sends a code to the address where an operator wants to be told of what they chose."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        t, mail = admin.tr(request), admin.runtime.mail
        if mail is None or not mail.on:
            return redirect("/me", request)
        address = parse_mailbox(fields.get("address", ""))
        if address is None:
            return me_page(request, session, 400, error=t("This is not an e-mail address."))
        who = person_of_operator(admin.events.operator(session))
        try:
            if not mail.ask_code(who, address, admin.lang(request)):
                error = t("Too many messages were asked for: try again in an hour.")
                return me_page(request, session, 429, error=error)
        except MAIL_FAILS:
            return me_page(request, session, 503, error=t(_NOT_KEPT))
        return redirect(alerts(request, session) + "?m=code_sent#mail", request)

    @router.post("/me/email/code")
    async def me_email_code(request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        t, mail, reader = admin.tr(request), admin.runtime.mail, admin.events.operator(session)
        if mail is None or not mail.on:
            return redirect("/me", request)
        if wait := admin.typed.hit(f"{reader.name}:{reader.created}"):
            return me_page(request, session, 429, error=t("Too many tries: wait {wait} s.", wait=f"{wait:.0f}"))
        try:
            if not mail.enter_code(person_of_operator(reader), fields.get("code", "")):
                error = t("This code is not right, or no longer serves. Ask for another one.")
                return me_page(request, session, 400, error=error)
            admin.events.begin_mail(reader)
        except MAIL_FAILS:
            return me_page(request, session, 503, error=t(_NOT_KEPT))
        log.info("an operator confirmed an e-mail address")
        return redirect("/notifications?m=address_on#by-mail", request)

    @router.post("/me/email/remove")
    async def me_email_remove(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        reader = admin.events.operator(session)
        try:
            admin.events.stop_mail(person_of_operator(reader))
            if admin.runtime.mail is not None:
                admin.runtime.mail.remove(person_of_operator(reader))
        except MAIL_FAILS:
            return me_page(request, session, 503, error=admin.tr(request)(_NOT_KEPT))
        return redirect(alerts(request, session) + "?m=email_removed", request)

    async def person(request: Request) -> notice_pages.Person | Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return notice_pages.Person(admin.events.operator(session), fields, session)

    def https_help(request: Request) -> str:
        lang = admin.lang(request)
        return f"{_SITE}{'' if lang == 'en' else lang.lower() + '/'}start/#https"

    def notices_page(request: Request, template: str, session: Session, status: int, **shown: Any) -> Response:
        said = notice_pages.DONE.get(request.query_params.get("m", ""))
        message = admin.tr(request)(said) if said is not None else None
        shown |= {"message": message, "help": https_help(request)}
        return admin.page(request, template, session, status, active="", **shown)

    notice_pages.add(
        router,
        notice_pages.Side(
            base="/admin",
            notices=admin.events.notices,
            push=admin.events.push,
            person=person,
            page=notices_page,
            redirect=lambda request, path: redirect(path, request),
            lang=admin.lang,
            tr=admin.tr,
            secure=admin.secure,
            game=lambda _session, ident: admin.runtime.game_name(ident),
            headers=_HEADERS,
            address=lambda session: admin.events.letters.address(admin.events.operator(session)),
            alerts=admin.events.alerts,
            mail_page="/admin/me/alerts#mail",
        ),
    )

    @router.post("/logout")
    async def logout(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        admin.store.logout(request.cookies.get(_COOKIE))
        if session.source == "local" and admin.space is not None:
            admin.space.people.close(admin.space.token(request))
        if session.outside and admin.sign_in is not None and admin.sign_in.logout_url:
            # the provider's own sign-out; without one, the sign-in page does not sign the person straight back in
            response = RedirectResponse(admin.sign_in.logout_url, status_code=303, headers=_HEADERS)
            admin.cookie(response, request, None)
            if admin.space is not None:
                admin.space.cookie(response, request, ACCOUNT_COOKIE, None)
            return response
        return redirect("/login?out=1" if session.outside else "/login", request, None)

    def opening_of(items: Sequence[attention.Item], *, named: bool) -> dict[str, Any]:
        """The title of the home page and what its drawing shows. `named`: this role may know the consoles."""
        runtime = admin.runtime
        traffic, catalog = runtime.traffic, runtime.browser.catalog()
        sources = [s.id for s in admin.config.sources]
        mine = [s for s in sources if s not in runtime.friends]  # a friend's bridge may be off: it is no trouble here
        down = [s for s in mine if (seen := runtime.stats.sources.get(s)) is not None and seen.reachable is False]
        mood, cause = opening.mood(items, sources, down, games=runtime.games_on)
        crossings = traffic.crossings()
        devices = [d for d in admin.consoles() if not d.frozen]
        names = {f"device:{d.id}": d.device for d in devices}
        going = [c for c in crossings if not c.done]
        loads = admin.loads(crossings, names, named=named)
        here, games = opening.reachable(catalog.titles, down)
        rate = traffic.rates()["bytes"]
        _, clients, _ = traffic.snapshot()
        whole = traffic.last_crossing()
        return {
            "top": opening.Opening(
                mood,
                dark=bool(down) or (runtime.games_on and not sources),
                source=down[0] if mood == "down" and len(down) == 1 else "",
                cause=cause,
                since=opening.down_since(runtime.history, down[0]) if mood == "down" and len(down) == 1 else None,
                here=here,
                games=games,
                loads=loads,
                more=max(len(crossings) - opening.SHOWN, 0),
                consoles=len({c.key for c in going}),
                left=opening.time_left(going, rate),
                houses=opening.houses(devices, clients, [c.key for c in crossings], named),
            ),
            "looks": opening.looks(loads),
            "short": opening.short,
            "long_title": opening.LONG,
            "rate": rate,
            "today": traffic.sent_today(),
            "whole": (whole.last, names.get(whole.key, "") if named else "") if whole is not None else None,
            "titles": catalog.titles,
            "covers": icons_of(load.id for load in loads if load.id),
        }

    @router.get("")
    @router.get("/")
    async def overview(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        return await apart(partial(overview_page, request, session))

    def waiting_for(role: str | None) -> list[attention.Item]:
        """What needs somebody, as far as this role may know."""
        desk, accounts = admin.lantern.desk, admin.lantern.accounts
        items = attention.collect(
            admin.runtime,
            pairing_state.listed(desk),
            admin.restart_needed(),
            paired=len(admin.consoles()) if accounts is not None else None,
        )
        return [
            i
            for i in items
            if (not i.private or may(role, "GET", i.href)) and (not i.news or may(role, "POST", "/admin/news"))
        ]

    def overview_page(request: Request, session: Session | None) -> Response:
        role = session.role if session is not None else None
        state, now = admin.state(), datetime.now(UTC)
        shown: dict[str, Any] = {}
        parts = {"opening": "_opening.html", "todo": "_todo.html", "state": "_state.html"}
        part = parts.get(request.query_params.get("fragment", ""))
        if part != "_state.html":
            shown["todo"] = waiting_for(role)
            shown |= opening_of(shown["todo"], named=may(role, "GET", "/admin/devices"))
            file = written()[0]
            shown["chosen"] = file.chosen or bool(file.sources)
            if shown["top"].mood == "new":  # the title says it, with the same button
                shown["todo"] = [i for i in shown["todo"] if i.href != "/admin/start"]
        if part != "_todo.html":
            shown["lines"] = admin.lines(state, admin.lang(request))
        if part is None:
            records = admin.lantern.telemetry if admin.config.telemetry.enabled else None
            taken: list[home.Pick] = []
            sharing = 0
            if records is not None and may(role, "GET", "/admin/statistics/games"):
                shelf = telemetry.Shelf.of(admin.runtime.projection)
                units = fleet.units(records, "statistics", now, shelf, shared_downloads())
                taken, sharing = home.most_taken(units, shelf, now)
            came = home.lately(admin.runtime, now)
            shown |= {"taken": taken, "sharing": sharing, "came": came, "sources": admin.config.sources}
            shown["titles"] = admin.runtime.browser.catalog().titles
            shown["icons"] = icons_of(pick.id for pick in (*taken, *came))
        return admin.page(
            request,
            part or "overview.html",
            session,
            active="overview",
            message=admin.tr(request)(_DONE[done]) if (done := request.query_params.get("m", "")) in _DONE else None,
            **shown,
        )

    @router.post("/news")
    async def news(request: Request) -> Response:
        _, fields, refused = await authed(request)
        if refused is not None:
            return refused
        admin.runtime.news.settle([fields.get("id", "")])
        return redirect("/", request)

    @router.get("/api/state")
    async def state(request: Request) -> Response:
        _, _, refused = await authed(request)
        if refused is not None:
            return Response(status_code=401, headers=_HEADERS)
        data, lang = admin.state(), admin.lang(request)
        data["rate_text"] = words.size(data["rate"], lang) + "/s" if data["rate"] else words.NONE
        data["eta_text"] = words.duration(data["eta"], lang) if data["eta"] else words.NONE
        data["pending_size_text"] = words.size(data["pending_bytes"], lang)
        return Response(json.dumps(data), media_type="application/json", headers=_HEADERS)

    @router.post("/scan")
    async def scan(request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        source = fields.get("source") or None
        if source is not None and source not in {s.id for s in admin.config.sources}:
            return Response("No such source.", 404, headers=_HEADERS)
        if fields.get("action") == "rehash":
            actions.rehash_source(admin.runtime, source, actor=session.name)
        else:
            actions.read_again(admin.runtime, source, actor=session.name)
        there = "/start" if fields.get("back") == "start" else "/"
        return redirect(f"{there}?m=" + ("queued" if fields.get("action") == "rehash" else "scan"), request)

    def cheats_of(catalog: Catalog) -> dict[str, int]:
        """How many cheat sets each title of the library has (the sets of titles it does not list are left out)."""
        found: dict[str, int] = {}
        for cheat in admin.runtime.projection.library.cheats():
            title = cheat.title_id.upper()
            if title in catalog.titles:
                found[title] = found.get(title, 0) + 1
        return found

    def icons_of(title_ids: Iterable[str]) -> set[str]:
        """The titles, among these, whose sheet has an icon the bridge holds."""
        projection = admin.runtime.projection
        return {i for i in title_ids if (sheet := projection.title(i)) is not None and sheet.icon is not None}

    def alone() -> frozenset[str] | None:
        """The titles whose game no mirror has; None when this bridge has no mirror."""
        mirrors = admin.runtime.mirrors
        found = mirrors.coverage() if mirrors is not None and mirrors.any() else None
        return found.alone if found is not None else None

    def by_sheet(wanted: str, catalog: Catalog) -> frozenset[str] | None:
        """The titles the filter of the sheets keeps; None when it asks for none of its values."""
        if wanted not in sheet_edits.FILTERS:
            return None
        runtime = admin.runtime
        return sheet_edits.narrowed(wanted, list(catalog.titles), runtime.sheet_edits, runtime.projection.title)

    def chosen(request: Request, catalog: Catalog) -> list[TitleInfo] | None:
        """The titles an export or a bulk action is about: those whose ids are in `ids` (comma separated), else
        those the filters of the library page keep, else None (the whole library)."""
        q = request.query_params
        ids = [i.strip().upper() for i in q.get("ids", "").split(",") if i.strip()][:_BULK]
        if ids:
            return [catalog.titles[i] for i in ids if i in catalog.titles]
        if not any(
            q.get(k) for k in ("q", "type", "source", "state", "genre", "console", "theme", "press", "buzz", "sheet")
        ):
            return None
        return search(
            catalog,
            flagged=catalog.flagged(),
            q=q.get("q", "")[:100],
            kind=q.get("type", ""),
            source=q.get("source", ""),
            state=q.get("state", ""),
            genre=q.get("genre", ""),
            console=q.get("console", ""),
            theme=q.get("theme", "")[:60],
            press=q.get("press", ""),
            buzz=q.get("buzz", ""),
            with_cheats=cheats_of(catalog),
            alone=alone() or (),
            among=by_sheet(q.get("sheet", ""), catalog),
            per_page=10**9,
        ).titles

    @router.get("/library/export")
    async def library_export(request: Request) -> Response:
        """The library as a file to keep: ?format=json (default, with a schema number) or csv. With the library
        page's filters, or `ids`, only those titles."""
        _, _, refused = await authed(request)
        if refused is not None:
            return refused
        catalog = admin.runtime.browser.catalog()
        titles = chosen(request, catalog)
        stamp = time.strftime("%Y-%m-%d", time.gmtime())
        if request.query_params.get("format") == "csv":
            body, kind, extension = catalog.export_csv(titles), "text/csv; charset=utf-8", "csv"
        else:
            document = catalog.export(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), titles)
            body, kind, extension = json.dumps(document, indent=2) + "\n", "application/json", "json"
        return Response(
            body,
            media_type=kind,
            headers={**_HEADERS, "Content-Disposition": f'attachment; filename="library-{stamp}.{extension}"'},
        )

    @router.get("/library/checks")
    async def library_checks(request: Request) -> Response:
        """Duplicates and updates without their game."""
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        every = admin.runtime.browser.catalog().issues()
        kind = request.query_params.get("kind", "")
        kept = [i for i in every if i.kind == kind] if kind in KINDS else every
        return admin.page(
            request,
            "checks.html",
            session,
            active="library",
            issues=kept,
            kind=kind if kind in KINDS else "",
            counts={k: sum(1 for i in every if i.kind == k) for k in KINDS},
            total=len(every),
        )

    def cleanup_report(request: Request) -> tuple[cleanup.Report, int, str]:
        """What the folders could do without, the days asked for and the kind shown."""
        runtime = admin.runtime
        q = request.query_params
        asked = q.get("days", "")
        days = int(asked) if asked in map(str, cleanup.WINDOWS) else cleanup.WINDOWS[0]
        since, taken = runtime.history.taken()
        found = cleanup.report(
            runtime.browser.catalog().titles,
            runtime.roots,
            since=since,
            taken=taken,
            arrived=runtime.history.arrivals(),
            window=days,
            kept=runtime.cleanup_kept,
            now=time.time(),
        )
        kind = q.get("kind", "")
        return found, days, kind if kind in cleanup.KINDS else ""

    @router.get("/library/cleanup")
    async def cleanup_page(request: Request) -> Response:
        """The files the folders could do without. Nothing is deleted."""
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        found, days, kind = await asyncio.to_thread(cleanup_report, request)  # it looks at the disk
        lines = [x for x in found.lines if kind in ("", x.kind)]
        number = request.query_params.get("page", "1")
        pages = max(1, -(-len(lines) // _CLEANUP_PAGE))
        page = min(max(1, int(number) if number.isdigit() else 1), pages)
        done = _DONE.get(request.query_params.get("m", ""))
        return admin.page(
            request,
            "cleanup.html",
            session,
            active="cleanup",
            message=admin.tr(request)(done) if done else None,
            found={"lines": lines[(page - 1) * _CLEANUP_PAGE : page * _CLEANUP_PAGE], "pages": pages},
            found_page=page,
            every_path="\n".join(cleanup.paths(lines)),
            aside=found.aside,
            kind=kind,
            kinds=cleanup.KINDS,
            counts={k: sum(1 for x in found.lines if x.kind == k) for k in cleanup.KINDS},
            total=len(found.lines),
            gain=cleanup.gain(found.lines),
            days=days,
            windows=cleanup.WINDOWS,
            since=found.since,
            counted=found.counted,
            least=cleanup.COUNTED_AT_LEAST,
        )

    @router.get("/library/cleanup/export")
    async def cleanup_export(request: Request) -> Response:
        """The list to keep: ?format=csv, or txt (one path a line)."""
        _, _, refused = await authed(request)
        if refused is not None:
            return refused
        found, _, kind = await asyncio.to_thread(cleanup_report, request)
        lines = [x for x in found.lines if kind in ("", x.kind)]
        stamp = time.strftime("%Y-%m-%d", time.gmtime())
        if request.query_params.get("format") == "txt":
            body, media, extension = "".join(f"{p}\n" for p in cleanup.paths(lines)), "text/plain", "txt"
        else:
            body, media, extension = cleanup.to_csv(lines), "text/csv", "csv"
        return Response(
            body,
            media_type=f"{media}; charset=utf-8",
            headers={**_HEADERS, "Content-Disposition": f'attachment; filename="cleanup-{stamp}.{extension}"'},
        )

    async def cleanup_choice(request: Request, keep: bool) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        key = (fields.get("kind", ""), fields.get("first", ""), fields.get("path", ""))
        if key[0] not in ("title", "file") or not key[1]:
            return back_to_list(fields, "/admin/library/cleanup", "")
        try:
            (admin.runtime.cleanup_kept.put if keep else admin.runtime.cleanup_kept.remove)(key)
        except OSError:
            text = admin.tr(request)("The choice could not be saved.")
            return Response(text, 500, headers=_HEADERS)
        return back_to_list(fields, "/admin/library/cleanup", "kept_aside" if keep else "proposed_again")

    @router.post("/library/cleanup/keep")
    async def cleanup_keep(request: Request) -> Response:
        return await cleanup_choice(request, True)

    @router.post("/library/cleanup/propose")
    async def cleanup_propose(request: Request) -> Response:
        return await cleanup_choice(request, False)

    @router.get("/library/ignored")
    async def ignored_files(request: Request) -> Response:
        """The packages that the library leaves out, and why."""
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        files = await asyncio.to_thread(admin.runtime.left_out)  # the parts of a cut package are looked at on the disk
        chosen = [
            {
                "one": one,
                "state": state,
                "game": one.identity,
                "name": admin.runtime.game_name(one.identity.title_id) or one.name or one.identity.title_id,
                "listed": one.identity.title_id in admin.runtime.browser.catalog().titles,
            }
            for one, state in admin.runtime.chosen_files()
        ]
        done = _DONE.get(request.query_params.get("m", ""))
        return admin.page(
            request,
            "ignored.html",
            session,
            active="library",
            files=files,
            chosen=chosen,
            locked=admin.runtime.associations.locked is not None,
            message=admin.tr(request)(done) if done else None,
        )

    def game_names() -> Iterator[tuple[str, str]]:
        """Every game the bridge has a name for: its library's, the sheets of its sources, then Atlas's."""
        for title in admin.runtime.browser.catalog().titles.values():
            yield title.title_id, title.name
        for sheets in list(admin.runtime.projection.sheets.values()):
            for title_id, sheet in list(sheets.items()):
                if sheet.name:
                    yield title_id, sheet.name
        if admin.runtime.atlas is not None:
            yield from admin.runtime.atlas.names()

    async def associate_view(
        request: Request, session: Session | None, file: Ignored, fields: Mapping[str, str], error: str | None = None
    ) -> Response:
        """The page that asks which game a file is: what it may be, from its name or from what was typed."""
        runtime = admin.runtime
        before = runtime.associations.get(file.source, file.path)
        typed = fields.get("q")
        query = (typed if typed is not None else associations.query_of(file.path))[:100]
        found = await asyncio.to_thread(lambda: associations.candidates(query, game_names()))
        stated = {
            build_identity(i, 0, "", "nsp").title_id
            for i in associations.stated(
                known_facts(runtime.roots.get(file.source), file.path, file.size, file.mtime_ns, shop=file.source)
            )
        }
        first = sorted(stated | ({before.identity.title_id} if before is not None else set()))
        games = [
            *(associations.Candidate(i, admin.runtime.game_name(i) or i) for i in first if console_of(i) is not None),
            *(c for c in found if c.title_id not in first),
        ]
        library = runtime.browser.catalog().titles
        defaults = {
            "game": before.identity.title_id if before is not None else "",
            "kind": before.identity.type if before is not None else ("update" if file.why == "version" else "base"),
            "version": str(before.version) if before is not None and before.version else "",
            "dlc": before.app_id if before is not None and before.identity.type == "dlc" else "",
            "other": "",
        }
        return admin.page(
            request,
            "associate.html",
            session,
            400 if error else 200,
            active="library",
            file=file,
            file_name=file.path.rsplit("#", 1)[-1],
            before=before,
            query=query,
            suggested=typed is None,
            games=[
                {
                    "id": c.title_id,
                    "name": c.name,
                    "stated": c.title_id in stated,
                    "listed": c.title_id in library,
                    "latest": runtime.atlas.latest(c.title_id) if runtime.atlas is not None else None,
                }
                for c in games
            ],
            f={k: fields.get(k, v) for k, v in defaults.items()},
            atlas=runtime.atlas is not None and len(runtime.atlas) > 0,
            error=error,
        )

    @router.get("/library/ignored/file")
    async def associate_page(request: Request) -> Response:
        """Asks which game an ignored file is (`source` and `path`), with a search (`q`)."""
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        q = request.query_params
        file = await asyncio.to_thread(admin.runtime.ignored_file, q.get("source", ""), q.get("path", ""))
        if file is None:
            return admin.page(request, "missing.html", session, status=404, active="library", file=True)
        return await associate_view(request, session, file, q)

    @router.post("/library/ignored/file")
    async def associate_save(request: Request) -> Response:
        """Keeps which game a person says a file is."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        t, runtime = admin.tr(request), admin.runtime
        file = await asyncio.to_thread(runtime.ignored_file, fields.get("source", ""), fields.get("path", ""))
        if file is None:
            return admin.page(request, "missing.html", session, status=404, active="library", file=True)
        if fields.get("seen") != f"{file.size}-{file.mtime_ns}":
            return await associate_view(
                request, session, file, fields, t("The file changed since this page was opened: look at it again.")
            )
        try:
            app_id, version = associations.choice(
                fields.get("kind", ""),
                fields.get("other", "").strip() or fields.get("game", ""),
                fields.get("version", "") if fields.get("kind") != "base" else "",
                fields.get("dlc", ""),
            )
        except associations.ChoiceError as error:
            return await associate_view(request, session, file, fields, t(str(error)))
        try:
            actions.choose_game(runtime, file, app_id, version, actor=session.name)
        except actions.Refused as error:
            return await associate_view(request, session, file, fields, t(error.text, **error.values))
        return redirect("/library/ignored?m=associated", request)

    @router.post("/library/ignored/forget")
    async def associate_forget(request: Request) -> Response:
        """Forgets which game a person said a file is."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        try:
            source, path = fields.get("source", ""), fields.get("path", "")
            known = actions.forget_game(admin.runtime, source, path, actor=session.name)
        except actions.Refused as error:
            return Response(admin.tr(request)(error.text), 500, headers=_HEADERS)
        if not known:
            return admin.page(request, "missing.html", session, status=404, active="library", file=True)
        return redirect("/library/ignored?m=dissociated", request)

    @router.get("/library/nup")
    async def nup_files(request: Request) -> Response:
        """The ``.nup`` files of the sources: recognised, described and served when valid."""
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        files = sorted(
            (source, path, size, info)
            for source, found in admin.runtime.stats.nups.items()
            for path, size, info in found
        )
        return admin.page(request, "nup.html", session, active="library", files=files)

    @router.get("/find")
    async def find_all(request: Request) -> Response:
        """What the search box finds beside the pages: games, accounts, consoles and settings (find.py)."""
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return Response(status_code=401, headers=_HEADERS)
        around = frame(request, session)
        topics = [x for one in around["subjects"] for x in one.topics]
        asked, t = request.query_params.get("q", ""), admin.tr(request)
        groups = await asyncio.to_thread(
            find_everywhere, admin, session.role, asked, topics, t, hidden=around["hidden"]
        )
        return Response(json.dumps(groups), media_type="application/json", headers=_HEADERS)

    @router.get("/library/{title_id}/image/{kind}")
    async def title_image(title_id: str, kind: str, request: Request) -> Response:
        """An image of a title's sheet."""
        _, _, refused = await authed(request)
        return refused if refused is not None else await admin.image(title_id, kind)

    inbox_page.routes(router, admin, authed=authed, redirect=redirect, game_names=game_names)

    @router.get("/library")
    async def library_page(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        q = request.query_params
        catalog = admin.runtime.browser.catalog()
        number = q.get("page", "1")
        flagged = catalog.flagged()
        cheats = cheats_of(catalog)
        lone = await run_in_threadpool(alone)
        among = await run_in_threadpool(by_sheet, q.get("sheet", ""), catalog)
        found = search(
            catalog,
            flagged=flagged,
            q=q.get("q", "")[:100],
            kind=q.get("type", ""),
            source=q.get("source", ""),
            state=q.get("state", ""),
            genre=q.get("genre", ""),
            console=q.get("console", ""),
            theme=q.get("theme", "")[:60],
            press=q.get("press", ""),
            buzz=q.get("buzz", ""),
            with_cheats=cheats,
            alone=lone or (),
            among=among,
            sort=q.get("sort", "name"),
            descending={"asc": False, "desc": True}.get(q.get("dir", "")),
            page=int(number) if number.isdigit() else 1,
        )
        sort = q.get("sort", "name") if q.get("sort", "name") in SORTS else "name"
        down = FIRST_DOWN[sort] if q.get("dir") not in ("asc", "desc") else q.get("dir") == "desc"
        done = _DONE.get(q.get("m", ""))
        return admin.page(
            request,
            "library.html",
            session,
            active="library",
            message=admin.tr(request)(done) if done else None,
            order={"sort": sort, "down": down},
            found=found,
            counts={**catalog.counts(), "cheats": len(cheats)},
            cheats=cheats,
            mirrored=lone is not None,
            genres=catalog.genres(),
            themes=catalog.themes(),
            figures=figured(catalog.titles.values()),
            consoles=catalog.consoles(),
            icons=icons_of(t.title_id for t in found.titles),
            ignored=sum(len(v) for v in admin.runtime.stats.ignored.values())
            + sum(len(v) for v in admin.runtime.stats.left_out.values()),
            by_hand=len(admin.runtime.associations.all()),
            nups=sum(len(v) for v in admin.runtime.stats.nups.values()),
            issues=sum(len(v) for v in flagged.values()),
            flagged=flagged.keys(),
            sources=[s.id for s in admin.config.sources],
            f={k: q.get(k, "") for k in _ASKED},
        )

    @router.post("/library/rehash")
    async def library_rehash(request: Request) -> Response:
        """Hash again every file of the titles ticked on the library page (`ids`, comma separated)."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        catalog = admin.runtime.browser.catalog()
        ids = [i.strip().upper() for i in fields.get("ids", "").split(",") if i.strip()][:_BULK]
        files = {(f.source, f.path) for i in ids if i in catalog.titles for f in catalog.titles[i].files}
        actions.rehash_files(admin.runtime, files, ids[0] if len(ids) == 1 else "", actor=session.name)
        return back_to_list(fields, "/admin/library", "queued" if files else "")

    def back_to_list(fields: dict[str, str], path: str, done: str) -> Response:
        """The list a gesture came from, with its search and its page (`next`), and what was done."""
        back = fields.get("next", "")
        stay = back.startswith(f"{path}?") and "//" not in back and "\\" not in back and "\n" not in back
        said = [p for p in (back if stay else "").partition("?")[2].split("&") if p and not p.startswith("m=")]
        query = "&".join([*said, f"m={done}"] if done else said)
        return RedirectResponse(f"{path}?{query}" if query else path, status_code=303, headers=_HEADERS)

    def convert_hints(title: TitleInfo, lang: str) -> dict[str, dict[str, Any]]:
        """For each file that can be converted, what the result should weigh for each level and mode (or for the
        one way back), so the page can show it while the choice is made."""
        compressor = admin.runtime.compressor
        found: dict[str, dict[str, Any]] = {}
        if compressor is None:
            return found
        for f in title.files:
            target, action = CONVERSIONS.get(f.format, ("", ""))
            if not target:
                continue
            choices = (
                [(lv, block) for lv in (3, 10, 18, 22) for block in (False, True)]
                if action == "compress"
                else [(18, False)]
            )
            table = {}
            for level, block in choices:
                expected, measured = compressor.estimate(f.format, f.size, level, block)
                key = f"{level}:{'block' if block else 'solid'}" if action == "compress" else "-"
                table[key] = {"text": _estimate_text(f.size, expected, lang), "measured": measured}
            default = table["18:solid" if action == "compress" else "-"]
            found[f"{f.source}/{f.path}"] = {"table": table, "default": default}
        return found

    def demand_of(session: Session, title: TitleInfo) -> title_page.Demand | None:
        """What the consoles say of a title, for whoever may read the statistics of the games."""
        runtime = admin.runtime
        records = admin.lantern.telemetry if admin.config.telemetry.enabled else None
        if records is None or not may(session.role, "GET", "/admin/statistics/games"):
            return None
        now, shelf = datetime.now(UTC), telemetry.Shelf.of(runtime.projection)
        units = fleet.units(records, "statistics", now, shelf, shared_downloads())
        offered = game.offer(title, runtime.projection.library.apps(), runtime.history)
        return title_page.demand(units, title.title_id, now, offered)

    def glance_view(request: Request, session: Session, title_id: str) -> Response:
        """The piece of a title's page shown beside the shelf (library.js). Not to be called from the loop."""
        runtime, atlas = admin.runtime, admin.runtime.atlas
        title = runtime.browser.catalog().titles.get(title_id.upper())
        if title is None:
            return Response("No such title.", 404, headers=_HEADERS)
        sheet = runtime.projection.title(title.title_id)
        return admin.page(
            request,
            "_glance.html",
            session,
            title=title,
            sheet=sheet,
            has_image=bool(sheet is not None and sheet.icon is not None),
            atlas=atlas.get(runtime.projection.sheet_id(title.title_id)) if atlas is not None else None,
            popular=atlas.popularity(title.title_id) if atlas is not None else None,
            demand=demand_of(session, title),
        )

    def title_view(request: Request, session: Session, title_id: str, done: str | None = None) -> Response:
        """Not to be called from the loop: what it counts takes longer the more consoles there are."""
        from lantern_bridge.accounts import BridgeAccounts  # here: that module reads this package

        runtime, atlas = admin.runtime, admin.runtime.atlas
        title = runtime.browser.catalog().titles.get(title_id.upper())
        if title is None:
            return admin.page(request, "missing.html", session, status=404, active="library", title_id=title_id[:32])
        cheats = [c for c in runtime.projection.library.cheats() if c.title_id.upper() == title.title_id]
        sheet = runtime.projection.title(title.title_id)
        here = runtime.browser.catalog().titles
        close = title_page.alike(atlas.similar(title.title_id) if atlas else (), here, (title.title_id,))
        asked = demand_of(session, title)
        before, after = title_page.neighbours(here.values(), title)
        accounts, linked = admin.lantern.accounts, [share.account for share in runtime.shares.given()]
        return admin.page(
            request,
            "title.html",
            session,
            active="library",
            title=title,
            before=before,
            after=after,
            issues=runtime.browser.catalog().flagged().get(title.title_id, []),
            sheet=sheet,
            provenance=runtime.projection.provenance.get(title.title_id, {}),
            field_labels={k: admin.tr(request)(v) for k, v in _SHEET_FIELDS.items()},
            has_image=bool(sheet is not None and sheet.icon is not None),
            shots=len(sheet.screenshots or []) if sheet is not None else 0,
            cheats=cheats,
            timings=runtime.stats.timings,
            open_folders={x.id for x in admin.config.sources if isinstance(x, FolderSource) and x.writable},
            conversions=CONVERSIONS,
            hints=convert_hints(title, admin.lang(request)),
            compress_status=runtime.compressor.status() if runtime.compressor is not None else "no_tool",
            atlas=atlas.get(runtime.projection.sheet_id(title.title_id)) if atlas is not None else None,
            edition=runtime.projection.beside(title.title_id),
            popular=atlas.popularity(title.title_id) if atlas is not None else None,
            trending=TRENDING,
            stores=atlas.stores(title.title_id) if atlas is not None else (),
            wiki=atlas.summary(title.title_id, admin.lang(request)) if atlas is not None else None,
            alike=close,
            alike_icons=icons_of(t.title_id for t in close),
            far=runtime.cache is not None and runtime.config.cache.enabled and runtime.keeper.holds(title.title_id),
            pinned=title.title_id in runtime.keeper.pins.all(),
            edition_of=atlas.edition_of(title.title_id) if atlas is not None else None,
            demand=asked,
            ongoing=title_page.ongoing(runtime, title, admin.behind),
            reach=title_page.reach(accounts, title.title_id, linked) if isinstance(accounts, BridgeAccounts) else None,
            rated=runtime.projection.rated(title.title_id),
            copies=title_page.copies(runtime, title),
            atlas_site=ATLAS_SITE,
            friends=sorted(runtime.projection.friends.intersection(title.sources)),
            message=admin.tr(request)(_DONE[done]) if done else None,
        )

    @router.get("/library/kept")
    async def library_kept(request: Request) -> Response:
        """The games of the far sources that are on the bridge's own disk, and why each is."""
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        t, cache, keeper = admin.tr(request), admin.runtime.cache, admin.runtime.keeper
        rows = await run_in_threadpool(keeper.rows)
        listed: Listing[keeping.Row] = arrange(
            rows,
            request.query_params,
            "/admin/library/kept",
            {
                "name": Column(t("Game"), lambda r: r.name or None),
                "wanted": Column(t("Why it is here"), lambda r: max(r.kept.worth, r.kept.asked), down=True),
                "size": Column(t("On the disk"), lambda r: r.kept.held or None, down=True),
                "used": Column(t("Last taken"), lambda r: r.kept.used, down=True),
            },
            default="-wanted",
            text=lambda r: f"{r.name} {r.title_id} {r.version}",
            kinds=(
                ("pinned", t("Pinned"), lambda r: r.why == "pinned"),
                ("ahead", t("Read ahead"), lambda r: r.why == "update"),
                ("mirror", t("Copies for other bridges"), lambda r: r.why == "mirror"),
                ("coming", t("Not here yet"), lambda r: r.state not in ("whole", "local")),
            ),
        )
        plan = admin.runtime.config.cache
        done = _DONE.get(request.query_params.get("m", ""))
        return admin.page(
            request,
            "_kept.html" if request.query_params.get("fragment") else "kept.html",
            session,
            active="kept",
            list=listed,
            kept=cache.standing() if cache is not None else None,
            far=admin.runtime.far,
            hours=(f"{plan.ahead_from:02}:00", f"{plan.ahead_to:02}:00"),
            message=t(done) if done else None,
        )

    @router.post("/library/kept/now")
    async def library_kept_now(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        await run_in_threadpool(partial(actions.fill, admin.runtime, actor=session.name))
        return redirect("/library/kept?m=read_ahead", request)

    @router.post("/library/{title_id}/keep")
    async def title_keep(title_id: str, request: Request) -> Response:
        """Pins a game, or lets go of it."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        on, ident = fields.get("keep") == "1", title_id.upper()
        try:
            await run_in_threadpool(partial(actions.pin, admin.runtime, ident, on, actor=session.name))
        except actions.Refused as error:
            status = {"failed": 500, "full": 409}.get(error.code, 404)
            return Response(admin.tr(request)(error.text), status, headers=_HEADERS)
        done = "pinned" if on else "unpinned"
        if fields.get("back") == "kept":
            return back_to_list(fields, "/admin/library/kept", done)
        return RedirectResponse(f"/admin/library/{ident}?m={done}", status_code=303, headers=_HEADERS)

    def sheet_form(
        request: Request,
        session: Session,
        title_id: str,
        typed: Mapping[str, str] | None = None,
        wrong: str | None = None,
        *,
        bad_image: tuple[str, str] | None = None,
        lower: tuple[str, bool] | None = None,
    ) -> Response:
        """The form of what is written in place of what the sources say of a game."""
        runtime = admin.runtime
        title = runtime.browser.catalog().titles.get(title_id.upper())
        sources = runtime.projection.unedited(title.title_id) if title is not None else None
        if title is None or sources is None:
            return admin.page(request, "missing.html", session, status=404, active="library", title_id=title_id[:32])
        t = admin.tr(request)
        said, origin = sources
        mine = runtime.sheet_edits.get(title.title_id)
        rows = []
        for name in sheet_edits.FIELDS:
            original = _sheet_said(said, name)
            shown = original
            if name == "genres":
                shown = ", ".join(str(t(words.GENRES[g])) if g in words.GENRES else g for g in said.genres or [])
            elif name == "languages":
                shown = ", ".join(words.tongue(tag) for tag in said.languages or [])
            elif name == "ratings":
                original = ""  # the sources may give several: nothing to start from
            kept = sheet_edits.written(name, mine[name]) if name in mine else ""
            rows.append(
                {
                    "name": name,
                    "label": t("Age rating" if name == "ratings" else _SHEET_FIELDS[name]),
                    "mine": name in mine,
                    "typed": typed.get(name, "") if typed is not None else kept,
                    "original": original,
                    "shown": shown,
                    "origin": origin.get(name, ""),
                }
            )
        chosen_rating = mine.get("ratings")
        sources_age = sheet_edits.age_said(said)
        ticked = next(r["typed"] for r in rows if r["name"] == "genres")
        served = runtime.projection.title(title.title_id)
        put = runtime.sheet_edits.images(title.title_id)
        sheet_images_of = {
            "icon": served.icon if served is not None else None,
            "banner": served.banner if served is not None else None,
        }
        shots = (served.screenshots or []) if served is not None else []
        provenance = runtime.projection.provenance.get(title.title_id, {})
        pictures = [
            {
                "name": name,
                "label": t(_SHEET_FIELDS[name]),
                "mine": name in put,
                "has": bool(shots if name == "screenshots" else sheet_images_of[name]),
                "origin": provenance.get(name, ""),
                "shots": len(shots),
                "files": [k.file for k in put.get(name, ())],
                "problem": t(_IMAGE_PROBLEMS[bad_image[1]]) if bad_image and bad_image[0] == name else None,
            }
            for name in sheet_edits.IMAGE_FIELDS
        ]
        done = _DONE.get(request.query_params.get("m", ""))
        return admin.page(
            request,
            "sheet.html",
            session,
            status=400 if wrong or bad_image else 200,
            rating_choices=_RATING_CHOICES,
            sources_ratings=_sheet_said(said, "ratings"),
            below=isinstance(chosen_rating, str) and sheet_edits.lower(chosen_rating, sources_age),
            lower=lower and (lower[0], lower[0].replace(":", " "), lower[1]),
            active="library",
            title=title,
            rows=rows,
            pictures=pictures,
            labels={k: t(v) for k, v in _SHEET_FIELDS.items()},
            genre_choices=sorted(
                ((g, str(t(words.GENRES[g]))) for g in sheet_edits.GENRES), key=lambda one: plain(one[1])
            ),
            chosen={g.strip() for g in str(ticked).split(",")},
            wrong=wrong,
            locked=runtime.sheet_edits.locked is not None,
            any_mine=bool(mine or put),
            message=t(done) if done else None,
        )

    @router.get("/library/{title_id}/glance")
    async def library_glance(request: Request, title_id: str) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return await run_in_threadpool(glance_view, request, session, title_id)

    @router.get("/library/{title_id}/sheet")
    async def title_edit(title_id: str, request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return await apart(partial(sheet_form, request, session, title_id))

    @router.post("/library/{title_id}/sheet")
    async def title_edit_save(title_id: str, request: Request) -> Response:
        """Saves what is written for a game. `revert`: a field to leave to the sources again, `*` for all of them."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        runtime, ident, revert = admin.runtime, title_id.upper(), fields.get("revert", "")
        if ident not in runtime.browser.catalog().titles:
            return await apart(partial(sheet_form, request, session, title_id))
        typed = {name: fields.get(name, "") for name in sheet_edits.FIELDS}
        typed["genres"] = ", ".join(g for g in sheet_edits.GENRES if fields.get(f"genre_{g}"))
        values: dict[str, sheet_edits.Value] = {}
        uploads: dict[str, list[sheet_images.Cleaned]] = {}
        drop: set[str] = set(sheet_edits.IMAGE_FIELDS) if revert == "*" else set()

        async def refused_image(field: str, why: str) -> Response:
            return await apart(partial(sheet_form, request, session, title_id, typed, bad_image=(field, why)))

        if revert != "*":
            if getattr(request.state, "too_big", False):
                return await refused_image("screenshots", "together")
            drop |= {key.removeprefix("drop_") for key in fields if key.startswith("drop_")}
            if revert in sheet_edits.IMAGE_FIELDS:
                drop.add(revert)
            for field, data in getattr(request.state, "files", []):
                if field not in sheet_edits.IMAGE_FIELDS or field == revert:
                    continue
                try:
                    uploads.setdefault(field, []).append(await run_in_threadpool(sheet_images.clean, data))
                except sheet_images.ImageProblem as problem:
                    return await refused_image(field, problem.why)
            for name in sheet_edits.FIELDS:
                if name == revert:
                    continue
                try:
                    value = sheet_edits.parse(name, typed[name])
                except sheet_edits.EditError:
                    return await apart(partial(sheet_form, request, session, title_id, typed, name))
                if value is not None:
                    values[name] = value
            # An age below the sources' opens the game to more people: it is said, and asked for, before it is kept.
            rating = values.get("ratings")
            unedited = runtime.projection.unedited(ident)
            if (
                isinstance(rating, str)
                and unedited is not None
                and rating != runtime.sheet_edits.get(ident).get("ratings")
                and fields.get("lower_ok") != rating
                and sheet_edits.lower(rating, sheet_edits.age_said(unedited[0]))
            ):
                return await apart(
                    partial(sheet_form, request, session, title_id, typed, lower=(rating, bool(uploads)))
                )
        try:
            changed = await run_in_threadpool(
                partial(runtime.edit_sheet, ident, values, actor=session.name, uploads=uploads, drop=drop)
            )
        except sheet_images.ImageProblem as problem:
            return await refused_image(next(iter(uploads)), problem.why)
        except sheet_edits.EditError:
            return await refused_image("screenshots", "shots")
        except OSError as error:
            log.warning("a changed sheet cannot be written: %s", error.strerror or error)
            return Response(admin.tr(request)(_SHEET_UNWRITTEN), 500, headers=_HEADERS)
        done = "sheet_saved" if changed else "sheet_same"
        where = f"/library/{ident}/sheet" if revert else f"/library/{ident}"
        return redirect(f"{where}?m={done}", request)

    @router.get("/library/{title_id}")
    async def title_sheet(title_id: str, request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        done = request.query_params.get("m")
        return await apart(partial(title_view, request, session, title_id, done if done in _DONE else None))

    @router.post("/library/{title_id}/rehash")
    async def title_rehash(title_id: str, request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        title = admin.runtime.browser.catalog().titles.get(title_id.upper())
        if title is None:
            return admin.page(request, "missing.html", session, status=404, active="library")
        mine = {(f.source, f.path) for f in title.files}
        if fields.get("path"):  # one file; it has to be one of this title's
            wanted = [(fields.get("source", ""), fields["path"])]
            if wanted[0] not in mine:
                return Response("No such file in this title.", 404, headers=_HEADERS)
        else:
            wanted = sorted(mine)
        actions.rehash_files(admin.runtime, wanted, title.title_id, actor=session.name)
        return await apart(partial(title_view, request, session, title.title_id, "queued"))

    @router.post("/library/{title_id}/delete")
    async def title_delete(title_id: str, request: Request) -> Response:
        """Deletes one file of a title from the disk (only in a folder the settings open to changes)."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        title = admin.runtime.browser.catalog().titles.get(title_id.upper())
        if title is None:
            return admin.page(request, "missing.html", session, status=404, active="library")
        source, path = fields.get("source", ""), fields.get("path", "")
        if (source, path) not in {(f.source, f.path) for f in title.files}:
            return Response(admin.tr(request)("No such file in this title."), 403, headers=_HEADERS)
        try:
            actions.delete_file(admin.runtime, title.title_id, source, path, actor=session.name)
        except actions.Refused as error:
            status = 500 if error.code == "failed" else 403
            return Response(admin.tr(request)(error.text), status, headers=_HEADERS)
        last = len(title.files) == 1  # nothing of the title is left: back to the library
        where = "/admin/library?m=deleted" if last else f"/admin/library/{title.title_id}?m=deleted"
        return RedirectResponse(where, status_code=303, headers=_HEADERS)

    @router.post("/library/{title_id}/convert")
    async def title_convert(title_id: str, request: Request) -> Response:
        """Queues the compression (or the decompression) of one file of a title, in a folder open to changes."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        t = admin.tr(request)
        title = admin.runtime.browser.catalog().titles.get(title_id.upper())
        if title is None:
            return admin.page(request, "missing.html", session, status=404, active="library")
        source, path, level = fields.get("source", ""), fields.get("path", ""), fields.get("level", "")
        if (source, path) not in {(f.source, f.path) for f in title.files}:
            return Response(t("No such file in this title."), 403, headers=_HEADERS)
        try:
            actions.convert_file(
                admin.runtime,
                title.title_id,
                source,
                path,
                level=int(level) if level.isdigit() else 18,
                block=fields.get("mode") == "block",
                delete_original=fields.get("delete") == "on",
                actor=session.name,
            )
        except actions.Refused as error:
            status = {"read_only": 403, "gone": 403, "unsupported": 400}.get(error.code, 409)
            return Response(t(error.text), status, headers=_HEADERS)
        return RedirectResponse("/admin/tasks?m=converting", status_code=303, headers=_HEADERS)

    def tasks_data(request: Request) -> dict[str, Any]:
        compressor = admin.runtime.compressor
        done = _DONE.get(request.query_params.get("m", ""))
        return {
            "jobs": compressor.jobs() if compressor is not None else [],
            "compress_status": compressor.status() if compressor is not None else "no_tool",
            "message": admin.tr(request)(done) if done else None,
            "now": time.time(),
        }

    @router.get("/tasks")
    async def tasks(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        template = "_tasks.html" if request.query_params.get("fragment") else "tasks.html"
        return admin.page(request, template, session, active="tasks", **tasks_data(request))

    @router.post("/tasks/{job_id}/cancel")
    async def task_cancel(job_id: int, request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        if not actions.cancel_conversion(admin.runtime, job_id, actor=session.name):
            return Response("No such running task.", 404, headers=_HEADERS)
        return RedirectResponse("/admin/tasks", status_code=303, headers=_HEADERS)

    def now_data() -> dict[str, Any]:
        """What the bridge is doing at this moment."""
        traffic, compressor = admin.runtime.traffic, admin.runtime.compressor
        transfers, clients, _ = traffic.snapshot()
        sent = {}
        titles = admin.runtime.browser.catalog().titles if transfers else {}
        for one in transfers:  # a file is read by the name of its title, when its address says which
            behind = admin.behind(one.path)
            if behind is not None and (title := titles.get(behind[0])) is not None and title.name:
                sent[one.id] = (title.name, behind[1])
        return {
            "sent_files": sent,
            "transfers": transfers,
            "jobs": [j for j in (compressor.jobs() if compressor else []) if j.state in ("queued", "running")],
            "latest": max(clients, key=lambda c: c.last, default=None),
            "rates": traffic.rates(),
            "day": traffic.day(),
            "seconds": traffic.seconds(),
            "totals": traffic.totals,
            "state": admin.state(),
            "queue": admin.runtime.line.view() if admin.runtime.line is not None else None,
            "now": time.monotonic(),
        }

    def journal_data(request: Request) -> dict[str, Any]:
        t, runtime = admin.tr(request), admin.runtime
        names = {kind: t(label) for kind, label in words.EVENTS.items()}
        titles = runtime.browser.catalog().titles

        def about(event: Event) -> str:
            """The subject in words: a title keeps its id in the journal, and is read by its name."""
            title = titles.get(event.subject) if event.kind in words.OF_A_TITLE else None
            return title.name if title is not None and title.name else event.subject

        changed: dict[float, list[tuple[str, str]]] = {}
        for at, _, kind, path in runtime.stats.changes:
            changed.setdefault(at, []).append((path, kind))

        def text(e: Event) -> str:
            files = " ".join(path for path, _ in changed.get(e.ts, ())) if e.kind == "scan" else ""
            return " ".join((names.get(e.kind, e.kind), e.subject, about(e), told(e), e.actor, files))

        def told(e: Event) -> str:
            return f"{e.detail} {words.happened(e.kind, e.detail, t, counter(admin.lang(request)))}"

        listed: Listing[Event] = arrange(
            runtime.history.events(MAX_EVENTS),
            request.query_params,
            "/admin/activity",
            {},
            text=text,
            steady=True,
            kinds=[(key, t(label), partial(_in_family, kinds)) for key, (label, kinds) in _FAMILIES.items()],
            per_page=30,
            anchor="journal",
        )
        accounts = admin.lantern.accounts
        return {
            "list": listed,
            "labels": names,
            "about": about,
            "people": {u.name for u in accounts.users()} if accounts is not None else set(),
            "files": {at: sorted(found, key=lambda f: f[0].casefold()) for at, found in changed.items()},
            "files_found": words.files_found,
            "names_file": lambda q, found: any(w in path.casefold() for w in q.casefold().split() for path, _ in found),
            "of_an_account": words.OF_AN_ACCOUNT,
            "usable": runtime.history.usable,
        }

    @router.get("/activity")
    async def activity(request: Request) -> Response:
        """What goes on, in a line when nothing does, and what happened before for who may read the journal."""
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        reads = may(session.role, "GET", "/admin/activity/export")
        part = request.query_params.get("fragment")
        if part == "now":
            return admin.page(request, "_now.html", session, active="activity", **now_data())
        if part and not reads:
            return Response("Not for this role.", 403, headers=_HEADERS)
        journal = journal_data(request) if reads else {}
        if part:
            return admin.page(request, "_journal.html", session, active="activity", **journal)
        return admin.page(request, "activity.html", session, active="activity", reads=reads, **now_data(), **journal)

    @router.get("/activity/traffic")
    async def activity_traffic(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        clients, t = admin.runtime.traffic.snapshot()[1], admin.tr(request)
        days = admin.runtime.history.days(14)
        machines: Listing[Client] = arrange(
            clients,
            request.query_params,
            "/admin/activity/traffic",
            {
                "name": Column(t("Machine"), lambda c: c.name),
                "last": Column(t("Last seen"), lambda c: c.last, down=True),
                "requests": Column(t("Requests"), lambda c: c.requests, down=True),
                "sent": Column(t("Sent"), lambda c: c.sent, down=True),
            },
            default="-last",
            per_page=10,
            anchor="machines",
        )
        return admin.page(
            request,
            "_traffic.html" if request.query_params.get("fragment") else "traffic.html",
            session,
            active="traffic",
            **now_data(),
            machines=machines,
            days=days,
            days_max=max((d.sent for d in days), default=0),
            uptime=time.time() - admin.runtime.stats.started,
        )

    @router.get("/activity/network")
    async def activity_network(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        network, pacer, t = admin.runtime.network, admin.runtime.pacer, admin.tr(request)
        if network is None:
            raise HTTPException(404)
        period = request.query_params.get("period", "")
        period = period if period in network_page.PERIODS else "day"
        now, past = network.now(), await run_in_threadpool(network_past.past, network, period)
        accounts, records = admin.lantern.accounts, admin.lantern.telemetry
        paired = {d.id: (d.device, d.user) for d in accounts.devices()} if accounts is not None else {}
        # What the consoles say is for who may see them: elsewhere too, an observer does not
        heard, plan = None, admin.config.telemetry
        asked = records is not None and plan.enabled and speeds.SECTION in plan.sections
        if session is not None and may(session.role, "GET", "/admin/statistics") and asked and records is not None:
            heard = await run_in_threadpool(network_page.told, speeds_told, records, network, admin.runtime.traffic)
        consoles: Listing[network_page.Console] = arrange(
            network_page.consoles(network, now, past, paired.get, pacer.held() if pacer is not None else {}),
            request.query_params,
            "/admin/activity/network",
            {
                "name": Column(t("Console"), lambda c: c.name),
                "now": Column(t("Now"), lambda c: c.now or None, down=True),
                "usual": Column(t("Usual speed"), lambda c: c.usual, down=True),
                "sent": Column(t("Sent in 24 hours"), lambda c: c.sent, down=True),
            },
            default="-now",
            text=lambda c: f"{c.name} {c.account} {c.net}",
            anchor="consoles",
            kept={"period": period if period != "day" else ""},
        )
        return admin.page(
            request,
            "_network.html" if request.query_params.get("fragment") else "network.html",
            session,
            active="network",
            now=now,
            past=past,
            period=period,
            lasted=max(60.0, time.time() - now.since) if now.since else 0,
            spot="consoles" if now.where else network_page.PLACES.get(now.state, ""),  # at one place, not here
            consoles=consoles,
            downloading=network.downloading(),
            rate=admin.runtime.traffic.rates()["bytes"] if now.sending else 0,
            keeping=admin.runtime.config.cache.enabled,
            shops_held=pacer is not None and pacer.shops.held,
            queue=admin.runtime.line.view() if admin.runtime.line is not None else None,
            usable=network.usable,
            heard=heard,
            told_weeks=await run_in_threadpool(speeds.weeks, admin.runtime.counts) if heard is not None else [],
            asked=asked,
            devices=len(admin.consoles()),
        )

    @router.get("/activity/export")
    async def events_export(request: Request) -> Response:
        _, _, refused = await authed(request)
        if refused is not None:
            return refused
        _, only = _FAMILIES.get(request.query_params.get("kind", ""), ("", frozenset()))
        rows = [e for e in admin.runtime.history.events(MAX_EVENTS) if not only or e.kind in only]
        if request.query_params.get("format") == "json":
            body = json.dumps(
                {
                    "schema": 1,
                    "events": [
                        {
                            "ts": iso_time(e.ts),
                            "kind": e.kind,
                            "subject": e.subject,
                            "detail": e.detail,
                            "actor": e.actor,
                        }
                        for e in rows
                    ],
                },
                indent=2,
            )
            return Response(body, media_type="application/json", headers=_attachment("json"))
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(("time", "kind", "subject", "detail", "actor"))
        for e in rows:
            writer.writerow([iso_time(e.ts), *(_csv_safe(v) for v in (e.kind, e.subject, e.detail, e.actor))])
        return Response(out.getvalue(), media_type="text/csv; charset=utf-8", headers=_attachment("csv"))

    def developer_only() -> None:
        if not admin.config.developer:
            raise HTTPException(404)

    @router.get("/developer")
    async def developer_page(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        developer_only()
        runtime = admin.runtime
        _, _, recent = runtime.traffic.snapshot()
        slow = sorted(runtime.stats.timings.items(), key=lambda kv: -kv[1][0])[:15]
        library = runtime.projection.library
        journal = library.journal()
        return admin.page(
            request,
            "developer.html",
            session,
            active="developer",
            recent=recent[:200],
            slow=slow,
            process={
                "pid": os.getpid(),
                "python": platform.python_version(),
                "platform": platform.platform(),
                "threads": threading.active_count(),
                "uptime": time.time() - runtime.stats.started,
                "apps": len(library.apps()),
                "titles": len(runtime.browser.catalog().titles),
                "journal": journal.position() if journal is not None else None,
                "cycle": admin.runtime.stats.hashed_files,
            },
            state=admin.state(),
            message=admin.tr(request)(_DONE[request.query_params["m"]])
            if request.query_params.get("m") in _DONE
            else None,
        )

    @router.get("/developer/title.json")
    async def developer_title(request: Request) -> Response:
        _, _, refused = await authed(request)
        if refused is not None:
            return Response(status_code=401, headers=_HEADERS)
        developer_only()
        title_id = request.query_params.get("id", "").strip().upper()
        runtime = admin.runtime
        title = runtime.browser.catalog().titles.get(title_id)
        sheet = runtime.projection.title(title_id)
        apps = [a for a in runtime.projection.library.apps() if a.title_id.upper() == title_id]
        body = {
            "title_id": title_id,
            "known": title is not None,
            "files": [dataclasses.asdict(f) for f in title.files] if title is not None else [],
            "sheet": sheet.to_json() if sheet is not None else None,
            "apps": [a.to_json() for a in apps],
        }
        return Response(json.dumps(body, indent=2), media_type="application/json", headers=_HEADERS)

    @router.get("/developer/check")
    async def developer_check(request: Request) -> Response:
        """What a console would meet asking for one title (see selfcheck.py)."""
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        developer_only()
        title_id = request.query_params.get("id", "").strip().upper()
        if not re.fullmatch(r"[0-9A-F]{16}", title_id):
            raise HTTPException(404)
        return admin.page(
            request,
            "check.html",
            session,
            active="developer",
            title_id=title_id,
            steps=selfcheck.check(admin.runtime, title_id),
        )

    @router.post("/developer/{action}")
    async def developer_action(action: str, request: Request) -> Response:
        _, _, refused = await authed(request)
        if refused is not None:
            return refused
        developer_only()
        if action == "forget":
            admin.runtime.browser.forget()
            log.info("developer: the catalogue cache was cleared")
        elif action == "scan":
            admin.runtime.wake()
            log.info("developer: a new pass was requested")
        else:
            raise HTTPException(404)
        return redirect("/developer?m=done", request)

    def ensure_account(accounts: Any, name: str, preset: str, session: Session) -> Any:
        """The account of that name, whatever its capitals, made with the rights of the preset when it does not exist
        (a child's account takes the usual age limit); None for a preset the pages do not know. An existing account
        keeps its own rights; one that has none yet, like that of somebody who only ran the bridge, takes those of the
        preset with its first console, if who approves may change it."""
        found = accounts.user(name) or accounts.user(people.twin(accounts, name))
        if found is not None and found.scopes:
            return found
        if preset not in presets.PRESETS:
            return None
        cap = presets.cap_from("child", "", False)[0] if preset == "child" else None
        how: dict[str, Any] = {"role": session.role, "actor": session.name}
        if found is not None:
            limit = cap if cap is not None else UNSET
            return people.change_account(
                accounts, admin.runtime, found, scopes=presets.PRESETS[preset], rating_cap=limit, **how
            )
        return people.add_account(accounts, admin.runtime, name, presets.PRESETS[preset], cap, **how)

    def suspension_notes(waiting: Iterable[Any]) -> dict[str, Any]:
        """For the pages that approve a console: `stopped`, the waiting ones whose key is suspended, with the live
        consoles and the holds to lift; `cautions`, the accounts with something suspended (spec § 5.11)."""
        accounts = admin.lantern.accounts
        if accounts is None:
            return {"stopped": {}, "cautions": []}
        holds, devices = people.holds_of(accounts), accounts.devices()
        stopped = {}
        for entry in waiting:
            if entry.key is None:
                continue
            live = [d for d in devices if d.frozen and d.key == entry.key]
            held = [h for h in holds if h.key == entry.key]
            if live or held:
                stopped[entry.id] = {"live": live, "held": held, "code": entry.code}
        return {"stopped": stopped, "cautions": people.suspensions(accounts)}

    def pairings_page(
        request: Request, session: Session | None, status: int = 200, error: str | None = None
    ) -> Response:
        desk, accounts = admin.lantern.desk, admin.lantern.accounts
        waiting = pairing_state.listed(desk)
        after = request.query_params.get("after", "")
        return admin.page(
            request,
            "pairings.html",
            session,
            status=status,
            active="pairings",
            waiting=waiting,
            lefts={e.id: desk.left(e) for e in waiting} if desk is not None else {},
            code_life=int(desk.expires) if desk is not None else 600,
            stage=admin.pairs.stand(desk, after) if desk is not None and after else None,
            follow=f"/admin/pair/state/{quote(after, safe='')}",
            users=[u.name for u in accounts.users() if u.scopes] if accounts is not None else [],
            error=error,
            message=admin.tr(request)(_DONE[done]) if (done := request.query_params.get("m", "")) in _DONE else None,
            **suspension_notes(waiting),
        )

    @router.get("/pairings")
    async def pairings(request: Request) -> Response:
        session, _, refused = await authed(request)
        return refused or pairings_page(request, session)

    @router.get("/pair")
    async def pair(request: Request) -> Response:
        """The device a QR code (or a code typed here) names, to approve or refuse. Reading it approves nothing."""
        code = pair_code(request.query_params.get("code"))
        session, _, refused = await authed(request)
        if refused is not None:
            if code and refused.status_code == 303:  # to the sign-in: it brings the operator back here
                refused.set_cookie(
                    _PAIR_COOKIE,
                    code,
                    max_age=600,  # a code lives ten minutes at most
                    path="/admin",
                    httponly=True,
                    samesite="lax",  # sent when a single sign-on provider sends the browser back
                    secure=admin.secure(request),
                )
            return refused
        t, key = admin.tr(request), admin.client(request)
        desk, accounts = admin.lantern.desk, admin.lantern.accounts
        entry, error, status, wait, stage = None, None, 200, 0.0, None
        after, chosen = request.query_params.get("after", ""), request.query_params.get("user", "")[:64]
        if after and desk is not None:  # a pairing this page just answered, followed to its end
            stage = admin.pairs.stand(desk, after)
        elif request.query_params.get("code"):
            if wait := admin.codes.wait(key):
                status, error = 429, t("Too many tries: wait {wait} s.", wait=f"{wait:.0f}")
            else:
                entry = desk.by_code(code) if desk is not None and code else None
                if entry is None:
                    admin.codes.record(key)
                    status = 404
                    error = t("No device is waiting with this code. It may have expired: start again on the device.")
                elif desk is not None:
                    desk.saw(entry)  # its console now says that somebody looks at it (spec § 5.2, "While it waits")
                    stage = admin.pairs.look(desk, entry)
        page = admin.page(
            request,
            "pair.html",
            session,
            status=status,
            active="pairings",
            entry=entry,
            stage=stage,
            follow=f"/admin/pair/state/{quote(stage.id, safe='')}" if stage is not None else "",
            users=[u.name for u in accounts.users() if u.scopes] if accounts is not None else [],
            error=error,
            account_chosen=chosen if accounts is not None and accounts.user(chosen) is not None else "",
            **suspension_notes([entry] if entry is not None else []),
            **(admin.code_field(request) | ({"typed": ""} if wait else {})),
        )
        if wait:
            page.headers["Retry-After"] = str(int(wait) + 1)
        return page

    @router.post("/pairings/{pairing_id}")
    async def decide(pairing_id: str, request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        t = admin.tr(request)
        there = {"start": "/start", "pair": "/pair"}.get(fields.get("back", ""), "/pairings")
        desk, accounts = admin.lantern.desk, admin.lantern.accounts
        entry = desk.by_id(pairing_id) if desk is not None else None  # only one that waits: not expired, not answered
        if desk is None or accounts is None or entry is None:
            return redirect(f"{'/pairings' if there == '/pair' else there}?m=gone", request)
        admin.pairs.look(desk, entry)
        # the page it goes back to follows the pairing to its end; the first steps have their own way of saying so
        after = "" if there == "/start" else f"&after={quote(entry.id, safe='')}"
        if fields.get("decision") == "refuse":
            people.refuse_pairing(admin.lantern, admin.runtime, entry, actor=session.name)
            admin.pairs.decided(entry.id, "refused")
            return redirect(f"{there}?m=refused{after}", request)
        if fields.get("decision") != "approve":
            return pairings_page(request, session, 400)
        name = fields.get("user", "").strip()
        if not name or len(name) > 64 or not set(name) <= _USER_CHARS:
            return pairings_page(
                request, session, 400, t("An account name is letters, digits, - _ and . (64 at most).")
            )
        if suspension_notes([entry])["stopped"]:  # before an account is made for it
            return pairings_page(request, session, 409, t(people.SUSPENDED_PAIRING))
        try:
            user = ensure_account(accounts, name, fields.get("preset", "full"), session)
            if user is None:
                return pairings_page(request, session, 400, t("Choose a preset from the list."))
            people.approve_pairing(admin.lantern, admin.runtime, entry, user, role=session.role, actor=session.name)
        except actions.Refused as error:
            return pairings_page(request, session, 403 if error.code == "protected" else 400, t(error.text))
        admin.pairs.decided(entry.id, "approved")
        return redirect(f"{there}?m=paired{after}", request)

    @router.get("/pair/state/{pairing_id}")
    async def pair_state(pairing_id: str, request: Request) -> Response:
        """Where a pairing that an operator looked at stands, for the page that follows it."""
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return Response(status_code=401, headers=_HEADERS)
        desk = admin.lantern.desk
        stand = admin.pairs.stand(desk, pairing_id) if desk is not None else None
        if stand is None:
            return Response(status_code=404, headers=_HEADERS)
        return JSONResponse(stand.document(), headers={**_HEADERS, "Cache-Control": "no-store"})

    last_used = partial(people.last_used, admin.runtime)

    def used_since(device: Device, days: int) -> bool:
        at = last_used(device)
        return at is not None and at > datetime.now(UTC) - timedelta(days=days)

    @router.get("/devices")
    async def devices(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        return await apart(partial(devices_page, request, session))

    def machines(devices: Iterable[Device]) -> dict[str, str]:
        """Those that are another bridge or a mirror, and which: they are paired as a console is, and are none."""
        accounts: Any = admin.lantern.accounts
        found: dict[str, str] = accounts.machines(devices) if accounts is not None else {}
        return found

    def devices_listed(
        request: Request, asked: Mapping[str, str]
    ) -> tuple[Listing[Device], set[str], dict[str, telemetry.Sheet], dict[str, str]]:
        """The devices this search and this filter find, those that are here now, what each console says of itself, and
        which of them are no console."""
        accounts, t, here = admin.lantern.accounts, admin.tr(request), admin.runtime.traffic.here()
        sheets = {e.device_id: s for s in told() for e in s.entries}

        def late(device: Device) -> int | None:
            return sheet.late if (sheet := sheets.get(device.id)) is not None else None

        def firmware(device: Device) -> tuple[Any, ...] | None:
            return version_key(sheet.version) if (sheet := sheets.get(device.id)) is not None else None

        def made(device: Device) -> list[str]:
            """The model and the systems a console says it has: the search reads them."""
            sheet = sheets.get(device.id)
            return [v for v in (sheet.model, sheet.version, sheet.custom) if v] if sheet is not None else []

        every = accounts.devices() if accounts else []
        others = machines(every)
        kept = {d.id for d in admin.lantern.held_devices()}

        def console(keep: Callable[[Device], bool]) -> Callable[[Device], bool]:
            return lambda d: d.id not in others and keep(d)

        def unused(device: Device) -> bool:
            """For thirty days; one paired since then had no time to be."""
            paired = parse_time(device.created)
            return not used_since(device, 30) and (paired is None or paired < datetime.now(UTC) - timedelta(days=30))

        listed: Listing[Device] = arrange(
            every,
            asked,
            "/admin/devices",
            {
                "name": Column(t("Console"), lambda d: d.device),
                "account": Column(t("Account"), lambda d: (d.user.casefold(), d.device.casefold())),
                "firmware": Column(t("Firmware"), firmware),
                "late": Column(t("Games"), late, down=True),
                "paired": Column(t("Paired"), lambda d: parse_time(d.created), down=True),
                "used": Column(t("Last used"), last_used, down=True),
            },
            default="account",
            text=lambda d: " ".join((d.device, d.user, *made(d))),
            kinds=[
                ("online", t("Online"), console(lambda d: d.id in here)),
                ("late", t("Outdated games"), console(lambda d: bool(late(d)))),
                ("used", t("Used this week"), console(lambda d: used_since(d, 7))),
                ("quiet", t("Not used for 30 days"), console(unused)),
                ("silent", t("Shares nothing"), console(lambda d: d.id not in sheets)),
                ("suspended", t("Suspended"), lambda d: d.frozen),
                *([("held", t("Held"), lambda d: d.id in kept)] if kept or asked.get("kind") == "held" else []),
                ("machines", t("Bridges and mirrors"), lambda d: d.id in others),
            ],
        )
        return listed, here, sheets, others

    def devices_page(
        request: Request, session: Session | None, status: int = 200, error: str | None = None
    ) -> Response:
        listed, here, sheets, others = devices_listed(request, request.query_params)
        done = _DONE.get(request.query_params.get("m", ""))
        return admin.page(
            request,
            "devices.html",
            session,
            status=status,
            active="devices",
            list=listed,
            every=rows_mark(d.id for d in listed.found),
            used=last_used,
            online=here,
            sheets=sheets,
            machines=others,
            held={d.id for d in admin.lantern.held_devices()},
            message=admin.tr(request)(done) if done else None,
            error=error,
        )

    def rows_mark(ids: Iterable[str]) -> str:
        """What tells one set of rows from another: "all of them" is only done to those the page counted."""
        return hashlib.sha256("\n".join(sorted(ids)).encode()).hexdigest()[:32]

    def ticked(fields: dict[str, str], found: Callable[[], Iterable[str]]) -> list[str] | None:
        """The rows a gesture is for: those ticked (`ids`), or every one the search finds (`all`); None when these are
        not those the page showed any more."""
        if not fields.get("all"):
            return [i.strip() for i in fields.get("ids", "").split(",") if i.strip()][:_BULK]
        every = list(found())
        return every if secrets.compare_digest(rows_mark(every).encode(), fields.get("mark", "").encode()) else None

    @router.post("/devices/group")
    async def devices_group(request: Request) -> Response:
        """Suspends, resumes or revokes the consoles ticked on the list, or all those it finds."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        gesture = fields.get("do", "")
        if gesture not in ("suspend", "resume", "revoke"):
            return Response("Choose suspend, resume or revoke.", 400, headers=_HEADERS)

        def act() -> Response:
            ids = ticked(fields, lambda: (d.id for d in devices_listed(request, fields)[0].found))
            if ids is None:
                return devices_page(request, session, 409, admin.tr(request)(_MOVED))
            if gesture == "revoke":
                done = people.revoke_devices(admin.lantern, admin.runtime, ids, actor=session.name)
            else:
                done = people.suspend_devices(
                    admin.lantern, admin.runtime, ids, gesture == "suspend", actor=session.name
                )
            said = "devices_revoked" if gesture == "revoke" else "devices_changed"
            return back_to_list(fields, "/admin/devices", said if done else "")

        return await asyncio.to_thread(act)  # not `apart`: a thousand of them must not hold every page back

    def kept_for(user: str, device_id: str | None = None) -> list[AppBackup]:
        """What the apps of an account, or of one device, keep: which app, when and how large, all there is to know."""
        store = admin.space.accounts.app_backups if admin.space is not None else None
        return store.of(user, device_id) if store is not None else []

    def told(
        user: str | None = None, *, device_id: str | None = None, console: str | None = None
    ) -> list[telemetry.Sheet]:
        """What the consoles say of themselves, for those whose user agreed that it is shown here."""
        records = admin.lantern.telemetry
        if records is None:
            return []
        found = telemetry.consoles(records, admin.runtime.projection, "view", user=user, console=console)
        return [s for s in found if device_id is None or any(e.device_id == device_id for e in s.entries)]

    def on_their_way(devices: Iterable[Device]) -> set[str]:
        """The titles whose game or update these devices are downloading at this moment."""
        from lantern_bridge.accounts import BridgeAccounts  # here: that module reads this package

        keys, accounts = {f"device:{d.id}" for d in devices}, admin.lantern.accounts
        out = set()
        for one in admin.runtime.traffic.snapshot()[0]:
            _, address, ident = one.path.rpartition("/files/")
            if one.key in keys and one.method == "GET" and address and isinstance(accounts, BridgeAccounts):
                behind = accounts.behind(admin.runtime, ident)
                if behind is not None and behind[1] in ("base", "update"):
                    out.add(behind[0])
        return out

    def sheet_view(request: Request, found: Device) -> dict[str, Any]:
        """What the page of a console shows of it: its last sheet, or the one of the console its address names (a
        device whose card went from a console to another has two), the weeks it was played and its history."""
        records, asked = admin.lantern.telemetry, request.query_params
        sheets = told(found.user, device_id=found.id) if records is not None else []
        if records is None or not sheets:
            return {"sheet": None, "weeks": [], "views": [], "devices": [found]}
        sheet = next((s for s in sheets if s.console == asked.get("console")), sheets[0])
        history = console_history.read(records, admin.runtime.projection, sheet.entries, use="view")
        whole = asked.get("history") == "all"
        held = {"games": sheet.games is not None, "homebrew": sheet.homebrew is not None, "history": history}
        views = [key for key, there in held.items() if there]
        wanted = "history" if whole else asked.get("view")
        ids = {e.device_id for e in sheet.entries}
        devices = [d for d in admin.lantern.accounts.devices() if d.id in ids] if admin.lantern.accounts else []
        games = sorted(sheet.games or (), key=lambda g: g.newer is None)  # what is behind comes first
        shown = {g.id for g in games}
        return {
            "sheet": dataclasses.replace(sheet, games=games) if sheet.games is not None else sheet,
            "others": [s for s in sheets if s is not sheet],
            "late": sum(g.newer is not None for g in games),
            "weeks": shore.weeks(sheet, datetime.now(UTC).date()),
            "views": views,
            "view": wanted if wanted in views else next(iter(views), None),
            "history": history,
            "whole": whole,
            "endless": console_history.endless(records, sheet.entries),
            "devices": devices,
            "moving": on_their_way(devices),
            "titles": admin.runtime.browser.catalog().titles,
            "icons": icons_of(shown),
        }

    def device_view(
        request: Request,
        session: Session,
        device_id: str,
        template: str = "device.html",
        *,
        status: int = 200,
        error: str | None = None,
        values: dict[str, Any] | None = None,
        typed: Mapping[str, str] | None = None,
    ) -> Response:
        """The page of a console, or the one its access is changed on (`device_access.html`)."""
        accounts = admin.lantern.accounts
        found = people.device(accounts, device_id)
        if accounts is None or found is None:
            return Response("No such device.", 404, headers=_HEADERS)
        owner = accounts.user(found.user)
        cap = found.rating_cap
        in_force = ratings.stricter(cap, owner.rating_cap if owner is not None else None)
        done = _DONE.get(request.query_params.get("m", ""))
        about: dict[str, Any] = {}
        if template == "device.html":
            about = sheet_view(request, found)
            lately = max((at for d in about["devices"] if (at := last_used(d)) is not None), default=None)
            here = any(admin.runtime.traffic.online(d.id) for d in about["devices"])
            about |= {
                "lately": lately,
                "drawn": shore.draw(about["weeks"], admin.lang(request), here=here),
                "words": telemetry.SECTION_NAMES,
                "asks": admin.lantern.telemetry is not None and admin.config.telemetry.enabled,
                "days": admin.config.telemetry.days,
                "writes": admin.runtime.messages is not None,
            }
        return admin.page(
            request,
            template,
            session,
            status=status,
            active="devices",
            device=found,
            account=owner,
            suspension=_suspension_form(found, typed),
            held=any(d.id == found.id for d in admin.lantern.held_devices(found.user)),
            used=last_used(found),
            seen=admin.runtime.traffic.clients.get(f"device:{device_id}"),
            app_backups=kept_for(found.user, device_id),
            app_names=app_names(admin.runtime.projection.library),
            part_names=PART_NAMES,
            parts_asked=admin.config.app_backups.parts,
            kind=machines([found]).get(found.id),
            in_force=in_force.age if in_force is not None else None,
            ranked=queue_page.rank_of(admin, "console", device_id),
            **about,
            values=values
            or {
                "scopes": found.scopes,
                "age": "" if cap is None or cap.age is None else str(cap.age),
                "hide_unrated": cap is not None and cap.unrated == "hide",
            },
            message=admin.tr(request)(done) if done else None,
            error=error,
        )

    @router.get("/devices/{device_id}")
    async def device_get(device_id: str, request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return await apart(partial(device_view, request, session, device_id))

    @router.get("/devices/{device_id}/access")
    async def device_access(device_id: str, request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return device_view(request, session, device_id, "device_access.html")

    def device_known(device_id: str) -> Any:
        return people.device(admin.lantern.accounts, device_id)

    @router.post("/devices/{device_id}/rename")
    async def device_rename(device_id: str, request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        found = device_known(device_id)
        if found is None:
            return Response("No such device.", 404, headers=_HEADERS)
        try:
            people.rename_device(
                admin.lantern.accounts,  # type: ignore[arg-type]
                admin.runtime,
                found,
                fields.get("name", ""),
                actor=session.name,
            )
        except actions.Refused as error:
            problem = admin.tr(request)(error.text)
            return device_view(request, session, device_id, "device_access.html", status=400, error=problem)
        return redirect(f"/devices/{device_id}?m=device_changed", request)

    @router.post("/devices/{device_id}/rights")
    async def device_rights(device_id: str, request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        found = device_known(device_id)
        if found is None:
            return Response("No such device.", 404, headers=_HEADERS)
        t = admin.tr(request)
        kept = tuple(s for s in found.scopes if fields.get(f"scope.{s}"))
        cap, problem = presets.cap_from("device", fields.get("age", ""), bool(fields.get("hide_unrated")))
        if problem is None:
            try:
                people.limit_device(
                    admin.lantern.accounts,  # type: ignore[arg-type]
                    admin.runtime,
                    found,
                    scopes=kept,
                    rating_cap=cap,
                    actor=session.name,
                )
            except actions.Refused as error:
                problem = error.text
        if problem is not None:
            typed = {
                "scopes": kept,
                "age": fields.get("age", ""),
                "hide_unrated": bool(fields.get("hide_unrated")),
            }
            return device_view(
                request, session, device_id, "device_access.html", status=400, error=t(problem), values=typed
            )
        return redirect(f"/devices/{device_id}?m=device_changed", request)

    @router.post("/devices/{device_id}/suspend")
    async def device_suspend(device_id: str, request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        found = device_known(device_id)
        if found is None:
            return Response("No such device.", 404, headers=_HEADERS)
        state = fields.get("state", "")
        if state not in ("suspended", "active"):
            return Response("Choose suspended or active.", 400, headers=_HEADERS)
        try:
            said = suspending.from_form(fields, admin.lang(request)) if state == "suspended" else None
        except actions.Refused as error:
            problem = admin.tr(request)(error.text)
            return device_view(
                request, session, device_id, "device_access.html", status=400, error=problem, typed=fields
            )
        people.suspend_devices(
            admin.lantern, admin.runtime, [device_id], state == "suspended", suspension=said, actor=session.name
        )
        if code := pair_code(fields.get("pair")):  # lifted from the page that approves it: back to it
            return redirect(f"/pair?code={quote(code, safe='')}", request)
        return redirect(f"/devices/{device_id}?m=device_changed", request)

    @router.post("/holds/{hold_id}/release")
    async def hold_release(hold_id: str, request: Request) -> Response:
        """Lifts the suspension of a console that signed out."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        found = people.release_hold(admin.lantern, admin.runtime, hold_id, actor=session.name)
        if code := pair_code(fields.get("pair")):
            return redirect(f"/pair?code={quote(code, safe='')}", request)
        if found is None:
            return redirect("/accounts", request)
        return redirect(f"/accounts/{quote(found.user, safe='')}?m=device_changed", request)

    @router.post("/devices/{device_id}/revoke")
    async def revoke(device_id: str, request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        people.revoke_devices(admin.lantern, admin.runtime, [device_id], actor=session.name)
        return redirect("/devices", request)

    @router.get("/logs")
    async def logs(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        level = request.query_params.get("level", "INFO").upper()
        level = level if level in LEVELS else "INFO"
        return admin.page(
            request,
            "logs.html",
            session,
            active="logs",
            level=level,
            sought=request.query_params.get("q", "")[:100],
            levels=LEVELS,
            lines=admin.ring.since(0, level, limit=200),
        )

    @router.get("/logs/stream")
    async def stream(request: Request) -> Response:
        _, _, refused = await authed(request)
        if refused is not None:
            return Response(status_code=401, headers=_HEADERS)
        level = request.query_params.get("level", "INFO").upper()
        wanted = request.headers.get("last-event-id") or request.query_params.get("after", "0") or "0"
        last = int(wanted) if wanted.isdigit() else 0  # a cursor that is no number starts from the beginning

        async def events() -> AsyncIterator[str]:
            nonlocal last
            beat = 0
            while not await request.is_disconnected():
                for line in admin.ring.since(last, level):
                    last = line.id
                    yield f"id: {line.id}\ndata: {json.dumps(line.to_json())}\n\n"
                    beat = 0
                beat += 1
                if beat >= 15:
                    yield ": keep-alive\n\n"
                    beat = 0
                await asyncio.sleep(1)

        return StreamingResponse(events(), media_type="text/event-stream", headers=_HEADERS)

    @router.get("/api/badges")
    async def api_badges(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return Response(status_code=401, headers=_HEADERS)
        found: dict[str, Any] = dict(admin.badges(session.role))
        if (work := maintenance_page.bar(admin.runtime.maintenance)) is not None:
            found["bar"] = work.mark  # the page asks for the bar again when it is not the one it has
        return Response(json.dumps(found), media_type="application/json", headers=_HEADERS)

    @router.get("/live")
    async def live(request: Request) -> Response:
        """Server-sent events for one block of a page: its fresh content, sent when it changes (not every pass)."""
        _, _, refused = await authed(request)
        if refused is not None:
            return Response(status_code=401, headers=_HEADERS)
        target = request.query_params.get("u", "")
        path = target.partition("?")[0]
        if (path not in _FOLLOWED and not _ONE.fullmatch(path)) or "\n" in target or "\r" in target:
            raise HTTPException(404)

        holder = admin.token(request) or ""
        if admin.streams.get(holder, 0) >= _STREAMS_PER_SESSION:
            return Response("Too many open streams for this session.", status_code=429, headers=_HEADERS)
        admin.streams[holder] = admin.streams.get(holder, 0) + 1

        async def events() -> AsyncIterator[str]:
            last: str | None = None
            sent = time.monotonic()
            try:
                while not await request.is_disconnected():
                    if admin.reloader is not None and admin.reloader.current is not request.app:
                        return  # the settings were applied: the browser reconnects to the new server
                    runtime = admin.runtime
                    with runtime.pulse.listen() as changed:  # opened first: a change while rendering is not lost
                        body = await _ask(request, target)
                        if (
                            body is None
                        ):  # the session ended or the page failed: the browser reconnects, is sent to sign in
                            return
                        if body != last:
                            last = body
                            yield f"data: {json.dumps(body)}\n\n"
                            sent = time.monotonic()
                        elif time.monotonic() - sent >= _BEAT:
                            yield ": keep-alive\n\n"
                            sent = time.monotonic()
                        # What changes by itself, the rates and the durations, is looked at every second while
                        # something is going on; otherwise the page waits for a change, or a few seconds.
                        moving = bool(runtime.traffic.active) or any(runtime.traffic.rates().values())
                        with contextlib.suppress(TimeoutError):
                            await asyncio.wait_for(changed.wait(), _BUSY if moving else _IDLE)
                    await asyncio.sleep(_SETTLE)  # a burst of changes is one look
            finally:
                left = admin.streams.get(holder, 1) - 1
                if left > 0:
                    admin.streams[holder] = left
                else:
                    admin.streams.pop(holder, None)

        return StreamingResponse(events(), media_type="text/event-stream", headers=_HEADERS)

    # -- settings --------------------------------------------------------------

    def frame(request: Request, session: Session | None, key: str = "") -> dict[str, Any]:
        """What every page of the settings shows around its own: the topics this role may open, and which one it is."""
        role = session.role if session else None
        hidden = settings.needless(admin.config, far=bool(admin.runtime.far))
        subjects = []
        for one in settings.SUBJECTS:
            topics = tuple(x for x in one.topics if may(role, "GET", x.href) and (x.key not in hidden or x.key == key))
            if topics:
                subjects.append(dataclasses.replace(one, topics=topics))
        return {
            "subjects": subjects,
            "subject": next((x for x in subjects if any(topic.key == key for topic in x.topics)), None),
            "topic": settings.TOPICS.get(key),
            "hidden": hidden,
            "active": f"config-{key}" if key else "config",
            "fields": settings.FIELDS,
        }

    def written() -> tuple[Config, str | None]:
        """The settings as the file has them; the running ones, and why, when it cannot be read."""
        try:
            return admin.file(), None
        except ConfigError as problem:
            return admin.config, str(problem)

    def said(problem: Exception, t: Any) -> str:
        """What to say of a refusal, translated when it is one of the bridge's own sentences."""
        if isinstance(problem, settings.Refused):
            return str(t(problem.text, **problem.values))
        if isinstance(problem, OSError):
            return f"{problem.strerror or problem}"
        text = str(problem)
        known = text in _FIXED or text in releases.FIXED or text in about.FIXED or text in homebrew_page.FIXED
        return str(t(text)) if known else text

    def last_change(t: Any) -> list[settings.Change]:
        """What taking the last change back would change; nothing when there is none."""
        if not admin.previous_path.exists():
            return []
        try:
            return settings.readable(changes(load(admin.previous_path), admin.file()), t)
        except (ConfigError, OSError):
            return []

    def settings_home(
        request: Request, session: Session | None, status: int = 200, error: str | None = None
    ) -> Response:
        """The first page of the settings: every topic and how it stands, or what a search finds."""
        t, tn = admin.tr(request), counter(admin.lang(request))
        file, broken = written()
        around = frame(request, session)
        asked = " ".join(request.query_params.get("q", "")[:100].split())
        done = _DONE.get(request.query_params.get("m", ""))
        return admin.page(
            request,
            "settings.html",
            session,
            status=500 if broken else status,
            **around,
            states=settings.states(
                file,
                roles=len(admin.store.roles.custom()),
                sessions=len(open_sessions()),
                failed=(admin.runtime.backups is not None and bool(admin.runtime.backups.error))
                or (admin.runtime.archiver.sender is not None and bool(admin.runtime.archiver.sender.error)),
                webhooks=len(admin.runtime.webhooks.store.destinations()) if admin.runtime.webhooks is not None else 0,
                stuck=any(hooks.troubled(admin.runtime)),
                connections=connections_page.standing(connections_page.rows(admin, t, tn), tn, t),
                t=t,
                n=tn,
            ),
            q=asked,
            found=settings.search(asked, [x for one in around["subjects"] for x in one.topics], t, around["hidden"]),
            restart=admin.restart_needed(),
            last=last_change(t),
            message=t(done) if done else None,
            error=error or broken,
        )

    @router.post("/config/telemetry/erase")
    async def telemetry_erase(request: Request) -> Response:
        """Everything the consoles sent, once telemetry is off: on, they would send it again."""
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        records = admin.lantern.telemetry
        if records is None or admin.config.telemetry.enabled:
            return redirect("/config/telemetry", request)
        count = telemetry.erase_all(records)
        log.info("the telemetry of the consoles was erased by %s (%d entries)", _log_safe(session.name), count)
        return redirect("/config/telemetry?m=telemetry_erased", request)

    def ranked_accounts() -> int | None:
        """How many accounts agreed to be counted in the rankings; None while nobody is asked."""
        records = admin.lantern.telemetry
        if records is None or rankings.USE not in records.settings.uses:
            return None
        return rankings.agreed(records)

    def usable(field: str, where: Callable[[], Path]) -> None:
        """Refuses a folder the bridge cannot write to, now rather than the day it needs it."""
        if why := actions.unwritable(where()):
            raise settings.Refused(field, "The bridge cannot write in this folder ({why}).", why=why)

    def topic_page(
        request: Request,
        session: Session | None,
        key: str,
        status: int = 200,
        *,
        problem: Exception | None = None,
        typed: dict[str, str] | None = None,
        **more: Any,
    ) -> Response:
        """One page of the settings. `problem`: what a form was refused for, said beside its field when it is about
        one; `typed`: what the form held, given back."""
        t = admin.tr(request)
        file, broken = written()
        done = _DONE.get(request.query_params.get("m", ""))
        error, wrong = more.pop("error", None), None
        if isinstance(problem, settings.Refused):
            wrong = (problem.field, said(problem, t))
            error = t("Nothing is saved yet: put right what is marked below.")
        elif problem is not None:
            error = said(problem, t)
        extra: dict[str, Any] = {}
        if key == "about":
            extra = presenting(request, file, typed)
        elif key in ("access", "messages"):
            extra = {"erases": settings}
        elif key == "two-factor":
            extra = {
                "second_said": settings.SECOND_SAID,
                "starts": file.two_factor.starts,
                "missing": sorted(
                    name
                    for name, _, _, _ in admin.store.people.holders()
                    if (one := find_account(name)) is not None
                    and not admin.store.people.second(one).on
                    and not admin.store.people.passkeys(one)
                ),
            }
        elif key == "telemetry":
            kept, records = admin.kept_histories(), admin.lantern.telemetry
            extra = {
                "usable": records is not None,
                # turned off, what was sent before is still there for its owners, and can be erased for all
                "left": records is not None and not file.telemetry.enabled and bool(records.entries()),
                "erases": settings,
                "history_spans": console_history.MONTHS,
                "histories_kept": (len(kept), sum(kept)),
            }
        elif key == "asks":
            sections, uses = settings.ask_rows(file, typed)
            accounts = admin.lantern.accounts
            store = admin.space.accounts.app_backups if admin.space is not None else None
            extra = {
                "apps_told": store.told() if store is not None else 0,
                "ask_sections": sections,
                "ask_uses": uses,
                "refused_now": [r.choice for r in (*sections, *uses) if settings.said_now(file, r.choice) == "refused"],
                "kept_consoles": admin.consoles_that_sent(),
                "ask_gone": [telemetry.SECTION_NAMES.get(c) or telemetry.USE_NAMES[c] for c in settings.ask_gone(file)],
                "asked_now": settings.asked(file),
                "paired": len(accounts.devices()) if accounts is not None else 0,
                "held": len(admin.lantern.held_devices()),
            }
        elif key == "rankings":
            extra = {"levels": settings.LEVELS, "ranked": ranked_accounts(), "activity_days": rankings.ACTIVITY_DAYS}
        elif key == "networks":
            network = admin.runtime.network
            extra = {
                "rows": network_page.naming(network, file.networks, typed, time.time()) if network is not None else [],
                "longest": NETWORK_NAME,
            }
        elif key == "limits":
            extra = network_page.limits(file, typed)
        elif key == "queue":
            extra = queue_page.given(admin, file.queue)
        elif key == "inbox":
            extra = arrival_settings(file, typed)
        elif key == "cache":
            cache = admin.runtime.cache
            extra = {
                "erases": settings,
                "kept": cache.standing() if cache is not None else None,
                "copies": admin.runtime.keeper.mirrored_here(),
            }
        elif key == "offline":
            mirrors = admin.runtime.mirrors
            extra = {
                "unusable": "offline" in admin.runtime.unusable,
                "mirrored": mirrors is not None and mirrors.any(),
            }
        elif key == "services":
            extra = services_of(file, typed, session)
        elif key == "atlas":
            extra = {
                "atlas_info": admin.runtime.atlas,
                "images_info": admin.runtime.atlas_images,
                "nlib_info": admin.runtime.nlib,
            }
        elif key == "mail":
            extra = mailing(request, file)
        elif key == "integrations":
            variable = file.mqtt.password_env if file.mqtt is not None else None
            extra = {
                "broker": admin.runtime.publisher,
                "unset": variable if variable and variable not in os.environ else None,
            }
        elif key == "api":
            extra = tokens_of(request, session)
        elif key == "backup":
            extra = copies_of(file)
        elif key == "feeds":
            extra = {"feeds_on": admin.config.feeds.enabled, **feeds.everyone(admin, request)}
        return admin.page(
            request,
            f"settings_{key.replace('-', '_')}.html",
            session,
            status=500 if broken else status,
            **frame(request, session, key),
            file=file,
            typed=typed,
            wrong=wrong,
            locked=session is None or not may(session.role, "POST", f"/admin/config/{key}"),
            restart=admin.restart_needed(),
            can_undo=done in (_DONE["saved"], _DONE["imported"]) and admin.previous_path.exists(),
            message=t(done) if done else None,
            error=error or broken,
            backups=admin.runtime.backups,
            updates=admin.runtime.updates,
            **extra,
            **more,
        )

    def services_of(file: Config, typed: Mapping[str, str] | None, session: Session | None) -> dict[str, Any]:
        """What the page Services shows of each: what is chosen, and how many consoles use it."""
        accounts = admin.lantern.accounts
        kept = admin.space.accounts.app_backups if admin.space is not None else None
        backed = (
            {(line.user, entry.device_id) for line in kept.held() for entry in kept.of(line.user)}
            if kept is not None
            else set()
        )
        store = admin.runtime.own_saves
        saved: set[str] = set()
        if store is not None and accounts is not None:
            saved = {device for user in accounts.users() for device in store.devices(user.name).values()}
        said = {
            name: (typed or {}).get(f"service_{name}", chosen) for name, chosen in settings.services_said(file).items()
        }
        kept_histories = admin.kept_histories()
        asked = admin.runtime.asks
        shared = session is not None and admin.lantern.groups is not None and registry.on(file, "play_time")
        return {
            "said": said,
            # Who does not have the right to share play time, offered once the service is on
            "without": without("groups", session) if shared and session is not None else [],
            "cards": settings.service_cards(
                file,
                # with no library nothing is listed as far: the games still kept can be let go all the same
                far=bool(admin.runtime.far) or not admin.runtime.games_on,
                histories=len(kept_histories),
                copies=(copies := admin.runtime.keeper.mirrored_here()),
                kept=len(admin.runtime.cache.kept()) - copies if admin.runtime.cache is not None else 0,
            ),
            "open_requests": sum(r.status == "open" for r in asked.requests()) if asked is not None else 0,
            "erases": settings,
            "counts": {
                "app_backups": len(backed),
                "saves": len(saved),
                "telemetry": admin.consoles_that_sent(),
                "messages": sum("messages" in device.scopes for device in admin.consoles()),
                "play_time": shared_time.consoles(admin.lantern.groups),
            },
        }

    def arrival_settings(file: Config, typed: Mapping[str, str] | None) -> dict[str, Any]:
        """What the page of the arrival folder needs: the folders it may file in, and what each naming gives."""
        sample = build_identity("0100ABCD00010000", 0, "Frost Garden", "nsp")
        template = (typed or {}).get("inbox_template") or (file.inbox.template if file.inbox else INBOX_TEMPLATE)
        shown = template
        for name, value in (
            ("name", sample.name),
            ("title_id", sample.title_id),
            ("app_id", sample.app_id),
            ("version", "0"),
            ("type", "base"),
            ("console", "switch"),
            ("ext", "nsp"),
        ):
            shown = shown.replace("{" + name + "}", value)
        return {
            "folders": [s for s in file.sources if isinstance(s, FolderSource) and s.writable],
            "naming": template,
            "example": shown,
            "namings": [(label, value) for label, value in settings.NAMINGS],
        }

    def copies_of(file: Config) -> dict[str, Any]:
        """What the page of the backup says of the complete copies, and of the one this bridge comes from."""
        held = admin.runtime.archiver
        record = held.record
        restored = record.get("restored") or {}
        try:
            place = held.directory if held.directory.exists() else admin.config_path.parent
            same = place.stat().st_dev == admin.runtime.state_dir.stat().st_dev
        except OSError:
            same = False
        return {
            "copied": record.get("copy") or {},
            "checked": record.get("checked") or {},
            "opened": record.get("opened") or {},
            "restored": restored if restored.get("access") is None and restored.get("seen") is False else {},
            "running": held.running,
            "failed": held.error,
            "same_disk": same,
            "apps_size": complete.size_of(admin.runtime.state_dir) if file.backup.key is not None else 0,
            **away_of(file),
        }

    def away_of(file: Config) -> dict[str, Any]:
        """What the page says of the copies sent off this machine."""
        plan, state = file.backup.offsite, offsite.State(admin.runtime.state_dir)
        sender = admin.runtime.archiver.sender
        return {
            "away": plan,
            "away_kinds": offsite_page.KIND_NAMES,
            "away_secret": bool(plan and (plan.secret_env or state.secret(plan, "secret"))),
            "away_private": bool(plan and state.secret(plan, "private_key")),
            "away_sent": sender.sent if sender is not None else {},
            "away_failed": offsite_page.reason(sender.error) if sender is not None and sender.error else None,
            "away_running": sender is not None and sender.running,
        }

    def mailing(request: Request, file: Config) -> dict[str, Any]:
        """What the page of the e-mail shows around its form: whether a key is kept, and what became of the messages."""
        mail, page = admin.runtime.mail, file.about.account_url or ""
        guess = page.removesuffix("/account") if page.endswith("/account") else ""
        here = admin.address(request) if admin.secure(request) else ""
        shown: dict[str, Any] = {"site": file.mail.site or guess or here}
        if mail is None:
            return shown
        try:
            letters = mail.store.recent(20)
            shown |= {"kept": mail.has_secret(file.mail), "letters": letters, "counts": mail.store.counts()}
            held = mail.on and mail.share_used
            shown["held"] = mail.store.chosen_waiting() + mail.mailings.waiting() if held else 0
            shown |= {"listens": mail.listens, "stopped": len(mail.store.stopped()), **mail.door.standing()}
        except sqlite3.Error:
            shown["unusable"] = True
        return shown | {
            "mailing": mail.on,
            "events_path": mail_returns.PATH,
            "events": mail_returns.EVENTS,
            "unusable": not mail.store.usable or shown.get("unusable", False),
            "trouble": mail_ways.WHY.get(mail.trouble, ""),
            "why": mail_ways.WHY,
            "kind_label": mail_texts.label,
        }

    def api_address(request: Request) -> str:
        """Where a script calls the API: as the reader reaches these pages."""
        return (admin.address(request) or str(request.base_url).rstrip("/")) + API_BASE

    def tokens_of(request: Request, session: Session | None) -> dict[str, Any]:
        """The tokens of the API, for its page: each with what it may do now. None when their file cannot be read."""
        store, accounts = admin.tokens, admin.lantern.accounts
        t, on = admin.tr(request), admin.config.api.enabled
        around: dict[str, Any] = {
            "words": tokens,
            "erases": settings,
            "api_on": on,
            "address": api_address(request) if on else "",
        }
        try:
            held = store.everyone() if store is not None else []
        except (TokensOff, sqlite3.Error):
            return {**around, "list": None}
        shown = tokens.listed(held, request.query_params, "/admin/config/api", t)
        users = {x.account: accounts.user(x.account) for x in shown.rows if x.member} if accounts is not None else {}
        now = {x.id: tokens.standing(x, users.get(x.account), admin.config.api.member_rights) for x in shown.rows}
        return {**around, "list": shown, "now": now}

    def limit_choices() -> dict[str, list[str]]:
        """What a token of the bridge can be limited to, today."""
        accounts = admin.lantern.accounts
        return {
            "source_names": [source.id for source in admin.config.sources],
            "account_names": sorted((u.name for u in accounts.users()), key=str.casefold) if accounts else [],
        }

    def chosen_accounts(names: tuple[str, ...]) -> list[User]:
        accounts = admin.lantern.accounts
        found = [user for name in names if accounts is not None and (user := accounts.user(name)) is not None]
        if len(found) != len(names):  # deleted since the form was shown: fewer names must not mean every account
            raise TokenError("No such account.", "accounts")
        return found

    def token_page(
        request: Request, session: Session, status: int = 200, *, error: TokenError | None = None, **more: Any
    ) -> Response:
        """Making a token: the form, what is asked before a right that can do harm, then the token itself, once."""
        t = admin.tr(request)
        return admin.page(
            request,
            "settings_api_new.html",
            session,
            status=status,
            **frame(request, session, "api"),
            back=("/admin/config/api", t("API")),
            words=tokens,
            days=LIFETIMES,
            address=api_address(request),
            **limit_choices(),
            wrong=error.field or "name" if error is not None else "",
            said=t(error.text, **error.values) if error is not None else "",
            **{"wanted": tokens.Draft(), **more},
        )

    @router.get("/config/api/new")
    async def token_new(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        if not admin.config.api.enabled:
            return redirect("/config/api", request)
        return token_page(request, session)

    @router.post("/config/api/new")
    async def token_create(request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        if not admin.config.api.enabled or admin.tokens is None:
            return redirect("/config/api", request)
        draft = tokens.read(fields)
        if any(not holds(session.role, TOKEN_RIGHTS[right]) for right in draft.rights):
            text = admin.tr(request)("A token cannot do more than you can.")
            return token_page(request, session, 403, wanted=draft, beyond=text)
        if "back" in fields:
            return token_page(request, session, wanted=draft)
        try:
            admin.tokens.check(draft.name, draft.rights, days=draft.days, networks=draft.networks)
            if set(draft.sources) - {source.id for source in admin.config.sources}:
                raise TokenError("No such source.", "sources")
            accounts = chosen_accounts(draft.accounts)
            if draft.risks and fields.get("sure") != draft.seal:
                return token_page(request, session, wanted=draft, asks=draft.risks)
            secret, made = admin.tokens.create(
                draft.name,
                draft.rights,
                made_by=session.name,
                days=draft.days,
                networks=draft.networks,
                sources=draft.sources,
                accounts=accounts,
            )
        except TokenError as error:
            return token_page(request, session, 400, error=error, wanted=draft)
        except (TokensOff, sqlite3.Error):
            return redirect("/config/api", request)  # which says that the file cannot be used
        log.info("a token of the API was made from the pages")
        admin.runtime.history.event("token_created", made.name, actor=session.name)
        return token_page(request, session, made=made, secret=secret)

    def card_page(
        request: Request,
        session: Session,
        ident: str,
        status: int = 200,
        *,
        error: TokenError | None = None,
        typed: tokens.Draft | None = None,
    ) -> Response:
        """One token: what it may do, from where, what the journal says of it, and the ways to narrow or end it."""
        t = admin.tr(request)
        try:
            token = admin.tokens.get(ident) if admin.tokens is not None else None
        except (TokensOff, sqlite3.Error):
            return redirect("/config/api", request)
        if token is None:
            return redirect("/config/api", request)
        accounts = admin.lantern.accounts
        user = accounts.user(token.account) if token.member and accounts is not None else None
        reads = may(session.role, "GET", "/admin/activity/export")
        history = admin.runtime.history
        return admin.page(
            request,
            "settings_api_token.html",
            session,
            status=status,
            **frame(request, session, "api"),
            back=("/admin/config/api", t("API")),
            words=tokens,
            token=token,
            now=tokens.standing(token, user, admin.config.api.member_rights),
            reads=reads,
            lines=tokens.about(token, history.events(MAX_EVENTS))[:10] if reads else [],
            labels={kind: t(label) for kind, label in words.EVENTS.items()},
            kept=typed.rights if typed else token.rights,
            listed=typed.networks if typed else " ".join(token.networks),
            ticked_sources=typed.sources if typed else token.sources,
            ticked_accounts=typed.accounts if typed else token.account_names,
            **limit_choices(),
            wrong=error.field if error is not None else "",
            said=t(error.text, **error.values) if error is not None else "",
        )

    @router.get("/config/api/token/{ident}")
    async def token_card(request: Request, ident: str) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return card_page(request, session, ident)

    @router.post("/config/api/limit")
    async def token_limit(request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        ident = fields.get("id", "")
        typed = dataclasses.replace(tokens.read(fields, own=True), networks=" ".join(fields.get("from", "").split()))
        try:
            held = admin.tokens.get(ident) if admin.tokens is not None else None
            changed = None
            if admin.tokens is not None and held is not None:
                # an account deleted since stays in the limit as it was: it opens nothing, and is not ticked away
                known = set(held.account_names)
                there = chosen_accounts(tuple(n for n in typed.accounts if n not in known))
                if set(typed.sources) - {*held.sources, *(source.id for source in admin.config.sources)}:
                    raise TokenError("No such source.", "sources")
                changed = admin.tokens.narrow(
                    ident,
                    rights=typed.rights,
                    networks=typed.networks,
                    sources=typed.sources,
                    accounts=[*there, *(n for n in typed.accounts if n in known)],
                )
        except TokenError as error:
            return card_page(request, session, ident, 400, error=error, typed=typed)
        except (TokensOff, sqlite3.Error):
            return redirect("/config/api", request)
        if changed is None:
            return redirect("/config/api", request)
        old, new = changed
        if (old.rights, old.networks, old.sources, old.accounts) != (
            new.rights,
            new.networks,
            new.sources,
            new.accounts,
        ):
            log.info("a token of the API was narrowed from the pages")
            admin.runtime.history.event("token_narrowed", new.name, new.account, actor=session.name)
        return redirect(f"/config/api/token/{new.id}?m=token_narrowed", request)

    @router.post("/config/api/revoke")
    async def token_revoke(request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        try:
            gone = admin.tokens.revoke(fields.get("id", "")) if admin.tokens is not None else None
        except (TokensOff, sqlite3.Error):
            return redirect("/config/api", request)
        if gone is not None:
            log.info("a token of the API was revoked from the pages")
            admin.runtime.history.event("token_revoked", gone.name, gone.account, actor=session.name)
        return redirect("/config/api?m=token_revoked", request)

    def presenting(request: Request, file: Config, typed: dict[str, str] | None) -> dict[str, Any]:
        """What the page of the presentation shows: the logos, and a suggestion as long as nothing is published."""
        t = admin.tr(request)
        shown = admin.lantern.about.icon_name() if admin.lantern.about is not None else None
        logo_error = None
        if file.about.icon is not None:
            try:
                about.read_icon(admin.config_path, file.about.icon)
            except ConfigError as problem:
                logo_error = t(str(problem))
        unpublished = file.about == About()
        present = file.about
        if unpublished:
            page = f"https://{request.headers.get('host', '')}/account" if admin.secure(request) else ""
            present = about.suggested(file.name, page if file.account_pages.enabled else "", t)
        chosen = next(iter(about.LOGOS)) if unpublished else about.picked(file.about.icon)
        if chosen is None:
            chosen = "keep" if file.about.icon is not None else "none"
        if typed and (typed.get("icon") in about.LOGOS or typed.get("icon") == "none"):
            chosen = typed["icon"]
        return {
            "logo": f"{admin.lantern.base}/v1/server/icon/{shown}" if shown else None,
            "logo_error": logo_error,
            "logos": about.LOGOS,
            "chosen": chosen,
            "present": present,
            "unpublished": unpublished,
            "own_logo": file.about.icon is not None and about.picked(file.about.icon) is None,
        }

    def storage_standing(source: Source) -> dict[str, Any] | None:
        """What the card of a storage says: whether its files may be read, how much waits, and what to agree to."""
        if not isinstance(source, StorageSource):
            return None
        count, total = admin.runtime.waiting_files(source.id)
        shop = admin.runtime.shops.get(source.id)
        trouble = shop.trouble if isinstance(shop, Storage) else None
        agree = AGREEMENTS.get(trouble.why) if trouble is not None else None
        seen = " ".join(trouble.seen) if trouble is not None and agree else ""
        return {"read": source.read, "files": count, "bytes": total, "agree": agree if seen else None, "seen": seen}

    def sources_view(
        request: Request,
        session: Session | None,
        status: int = 200,
        *,
        tested: dict[str, Any] | None = None,
        error: str | None = None,
        draft: dict[str, str] | None = None,
    ) -> Response:
        if draft and draft.get("back") == "start":  # the form of the setup guide: what is wrong is said there
            return start_view(request, session, status, tested=tested, error=error, draft=draft)
        if draft and draft.get("back") == "bridges":  # likewise, on the page that links a bridge
            return linking(request, session, status, error=error, typed=draft)
        t = admin.tr(request)
        blocks = {"certificates": "_certificates.html", "state": "_sources.html"}
        file, broken = written()
        sources = [
            {
                "id": x.id,
                "kind": kind_of(x),
                "location": x.location,
                "writable": getattr(x, "writable", None),
                "slow": getattr(x, "slow", None),
                "user": getattr(x, "user", None),
                "password_env": getattr(x, "password_env", None),
                "password_set": bool(getattr(x, "password_env", None)) and getattr(x, "password_env", "") in os.environ,
                "token_env": getattr(x, "token_env", None),
                "sheets_only": not getattr(x, "files", True),
                "token_set": bool(getattr(x, "token_env", None) and os.environ.get(getattr(x, "token_env", ""))),
                "server": admin.runtime.shops.get(x.id),
                "left_out": len(admin.runtime.stats.left_out.get(x.id, ())),
                "hauth_env": getattr(x, "hauth_env", None),
                "hauth_set": bool(getattr(x, "hauth_env", None)) and getattr(x, "hauth_env", "") in os.environ,
                "certificate": admin.standing(x),
                "storage": storage_standing(x),
                "link": neighbour.standing(admin.runtime, x),
                "serving": mirrors.serving(admin.runtime, x),
                "muted": x.id in admin.runtime.muted,  # a bridge that is not read while the links are off
            }
            for x in file.sources
        ]
        done = _DONE.get(request.query_params.get("m", ""))
        return admin.page(
            request,
            blocks.get(request.query_params.get("fragment", "")) or "sources.html",
            session,
            status=500 if broken else status,
            active="sources",
            file=file,
            sources=sources,
            address=mirrors.suggested(admin.address(request)),
            state=admin.state(),
            restart=admin.restart_needed(),
            message=t(done) if done else None,
            error=error or broken,
            tested=tested,
            prefill=draft or {},
            can_undo=admin.previous_path.exists(),
        )

    async def change(
        request: Request, edit: Any, done: str, topic: str | None = None, *, back: str = "sources", check: Any = None
    ) -> Response:
        """Applies `edit(config, fields)` to the settings file and answers with the page the form is on (or with what
        is wrong, there too): a `topic` of the settings, or one of the pages a form names in `back`. `check`: what to
        say, in the reader's language, of a source that cannot be read; nothing is then written."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        if check is not None and (wrong := await check(fields, admin.tr(request))) is not None:
            typed = {k: v for k, v in fields.items() if k != "csrf"}
            return await asyncio.to_thread(sources_view, request, session, 400, error=wrong, draft=typed)
        try:
            await admin.change(lambda config: edit(config, fields), session, done)
        except (ConfigError, OSError) as error:
            status, typed = 500 if isinstance(error, OSError) else 400, {k: v for k, v in fields.items() if k != "csrf"}
            if topic is not None:
                return topic_page(request, session, topic, status, problem=error, typed=typed)
            told = said(error, admin.tr(request))
            if fields.get("back") == "homebrew":
                return homebrew_view(request, session, status, error=told)
            return sources_view(request, session, status, error=told, draft=typed)
        if topic is not None:
            return redirect(f"/config/{topic}?m={done}", request)
        named = fields.get("back")
        return redirect(f"/{named if named in ('start', 'sources', 'homebrew') else back}?m={done}", request)

    _FIXED = {
        "No such source.",
        "Only an AeroFoil source has logins.",
        "This changed since the page was shown: look again.",
        "Choose a number of devices from 1 to 20.",
        "There is nothing to undo.",
        "The last change is one that only the owner may take back.",
        "That repository is already there.",
        "Choose a kind from the list.",
        "That repository is not there.",
        NOT_A_MIRROR,
        *neighbour.FIXED,
    }
    _CERTIFICATE = ("once", "pin", "refuse", "forget")

    @router.post("/config/sources/{sid}/read")
    async def config_read(sid: str, request: Request) -> Response:
        """Lets the bridge read the files of a storage, or stops it."""

        def edit(config: Config, f: dict[str, str]) -> str | None:
            at = find(config, sid)
            source = config.sources[at] if at is not None else None
            if at is None or not isinstance(source, StorageSource):
                return "No such source."
            config.sources[at] = dataclasses.replace(source, read=f.get("read") == "1")
            log.info("source %s: its files are %s", sid, "to be read" if f.get("read") == "1" else "no longer read")
            return None

        return await change(request, edit, "saved")

    @router.post("/config/sources/{sid}/agree")
    async def config_agree(sid: str, request: Request) -> Response:
        """Allows an address of the house, or trusts the key of an SFTP server, that the page showed."""

        def edit(config: Config, f: dict[str, str]) -> str | None:
            at = find(config, sid)
            source = config.sources[at] if at is not None else None
            if at is None or not isinstance(source, StorageSource):
                return "No such source."
            now = storage_standing(source)
            # What is agreed to is what the page showed: something else may have come since.
            if now is None or now["agree"] != f.get("what") or now["seen"] != f.get("seen"):
                return "This changed since the page was shown: look again."
            if now["agree"] == "host_key" and isinstance(source, SftpSource):
                config.sources[at] = dataclasses.replace(source, host_key=now["seen"])
            else:
                allowed = dict.fromkeys((*source.agreed, *now["seen"].split()))
                config.sources[at] = dataclasses.replace(source, agreed=tuple(allowed))
            log.info("source %s: %s agreed to on the Sources page", sid, now["agree"])
            return None

        answer = await change(request, edit, "saved")
        if answer.status_code < 400:
            current().read_now(sid)
        return answer

    @router.post("/config/sources/{sid}/certificate")
    async def config_certificate(sid: str, request: Request) -> Response:
        """What to do of a shop's certificate that the usual check does not accept (sources/certificates.py)."""
        session, fields, refused = await authed(request)
        if refused is not None:
            return refused
        t = admin.tr(request)
        action = fields.get("action", "")
        try:
            config = admin.file()
            at = find(config, sid)
            source = config.sources[at] if at is not None else None
            if at is None or not isinstance(source, ShopSource) or action not in _CERTIFICATE:
                return sources_view(request, session, 404, error=t("No such source."))
            guard, shown = admin.runtime.certificates, admin.standing(source)
            # The key named is the one the page showed: another may have come since, which nobody compared.
            if action != "forget" and (shown is None or fields.get("spki") != shown.spki):
                gone = "The certificate changed since this page was shown: compare its fingerprint again."
                return sources_view(request, session, 409, error=t(gone))
            spki = shown.spki if shown is not None else ""
            pin, refuse = source.pin_spki, source.refuse_spki
            if action == "pin":
                pin, refuse = spki, None
            elif action == "refuse":
                pin, refuse = None if pin == spki else pin, spki
            elif action == "forget":
                pin = refuse = None
            elif refuse == spki:
                refuse = None
            changed = (pin, refuse) != (source.pin_spki, source.refuse_spki)
            if changed:
                config.sources[at] = dataclasses.replace(source, pin_spki=pin, refuse_spki=refuse)
                admin.write(config)
        except ConfigError as error:
            return sources_view(request, session, 400, error=str(error))
        except OSError as error:
            return sources_view(request, session, 500, error=f"{error.strerror or error}")
        said = {"once": "trusted for now", "pin": "pinned", "refuse": "refused", "forget": "forgotten"}[action]
        key = f" (key {short(spki)})" if spki else ""
        log.info("source %s: certificate %s from the pages%s", source.id, said, key)
        admin.audit(session, [f"{source.id}{key}"], f"certificate {said}")
        if changed:
            await admin.apply()
        if not (action == "refuse" and shown is not None and shown.blocked):  # else the page goes on showing it
            guard.forget(source.server, cut=action in ("refuse", "forget"))
        if action == "once":
            guard.trust(source.server, spki)
        current().read_now(source.id)
        return redirect(f"/sources?m=certificate_{action}", request)

    def start_view(
        request: Request,
        session: Session | None,
        status: int = 200,
        *,
        tested: dict[str, Any] | None = None,
        error: str | None = None,
        draft: dict[str, str] | None = None,
        checked: dict[str, str] | None = None,
    ) -> Response:
        """The setup guide: one step open at a time, the others in a line. It follows the bridge by itself."""
        t, runtime = admin.tr(request), admin.runtime
        done = _DONE.get(request.query_params.get("m", ""))
        desk, accounts = admin.lantern.desk, admin.lantern.accounts
        file, broken = written()
        state = admin.state()
        stats = runtime.stats
        address = admin.address(request)
        archiver = runtime.archiver
        last_copy = archiver.last() if file.backup.enabled else None
        paired = len(admin.consoles())
        # only a bridge that has nothing yet is asked what it is for; one in service keeps what it does
        fresh = not paired and not admin.config.public
        asking = fresh and not file.sources and not file.chosen
        reopened = fresh and bool(request.query_params.get("choose"))
        found = attention.guide(
            state,
            paired=paired,
            saved=bool(file.sources),
            held=admin.restart_needed(),
            public=admin.config.public,
            ignored=sum(map(len, stats.ignored.values())) + sum(map(len, stats.left_out.values())),
            # a console that asks to connect came over https, whatever address this page was opened at
            # where the owner lets consoles come without HTTPS, the address of this page will do
            https=address.startswith("https://")
            or (file.plain_http and bool(address))
            or bool(desk is not None and desk.waiting()),
            backed=last_copy is not None,
            chosen=not (asking or reopened),
            games=registry.on(file, "games"),
        )
        # A source that gives nothing can be told again: the first step opens on it, and the answer takes its place.
        if found.step == attention.READ and file.sources and (draft or request.query_params.get("change")):
            found = dataclasses.replace(found, step=attention.SOURCE)
            draft = draft or told_again(file.sources[-1])
        fragment = bool(request.query_params.get("fragment"))
        secure = admin.secure(request)
        # A proxy says it ended the TLS and the bridge does not believe it: the settings are one line short.
        said_https = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https"
        return admin.page(
            request,
            "_start.html" if fragment else "start.html",
            session,
            status=500 if broken else status,
            active="overview",
            guide=found,
            said=attention.READING[found.reading],
            arrival=found.games and found.step not in (attention.CHOOSE, attention.SOURCE) and file.inbox is None,
            purposes=purposes.PURPOSES,
            picked=purposes.chosen(file),
            fresh=fresh,
            state=state,
            saved=[x.id for x in file.sources],
            offered=admin.folders() if found.step == attention.SOURCE else [],
            container=folders.in_container(),
            uid=os.getuid() if hasattr(os, "getuid") else None,
            waiting=(
                waiting := pairing_state.listed(desk) if found.step in (0, attention.CONSOLE, attention.BACKUP) else []
            ),
            **suspension_notes(waiting),
            users=[u.name for u in accounts.users() if u.scopes] if accounts is not None else [],
            address=address,
            secure=secure,
            proxy=admin.peer(request) if said_https and not secure else None,
            checked=checked,
            backup_on=file.backup.enabled,
            backup_last=last_copy,
            backup_error=archiver.error,
            code=qr.draw(f"{address}/") if address.startswith("https://") or (file.plain_http and address) else None,
            plain=file.plain_http,
            help=https_help(request),
            message=t(done) if done else None,
            error=broken,
            wrong=error,
            tested=tested,
            prefill=draft or {},
            moved=bool(
                done or tested or error or draft or checked
            ),  # the page answers a gesture: the reader is taken to the step
        )

    @router.get("/start")
    async def start(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None:
            unsigned = refused.status_code == 303 and admin.store.configured  # a role too low gets its own page
            return redirect("/login?to=start", request) if unsigned else refused
        return await asyncio.to_thread(start_view, request, session)

    @router.post("/start/services")
    async def start_services(request: Request) -> Response:
        """What the bridge is for, as the first step of the guide asks it: only of one that has no console yet."""
        session, fields, refused = await authed(request)
        if refused is not None:
            return refused
        if admin.consoles() or admin.config.public:
            return redirect("/config/services", request)  # in service: each switch says there what it stops
        picked = {one.key for one in purposes.PURPOSES if f"on_{one.key}" in fields}

        def edit(config: Config) -> str | None:
            if not picked:
                return str(admin.tr(request)("Tick at least one."))
            purposes.apply(config, picked)
            return None

        try:
            await admin.change(edit, session, "services chosen")
        except (settings.Refused, ConfigError, OSError) as error:
            wrong = said(error, admin.tr(request))
            return await asyncio.to_thread(start_view, request, session, 400, error=wrong)
        return redirect("/start", request)

    @router.post("/start/address")
    async def start_address(request: Request) -> Response:
        """Tries an https address the operator has: whether it leads to this bridge. Nothing is kept."""
        session, fields, refused = await authed(request)
        if refused is not None:
            return refused
        address = secure_address.origin(fields.get("address", "")[:300])
        result = await asyncio.to_thread(secure_address.look, address, admin.config.uid)
        checked = {"result": result, "address": address, "typed": fields.get("address", "")[:300]}
        return await asyncio.to_thread(start_view, request, session, checked=checked)

    @router.post("/start/backup")
    async def start_backup(request: Request) -> Response:
        """Turns the daily backup on and makes the first one now."""
        session, _, refused = await authed(request)
        if refused is not None:
            return refused

        def edit(config: Config) -> str | None:
            config.backup.enabled = True
            return None

        try:
            usable("directory", lambda: backup.folder(admin.file().backup, admin.config_path))
            await admin.change(edit, session, "scheduled backup")
        except (settings.Refused, ConfigError, OSError) as error:
            wrong = said(error, admin.tr(request))
            return await asyncio.to_thread(start_view, request, session, 400, error=wrong)
        # the runtime made from the new settings: the one of these pages may still have the backup off
        runtime = admin.reloader.state.runtime if admin.reloader is not None else admin.runtime
        runtime.archiver.start(session.name if session is not None else "")
        return redirect("/start?m=copy_now", request)

    @router.get("/config")
    async def config_page(request: Request) -> Response:
        session, _, refused = await authed(request)
        return refused if refused is not None else settings_home(request, session)

    @router.get("/sources")
    async def sources_page(request: Request) -> Response:
        session, _, refused = await authed(request)
        return refused if refused is not None else sources_view(request, session)

    def settings_routes(key: str) -> None:
        """The page of a topic, and the form that saves it."""

        @router.get(f"/config/{key}", name=f"settings {key}")
        async def topic_get(request: Request) -> Response:
            session, _, refused = await authed(request)
            if refused is None and key == "networks":  # it reads three months of measurements
                return await run_in_threadpool(topic_page, request, session, key)
            if refused is None and key == "atlas" and request.query_params.get("fragment"):
                return admin.page(
                    request,
                    "_atlas_state.html",
                    session,
                    atlas_info=admin.runtime.atlas,
                    images_info=admin.runtime.atlas_images,
                )
            return refused if refused is not None else topic_page(request, session, key)

        if key not in settings.EDITS or key == "backup":  # its form is /config/backup/schedule
            return

        @router.post(f"/config/{key}", name=f"save {key}")
        async def topic_post(request: Request) -> Response:
            def edit(config: Config, f: dict[str, str]) -> None:
                was = config.admin_lan_only
                if key == "asks" and "erase_refused" not in f:
                    records = admin.lantern.telemetry
                    if settings.newly_refused(config, f) and records is not None and records.entries():
                        raise settings.Refused(
                            "telemetry_erase",
                            "Refusing erases what the consoles already sent of it: tick the box to confirm, or leave "
                            "the line as it was.",
                        )
                if key == "asks" and f.get("ask_app_backups") == "refused" and "erase_app_parts" not in f:
                    kept = admin.space.accounts.app_backups if admin.space is not None else None
                    if config.app_backups.parts != "refused" and kept is not None and kept.told():
                        raise settings.Refused(
                            "app_backup_parts_erase",
                            "Refusing erases what the app backups already said they hold: tick the box to confirm, or "
                            "leave the line as it was.",
                        )
                settings.EDITS[key](config, f)
                if key == "about":
                    logo(config, f)
                turned_on = config.cache.enabled and (key == "cache" or (key == "services" and "on_cache" in f))
                if turned_on and (chosen := config.cache.directory) is not None:
                    usable("cache_directory", lambda: Path(chosen))
                if key == "mail":
                    mail_secret(config, f)
                if config.admin_lan_only and not was and not admin.reachable(request):
                    raise settings.Refused(
                        "admin_lan_only", "You are not on the local network: this would close these pages to you."
                    )

            return await change(request, edit, "saved", key)

    def logo(config: Config, f: dict[str, str]) -> None:
        """The logo of the presentation. `icon` is `keep`, `none`, one of the bridge's logos, or `new`: the image that
        comes as base64 in `icon_data`. The last thing read: a text that is refused leaves no file behind."""
        choice, data = f.get("icon", "keep"), None
        try:
            if choice == "new":
                data = about.decode_icon(f.get("icon_data", ""))
            elif choice not in ("keep", "none"):
                data = about.logo(choice)
            if data is not None:
                config.about.icon = about.keep_icon(admin.config_path, data)
            elif choice == "none":
                config.about.icon = None
        except ConfigError as error:
            raise settings.Refused("icon", str(error)) from error

    def mail_secret(config: Config, f: dict[str, str]) -> None:
        """Keeps the key or the password that was typed, sealed and never in the settings; without one, the one that is
        kept serves on. The last thing read, as the logo."""
        plan, mail = config.mail, admin.runtime.mail
        name = "mail_key" if plan.way == "resend" else "mail_password"
        typed, signing = f.pop(name, "").strip(), f.pop("mail_events", "").strip()
        f.pop("mail_key", None), f.pop("mail_password", None)  # a form that is refused never gives one back
        if mail is None or not (plan.way == "resend" or plan.user):
            return
        if len(typed) > 512 or not ((typed.isascii() and typed.isprintable()) or plan.way == "smtp"):
            raise settings.Refused(name, "This is not a key.")
        if signing and plan.way == "resend" and mail_returns.signing_key(signing) is None:
            raise settings.Refused("mail_events", "This is not a signing secret: it starts with whsec_.")
        try:
            if typed:
                mail.keep_secret(plan, typed)
            elif plan.enabled and not mail.has_secret(plan):
                raise settings.Refused(name, "Write it here: the bridge has none for this service yet.")
            if signing and plan.way == "resend":
                mail.keep_signing(signing)
        except MAIL_FAILS as error:
            log.error("the key of the e-mail could not be kept: %s", type(error).__name__)
            raise settings.Refused(name, "The bridge could not keep it: its logs say why.") from error

    for key in settings.PAGES:
        settings_routes(key)

    def connections_view(
        request: Request, session: Session | None, status: int = 200, error: str | None = None
    ) -> Response:
        """Everything the bridge is connected to, followed live."""
        t, tried = admin.tr(request), connections_page.TRIED.get(request.query_params.get("tried", ""))
        return admin.page(
            request,
            "_connections.html" if request.query_params.get("fragment") else "settings_connections.html",
            session,
            status=status,
            **frame(request, session, "connections"),
            rows=connections_page.rows(admin, t, counter(admin.lang(request))),
            message=t(tried) if tried else None,
            error=error,
        )

    @router.get("/connections")
    async def connections_get(request: Request) -> Response:
        session, _, refused = await authed(request)
        return refused if refused is not None else await asyncio.to_thread(connections_view, request, session)

    @router.get("/connections/recipes")
    async def recipes_get(request: Request) -> Response:
        """What to paste in the programs people already have, with the address of this bridge in it."""
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        address = admin.address(request)
        return admin.page(
            request,
            "settings_recipes.html",
            session,
            **frame(request, session, "recipes"),
            recipes=recipes.made(admin.config, address or recipes.STAND_IN),
            stand_in=None if address else recipes.STAND_IN,
        )

    @router.post("/connections/{key}/test")
    async def connections_test(request: Request, key: str) -> Response:
        """Tries one of them now, and says what came of it."""
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        t = admin.tr(request)
        if wait := admin.trials.hit("connections"):
            error = t("Too many tries: wait {wait} s.", wait=f"{wait:.0f}")
            return await asyncio.to_thread(connections_view, request, session, 429, error)
        try:
            why = await asyncio.to_thread(connections_page.attempt, admin, key)
        except KeyError:
            return redirect("/connections", request)  # turned off meanwhile
        if why is None:
            return redirect(f"/connections?tried={key}", request)
        error = t("The trial did not go through: {why}", why=words.why(why, t) or t(why))
        return await asyncio.to_thread(connections_view, request, session, 502, error)

    @router.post("/config/atlas/read")
    async def config_atlas_read(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        actions.read_atlas(admin.runtime, actor=session.name if session is not None else "")
        return redirect("/config/atlas?m=atlas_asked", request)

    @router.post("/config/atlas/images")
    async def config_atlas_images(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        actions.renew_atlas_images(admin.runtime, actor=session.name if session is not None else "")
        return redirect("/config/atlas?m=atlas_images_asked", request)

    @router.post("/config/mail/test")
    async def config_mail_test(request: Request) -> Response:
        """Sends the test message to the address typed, and says what the service answered."""
        session, fields, refused = await authed(request)
        if refused is not None:
            return refused
        t, mail = admin.tr(request), admin.runtime.mail
        if mail is None or not mail.on:
            return redirect("/config/mail", request)
        to = parse_mailbox(fields.get("to", ""))
        if to is None:
            return topic_page(request, session, "mail", 400, error=t(settings.MAILBOX))
        if wait := admin.mails.hit("test"):
            error = t("Too many tries: wait {wait} s.", wait=f"{wait:.0f}")
            return topic_page(request, session, "mail", 429, error=error)
        answer = await asyncio.to_thread(mail.test, to, admin.lang(request))
        if answer.what != mail_ways.SENT:
            return topic_page(request, session, "mail", 502, error=t(mail_ways.WHY[answer.why]))
        return redirect("/config/mail?m=mail_tested", request)

    @router.post("/config/mail/domain")
    async def config_mail_domain(request: Request) -> Response:
        """Reads what the DNS says of the sender's domain."""
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        plan = admin.config.mail
        if not plan.sender:
            return redirect("/config/mail", request)
        domain = plan.sender.rpartition("@")[2]
        records = await asyncio.to_thread(mail_domain.check, domain, plan.way)
        return topic_page(request, session, "mail", records=records, domain=domain)

    @router.post("/config/mail/forget")
    async def config_mail_forget(request: Request) -> Response:
        """Turns the e-mails off and forgets what opens the service."""

        def edit(config: Config, _: dict[str, str]) -> None:
            config.mail.enabled = False
            if admin.runtime.mail is not None:
                try:
                    admin.runtime.mail.keep_secret(config.mail, None)
                except MAIL_FAILS as error:
                    raise ConfigError("The bridge could not keep it: its logs say why.") from error

        return await change(request, edit, "mail_forgotten", "mail")

    hooks.routes(router, admin, authed=authed, redirect=redirect, frame=frame)
    feeds.mount(router, admin, authed=authed, redirect=redirect, done=_DONE)

    @router.post("/config/notifications/test")
    async def config_notify_test(request: Request) -> Response:
        """Sends a text to the address the settings have, and says whether it was taken."""
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        notifier = admin.runtime.notifier
        if notifier is None:
            return redirect("/config/notifications", request)
        t = admin.tr(request)
        await asyncio.to_thread(notifier.test)
        if notifier.error is not None:
            text = t(
                "The address did not take the message: check it, and that its service runs ({why}).", why=notifier.error
            )
            return topic_page(request, session, "notifications", 502, error=text)
        return redirect("/config/notifications?m=notified", request)

    @router.get("/config/export")
    async def config_export(request: Request) -> Response:
        """The settings as one file (the file itself holds no password: sources name the variable that does)."""
        _, _, refused = await authed(request)
        if refused is not None:
            return refused
        try:
            text = admin.file().to_toml()
        except ConfigError as error:
            log.warning("the settings could not be exported: %s", error)
            return Response("The settings file cannot be read.", 500, headers=_HEADERS)
        return Response(
            text,
            media_type="application/toml",
            headers={**_HEADERS, "Content-Disposition": 'attachment; filename="lantern-bridge-settings.toml"'},
        )

    @router.post("/config/import")
    async def config_import(request: Request) -> Response:
        """Settings from an exported file: shown as a list of what would change, applied on a second step.

        The bridge keeps its own identity (the `uid` the devices are paired with), whatever the file says.
        """
        session, fields, refused = await authed(request)
        if refused is not None:
            return refused
        t = admin.tr(request)
        text = fields.get("toml", "")
        try:
            current = admin.file()
            incoming = check(parse_text(text, current.uid))
            lines = changes(current, incoming)
        except ConfigError as error:
            return topic_page(
                request, session, "transfer", 400, error=f"{t('The file cannot be used:')} {error}", imported=text
            )
        if not lines:
            return topic_page(request, session, "transfer", error=t("This file changes nothing."), imported=text)
        if not fields.get("confirm"):
            return topic_page(
                request,
                session,
                "transfer",
                preview=settings.readable(lines, t),
                warnings=settings.losses(current, incoming, len(admin.kept_histories())),
                imported=text,
            )
        try:
            done = admin.write(incoming)
        except (ConfigError, OSError) as error:
            status = 500 if isinstance(error, OSError) else 400
            return topic_page(request, session, "transfer", status, problem=error, imported=text)
        log.info("settings imported from a file")
        admin.audit(session, done, "imported")
        await admin.apply()
        return redirect("/config/transfer?m=imported", request)

    @router.post("/config/backup")
    async def config_backup(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        scratch = tempfile.NamedTemporaryFile(prefix="lantern-bridge-", suffix=".zip", delete=False)  # noqa: SIM115
        scratch.close()
        try:
            await asyncio.to_thread(backup.make, admin.runtime.state_dir, admin.config_path, Path(scratch.name))
        except (backup.BackupError, ConfigError, OSError, sqlite3.Error) as error:
            with contextlib.suppress(FileNotFoundError):
                os.remove(scratch.name)
            return topic_page(request, session, "backup", 400, error=str(error))
        log.info("a backup was downloaded")
        name = f"lantern-bridge-backup-{time.strftime('%Y%m%d-%H%M%S')}.zip"
        return FileResponse(
            scratch.name,
            media_type="application/zip",
            filename=name,
            headers=_HEADERS,
            background=BackgroundTask(Path(scratch.name).unlink, missing_ok=True),
        )

    @router.post("/config/backup/key/new")
    async def config_backup_key_new(request: Request) -> Response:
        """A recovery key, shown once. Nothing is kept of it: the one that is pasted back is the one that serves."""
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        return topic_page(request, session, "backup", given=age.new_key())

    @router.post("/config/backup/key")
    async def config_backup_key(request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None:
            return refused
        try:
            public = age.public_of(age.private_in(fields.get("key", "")))
        except age.AgeError:
            text = admin.tr(request)(BAD_KEY)
            return topic_page(request, session, "backup", 400, error=text, given=fields.get("given") or None)

        def edit(config: Config) -> str | None:
            config.backup.key, config.backup.enabled = public, True
            return None

        try:
            usable("directory", lambda: backup.folder(admin.file().backup, admin.config_path))
            await admin.change(edit, session, "recovery key")
        except (ConfigError, OSError) as error:
            return topic_page(request, session, "backup", 400, problem=error)
        # the runtime made from the new settings: the one of these pages still writes without a key
        runtime = admin.reloader.state.runtime if admin.reloader is not None else admin.runtime
        runtime.archiver.start(session.name if session is not None else "")
        return redirect("/config/backup?m=copy_key", request)

    @router.post("/config/backup/now")
    async def config_backup_now(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        admin.runtime.archiver.start(session.name if session is not None else "")
        return redirect("/config/backup?m=copy_now", request)

    @router.post("/config/backup/copy")
    async def config_backup_copy(request: Request) -> Response:
        """A complete copy to take away, checked like those of the schedule."""
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        plan, state = admin.config.backup, admin.runtime.state_dir
        if plan.key is None:
            return redirect("/config/backup", request)
        scratch = tempfile.NamedTemporaryFile(prefix="lantern-bridge-", suffix=".age", delete=False)  # noqa: SIM115
        scratch.close()
        path, key = Path(scratch.name), plan.key

        def copy() -> None:
            try:
                opens = complete.make(state, admin.config_path, path, key, app_backups=plan.app_backups)
                complete.check(path, state, file_key=opens)
            except BaseException:
                path.unlink(missing_ok=True)
                raise

        try:
            await asyncio.to_thread(copy)
        except (backup.BackupError, ConfigError, OSError, sqlite3.Error) as error:
            return topic_page(request, session, "backup", 400, error=str(error))
        log.info("a complete copy was downloaded")
        return FileResponse(
            path,
            media_type="application/octet-stream",
            filename=f"lantern-bridge-backup-{time.strftime('%Y%m%d-%H%M%S')}.age",
            headers=_HEADERS,
            background=BackgroundTask(path.unlink, missing_ok=True),
        )

    @router.post("/config/backup/check")
    async def config_backup_check(request: Request) -> Response:
        """The last copy, restored in a scratch folder with the operator's own key, which is not kept."""
        session, fields, refused = await authed(request)
        if refused is not None:
            return refused
        t, held = admin.tr(request), admin.runtime.archiver
        copies = [path for path in backup.archives(held.directory) if path.suffix == ".age"]
        if not copies:
            return topic_page(request, session, "backup", 400, error=t("No backup made yet."))
        try:
            private = age.private_in(fields.get("key", ""))
            await asyncio.to_thread(complete.check, copies[-1], admin.runtime.state_dir, private)
        except age.AgeError:
            return topic_page(request, session, "backup", 400, error=t(BAD_KEY))
        except complete.OtherKey:
            text = t("This key does not open the last copy: it was sealed for another one.")
            return topic_page(request, session, "backup", 400, error=text)
        except (backup.BackupError, OSError, sqlite3.Error) as error:
            return topic_page(request, session, "backup", 400, error=f"{t('The last attempt failed:')} {error}")
        held.record.set(opened={"at": time.time(), "name": copies[-1].name})
        return redirect("/config/backup?m=copy_opens", request)

    def fresh_runtime() -> Runtime:
        """The runtime made from the settings as they are now: the one of these pages may be the one before."""
        return admin.reloader.state.runtime if admin.reloader is not None else admin.runtime

    async def tried_offsite(request: Request, session: Any) -> Response:
        """The page again, with what trying the destination found."""
        sender = fresh_runtime().archiver.sender
        tried = await asyncio.to_thread(offsite_page.try_out, sender) if sender is not None else None
        log.info("the destination of the copies was tried: %s", (tried and tried.why) or "it works")
        return topic_page(request, session, "backup", tried=tried)

    def not_kept(request: Request, session: Any, error: Exception) -> Response:
        return topic_page(request, session, "backup", 400, problem=error)

    @router.post("/config/backup/offsite")
    async def config_backup_offsite(request: Request) -> Response:
        """Where the copies go. The password and the private key are kept sealed, never in the settings."""
        session, fields, refused = await authed(request)
        if refused is not None:
            return refused
        state = offsite.State(admin.runtime.state_dir)
        typed = {name: fields.pop(name, "").strip() for name in ("secret", "private_key")}

        def edit(config: Config) -> str | None:
            plan = offsite_page.plan_of(config, fields)
            before = config.backup.offsite
            for name, value in typed.items():
                if value:
                    state.keep_secret(plan, name, value.replace("\r\n", "\n") + "\n" if name != "secret" else value)
                elif (
                    before is not None
                    and before != plan
                    and (before.kind, before.url, before.user) == (plan.kind, plan.url, plan.user)
                    and (kept := state.secret(before, name))
                ):
                    state.keep_secret(plan, name, kept)
            config.backup.offsite = plan
            return None

        try:
            await admin.change(edit, session, "destination of the copies")
        except (ConfigError, OSError, sealing.SealError) as error:
            return not_kept(request, session, error)
        return await tried_offsite(request, session)

    @router.post("/config/backup/offsite/trust")
    async def config_backup_offsite_trust(request: Request) -> Response:
        """A certificate, an SFTP key or addresses of the local network, agreed to after comparing them."""
        session, fields, refused = await authed(request)
        if refused is not None:
            return refused
        what, value = fields.get("what", ""), fields.get("value", "")

        def edit(config: Config) -> str | None:
            if config.backup.offsite is None or what not in offsite_page.AGREE or not value:
                return None
            config.backup.offsite = offsite_page.agreed(config.backup.offsite, what, value)
            return None

        try:
            await admin.change(edit, session, "destination of the copies")
        except (ConfigError, OSError) as error:
            return not_kept(request, session, error)
        return await tried_offsite(request, session)

    @router.post("/config/backup/offsite/test")
    async def config_backup_offsite_test(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        return await tried_offsite(request, session)

    @router.post("/config/backup/offsite/send")
    async def config_backup_offsite_send(request: Request) -> Response:
        """Sends the newest copy now, without waiting for the next try."""
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        sender = admin.runtime.archiver.sender
        if sender is not None and not sender.running:
            actor = session.name if session is not None else ""
            threading.Thread(
                target=sender.run_once,
                kwargs={"actor": actor, "again": True},
                name="lantern-bridge-offsite-asked",
                daemon=True,
            ).start()
        return redirect("/config/backup?m=copy_sending", request)

    @router.post("/config/backup/offsite/check")
    async def config_backup_offsite_check(request: Request) -> Response:
        """The newest copy of the destination, fetched and restored in a scratch folder with the operator's key."""
        session, fields, refused = await authed(request)
        if refused is not None:
            return refused
        t, sender = admin.tr(request), admin.runtime.archiver.sender
        if sender is None:
            return redirect("/config/backup", request)
        try:
            private = age.private_in(fields.get("key", ""))
            await asyncio.to_thread(offsite_page.check, sender, private)
        except age.AgeError:
            return topic_page(request, session, "backup", 400, error=t(BAD_KEY))
        except complete.OtherKey:
            text = t("This key does not open the last copy: it was sealed for another one.")
            return topic_page(request, session, "backup", 400, error=text)
        except remote.StoreError as error:
            return topic_page(request, session, "backup", 400, error=t(offsite_page.reason(error.why)))
        except offsite_page.FAILS as error:
            return topic_page(request, session, "backup", 400, error=f"{t('The last attempt failed:')} {error}")
        return redirect("/config/backup?m=copy_away_opens", request)

    @router.post("/config/backup/offsite/remove")
    async def config_backup_offsite_remove(request: Request) -> Response:
        """Stops sending and forgets the password. What is already there stays there."""
        session, _, refused = await authed(request)
        if refused is not None:
            return refused

        def edit(config: Config) -> str | None:
            config.backup.offsite = None
            return None

        try:
            await admin.change(edit, session, "destination of the copies")
        except (ConfigError, OSError) as error:
            return not_kept(request, session, error)
        offsite.State(admin.runtime.state_dir).set(secret=None, private_key=None, failed=None, sent=None, access=None)
        return redirect("/config/backup?m=copy_away_off", request)

    @router.post("/config/backup/seen")
    async def config_backup_seen(request: Request) -> Response:
        """Somebody looked at who may come in, after a restoration that could not know."""
        _, _, refused = await authed(request)
        if refused is not None:
            return refused
        admin.runtime.archiver.record.amend("restored", seen=True)
        return redirect("/config/backup", request)

    @router.post("/config/backup/schedule")
    async def config_backup_schedule(request: Request) -> Response:
        def edit(config: Config, f: dict[str, str]) -> None:
            settings.EDITS["backup"](config, f)
            if (
                config.backup.enabled
            ):  # a folder that cannot be written to is said now, not the night of the first backup
                usable("directory", lambda: backup.folder(config.backup, admin.config_path))

        return await change(request, edit, "saved", "backup")

    def build(f: dict[str, str]) -> Source:
        """The source the add form describes (ConfigError for what it cannot be)."""
        kind, sid, where = f.get("kind", ""), f.get("id", "").strip(), f.get("where", "").strip()
        cls: Any = SOURCE_KINDS.get(kind)
        if cls is None:
            raise ConfigError("this kind of source is not supported")
        if kind == "folder":
            return FolderSource(
                id=sid, path=Path(where), writable=f.get("writable") == "on", slow=f.get("slow") == "on"
            )
        if kind in remote.KINDS:
            table = {k: f.get(k, "").strip() or None for k in ("user", "password_env", "region", "key_file")}
            if table["password_env"] is not None and not ENV_NAME.match(table["password_env"]):
                raise ConfigError("a variable's name is letters, digits and _")
            wanted = {"s3": ("region",), "webdav": (), "sftp": ("key_file",)}[kind]
            table = {k: v for k, v in table.items() if v is not None and (k in ("user", "password_env") or k in wanted)}
            return storage_source(sid, kind, {"url": where, **table})
        if cls is LanternSource:
            friend = f.get("friend") == "on" or f.get("whose") == "friend"
            return LanternSource(id=sid, url=where, pin_spki=f.get("pin_spki") or None, friend=friend)
        if cls is RommSource:
            token = f.get("token_env", "").strip() or None
            if token is not None and not ENV_NAME.match(token):
                raise ConfigError("a variable's name is letters, digits and _")
            return RommSource(id=sid, url=where, token_env=token, files=f.get("sheets_only") != "on")
        user, env = f.get("user", "").strip() or None, f.get("password_env", "").strip() or None
        if env is not None and not ENV_NAME.match(env):
            raise ConfigError("a variable's name is letters, digits and _")
        hauth = f.get("hauth_env", "").strip() or None
        if hauth is not None and not ENV_NAME.match(hauth):
            raise ConfigError("a variable's name is letters, digits and _")
        built: Source = cls(id=sid, url=where, user=user, password_env=env, hauth_env=hauth)
        return built

    def told_again(source: Source) -> dict[str, str]:
        """The fields of the add form for a source that is there, to tell it again; `replace` names it."""
        return {
            "kind": kind_of(source),
            "where": str(getattr(source, "path", None) or getattr(source, "url", "")),
            "user": getattr(source, "user", None) or "",
            "password_env": getattr(source, "password_env", None) or "",
            "hauth_env": getattr(source, "hauth_env", None) or "",
            "token_env": getattr(source, "token_env", None) or "",
            "region": getattr(source, "region", None) or "",
            "key_file": getattr(source, "key_file", None) or "",
            "replace": source.id,
        }

    def current() -> Runtime:
        """The runtime of the settings just applied."""
        return admin.reloader.state.runtime if admin.reloader is not None else admin.runtime

    @router.post("/config/sources")
    async def config_add(request: Request) -> Response:
        asked: list[tuple[LanternSource, str, dict[str, str]]] = []
        gone: list[LanternSource] = []

        def edit(config: Config, f: dict[str, str]) -> str | None:
            if f.get("back") == "start" and f.get("replace"):  # told again: the source that gave nothing leaves
                gone.extend(x for x in config.sources if x.id == f["replace"] and isinstance(x, LanternSource))
                config.sources[:] = [x for x in config.sources if x.id != f["replace"]]
            if f.get("kind") == "lantern":
                f = neighbour.read_form(f)
            if not f.get("id", "").strip():
                f = {**f, "id": folders.name_for(f.get("where", ""), (x.id for x in config.sources))}
            built = build(f)
            config.sources.append(built)
            if isinstance(built, LanternSource):
                asked.append((built, f["invitation"], f))
            return None

        answer = await change(request, edit, "added", check=unreadable)
        if answer.status_code >= 400:
            return answer
        for source in gone:
            await asyncio.to_thread(neighbour.let_go, current(), source)
        for source, invitation, f in asked:  # its page says what comes next, the guide does not
            await asyncio.to_thread(neighbour.ask, current(), source, invitation)
            if f.get("back") == "bridges":
                await asyncio.to_thread(bridges.tie, current(), f.get("account", ""), source.id)
                return redirect(f"/bridges/from/{source.id}?m=connecting", request)
            return redirect("/sources?m=connecting", request)
        return answer

    async def unreadable(f: dict[str, str], t: Any) -> str | None:
        """What to say of a source the form describes and the bridge cannot read, before it is saved. A folder is
        always looked at. A shop is asked for its files by the guide only (elsewhere, one may add a shop that is off),
        and its certificate or its version is settled once it is a source."""
        try:
            told_of = neighbour.read_form(f) if f.get("kind") == "lantern" else f
            source = build({**told_of, "id": f.get("id", "").strip() or "new"})
        except ConfigError:
            return None  # `change` says what is wrong with it
        if isinstance(source, FolderSource):
            if not source.path.is_dir():
                told = t("The bridge cannot find {folder}. Check the spelling.", folder=source.path)
                return f"{told} {t('In a container, give the path it has inside.')}" if folders.in_container() else told
            ok, _ = await probe_source(source, t)
            return None if ok else t("The bridge is not allowed to open {folder}.", folder=source.path)
        if f.get("back") != "start" or isinstance(source, LanternSource):
            return None  # a Lantern server is asked right after, and its page says what it answers

        def ask() -> str | None:
            from lantern_bridge.sources.tinfoil import CertificateBlocked, Outdated, UpstreamError

            shop = admin.runtime.open_shop(source, Guard())
            try:
                next(iter(shop.listing()), None)
            except (CertificateBlocked, Outdated):
                return None
            except UpstreamError as error:
                told = t(
                    "The bridge could not read {address}. Check the address, and that the server is on.",
                    address=source.location,
                )
                return told if "cannot be reached" in str(error) else f"{told} ({error})"
            finally:
                shop.close()
            return None

        return await asyncio.to_thread(ask)

    @router.post("/config/sources/probe")
    async def config_probe(request: Request) -> Response:
        """Tries the source the form describes, without saving anything."""
        session, fields, refused = await authed(request)
        if refused is not None:
            return refused
        t = admin.tr(request)
        typed = {k: v for k, v in fields.items() if k != "csrf"}
        try:
            source = build(neighbour.read_form(fields) if fields.get("kind") == "lantern" else fields)
        except ConfigError as error:
            return sources_view(request, session, 400, error=t(str(error)), draft=typed)
        ok, text = await probe_source(source, t, Guard())
        shown = {"id": source.id or t("New source"), "ok": ok, "text": text}
        return sources_view(request, session, tested=shown, draft=typed)

    @router.post("/config/undo")
    async def config_undo(request: Request) -> Response:
        """Brings the settings from before the last change back; again, and the change is back."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        on_sources, topic = fields.get("back") == "sources", settings.TOPICS.get(fields.get("back", ""))
        try:
            before = admin.previous_path
            keeps = holds(session.role, "access.manage")
            if not keeps and before.exists() and _owners(load(before)) != _owners(admin.file()):
                raise ConfigError("The last change is one that only the owner may take back.")
            done = admin.undo()
        except (ConfigError, OSError) as error:
            status, told = 500 if isinstance(error, OSError) else 400, said(error, admin.tr(request))
            shown = sources_view if on_sources else settings_home
            return shown(request, session, status, error=told)
        log.info("settings changed from the pages: the last change was taken back")
        admin.audit(session, done, "undone")
        await admin.apply()
        there = "sources" if on_sources else f"config/{topic.key}" if topic is not None else "config"
        erased = topic is not None and topic.key in settings.ERASING
        return redirect(f"/{there}?m={'undone_erased' if erased else 'undone'}", request)

    def find(config: Config, sid: str) -> int | None:
        return next((n for n, x in enumerate(config.sources) if x.id == sid), None)

    def homebrew_view(
        request: Request, session: Session | None, status: int = 200, *, error: str | None = None
    ) -> Response:
        """The GitHub repositories whose releases are served as homebrew, and what became of each."""
        t = admin.tr(request)
        done = _DONE.get(request.query_params.get("m", ""))
        status_of = {row["repo"]: row for row in admin.runtime.releases.status()} if admin.runtime.releases else {}
        try:
            file = admin.file()
        except ConfigError:
            file = admin.config
        rows = []
        for r in file.homebrew:
            row = {
                "repo": r.repo,
                "asset": r.asset,
                "kind": r.kind,
                "prerelease": r.prerelease,
                "approve": r.approve,
                **status_of.get(r.repo, {}),
            }
            if row.get("moved"):
                row["moved"] = t("GitHub now calls it {name}.", name=row["moved"])
            if row.get("error") in releases.FIXED:
                row["error"] = t(row["error"])
            rows.append(row)
        return admin.page(
            request,
            "homebrew.html",
            session,
            status=status,
            active="homebrew",
            rows=rows,
            kinds=releases.KINDS,
            **homebrew_page.context(admin, file.homebrew_sources, t),
            token_set=bool(file.github_token_env and file.github_token_env in os.environ),
            message=t(done) if done else None,
            error=error,
        )

    homebrew_page.mount(
        router, admin, authed=authed, redirect=redirect, home=homebrew_view, done=_DONE, headers=_HEADERS
    )

    @router.get("/homebrew")
    async def homebrew_home(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        return homebrew_view(request, session)

    @router.post("/homebrew/add")
    async def homebrew_add(request: Request) -> Response:
        def edit(config: Config, f: dict[str, str]) -> str | None:
            try:
                name = releases.parse_repo(f.get("repo", ""))
            except releases.ReleaseError as error:
                return str(error)
            if any(r.repo.lower() == name.lower() for r in config.homebrew):
                return "That repository is already there."
            kind = f.get("kind", "") or None
            if kind is not None and kind not in releases.KINDS:
                return "Choose a kind from the list."
            asset = f.get("asset", "").strip() or None
            config.homebrew.append(HomebrewRepo(name, asset, kind, "prerelease" in f))
            return None

        return await change(request, edit, "homebrew_added")

    @router.post("/homebrew/remove")
    async def homebrew_remove(request: Request) -> Response:
        def edit(config: Config, f: dict[str, str]) -> str | None:
            keep = [r for r in config.homebrew if r.repo != f.get("repo", "")]
            if len(keep) == len(config.homebrew):
                return "That repository is not there."
            config.homebrew = keep
            return None

        return await change(request, edit, "homebrew_removed")

    @router.post("/homebrew/accept")
    async def homebrew_accept(request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        repo = fields.get("repo", "")
        found = admin.runtime.releases
        if found is None or not found.accept(repo, fields.get("pending", "")):
            return homebrew_view(request, session, 409, error=admin.tr(request)("That changed: read it again."))
        admin.runtime.history.event("settings_saved", "homebrew", repo, actor=session.name)
        return redirect("/homebrew?m=homebrew_accepted", request)

    async def homebrew_move(request: Request, go: str) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        repo, found = fields.get("repo", ""), admin.runtime.releases
        done = False
        if found is not None and go == "follow":
            done = found.follow(repo)
        elif found is not None:
            act = found.go_back if go == "back" else found.approve
            done = act(repo, fields.get("version", ""))
        if not done:
            return homebrew_view(request, session, 409, error=admin.tr(request)("That changed: read it again."))
        admin.runtime.history.event("settings_saved", "homebrew", repo, actor=session.name)
        return redirect(f"/homebrew?m=homebrew_{go}", request)

    @router.post("/homebrew/back")
    async def homebrew_back(request: Request) -> Response:
        return await homebrew_move(request, "back")

    @router.post("/homebrew/follow")
    async def homebrew_follow(request: Request) -> Response:
        return await homebrew_move(request, "follow")

    @router.post("/homebrew/approve")
    async def homebrew_approve(request: Request) -> Response:
        return await homebrew_move(request, "approve")

    @router.post("/homebrew/ask")
    async def homebrew_ask(request: Request) -> Response:
        """Whether a new version of a repository waits for a person before the consoles get it."""
        on = False

        def edit(config: Config, f: dict[str, str]) -> str | None:
            nonlocal on
            on = f.get("on") == "1"
            for n, one in enumerate(config.homebrew):
                if one.repo == f.get("repo", ""):
                    config.homebrew[n] = dataclasses.replace(one, approve=on)
                    return None
            return "That repository is not there."

        return await change(request, edit, "homebrew_asks_set")

    @router.post("/homebrew/check")
    async def homebrew_check(request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        actions.check_homebrew(admin.runtime, fields.get("repo") or None, actor=session.name)
        return redirect("/homebrew?m=homebrew_checking", request)

    @router.post("/config/sources/{sid}/remove")
    async def config_remove(sid: str, request: Request) -> Response:
        gone: list[Source] = []

        def edit(config: Config, f: dict[str, str]) -> str | None:
            at = find(config, sid)
            if at is None:
                return "No such source."
            gone.append(config.sources.pop(at))
            return None

        answer = await change(request, edit, "removed")
        if answer.status_code < 400:
            for source in gone:
                if isinstance(source, LanternSource):
                    await asyncio.to_thread(neighbour.let_go, current(), source)
        return answer

    neighbour.routes(router, admin, authed=authed, redirect=redirect, sources_view=sources_view)
    linking = bridges.routes(router, admin, authed=authed, redirect=redirect, done=_DONE, current=current)
    passing.routes(router, admin, authed=authed, redirect=redirect)
    mirrors.routes(router, admin, authed=authed, redirect=redirect, done=mirrors.DONE, sources_view=sources_view)
    queue_page.routes(router, admin, authed=authed, redirect=redirect, back=back_to_list)
    standby.routes(router, admin, authed=authed, redirect=redirect, done=standby.DONE, why=words.why)

    @router.post("/config/sources/{sid}/writable")
    async def config_writable(sid: str, request: Request) -> Response:
        """Allows, or forbids, the pages to delete and compress files in a folder."""

        def edit(config: Config, f: dict[str, str]) -> str | None:
            at = find(config, sid)
            folder = config.sources[at] if at is not None else None
            if at is None or not isinstance(folder, FolderSource):
                return "No such source."
            config.sources[at] = dataclasses.replace(folder, writable=f.get("allow") == "1")
            return None

        return await change(request, edit, "saved")

    @router.post("/config/sources/{sid}/slow")
    async def config_slow(sid: str, request: Request) -> Response:
        """Says that a folder is far, so that its games are kept here, or that it is not."""

        def edit(config: Config, f: dict[str, str]) -> str | None:
            at = find(config, sid)
            folder = config.sources[at] if at is not None else None
            if at is None or not isinstance(folder, FolderSource):
                return "No such source."
            config.sources[at] = dataclasses.replace(folder, slow=f.get("slow") == "1")
            return None

        return await change(request, edit, "saved")

    @router.post("/config/sources/{sid}/files")
    async def config_files(sid: str, request: Request) -> Response:
        """Takes the games of a RomM, or only its sheets and covers."""

        def edit(config: Config, f: dict[str, str]) -> str | None:
            at = find(config, sid)
            romm = config.sources[at] if at is not None else None
            if at is None or not isinstance(romm, RommSource):
                return "No such source."
            config.sources[at] = dataclasses.replace(romm, files=f.get("take") == "1")
            return None

        return await change(request, edit, "saved")

    async def move(sid: str, request: Request, step: int) -> Response:
        def edit(config: Config, f: dict[str, str]) -> str | None:
            at = find(config, sid)
            if at is None:
                return "No such source."
            to = at + step
            if 0 <= to < len(config.sources):
                config.sources[at], config.sources[to] = config.sources[to], config.sources[at]
            return None

        return await change(request, edit, "moved")

    @router.post("/config/sources/{sid}/up")
    async def config_up(sid: str, request: Request) -> Response:
        return await move(sid, request, -1)

    @router.post("/config/sources/{sid}/down")
    async def config_down(sid: str, request: Request) -> Response:
        return await move(sid, request, 1)

    @router.post("/config/sources/{sid}/test")
    async def config_test(sid: str, request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        t = admin.tr(request)
        try:
            at = find(admin.file(), sid)
            source = admin.file().sources[at] if at is not None else None
        except ConfigError as error:
            return sources_view(request, session, 500, error=str(error))
        if source is None:
            return sources_view(request, session, 404, error=t("No such source."))
        ok, text = await probe_source(source, t)
        return sources_view(request, session, tested={"id": sid, "ok": ok, "text": text})

    async def probe_source(source: Source, t: Any, guard: Guard | None = None) -> tuple[bool, str]:
        """Whether a source can be read: a folder is looked at, a shop is asked for its listing. `guard`: what
        remembers its certificate, for a source that is not in the settings."""
        found = await asyncio.to_thread(actions.try_source, admin.runtime, source, guard)
        if isinstance(source, FolderSource):
            return found.ok, t("The folder is there and can be read.") if found.ok else t("The folder cannot be read.")
        if found.code == "certificate":
            if guard is None:  # the page shows the certificate, with what can be done
                return False, t("The shop's certificate is not accepted: nothing was sent to it.")
            told = t("The shop's certificate is not recognised. Add the source: this page then lets you decide.")
            seen = guard.seen(source.server)
            return False, f"{told} {short(seen.spki)}" if seen is not None else told
        if found.code == "outdated":
            return False, t(
                "This RomM is version {found}, and the bridge needs {version} or later: update RomM. "
                "Until then, nothing is read from it.",
                found=found.version,
                version=Romm.oldest,
            )
        if found.code == "access":
            return False, words.why(found.error, t) or found.error
        if found.code == "unreachable":
            return False, f"{t('The shop did not answer')}: {found.error}"
        text = {
            "sheets": "The shop answers; only its sheets and covers are taken.",
            "files": "The shop answers; it lists files.",
            "empty": "The shop answers; it lists no file.",
            "server": "The server answers. The bridge is not connected to it yet.",
        }[found.code]
        made = f"RomM {found.version}" if isinstance(source, RommSource) else found.version
        return True, t(text) + (f" ({made})" if found.version else "")

    # -- accounts --------------------------------------------------------------

    def shop_logins(session: Session | None) -> AerofoilSource | None:
        """The AeroFoil source, whose logins hold the name of a secret: only for the roles that may tie one."""
        if session is None or not may(session.role, "POST", "/admin/accounts/x/login"):
            return None
        try:
            return admin.aerofoil(admin.file())
        except ConfigError:
            return admin.aerofoil(admin.config)

    def shown_login(login: Login) -> dict[str, Any]:
        return {"user": login.user, "password_env": login.password_env, "set": login.password_env in os.environ}

    def accounts_listed(
        request: Request, asked: Mapping[str, str], aero: AerofoilSource | None
    ) -> Listing[dict[str, Any]]:
        t = admin.tr(request)
        accounts = admin.lantern.accounts
        logins = {x.account: x for x in aero.logins} if aero else {}
        rows: list[dict[str, Any]] = []
        every = accounts.users() if accounts is not None else []
        mail, stopped = admin.runtime.mail, {}
        if mail is not None and mail.on:
            with contextlib.suppress(sqlite3.Error):
                stopped = {(who.name, who.created): why for who, why in mail.store.stopped().items()}
        theirs: dict[str, list[Device]] = {}
        for device in accounts.devices() if accounts is not None else []:
            theirs.setdefault(device.user, []).append(device)
        holding = {(name, created): held for name, created, held, _ in admin.store.people.holders()}
        for user in every:
            login, held = logins.get(user.name), theirs.get(user.name, [])
            rows.append(
                {
                    "name": user.name,
                    "state": "frozen" if user.frozen else "active",
                    "bridge": admin.runtime.shares.of(user.name),
                    "scopes": list(user.scopes),
                    "preset": presets.preset_of(user.scopes),
                    "age": user.rating_cap.age if user.rating_cap is not None else None,
                    "hide_unrated": user.rating_cap is not None and user.rating_cap.unrated == "hide",
                    "devices": [d.device for d in held],
                    "last": max((at for d in held if (at := last_used(d)) is not None), default=None),
                    "login": shown_login(login) if login else None,
                    "mail": stopped.get((user.name, user.created), ""),
                    "looked_after": admin.runtime.family.care(user) is not None,
                    "roles": list(holding.get((user.name, user.created), ())),
                }
            )
        return arrange(
            rows,
            asked,
            "/admin/accounts",
            {
                "name": Column(t("Account"), lambda a: a["name"]),
                "devices": Column(t("Consoles"), lambda a: len(a["devices"]), down=True),
                "last": Column(t("Last seen"), lambda a: a["last"], down=True),
            },
            default="name",
            text=lambda a: " ".join((a["name"], *a["devices"])),
            kinds=[
                *(
                    (key, t(name), lambda a, key=key: a["preset"] == key)
                    for key, name in (("full", "Full"), ("child", "Child"), ("guest", "Guest"), ("custom", "Custom"))
                ),
                ("family", t("Looked after"), lambda a: a["looked_after"]),
                ("roles", t("With a role"), lambda a: bool(a["roles"])),
                ("frozen", t("Frozen"), lambda a: a["state"] != "active"),
                *([("mail", t("E-mails stopped"), lambda a: bool(a["mail"]))] if stopped else []),
            ],
        )

    def accounts_page(
        request: Request, session: Session | None, status: int = 200, error: str | None = None
    ) -> Response:
        t, aero = admin.tr(request), shop_logins(session)
        listed = accounts_listed(request, request.query_params, aero)
        done = _DONE.get(request.query_params.get("m", ""))
        return admin.page(
            request,
            "accounts.html",
            session,
            status=status,
            active="accounts",
            list=listed,
            every=rows_mark(a["name"] for a in listed.found),
            aero={"id": aero.id, "user": aero.user} if aero else None,
            restart=admin.restart_needed(),
            message=t(done) if done else None,
            error=error,
        )

    @router.get("/accounts")
    async def accounts_get(request: Request) -> Response:
        session, _, refused = await authed(request)
        return refused if refused is not None else await apart(partial(accounts_page, request, session))

    @router.post("/accounts/group")
    async def accounts_group(request: Request) -> Response:
        """Freezes or thaws the accounts ticked on the list, or all those it finds."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        state = {"freeze": "frozen", "thaw": "active"}.get(fields.get("do", ""))
        if state is None:
            return Response("Choose freeze or thaw.", 400, headers=_HEADERS)

        def act() -> Response:
            names = ticked(fields, lambda: (a["name"] for a in accounts_listed(request, fields, None).found))
            if names is None:
                return accounts_page(request, session, 409, admin.tr(request)(_MOVED))
            done = people.set_accounts_state(admin.lantern, admin.runtime, names, state, actor=session.name)
            return back_to_list(fields, "/admin/accounts", "accounts_changed" if done else "")

        return await asyncio.to_thread(act)

    # -- the accounts of the players -----------------------------------------------

    def account_values(user: Any) -> dict[str, Any]:
        cap = user.rating_cap
        return {
            "preset": presets.preset_of(user.scopes),
            "scopes": user.scopes,
            "age": "" if cap is None or cap.age is None else str(cap.age),
            "hide_unrated": cap is not None and cap.unrated == "hide",
        }

    def stronger(session: Session, user: User) -> str | None:
        """Why who asks may not touch this account, in a fixed text; None when they may."""
        if people.outranks(admin.runtime, user, session.role):
            return people.STRONGER
        return None if people.may_change(admin.runtime, user, session.role) else people.HELD

    def role_card(session: Session, user: User) -> dict[str, Any]:
        """The roles of an account, and which of them who asks may give or take away."""
        store, mine = admin.store.people, held(session)
        has = store.roles_of(user)
        known = [r.name for r in store.roles.every()]
        accounts = admin.lantern.accounts
        return {
            "held": has,
            "listed": [*known, *(name for name in has if name not in known)],
            "known": known,
            "givable": [name for name in known if covers(mine, store.roles.resolve(name))],
            "may": may(session.role, "POST", f"/admin/accounts/{user.name}/roles")
            and covers(mine, store.standing(user)),
            "why_not": people.why_no_role(admin.runtime, user),
            "last": accounts is not None and people.last_owner(admin.runtime, accounts, user),
            "opens": store.opens(user),
            "own": session.user is not None and session.user.name == user.name,
            "may_manage": may(session.role, "POST", f"/admin/accounts/{user.name}/roles"),
            "min_length": MIN_LENGTH,
        }

    def account_view(
        request: Request,
        session: Session,
        name: str,
        *,
        status: int = 200,
        error: str | None = None,
        values: dict[str, Any] | None = None,
        link: tuple[str, str] | None = None,
        tab: str = "access",
        typed: Mapping[str, str] | None = None,
    ) -> Response:
        """A person's page, by its tabs: their consoles, or their access, where every form of the account is (the
        conversation is the third, `conversation_page`)."""
        accounts = admin.lantern.accounts
        user = accounts.user(name) if accounts is not None else None
        if accounts is None or user is None:
            return Response("No such account.", 404, headers=_HEADERS)
        done = _DONE.get(request.query_params.get("m", ""))
        devices = accounts.devices(name)
        shown: dict[str, Any] = {
            "account": user,
            "suspension": _suspension_form(user, typed),
            "tab": tab,
            "messages": admin.runtime.messages is not None,
            "held": account_values(user),
            "last": max((at for d in devices if (at := last_used(d)) is not None), default=None),
            "editable": people.may_change(admin.runtime, user, session.role),
            "copied": admin.runtime.copied.holds(name) if admin.runtime.copied is not None else None,
            "cared": admin.runtime.family.care(user),
        }
        if tab == "consoles":
            shown |= {
                "devices": devices,
                "last_used": last_used,
                "invitations": [i for i in accounts.invitations() if i.user == name],
                "holds": [h for h in people.holds_of(accounts) if h.user == name],
                "app_backups": kept_for(name),
                "app_names": app_names(admin.runtime.projection.library),
                "part_names": PART_NAMES,
                "parts_asked": admin.config.app_backups.parts,
                "says": {e.device_id: s.page for s in told(name) for e in s.entries},
            }
        else:
            aero = shop_logins(session)
            shown |= {
                "values": values or account_values(user),
                "choices": presets.grantable(session.role),
                "access": admin.space.people.access(user) if admin.space is not None else None,
                "holding": role_card(session, user),
                "link": link,
                "mails": admin.runtime.mail is not None and admin.runtime.mail.on,
                "mailbox": admin.runtime.mail.mailbox(user) if admin.runtime.mail is not None else None,
                "aero": aero,
                "ranked": queue_page.rank_of(admin, "account", name),
                "family": family_page.shown(
                    admin.runtime, accounts.users(), user, request.query_params.get("parent", "")[:100]
                ),
                "login": next((shown_login(x) for x in aero.logins if x.account == name), None) if aero else None,
            }
        return admin.page(
            request,
            "account.html" if tab == "consoles" else "account_access.html",
            session,
            status=status,
            active="accounts",
            **shown,
            message=admin.tr(request)(done) if done else None,
            error=error,
        )

    family_page.routes(router, admin, authed=authed, redirect=redirect, view=account_view)

    def described(fields: dict[str, str], role: str) -> tuple[tuple[str, ...], Any, str | None]:
        """The scopes and the rating cap a form asks for, and the fixed text of what is wrong with it."""
        preset = fields.get("preset", "")
        scopes, problem = presets.scopes_from(preset, fields, role)
        if problem is not None:
            return (), None, problem
        cap, problem = presets.cap_from(preset, fields.get("age", ""), bool(fields.get("hide_unrated")))
        return scopes, cap, problem

    @router.post("/accounts")
    async def account_create(request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        accounts = admin.lantern.accounts
        if accounts is None:
            return redirect("/", request)
        name, scopes, cap, wrong = person_of(fields, session.role)
        if wrong is not None:
            return invite_page(request, session, fields, 400, **wrong)
        try:
            people.add_account(accounts, admin.runtime, name, scopes, cap, role=session.role, actor=session.name)
        except actions.Refused as error:
            return invite_page(request, session, fields, 400, admin.tr(request)(error.text))
        return redirect(f"/accounts/{name}?m=account_added", request)

    @router.get("/accounts/{account}")
    async def account_get(account: str, request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return account_view(request, session, account, tab="consoles")

    @router.get("/accounts/{account}/access")
    async def account_access_get(account: str, request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return account_view(request, session, account)

    @router.post("/accounts/{account}/edit")
    async def account_edit(account: str, request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        t = admin.tr(request)
        accounts = admin.lantern.accounts
        user = accounts.user(account) if accounts is not None else None
        if accounts is None or user is None:
            return Response("No such account.", 404, headers=_HEADERS)
        if (held_more := stronger(session, user)) is not None:
            return account_view(
                request,
                session,
                account,
                status=403,
                error=t(held_more),
            )
        scopes, cap, problem = described(fields, session.role)
        if problem is not None:
            return account_view(
                request,
                session,
                account,
                status=400,
                error=t(problem),
                values={
                    "preset": fields.get("preset", "full"),
                    "scopes": tuple(s for s in presets.grantable(session.role) if fields.get(f"scope.{s}")),
                    "age": fields.get("age", ""),
                    "hide_unrated": bool(fields.get("hide_unrated")),
                },
            )
        try:
            people.change_account(
                accounts, admin.runtime, user, scopes=scopes, rating_cap=cap, role=session.role, actor=session.name
            )
        except actions.Refused as error:
            return account_view(request, session, account, status=409, error=t(error.text))
        return redirect(f"/accounts/{account}/access?m=account_changed", request)

    @router.post("/accounts/{account}/state")
    async def account_state(account: str, request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        accounts = admin.lantern.accounts
        state = fields.get("state", "")
        if accounts is None or accounts.user(account) is None:
            return Response("No such account.", 404, headers=_HEADERS)
        if state not in ("active", "frozen"):
            return Response("Choose active or frozen.", 400, headers=_HEADERS)
        try:
            said = suspending.from_form(fields, admin.lang(request)) if state == "frozen" else None
            people.set_accounts_state(
                admin.lantern, admin.runtime, [account], state, suspension=said, actor=session.name
            )
        except actions.Refused as error:
            status = 400 if error.code == "suspension" else 409
            return account_view(
                request, session, account, status=status, error=admin.tr(request)(error.text), typed=fields
            )
        return redirect(f"/accounts/{account}/access?m=account_changed", request)

    @router.post("/accounts/{account}/access")
    async def account_access(account: str, request: Request) -> Response:
        """The way in to the account's own pages: a new first-access link, shown once, or none at all."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        t, accounts, space = admin.tr(request), admin.lantern.accounts, admin.space
        user = accounts.user(account) if accounts is not None else None
        if accounts is None or user is None:
            return Response("No such account.", 404, headers=_HEADERS)
        if space is None or not admin.config.account_pages.enabled or space.people.locked is not None:
            return account_view(request, session, account, status=409, error=t("The accounts' own pages are off."))
        if (held := stronger(session, user)) is not None:  # its link would open the rights of that account
            return account_view(request, session, account, status=403, error=t(held))
        if fields.get("do") == "remove":
            try:
                people.shut_access(accounts, admin.runtime, user, role=session.role, actor=session.name)
            except actions.Refused as refusal:
                return account_view(request, session, account, status=409, error=t(refusal.text))
            if admin.runtime.mail is not None:  # nobody could change it any more
                with contextlib.suppress(*MAIL_FAILS):
                    admin.runtime.mail.remove(user)
            return redirect(f"/accounts/{account}/access?m=account_changed", request)
        from lantern_bridge.account.store import LINK_DAYS  # here: that module reads this package

        mail, to = admin.runtime.mail, None
        if fields.get("do") == "mail":
            if mail is None or not mail.on:
                return account_view(request, session, account, status=409, error=t("The e-mails are off."))
            to = parse_mailbox(fields.get("to", ""))
            if to is None:
                return account_view(request, session, account, status=400, error=t(settings.MAILBOX))
            if wait := admin.mails.hit(account):
                error = t("Too many tries: wait {wait} s.", wait=f"{wait:.0f}")
                return account_view(request, session, account, status=429, error=error)
        code = space.people.make_link(user)
        log.info("a first-access link was made for account %s", _log_safe(account))
        admin.runtime.history.event("account_changed", account, "own pages: first-access link", actor=session.name)
        if mail is not None and to is not None:
            lang = fields.get("lang", "")
            try:
                sent = mail.send_first(user, to, lang if lang in LANGUAGES else "en", typed_code(code), LINK_DAYS)
            except MAIL_FAILS:
                sent = False
            if not sent:
                error = t("The message could not be written: the logs say why.")
                return account_view(request, session, account, status=503, error=error)
            return redirect(f"/accounts/{account}/access?m=mailed", request)
        base = admin.address(request)
        if not base.startswith("https://"):  # a password is typed there
            base = ""
        return account_view(request, session, account, link=(f"{base}/account/first#{code}" if base else "", code))

    @router.post("/accounts/{account}/roles")
    async def account_roles(account: str, request: Request) -> Response:
        """Which roles the account holds. Nobody gives or takes away what they do not hold, nor touches somebody
        stronger; an owner who can sign in always stays. Roles that open more end the sessions of the account."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        accounts = admin.lantern.accounts
        user = accounts.user(account) if accounts is not None else None
        if accounts is None or user is None:
            return Response("No such account.", 404, headers=_HEADERS)
        own = session.user is not None and session.user.name == user.name
        if fields.get("do") == "password":  # for somebody whose browser reaches no HTTPS address
            t = admin.tr(request)
            if own:
                return redirect("/me", request)
            if fields.get("password", "") != fields.get("again", ""):
                return account_view(request, session, account, status=400, error=t("The two new passwords differ."))
            try:
                await asyncio.to_thread(
                    people.set_password_for,
                    admin.runtime,
                    user,
                    fields.get("password", ""),
                    role=session.role,
                    actor=session.name,
                )
            except actions.Refused as error:
                status = 403 if error.code == "protected" else 400
                return account_view(request, session, account, status=status, error=t(error.text))
            return redirect(f"/accounts/{account}/access?m=password_set#roles", request)
        wanted = [key.removeprefix("role.") for key in fields if key.startswith("role.")]
        try:
            await asyncio.to_thread(
                people.set_roles,
                accounts,
                admin.runtime,
                user,
                wanted,
                role=session.role,
                actor=session.name,
                keep=admin.token(request) if own else None,
            )
        except actions.Refused as error:
            status = 403 if error.code == "protected" else 409
            return account_view(request, session, account, status=status, error=admin.tr(request)(error.text))
        return redirect(f"/accounts/{account}/access?m=roles_changed#roles", request)

    @router.post("/accounts/{account}/mail")
    async def account_mail(account: str, request: Request) -> Response:
        """Lets the messages leave again for an address that was refused, or whose reader called one spam."""
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        accounts, mail = admin.lantern.accounts, admin.runtime.mail
        user = accounts.user(account) if accounts is not None else None
        if user is None or mail is None:
            return Response("No such account.", 404, headers=_HEADERS)
        try:
            resumed = mail.resume(user)
        except MAIL_FAILS:
            error = admin.tr(request)("The bridge could not keep it: its logs say why.")
            return account_view(request, session, account, status=503, error=error)
        if resumed:
            log.info("the messages to account %s leave again", _log_safe(account))
            admin.runtime.history.event("mail_resumed", account, actor=session.name)
        return redirect(f"/accounts/{account}/access?m=mail_resumed", request)

    @router.post("/accounts/{account}/two-factor")
    async def account_second(account: str, request: Request) -> Response:
        """Takes the second factor and the passkeys of a person who lost their device away: they sign in with their
        password alone, their sessions end, and their pages tell them who did it."""
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        t, accounts, space = admin.tr(request), admin.lantern.accounts, admin.space
        user = accounts.user(account) if accounts is not None else None
        if user is None:
            return Response("No such account.", 404, headers=_HEADERS)
        if space is None or space.people.locked is not None:
            return account_view(request, session, account, status=409, error=t("The accounts' own pages are off."))
        if (held := stronger(session, user)) is not None:  # as its link: it leads to the rights of that account
            return account_view(request, session, account, status=403, error=t(held))
        if session.user is not None and session.user.name == user.name:  # or a rule that asks for one is stepped round
            text = "Your own two-factor sign-in and passkeys are under My account."
            return account_view(request, session, account, status=400, error=t(text))
        had, keys = space.people.reset(user, session.name)
        if not had and not keys:
            text = "This person has no two-factor sign-in and no passkey."
            return account_view(request, session, account, status=400, error=t(text))
        log.info("the two-factor sign-in and the passkeys of account %s were reset", _log_safe(account))
        what = "two-factor and passkeys" if had and keys else "passkeys" if keys else "two-factor"
        admin.runtime.history.event("account_changed", account, f"own pages: {what} reset", actor=session.name)
        for kind in (*(("second_reset",) if had else ()), *(("passkey_removed",) if keys else ())):
            space.second.changed(user, kind)
        return redirect(f"/accounts/{account}/access?m={'passkeys_reset' if keys else 'second_reset'}", request)

    @router.post("/accounts/{account}/delete")
    async def account_delete(account: str, request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        t = admin.tr(request)
        accounts = admin.lantern.accounts
        user = accounts.user(account) if accounts is not None else None
        if accounts is None or user is None:
            return Response("No such account.", 404, headers=_HEADERS)
        try:
            # Off the loop: it waits for the requests under way before it erases what the account has.
            await asyncio.to_thread(
                people.delete_account, admin.lantern, admin.runtime, user, role=session.role, actor=session.name
            )
        except actions.Refused as error:
            status = 403 if error.code == "protected" else 409
            return account_view(request, session, account, status=status, error=t(error.text))
        await admin.drop_login(session, account)
        return redirect("/accounts?m=account_deleted", request)

    @router.post("/accounts/{account}/login")
    async def account_login(account: str, request: Request) -> Response:
        def edit(config: Config, f: dict[str, str]) -> str | None:
            aero = admin.aerofoil(config)
            known = admin.lantern.accounts is not None and admin.lantern.accounts.user(account) is not None
            user, env = f.get("user", "").strip(), f.get("password_env", "").strip()
            if aero is None:
                return "Only an AeroFoil source has logins."
            if not known or not user or len(user) > 128 or not ENV_NAME.match(env):
                raise ConfigError("an account that exists, an AeroFoil user and the name of a variable are needed")
            kept = (*(x for x in aero.logins if x.account != account), Login(account, user, env))
            config.sources[config.sources.index(aero)] = dataclasses.replace(aero, logins=kept)
            return None

        return await change(request, edit, "tied", back=f"accounts/{quote(account)}/access")

    @router.post("/accounts/{account}/login/remove")
    async def account_unlogin(account: str, request: Request) -> Response:
        def edit(config: Config, f: dict[str, str]) -> str | None:
            aero = admin.aerofoil(config)
            if aero is None:
                return "Only an AeroFoil source has logins."
            kept = tuple(x for x in aero.logins if x.account != account)
            config.sources[config.sources.index(aero)] = dataclasses.replace(aero, logins=kept)
            return None

        return await change(request, edit, "untied", back=f"accounts/{quote(account)}/access")

    # -- the rights that came after some accounts --------------------------------

    def without(scope: str, session: Session) -> list[dict[str, Any]]:
        """The accounts that do not hold `scope`, those of before it among them: nothing gives them the right but
        the operator who ticks them. A guest's account is left unticked: it holds the library alone on purpose."""
        accounts = admin.lantern.accounts
        return [
            {"name": u.name, "ticked": presets.preset_of(u.scopes) != "guest"}
            for u in (accounts.users() if accounts is not None else [])
            if scope not in u.scopes
            and people.may_change(admin.runtime, u, session.role)
            and not people.copied(admin.runtime, u.name)
        ]

    def composing(request: Request, form: dict[str, str] | None) -> dict[str, Any]:
        """What the form that writes a message needs, and what shows the ones already written. `form`: what was typed,
        given back."""
        t, shelf, lantern = admin.tr(request), admin.shelf(), admin.lantern
        return {
            "form": form or {},
            "offered": lantern.message_parts,
            "size": lantern.message_limits.size,
            "client_id": (form or {}).get("client_id") or secrets.token_urlsafe(18),
            "words": composer,
            "buttons": lambda m: composer.shown_actions(m.get("actions") or (), t, shelf),
            "answers": lambda m: composer.answers_of(lantern, m["id"], m.get("actions") or ()),
        }

    def looking(fields: Mapping[str, str]) -> dict[str, Any]:
        """What `_preview.html` shows of a form being written: the message, what is missing, and who cannot read it."""
        size = admin.lantern.message_limits.size
        look = composer.look(fields, admin.lantern.message_parts, admin.shelf(), size)
        named = fields.get("user", "") if fields.get("to") == "one" else None
        unsaid: list[composer.Check] = []
        if named is not None and named not in users():
            unsaid.append(composer.Check("todo", "Choose who receives it.", field="user"))
        try:
            outgoing.moment(fields, datetime.now(UTC))
        except composer.ComposeError as error:
            unsaid.append(composer.Check("todo", str(error), field=error.field))
        if too_quiet(fields):
            unsaid.append(composer.Check("todo", _TOO_QUIET, field="mail"))
        if unsaid:
            look = dataclasses.replace(look, checks=(*unsaid, *(c for c in look.checks if c.level != "ok")))
        if places := PLACE.findall(f"{fields.get('title', '')}\n{fields.get('body', '')}"):
            told = composer.Check("warn", "Still to fill in: {name}", name=", ".join(dict.fromkeys(places)))
            look = dataclasses.replace(look, checks=(*look.checks, told))
        takes, shown_for = fields.get("mail_days", ""), fields.get("days") or str(admin.config.messages.days)
        known = re.fullmatch(r"[0-9]{1,5}", takes) is not None and shown_for.isdecimal()
        if fields.get("mail") and named is None and known and int(takes) > int(shown_for):
            more = "Show it for longer: once it is over, nobody else gets the e-mail."
            told = composer.Check("warn", "It is over before everyone has the e-mail", more)
            look = dataclasses.replace(look, checks=(*look.checks, told))
        people = [u for u in users().values() if named in (None, u.name)] if fields.get("to") != "consoles" else []
        pictured = bool(look.draft.get("image") or fields.get("pictured") or fields.get("image_data"))
        blocks = look.draft.get("rich") or [{"kind": "paragraph", "runs": [{"text": look.draft.get("body", "")}]}]
        listed, cut = console.excerpt(blocks, pictured)
        about = admin.lantern.about
        logo = about.icon_name() if about is not None else None
        return {
            "look": look,
            "pictured": pictured,
            "listed": listed,
            "cut": cut,
            "logo": f"{admin.lantern.base}/v1/server/icon/{logo}" if logo else None,
            "bold": console.bold,
            "brief": console.BRIEF,
            "barred": [u.name for u in people if "messages" not in u.scopes and not u.frozen],
            "frozen": [u.name for u in people if u.frozen and not messages_open(u)],
        }

    def too_quiet(fields: Mapping[str, str]) -> bool:
        """Whether a form asks for an e-mail of a message that is to tell nobody it is there."""
        return bool(fields.get("mail")) and fields.get("to") != "one" and fields.get("level") == "quiet"

    def by_mail(names: Collection[str] | None = None) -> dict[str, Any]:
        """What the editor says of the e-mails of a message to these accounts, None for everyone: nothing when the
        bridge sends none."""
        group = admin.runtime.group_mail
        with contextlib.suppress(sqlite3.Error):
            if group is not None and group.on:
                found = group.audience(names)
                free = group.mail.plan.way == "resend" and 0 < group.mail.plan.chosen_a_day <= 100
                return {"by_mail": found, "spread": group.spread(found.count), "free_plan": free}
        return {}

    def users() -> dict[str, User]:
        accounts = admin.lantern.accounts
        return {u.name: u for u in accounts.users()} if accounts is not None else {}

    def trial_accounts() -> list[str]:
        """The accounts a message may be tried on: those that can read it."""
        return [name for name, u in users().items() if messages_open(u)]

    def trial_of(request: Request, session: Session) -> str:
        """The operator's own account, as far as it can be told: the one tried last here, or the one of their name."""
        names = trial_accounts()
        kept = request.cookies.get(_TRIAL_COOKIE, "")
        return kept if kept in names else next((n for n in names if n.lower() == session.name.lower()), "")

    def talks(request: Request, conversations: list[Conversation]) -> Listing[Conversation]:
        t = admin.tr(request)
        return arrange(
            conversations,
            request.query_params if request.method == "GET" else {},
            "/admin/messages",
            {
                "waiting": Column(t("To answer first"), lambda c: (not c.waiting, -c.last.seq)),
                "name": Column(t("Account"), lambda c: c.user),
                "last": Column(t("When"), lambda c: c.last.seq, down=True),
                "count": Column(t("Messages"), lambda c: c.count, down=True),
            },
            default="waiting",
            text=lambda c: f"{c.user} {c.last.body}",
            kinds=[
                ("waiting", t("To answer"), lambda c: c.waiting),
                ("settled", t("Settled"), lambda c: not c.waiting),
            ],
        )

    def messages_page(
        request: Request,
        session: Session,
        status: int = 200,
        error: str | None = None,
    ) -> Response:
        store, t = admin.runtime.messages, admin.tr(request)
        done = _DONE.get(request.query_params.get("m", ""))
        fragment = bool(request.query_params.get("fragment"))
        full = store is not None and not fragment
        return admin.page(
            request,
            "_messages.html" if fragment else "messages.html",
            session,
            status=status,
            active="messages",
            on=store is not None,
            list=talks(request, store.conversations() if store is not None else []),
            going=len(store.sendings.going_on()) if store is not None and full else 0,
            without=[] if fragment else without("messages", session),
            days=admin.config.messages.days,
            message=t(done) if done else None,
            error=error,
        )

    def writing_page(
        request: Request,
        session: Session,
        form: dict[str, str] | None = None,
        status: int = 200,
        wrong: composer.ComposeError | None = None,
        *,
        tried: str = "",
        said: str = "",
        **more: Any,
    ) -> Response:
        """The editor. `form`: a draft, or what was typed, given back: with what is `wrong`, with what was `said` of
        it, or once the message was sent to the account `tried` alone. `more`: what the writing to consoles chosen adds
        to it."""
        t, given = admin.tr(request), form or {}
        faults: dict[str, str] = {}
        if wrong is not None:
            looked = composer.look(given, admin.lantern.message_parts, admin.shelf(), admin.lantern.message_limits.size)
            faults = {c.field: t(c.text) for c in reversed(looked.checks) if c.level == "todo"}
            faults = faults if wrong.field not in ("try_on", "template_name") else {}
            faults[wrong.field] = t(str(wrong))
        if tried:
            said = t("Sent to {name} alone. Look at it there, then send it.", name=tried)
        done = _DONE.get(request.query_params.get("m", ""))
        store, everyone = admin.runtime.messages, users()
        return admin.page(
            request,
            "message_new.html",
            session,
            status=status,
            active="messages",
            **{
                "on": store is not None,
                "to": "everyone",
                "chooses": chooses(),
                "names": sorted(everyone, key=str.lower),
                "count": len(trial_accounts()),
                "trials": trial_accounts(),
                "trial": tried or trial_of(request, session),
                "days": admin.config.messages.days,
                "given": wrong is not None or bool(said),
                "keeps": store is not None and store.outbox.usable,
                "held": math.ceil(outbox.HOLD),
                "when": outgoing.shown_when(given),
                "zone": words.zone(time.time()),
                "templates": store.templates.every(t) if store is not None else [],
                "drafts": len(store.outbox.drafts(session.name)) if store is not None and not given else 0,
                "blank": not outbox.something(given),
                "faults": faults,
                "blocks": composer.read_blocks(composer.typed_text(given)),
                **({} if "found" in more else by_mail()),
                "message": said or (t(done) if done else None),
                "error": t(str(wrong)) if wrong is not None else None,
                **composing(request, form),
                **looking(given),
                **more,
            },
        )

    def said_by(store: BridgeMessages) -> tuple[list[list[StoredMessage]], dict[str, str]]:
        """What was sent to many, and the sending each message is of, where one is kept (sendings.py)."""
        every = admin.lantern.every_message()
        of = store.sendings.of(every)
        return targeting.sendings(every, store.targets(), of), of

    def chooses() -> bool:
        """Whether a message may go to consoles chosen by what they share."""
        records = admin.lantern.telemetry
        return records is not None and targeting.USE in records.settings.uses

    def consoles_page(
        request: Request,
        session: Session,
        aim: targeting.Aim,
        *,
        writing: bool = False,
        status: int = 200,
        problem: str = "",
        wrong: composer.ComposeError | None = None,
        form: dict[str, str] | None = None,
        tried: str = "",
        said: str = "",
    ) -> Response:
        """Whom to write to, then, `writing`, the message. `problem`: why a filter cannot be added; the rest is the
        editor's (`writing_page`)."""
        records, now = admin.lantern.telemetry, datetime.now(UTC)
        if records is None or not chooses():
            return admin.page(request, "messages_consoles.html", session, status=status, active="messages", on=False)
        shelf = telemetry.Shelf.of(admin.runtime.projection)
        every, held = echoes(aim)
        found = targeting.pick(records, readers(), aim, now, shelf=shelf, downloads=shared_downloads(), echoes=held)
        arrivals = Arrivals(admin.runtime.history, admin.runtime.projection)
        store, others = admin.runtime.messages, {u.sheet.user for u in found.fleet} & readers()
        may = targeting.may_go_on(aim.rule) and store is not None and store.sendings.usable
        context: dict[str, Any] = {
            "view": aim,
            "where": "/admin/messages/consoles",
            "found": found,
            "may_go_on": may,
            "choices": fleet.choices(aim.rule, found.fleet, shelf, arrivals),
        }
        if writing and (found.chosen or may):
            return writing_page(
                request,
                session,
                {**(form or {}), "to": "consoles"},
                status,
                wrong,
                tried=tried,
                said=said,
                to="consoles",
                spans=[(days, (now + timedelta(days=days)).date()) for days in SPANS],
                others=len(others - set(found.users)),
                full=store is not None and len(store.sendings.going_on()) >= MOST,
                most=MOST,
                rule=dumps(aim.rule) if aim.rule is not None else "",
                **by_mail(set(found.users)),
                **context,
            )
        return admin.page(
            request,
            "messages_consoles.html",
            session,
            status=status,
            active="messages",
            on=True,
            joins=True,
            counted=len(found.fleet),
            ages=targeting.AGES,
            echoes=held,
            recent=[(g[0].id, views.first_words(g[0]), g[0].created) for g in every[: views.PER_PAGE]],
            seeing=admin.config.messages.views,
            problem=problem,
            message=None,
            error=admin.tr(request)(str(wrong)) if wrong is not None else None,
            **context,
        )

    def echoes(aim: targeting.Aim) -> tuple[list[list[StoredMessage]], dict[str, reminders.Echo]]:
        """What was sent to many, and what came back of the messages the filters ask about."""
        store = admin.runtime.messages
        if store is None:
            return [], {}
        said = said_by(store)[0]
        return said, reminders.echoes(store, said, store.targets(), reminders.about(aim.rule))

    def readers() -> set[str]:
        return targeting.readers(admin.lantern.accounts)

    def conversation_page(
        request: Request,
        session: Session,
        name: str,
        *,
        status: int = 200,
        error: str | None = None,
        form: dict[str, str] | None = None,
    ) -> Response:
        store, accounts = admin.runtime.messages, admin.lantern.accounts
        user = accounts.user(name) if accounts is not None else None
        if store is None or user is None:
            return Response("No such conversation.", 404, headers=_HEADERS)
        done = _DONE.get(request.query_params.get("m", ""))
        # what this operator began for them: a text alone goes on in the box, the rest in the editor
        begun = [d for d in store.outbox.drafts(session.name) if d.to == "one" and d.fields.get("user") == name]
        short = next((d for d in begun if outgoing.plain(d.fields)), None)
        others = [
            (d.id, outgoing.headline(d.fields) or admin.tr(request)("No text yet"), d.changed)
            for d in begun
            if d is not short
        ]
        if form is None and short is not None:
            form = form_of(store, short)
        return admin.page(
            request,
            "conversation.html",
            session,
            status=status,
            active="messages",
            **about_account(name),
            tab="messages",
            page=Desk.operators(admin.lantern).page(name, request.query_params.get("c", "")),
            waiting=any(c.user == name and c.waiting for c in store.conversations()),
            views=admin.config.messages.views,
            shares=store.shares_views(name),
            state=seen_by(store, name),
            hidden=targeting.unnamed(admin.lantern.telemetry, store.every(name), store.targets(name)),
            blocks=composer.read_blocks(composer.typed_text(form or {})),
            given=error is not None,
            others=others,
            **composing(request, form),
            message=admin.tr(request)(done) if done else None,
            error=error,
        )

    def seen_by(store: BridgeMessages, name: str) -> Callable[[dict[str, Any]], views.Reader | None]:
        """What a conversation says of each message it holds: whether its account saw it, as far as may be said."""
        since = store.shares_since(name)
        kept = {m.id: m for m in store.every(name)}

        def of(shown: dict[str, Any]) -> views.Reader | None:
            message = kept.get(shown["id"])
            if message is None or message.sender != "server" or not admin.config.messages.views:
                return None
            found = next((r for r in store.recipients(message.id) if r.user == name), None)
            return views.Reader(name, views.state(message, found, since), found.seen) if found is not None else None

        return of

    def send(
        session: Session, fields: dict[str, str], user: str | None, *, trial: bool = False
    ) -> composer.ComposeError | None:
        """Writes to an account, or to everyone; what is wrong, or None once it is sent. The image of `fields` is kept
        first, so that a form given back still has it. `trial`: before it goes to the others."""
        try:
            composer.keep_image(admin.lantern, fields)
            admin.lantern.write_message(
                **composer.compose(fields, admin.lantern.message_parts, admin.shelf()),
                user=user,
                everyone=user is None,
                client_id=(fields.get("client_id") if not trial else None) or None,
            )
        except composer.ComposeError as error:
            return error
        except ProblemError as error:
            return composer.ComposeError(refusal(error), "body" if error.status == 413 else "")
        detail = "a trial" if trial else "" if user else "to everyone"
        admin.runtime.history.event("message_sent", user or "", detail, actor=session.name)
        return None

    # -- what has not left yet: the drafts, the seconds to cancel, the time chosen (outbox.py, outgoing.py) --------

    def form_of(store: BridgeMessages, item: Item) -> dict[str, str]:
        """The form of what is kept, its image given to the messages' store again: that one erases what none shows."""
        fields = {k: v for k, v in item.fields.items() if k != "image"}
        with contextlib.suppress(ProblemError):
            if (image := store.outbox.image(item.id)) is not None:
                fields["image"] = admin.lantern.keep_message_image(image)
        return {**fields, "client_id": item.id, "revision": str(item.revision)}

    def keep(session: Session, fields: dict[str, str], *, checked: bool = True) -> int:
        """Keeps a form as a draft and gives its revision. `checked`: only over the revision the page knows."""
        store, ident, held = admin.runtime.messages, fields.get("client_id", ""), fields.get("revision", "")
        if store is None:
            raise OutboxError("Messages are off.")
        composer.keep_image(admin.lantern, fields)
        revision = int(held) if re.fullmatch(r"[0-9]{1,9}", held) else 0
        if checked and not revision and admin.delivery.written(Item(ident, session.name, fields)):
            raise OutboxError("This message was sent already.")
        if fields.get("image_waits") and (before := store.outbox.get(ident)) is not None:
            fields["image"] = before.fields.get("image", "")  # the page went before it knew whether its image arrived
        name = fields.get("image", "")
        image = (store.image_data(name) or store.outbox.image(ident)) if name else None
        turn = fields.get("turn", "")
        page = (fields.get("page", "")[:40], int(turn)) if re.fullmatch(r"[0-9]{1,9}", turn) else ("", 0)
        return store.outbox.save(ident, session.name, fields, image, revision if checked else None, page)

    def dispatch(session: Session, fields: dict[str, str], approved: frozenset[str] | None = None) -> str:
        """Sends what a form holds, in a few seconds or at the time it asks, and gives where the page goes then. The
        same form again changes nothing. `approved`: the marks of the accounts the page showed. ComposeError: what is
        wrong."""
        store, now = admin.runtime.messages, datetime.now(UTC)
        if store is None:
            raise composer.ComposeError("Messages are off.")
        at = outgoing.moment(fields, now)
        if too_quiet(fields):
            raise composer.ComposeError(_TOO_QUIET, "mail")
        composer.keep_image(admin.lantern, fields)
        admin.delivery.compose(fields)
        box, ident = store.outbox, fields.setdefault("client_id", secrets.token_urlsafe(18))
        one = Item(ident, session.name, outbox.kept_fields(fields), approved=approved)
        user, direct = one.fields.get("user", "") if one.to == "one" else "", False
        try:
            before = box.get(ident)
            if before is not None and before.waits:
                if before.fields != one.fields:
                    raise OutboxError("This message waits to leave: stop it before you change it.")
            elif before is None and admin.delivery.written(one):
                direct = True
            elif at is None and (outbox.HOLD <= 0 or not box.usable):
                direct = True
                detail = admin.delivery(one, now.timestamp())
                with contextlib.suppress(OutboxError):
                    box.erase(ident, session.name)
                admin.runtime.history.event("message_sent", user, detail, actor=session.name)
            else:
                keep(session, fields, checked=False)
                box.leave(ident, at or time.time() + outbox.HOLD, held=at is None, approved=approved)
                if at is not None:
                    to = {"one": "", "everyone": "to everyone, "}.get(one.to, "to consoles chosen by telemetry, ")
                    detail = f"{to}for {datetime.fromtimestamp(at, UTC):%Y-%m-%d %H:%M} UTC"
                    admin.runtime.history.event("message_scheduled", user, detail, actor=session.name)
        except OutboxError as error:
            raise composer.ComposeError(str(error)) from error
        if at is not None:
            return "/messages/outbox?m=scheduled"
        said = f"?m={'goes_on' if fields.get('go_on') else 'message_sent'}" if direct else ""
        return (f"/messages/with/{user}" if user else "/messages/sent") + said

    def aside(
        request: Request, session: Session, fields: dict[str, str], again: Callable[..., Response]
    ) -> Response | None:
        """The buttons of the editor that send nothing to others; None for the one that does."""
        store = admin.runtime.messages
        opened, kept = fields.pop("open", ""), fields.pop("keep", "")
        as_template, trying = fields.pop("as_template", ""), fields.pop("try", "")
        fields.setdefault("client_id", secrets.token_urlsafe(18))
        try:
            if opened or kept:  # `open`: an answer begun in a conversation goes on in the editor
                if not outbox.something(fields):
                    if opened:
                        return redirect(f"/messages/new?{urlencode({'to': fields.get('user', '')})}", request)
                    raise composer.ComposeError("Write a title or a text first.", "body")
                keep(session, fields)
                return redirect(
                    f"/messages/new?draft={fields['client_id']}" + ("" if opened else "&m=draft_kept"), request
                )
            if as_template and store is not None:
                composer.keep_image(admin.lantern, fields)
                if not outbox.something(fields):
                    raise composer.ComposeError("Write a title or a text first.", "body")
                name = " ".join(fields.pop("template_name", "").split())
                if (problem := store.templates.keep(name, fields, admin.tr(request))) is not None:
                    raise composer.ComposeError(problem, "template_name")
                return again(form=fields, said=admin.tr(request)("Kept as a template: {name}", name=name))
        except (composer.ComposeError, OutboxError) as error:
            wrong = error if isinstance(error, composer.ComposeError) else composer.ComposeError(str(error))
            return again(form=fields, status=400, wrong=wrong)
        return try_message(request, session, fields, again) if trying else None

    @router.post("/messages/draft")
    async def messages_draft(request: Request) -> Response:
        """What is being written, kept as one types: its new revision, and the name of its image."""
        session, fields, refused = await authed(request)
        store = admin.runtime.messages
        if refused is not None or session is None or store is None:
            return refused or Response(status_code=404, headers=_HEADERS)
        status, said = 200, dict[str, Any](revision=0, image="")
        try:
            if outbox.something(fields) or fields.get("image_data"):
                said["revision"] = keep(session, fields)
                said["image"] = fields.get("image", "")
            else:  # all of it was erased: there is nothing to keep
                store.outbox.erase(fields.get("client_id", ""), session.name)
        except (OutboxError, composer.ComposeError) as error:
            status, said = 409, {"error": admin.tr(request)(str(error))}
        return Response(json.dumps(said), status, media_type="application/json", headers=_HEADERS)

    @router.get("/messages/outbox")
    async def messages_outbox(request: Request) -> Response:
        """The drafts of the operator, and what waits or did not leave, whoever wrote it."""
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        store, t, q = admin.runtime.messages, admin.tr(request), request.query_params
        done, fragment = _DONE.get(q.get("m", "")), bool(q.get("fragment"))
        box = store.outbox if store is not None else None
        items = [*box.missed(), *box.waiting(), *box.drafts(session.name)] if box is not None else []
        late = q.get("m") == "too_late"
        return admin.page(
            request,
            "_outbox.html" if fragment else "outbox.html",
            session,
            active="messages-outbox",
            on=store is not None,
            usable=box is not None and box.usable,
            list=outgoing.listing(outgoing.rows(items, t), q, t),
            templates=store.templates.every(t) if store is not None else [],
            changed=store.templates.changed if store is not None else False,
            days=admin.config.messages.days,
            message=t(done) if done and not late else None,
            error=t(done) if done and late else None,
        )

    @router.get("/messages/leaving")
    async def messages_leaving(request: Request) -> Response:
        """What the operator just sent: whether it still waits (``held``) or did not leave (``missed``)."""
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return Response(status_code=401, headers=_HEADERS)
        box = admin.runtime.messages.outbox if admin.runtime.messages is not None else None
        found = {
            "held": [one.id for one in box.held(session.name)] if box is not None else [],
            "missed": [one.id for one in box.missed()] if box is not None else [],
        }
        return Response(json.dumps(found), media_type="application/json", headers=_HEADERS)

    @router.get("/messages/outbox/{ident}")
    async def messages_waiting(ident: str, request: Request) -> Response:
        """A message that waits, or that did not leave, as it was written."""
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        store, t = admin.runtime.messages, admin.tr(request)
        one = store.outbox.get(ident) if store is not None else None
        if store is None or one is None:
            return redirect("/messages/outbox?m=draft_gone", request)
        if one.leaves is None:
            return redirect(f"/messages/new?draft={ident}", request)
        form = form_of(store, one)
        now = datetime.now(UTC)
        view = targeting.read_aim(one.fields, now.date()) if one.to == "consoles" else None
        return admin.page(
            request,
            "outbox_message.html",
            session,
            active="messages-outbox",
            row=outgoing.rows([one], t)[0],
            view=view,
            why=t(one.missed),
            **composing(request, form),
            **looking(form | {"leaves": ""}),
        )

    @router.post("/messages/outbox/stop")
    async def messages_unsend(request: Request) -> Response:
        """It does not leave: a draft again, of the operator who stopped it."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        store, ident = admin.runtime.messages, fields.get("id", "")
        one = store.outbox.get(ident) if store is not None else None
        if store is None or one is None or (one.leaves is not None and not store.outbox.stop(ident, session.name)):
            return redirect("/messages/outbox?m=too_late", request)
        if one.waits and not one.held:
            user = one.fields.get("user", "") if one.to == "one" else ""
            admin.runtime.history.event("message_stopped", user, actor=session.name)
        return redirect(f"/messages/new?draft={ident}" + ("&m=stopped" if one.waits else ""), request)

    @router.post("/messages/outbox/send")
    async def messages_send_now(request: Request) -> Response:
        """What waits for its time, or did not leave, leaves now: with the same seconds to cancel it."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        store, ident = admin.runtime.messages, fields.get("id", "")
        one = store.outbox.get(ident) if store is not None else None
        if one is not None and one.held:  # pressed twice
            return redirect("/messages/outbox", request)
        at = time.time() + max(0.0, outbox.HOLD)
        if store is None or one is None or one.leaves is None:
            return redirect("/messages/outbox?m=too_late", request)
        if not store.outbox.leave(ident, at, held=True, owner=session.name):
            return redirect("/messages/outbox?m=too_late", request)
        return redirect("/messages/outbox", request)

    @router.post("/messages/outbox/erase")
    async def messages_erase(request: Request) -> Response:
        """A draft of the operator, or a message that did not leave. The editor sends its whole form."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        store, ident = admin.runtime.messages, fields.get("id") or fields.get("client_id", "")
        with contextlib.suppress(OutboxError):
            if store is not None:
                store.outbox.erase(ident, session.name)
        return redirect("/messages/outbox?m=draft_erased", request)

    @router.post("/messages/templates")
    async def messages_templates(request: Request) -> Response:
        """Removes a template (``remove``), or puts back those the bridge comes with."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        store, key = admin.runtime.messages, fields.get("remove", "")
        problem = None
        if store is not None:
            problem = store.templates.remove(key) if key else store.templates.restore()
        if problem is not None:
            log.warning("the templates of messages were not changed")
        said = "" if problem else "?m=template_removed" if key else "?m=templates_restored"
        return redirect(f"/messages/outbox{said}#templates", request)

    @router.get("/messages")
    async def messages_get(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return messages_page(request, session)

    @router.get("/messages/new")
    async def message_new(request: Request) -> Response:
        """The editor, for everyone or for the account `to`: blank, from a `template`, or on a `draft`."""
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        store, q = admin.runtime.messages, request.query_params
        if store is not None and (ident := q.get("draft", "")):
            one = store.outbox.get(ident)
            if one is None or (one.leaves is None and one.owner != session.name):
                return redirect("/messages/outbox?m=draft_gone", request)
            if one.leaves is not None:
                return redirect(f"/messages/outbox/{ident}", request)
            if one.to == "consoles":
                aim = dataclasses.replace(targeting.read_aim(one.fields, datetime.now(UTC).date()), draft=ident)
                said = f"&m={done}" if (done := q.get("m", "")) in _DONE else ""
                return redirect(f"/messages/consoles{aim.query()}&step=write{said}", request)
            return writing_page(request, session, form_of(store, one))
        name = q.get("to", "")
        person = {"to": "one", "user": name} if name in users() else {}
        about = {"title": title} if (title := q.get("title", "").strip()[:120]) else {}
        return writing_page(request, session, started(request) | about | person)

    def started(request: Request) -> dict[str, str]:
        """What the `template` of the address begins a message with."""
        store, key = admin.runtime.messages, request.query_params.get("template", "")
        found = store.templates.get(key, admin.tr(request)) if store is not None and key else None
        return dict(found.fields) if found is not None else {}

    @router.post("/messages/new")
    async def message_write(request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        if admin.runtime.messages is None:
            return writing_page(request, session, status=409)
        answer = aside(request, session, fields, partial(writing_page, request, session))
        if answer is not None:
            return answer
        try:
            if fields.get("to") == "one" and fields.get("user", "") not in users():
                raise composer.ComposeError("Choose who receives it.", "user")
            if fields.get("to") != "one":  # a person chosen, then everyone
                fields.pop("user", None)
            return redirect(dispatch(session, fields), request)
        except composer.ComposeError as error:
            return writing_page(request, session, fields, 400, error)

    def try_message(
        request: Request, session: Session, fields: dict[str, str], again: Callable[..., Response]
    ) -> Response:
        """The message to one account alone, the operator's own: the form comes back as it was (`again`)."""
        name = fields.get("try_on", "")
        wrong: composer.ComposeError | None
        if name in trial_accounts():
            wrong = send(session, fields, name, trial=True)
        else:
            wrong = composer.ComposeError("Choose your account in the list.", "try_on")
        if wrong is not None:
            return again(form=fields, status=400, wrong=wrong)
        response = again(form=fields, tried=name)
        response.set_cookie(
            _TRIAL_COOKIE,
            name,
            max_age=365 * 86400,
            path="/admin/messages",
            samesite="strict",
            httponly=True,
            secure=admin.secure(request),
        )
        return response

    @router.get("/messages/sent")
    async def messages_sent(request: Request) -> Response:
        """What was sent to everyone or to consoles chosen, and what came back of it; `of`: the one shown whole, the
        newest otherwise."""
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return await apart(partial(sent_page, request, session))

    def sent_page(request: Request, session: Session) -> Response:
        store, q = admin.runtime.messages, request.query_params
        said, of = said_by(store) if store is not None else ([], {})
        listed: Listing[list[StoredMessage]] = arrange(
            said, q, "/admin/messages/sent", {}, text=lambda g: g[0].body, per_page=views.PER_PAGE
        )
        shown_rows, people = listed.rows, users()
        opened = one_of(said, q.get("of", ""))
        group = opened or (shown_rows[0] if shown_rows else None)
        chosen = group[0] if group else None
        kept = {one.id: one for one in store.sendings.every()} if store is not None and chooses() else {}
        ours = {g[0].id: kept[of[g[0].id]] for g in [*shown_rows, group or []] if g and of.get(g[0].id) in kept}
        mine = ours.get(chosen.id) if chosen is not None else None
        whole = followed(store, group, people, mine) if store is not None and group else None
        records, reminded = admin.lantern.telemetry, []
        if store is not None and group and records is not None and chooses():
            back = reminders.echo(store, group, store.targets())
            reminded = targeting.remind(records, readers(), back, datetime.now(UTC), views=admin.config.messages.views)
        became: dict[str, effects.Effect | None] = {}
        names: dict[str, str] = {}
        going = [one for one in kept.values() if one.goes_on]
        if store is not None and records is not None and (going or ours):
            now, shelf = datetime.now(UTC), telemetry.Shelf.of(admin.runtime.projection)
            consoles = fleet.units(records, targeting.USE, now, shelf, shared_downloads())
            by_key, targets = {u.key: u for u in consoles}, store.targets()
            for g in [*shown_rows, group or []]:
                if g and (one := ours.get(g[0].id)) is not None:
                    became[g[0].id] = effects.effect(one.rule, g, targets, by_key, now)
            arrivals = Arrivals(admin.runtime.history, admin.runtime.projection)
            for one in (*going, *([mine] if mine is not None else [])):
                names |= fleet.choices(one.rule, consoles, shelf, arrivals).names
        mailed, posting = mailed_of(said, of, [*shown_rows, group or []])
        done = _DONE.get(q.get("m", ""))
        return admin.page(
            request,
            "_sent.html" if q.get("fragment") else "sent.html",
            session,
            active="messages-sent",
            message=admin.tr(request)(done) if done else None,
            going=going[::-1],
            mailed=mailed,
            posting=posting,
            became=became,
            mine=mine,
            choices={"names": names},
            on=store is not None,
            views=admin.config.messages.views,
            rows=[views.follow(store, g[0], people, *g[1:]) for g in shown_rows] if store is not None else [],
            whole=whole,
            opened=chosen.id
            if opened and chosen is not None
            else "",  # the newest stays the newest when one more leaves
            reminders=reminded,
            reminds=chooses(),
            shown={**dataclasses.asdict(chosen), "image": {"sha256": chosen.image} if chosen.image else None}
            if chosen is not None
            else None,
            list=listed,
            few=views.FEW,
            days=admin.config.messages.days,
            **composing(request, None),
        )

    def one_of(said: list[list[StoredMessage]], ident: str) -> list[StoredMessage] | None:
        """The sending a message is of; None once it is erased."""
        return next((g for g in said if any(m.id == ident for m in g)), None)

    def followed(
        store: BridgeMessages, group: list[StoredMessage], people: Mapping[str, User], mine: Sending | None
    ) -> views.Sent:
        """A sending and its accounts, without the names no page may say. `mine`: how its consoles were chosen."""
        needs = effects.shares(mine.rule if mine is not None else None)
        hidden = targeting.unnamed(admin.lantern.telemetry, group, store.targets(), needs)
        return views.follow(store, group[0], people, *group[1:], unnamed=hidden)

    @router.get("/messages/sent/{ident}")
    async def messages_readers(request: Request, ident: str) -> Response:
        """The accounts a message was sent to: who saw it, and who answered what."""
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return await apart(partial(readers_page, request, session, ident))

    def readers_page(request: Request, session: Session, ident: str) -> Response:
        store, q, t = admin.runtime.messages, request.query_params, admin.tr(request)
        said, of = said_by(store) if store is not None else ([], {})
        group = one_of(said, ident)
        if store is None or group is None:
            return redirect("/messages/sent", request)
        sending = of.get(group[0].id)
        mine = next((one for one in store.sendings.every() if one.id == sending), None) if chooses() else None
        whole = followed(store, group, users(), mine)
        seen, asks = admin.config.messages.views, whole.asks is not None
        if not (seen or asks):  # nothing is known of any of them
            return redirect(f"/messages/sent?of={ident}", request)
        columns: dict[str, Column[views.Reader]] = {"account": Column(t("Account"), lambda r: r.user)}
        kinds: list[tuple[str, str, Callable[[views.Reader], bool]]] = []
        if seen:
            columns["seen"] = Column(t("Seen"), lambda r: r.seen, down=True)
            kinds += [
                ("seen", t("Seen"), lambda r: r.state == views.SEEN),
                ("not_yet", t("Not seen yet"), lambda r: r.state == views.NOT_YET),
                ("unknown", t("Not known whether they saw it"), lambda r: r.state in (views.LATER, views.UNSHARED)),
            ]
        if asks:
            columns["answer"] = Column(t("Answer"), lambda r: r.answer)
            kinds += [
                ("answered", t("With an answer"), lambda r: r.answer is not None),
                ("silent", t("Without an answer"), lambda r: r.answer is None),
            ]
        named = [r for r in whole.readers if r.named]
        listed = arrange(
            named,
            q,
            f"/admin/messages/sent/{ident}",
            columns,
            default="account",
            text=lambda r: f"{r.user} {r.answer or ''}",
            kinds=kinds,
        )
        return admin.page(
            request,
            "_sent_readers.html" if q.get("fragment") else "sent_readers.html",
            session,
            active="messages-sent",
            list=listed,
            whole=whole,
            views=seen,
            hidden=len(whole.readers) - len(named),
        )

    def mailed_of(
        said: list[list[StoredMessage]], of: Mapping[str, str], shown: list[list[StoredMessage]]
    ) -> tuple[dict[str, Mailing], list[tuple[Mailing, str, int]]]:
        """How far the e-mails of the messages shown are, by the id of the first of each, then those still on their
        way, whichever they are: with the title of their message, and how many days they take."""
        group = admin.runtime.group_mail
        if group is None:
            return {}, []
        ident = {g[0].id: of.get(g[0].id) or g[0].client_id or "" for g in said}
        titles = {ident[g[0].id]: views.first_words(g[0]) for g in said}
        with contextlib.suppress(sqlite3.Error):
            found = group.progress({ident[g[0].id] for g in shown if g})
            leaving = [(one, titles.get(one.id, ""), group.days(one)) for one in group.running()]
            return {g[0].id: found[ident[g[0].id]] for g in shown if g and ident[g[0].id] in found}, leaving
        return {}, []

    def stop_mailing(ident: str, session: Session) -> bool:
        """Nobody else gets the e-mail of a message. Whether anybody still waited for it."""
        group, one = admin.runtime.group_mail, None
        with contextlib.suppress(*MAIL_FAILS):
            one = group.stop(ident) if group is not None else None
        if one is None or not one.out:
            return False
        detail = f"by e-mail: {one.sent} of {one.total}"
        admin.runtime.history.event("mailing_stopped", "", detail, actor=session.name)
        return True

    @router.get("/messages/consoles")
    async def messages_consoles(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return await apart(partial(choosing_page, request, session))

    def choosing_page(request: Request, session: Session) -> Response:
        asked = request.query_params
        aim, problem = targeting.read_aim(asked, datetime.now(UTC).date()), ""
        if "field" in asked or "message" in asked:
            try:
                shelf = telemetry.Shelf.of(admin.runtime.projection)
                newest = fleet.newest_here(shelf, Arrivals(admin.runtime.history, admin.runtime.projection))
                row = reminders.condition(asked) or fleet.typed(asked, newest)
                rule = fleet.with_condition(aim.rule, row, either=asked.get("join") == "or", fields=aim.fields)
                return redirect("/messages/consoles" + aim.query(rule=rule), request)
            except RuleError as error:
                problem = refused_filter(error)
        writing, store, form = asked.get("step") == "write", admin.runtime.messages, None
        one = store.outbox.get(aim.draft) if store is not None and aim.draft else None
        if store is not None and one is not None and one.leaves is None and one.owner == session.name:
            form = form_of(store, one) if writing else None
        elif aim.draft:  # sent or erased since
            aim = dataclasses.replace(aim, draft="")
        return consoles_page(request, session, aim, writing=writing, problem=problem, form=form or started(request))

    @router.post("/messages/consoles")
    async def messages_to_consoles(request: Request) -> Response:
        """Writes to the consoles that were on the page, and to no other: when the list is not the same any more, it is
        shown again instead."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        now, records, store = datetime.now(UTC), admin.lantern.telemetry, admin.runtime.messages
        aim, go_on = targeting.read_aim(fields, now.date()), bool(fields.get("go_on"))
        if records is None or store is None or not chooses():
            return consoles_page(request, session, aim, status=409)
        if store.outbox.get(ident := fields.get("client_id", "")) is not None:
            aim = dataclasses.replace(aim, draft=ident)
        answer = aside(request, session, fields, partial(consoles_page, request, session, aim, writing=True))
        if answer is not None:
            return answer
        status, approved = 409, None
        try:
            if aim.odd or aim.rule is None:
                raise composer.ComposeError(_NOT_THE_SAME)
            waits = (one := store.outbox.get(ident)) is not None and one.waits
            if fields.get("leaves") != "later" and not waits:
                found = await apart(partial(admin.delivery.chosen, aim, now))
                if fields.get("mark") != found.mark or not (found.chosen or go_on):
                    raise composer.ComposeError(_NOT_THE_SAME)
                approved = frozenset(mark_of(ident, name) for name in found.users)
            status = 400
            if go_on:
                admin.delivery.goes_on(aim, fields, ident)
            return redirect(dispatch(session, fields, approved), request)
        except composer.ComposeError as error:
            again = partial(consoles_page, request, session, aim, writing=True, status=status, wrong=error, form=fields)
            return await apart(again)

    @router.post("/messages/sent/stop")
    async def messages_stop(request: Request) -> Response:
        """A message that goes on stops: nobody else receives it."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        store, ident = admin.runtime.messages, fields.get("id", "")
        one = next((s for s in store.sendings.going_on() if s.id == ident), None) if store is not None else None
        if store is not None and one is not None and store.sendings.end(ident):
            detail = f"stopped, accounts: {len(store.sendings.marks(ident))}"
            admin.runtime.history.event("sending_ended", "", detail, actor=session.name)
            stop_mailing(ident, session)
        return redirect("/messages/sent?m=sending_stopped", request)

    @router.post("/messages/sent/mail/stop")
    async def messages_mail_stop(request: Request) -> Response:
        """The e-mails of a message stop; the message itself stays where it is."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        await apart(partial(stop_mailing, fields.get("id", ""), session))
        return redirect("/messages/sent?m=mailing_stopped", request)

    @router.post("/messages/mail")
    async def messages_mail(request: Request) -> Response:
        """The e-mail of the message being written, as the operator would get it: nothing leaves."""
        session, fields, refused = await authed(request)
        store, group = admin.runtime.messages, admin.runtime.group_mail
        if refused is not None or session is None or store is None or group is None:
            return refused or Response(status_code=404, headers=_HEADERS)
        with contextlib.suppress(composer.ComposeError):
            composer.keep_image(admin.lantern, fields)
        size = admin.lantern.message_limits.size
        draft = composer.look(fields, admin.lantern.message_parts, admin.shelf(), size).draft
        image = store.image_data(name) if (name := fields.get("image", "")) else None
        letter = group.show(draft, image, trial_of(request, session) or session.name, admin.lang(request))
        html = letter.html
        for name, data in letter.images.items():
            shown = f"data:image/{mail_ways.picture_kind(data)};base64,{base64.b64encode(data).decode()}"
            html = html.replace(f"cid:{name}", shown)
        policy = "default-src 'none'; img-src data:; style-src 'unsafe-inline'; frame-ancestors 'none'; sandbox"
        return HTMLResponse(html, headers={**_HEADERS, "Content-Security-Policy": policy})

    @router.post("/messages/preview")
    async def messages_preview(request: Request) -> Response:
        """The message being written, as an app that knows all of it may show it; nothing is kept."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None or admin.runtime.messages is None:
            return refused or Response(status_code=404, headers=_HEADERS)
        fields["image"] = ""  # the page draws the image itself: it was not sent yet
        return admin.page(request, "_preview.html", session, **composing(request, fields), **looking(fields))

    @router.get("/messages/find")
    async def messages_find(request: Request) -> Response:
        """The games or the homebrew a button may open, for what is typed so far."""
        _, _, refused = await authed(request)
        if refused is not None:
            return Response(status_code=401, headers=_HEADERS)
        q = request.query_params
        rows = admin.shelf().find(q.get("kind", ""), q.get("q", ""), admin.tr(request))
        return Response(json.dumps(rows), media_type="application/json", headers=_HEADERS)

    @router.get("/messages/image/{sha256}")
    async def messages_image(sha256: str, request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return picture(Desk.operators(admin.lantern).image(sha256) if admin.runtime.messages is not None else None)

    def give(session: Session, fields: dict[str, str], scope: str) -> int:
        """Gives `scope` to the accounts ticked, and says to how many."""
        accounts = admin.lantern.accounts
        given = [a["name"] for a in without(scope, session) if fields.get(f"give.{a['name']}")]
        for name in given:
            if accounts is not None and (user := accounts.user(name)) is not None:
                people.change_account(
                    accounts,
                    admin.runtime,
                    user,
                    scopes=(*user.scopes, scope),
                    role=session.role,
                    actor=session.name,
                    detail=f"right added: {scope}",
                )
        log.info("%d accounts were given the right %s", len(given), scope)
        return len(given)

    @router.post("/config/services/rights")
    async def play_time_rights(request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        if not give(session, fields, "groups"):
            return redirect("/config/services#rights", request)
        return redirect("/config/services?m=play_time_rights", request)

    @router.post("/messages/rights")
    async def messages_rights(request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        if not give(session, fields, "messages"):
            return messages_page(request, session, 400, admin.tr(request)("Tick at least one account."))
        return redirect("/messages?m=message_rights", request)

    # -- the games people ask for ----------------------------------------------------

    def requests_page(
        request: Request,
        session: Session,
        *,
        status: int = 200,
        error: str | None = None,
        typed: tuple[str, str] = ("", ""),
        name: str = "",
    ) -> Response:
        """The requests of everybody, or on their own page those of the account `name`. `typed`: the word of a refusal
        that was not sent, given back with the first request it was for."""
        t, people, store = admin.tr(request), users(), admin.runtime.asks
        if name and (name not in people or store is None):
            return Response("No such account.", 404, headers=_HEADERS)
        found = wishes.rows(admin.runtime, store.requests(name or None) if store is not None else [], people)
        if name and store is not None:
            found = wishes.shared(found, store.requests(), name, admin.runtime.shares.accounts())
        fragment = bool(request.query_params.get("fragment")) and request.method == "GET"
        done = _DONE.get(request.query_params.get("m", ""))
        template, more = "_requests.html" if fragment else "requests.html", {"active": "requests"}
        if name:
            template, more = "account_requests.html", {"active": "accounts", "tab": "requests", **about_account(name)}
        return admin.page(
            request,
            template,
            session,
            status=status,
            on=store is not None,
            list=None if name else wishes.listing(found, request.query_params, t),
            waiting=[r for r in found if r.ask.status == OPEN] if name else [],
            answered=[r for r in found if r.ask.status != OPEN] if name else [],
            person=name,
            longest=wishes.WORD,
            writes=admin.runtime.messages is not None and may(session.role, "GET", "/admin/messages/new"),
            typed=typed,
            message=t(done) if done else None,
            error=error,
            **more,
        )

    def about_account(name: str) -> dict[str, Any]:
        """What the head of the pages of one account says of it."""
        accounts = admin.lantern.accounts
        devices = accounts.devices(name) if accounts is not None else []
        return {
            "account": users()[name],
            "held": account_values(users()[name]),
            "messages": admin.runtime.messages is not None,
            "last": max((at for d in devices if (at := last_used(d)) is not None), default=None),
            "cared": admin.runtime.family.care(users()[name]),
        }

    @router.get("/requests")
    async def requests_get(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return requests_page(request, session)

    @router.get("/accounts/{account}/requests")
    async def account_requests(account: str, request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return requests_page(request, session, name=account)

    @router.post("/requests")
    async def requests_answer(request: Request) -> Response:
        """Says that a game was added, or no, to everybody a line of the page names: the requests of `ids`. From the
        page of an account (`user`), to that person alone."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        store, user = admin.runtime.asks, fields.get("user", "")
        verdict, word = fields.get("answer", ""), " ".join(fields.get("reason", "").split())
        if store is None or verdict not in (DONE, DECLINED) or (user and user not in users()):
            return Response("No such request.", 404, headers=_HEADERS)
        ids = [i for i in fields.get("ids", "").split(",") if i]
        if len(word.encode()) > REASON_BYTES:
            text = admin.tr(request)("Write {count} characters at most.", count=wishes.WORD)
            return requests_page(
                request, session, status=400, error=text, typed=(ids[0] if ids else "", word), name=user
            )
        mine = {r.id for r in store.requests(user or None)}
        told = people.answer_requests(
            admin.lantern, admin.runtime, [i for i in ids if i in mine], verdict, word, actor=session.name
        )
        said = "request_gone" if not told else "request_added" if verdict == DONE else "request_declined"
        near = (
            f"#ask-{quote(line)}" if (line := fields.get("near", "")) else "#content"
        )  # the reader goes on from there
        if user:
            return redirect(f"/accounts/{user}/requests?m={said}{near}", request)
        kept = {k: v for k in ("q", "sort", "page") if (v := fields.get(k, ""))}
        return redirect("/requests?" + urlencode({**kept, "m": said}) + near, request)

    # -- the backups of the consoles' apps ------------------------------------------

    def app_backups_page(
        request: Request, session: Session | None, status: int = 200, error: str | None = None
    ) -> Response:
        if session is None:
            return redirect("/login", request)
        store = admin.space.accounts.app_backups if admin.space is not None else None
        held, t = store.held() if store is not None else [], admin.tr(request)
        done = _DONE.get(request.query_params.get("m", ""))
        return admin.page(
            request,
            "app_backups.html",
            session,
            status=status,
            active="app-backups",
            usable=store is not None,
            on=admin.config.app_backups.enabled,
            limits=admin.config.app_backups,
            list=arrange(
                held,
                request.query_params if request.method == "GET" else {},
                "/admin/app-backups",
                {
                    "name": Column(t("Account"), lambda line: line.user),
                    "last": Column(t("Last received"), lambda line: line.last, down=True),
                    "count": Column(t("Backups"), lambda line: line.count, down=True),
                    "size": Column(t("Size"), lambda line: line.size, down=True),
                },
                default="-size",
                text=lambda line: line.user,
            ),
            total=sum(line.size for line in held),
            known={u.name for u in accounts.users()} if (accounts := admin.lantern.accounts) is not None else set(),
            without=without("app_backups", session),
            message=admin.tr(request)(done) if done else None,
            error=error,
        )

    @router.get("/app-backups")
    async def app_backups_get(request: Request) -> Response:
        session, _, refused = await authed(request)
        return refused if refused is not None else app_backups_page(request, session)

    @router.post("/app-backups/rights")
    async def app_backups_rights(request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        if not give(session, fields, "app_backups"):
            return app_backups_page(request, session, 400, admin.tr(request)("Tick at least one account."))
        return redirect("/app-backups?m=app_backup_rights", request)

    @router.post("/app-backups/erase")
    async def app_backups_erase(request: Request) -> Response:
        """All that one account keeps, the account staying as it is; or what is left of an account that is gone."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        name, t = fields.get("user", ""), admin.tr(request)
        store = admin.space.accounts.app_backups if admin.space is not None else None
        user = accounts.user(name) if (accounts := admin.lantern.accounts) is not None else None
        if store is None or (user is None and not any(line.user == name for line in store.held())):
            return Response("No such account.", 404, headers=_HEADERS)

        def back(status: int, error: str) -> Response:
            if user is None:
                return app_backups_page(request, session, status, error)
            return account_view(request, session, name, status=status, error=error)

        if user is not None and (held_more := stronger(session, user)) is not None:
            return back(403, t(held_more))
        try:
            count = store.erase(name)
        except (ProblemError, DocumentError, OSError) as error:
            log.error("the app backups of %s could not be erased: %s", _log_safe(name), type(error).__name__)
            return back(503, t("The app backups could not be erased. The log says more."))
        log.info("the app backups of %s were erased from the pages (%d)", _log_safe(name), count)
        if user is None:
            return redirect("/app-backups?m=app_backups_erased", request)
        if count:
            admin.runtime.history.event("account_changed", name, f"app backups erased: {count}", actor=session.name)
        return redirect(f"/accounts/{name}?m=app_backups_erased", request)

    # -- what the consoles say of themselves --------------------------------------------

    # -- the consoles as a whole ----------------------------------------------------------

    def refused_filter(error: RuleError) -> str:
        full = error.code in ("too_many", "too_long", "too_deep")
        return "full" if full else "window" if error.code == "window" else "unread"

    def write_to(view: fleet.View, today: date) -> str:
        """Where the filters of a page of statistics choose whom to write to."""
        return targeting.address(view.rule, today) if view.rule is not None and chooses() else ""

    def statistics_view(request: Request, path: str, now: datetime) -> tuple[fleet.View, str, Arrivals] | Response:
        """The view of the address, and why the filter just typed cannot be added; one that can is, by its address."""
        asked = request.query_params
        arrivals = Arrivals(admin.runtime.history, admin.runtime.projection)
        view = fleet.read_view(asked, now.date(), arrivals.find)
        if "field" not in asked:
            return view, "", arrivals
        try:
            shelf = telemetry.Shelf.of(admin.runtime.projection)
            rule = fleet.with_condition(view.rule, fleet.typed(asked, fleet.newest_here(shelf, arrivals)))
        except RuleError as error:
            return view, refused_filter(error), arrivals
        return redirect(path + view.query(rule=rule), request)

    def shared_downloads() -> Downloads | None:
        """What the consoles downloaded, for those whose user agreed to it; None while no list of it is kept."""
        accounts, diary = admin.lantern.accounts, admin.runtime.diary
        return Downloads(diary, accounts) if accounts is not None and diary.on else None

    def versions(arrivals: Arrivals, units: list[fleet.Unit], now: datetime) -> list[Arrival]:
        """The versions "since a version" offers: the last to come, and those of the games these consoles have."""
        held = {id_ for unit in units for id_ in unit.titles or ()}
        return arrivals.latest(held, now=now, days=fleet.KEEP_DAYS - 1)

    @router.get("/statistics")
    async def statistics(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return await apart(partial(answers_page, request, session))

    def answers_page(request: Request, session: Session) -> Response:
        """Who downloads what, when and from where, and what is missing. It takes the period of the other pages and
        keeps their filters for them: what left the server is not known by firmware nor by game."""
        now = datetime.now(UTC)
        read = statistics_view(request, "/statistics", now)
        if isinstance(read, Response):
            return read
        view, _, arrivals = read
        records = admin.lantern.telemetry if admin.config.telemetry.enabled else None
        shelf = telemetry.Shelf.of(admin.runtime.projection)
        units = fleet.units(records, "statistics", now, shelf, shared_downloads()) if records is not None else []
        accounts = admin.lantern.accounts
        paired = {d.id: (d.device, d.user) for d in accounts.devices()} if accounts is not None else {}
        found = answers.answer(view, admin.runtime, units, shelf, named=paired.get, today=now.date())
        return admin.page(
            request,
            "statistics.html",
            session,
            active="statistics",
            tab="answers",
            where="/admin/statistics",
            on=records is not None,
            # Nothing left yet, and nothing was asked: a period would only choose among nothing
            bare=not found.sent and not request.url.query,
            view=view,
            all=found,
            asks=records is not None and DOWNLOADS in records.settings.uses and admin.runtime.diary.on,
            zone=words.zone(now.timestamp()),
            titles=admin.runtime.browser.catalog().titles,
            icons=icons_of(pick.id for pick in found.what),
            today=now.date(),
            oldest=now.date() - timedelta(days=fleet.KEEP_DAYS - 1),
            periods=fleet.PERIODS,
            versions=versions(arrivals, units, now),
        )

    @router.get("/statistics/fleet")
    async def statistics_fleet(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return await apart(partial(fleet_page, request, session))

    def fleet_page(request: Request, session: Session) -> Response:
        now = datetime.now(UTC)
        read = statistics_view(request, "/statistics/fleet", now)
        if isinstance(read, Response):
            return read
        view, error, arrivals = read
        records = admin.lantern.telemetry if admin.config.telemetry.enabled else None
        shelf = telemetry.Shelf.of(admin.runtime.projection)
        narrow = view.rule is not None
        units = (
            fleet.units(records, "statistics", now, shelf, shared_downloads(), histories=narrow)
            if records is not None
            else []
        )
        if narrow:
            figures = fleet.filtered(view, units, now, admin.runtime.counts)
        else:
            live = (now.date(), fleet.census(units)) if records is not None else None
            figures = fleet.overview(view, admin.runtime.counts, live)
        return admin.page(
            request,
            "statistics_fleet.html",
            session,
            active="statistics",
            tab="fleet",
            where="/admin/statistics/fleet",
            on=records is not None,
            # Nobody to count, and nothing was asked: a period and filters would only choose among nothing
            bare=not units and not request.url.query and not any(bar.total for bar in figures.bars),
            view=view,
            error=error,
            choices=fleet.choices(view.rule, units, shelf, arrivals),
            all=figures,
            # The filters judge today: the figure of another day would lead to other consoles
            lead=fleet.leads(view, units) if records is not None and figures.day == now.date() else (lambda _: ""),
            today=now.date(),
            oldest=now.date() - timedelta(days=fleet.KEEP_DAYS - 1),
            periods=fleet.PERIODS,
            versions=versions(arrivals, units, now),
            keep=fleet.KEEP_DAYS,
            write_to=write_to(view, now.date()),
            paired=len(admin.consoles()),
        )

    @router.get("/statistics/games")
    async def statistics_games(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return await apart(partial(games_page, request, session))

    def games_page(request: Request, session: Session) -> Response:
        now = datetime.now(UTC)
        read = statistics_view(request, "/statistics/games", now)
        if isinstance(read, Response):
            return read
        view, error, arrivals = read
        records = admin.lantern.telemetry if admin.config.telemetry.enabled else None
        shelf = telemetry.Shelf.of(admin.runtime.projection)
        units = fleet.units(records, "statistics", now, shelf, shared_downloads()) if records is not None else []
        chosen, unknown = fleet.choose(view.rule, units, now)
        if view.rule is not None:
            figures = fleet.behind_now(view, chosen, now)
        else:
            live = (now.date(), fleet.census(units)) if records is not None else None
            figures = fleet.behind(view, admin.runtime.counts, live)
        return admin.page(
            request,
            "statistics_games.html",
            session,
            active="statistics",
            tab="games",
            where="/admin/statistics/games",
            on=records is not None,
            view=view,
            error=error,
            choices=fleet.choices(view.rule, units, shelf, arrivals),
            write_to=write_to(view, now.date()),
            kept=len(chosen),
            counted=len(units),
            unknown=unknown,
            all=figures,
            shelves=fleet.shelves(view, chosen, shelf),
            lead=fleet.leads(view, units) if records is not None and figures.day == now.date() else (lambda _: ""),
            path=fleet.paths(view, now.date()),
            known=admin.runtime.diary.whole_since(),
            today=now.date(),
            oldest=now.date() - timedelta(days=fleet.KEEP_DAYS - 1),
            periods=fleet.PERIODS,
            versions=versions(arrivals, units, now),
            keep=fleet.KEEP_DAYS,
        )

    @router.get("/statistics/play")
    async def statistics_play(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return await apart(partial(play_page, request, session))

    def play_page(request: Request, session: Session) -> Response:
        now = datetime.now(UTC)
        read = statistics_view(request, "/statistics/play", now)
        if isinstance(read, Response):
            return read
        view, error, arrivals = read
        records = admin.lantern.telemetry if admin.config.telemetry.enabled else None
        shelf = telemetry.Shelf.of(admin.runtime.projection)
        downloads = shared_downloads()
        counted, seen = (
            fleet.units(records, use, now, shelf, downloads, histories=True) if records is not None else []
            for use in ("statistics", "view")
        )
        known = play_time.known_from(counted, now.date())
        return admin.page(
            request,
            "statistics_play.html",
            session,
            active="statistics",
            tab="play",
            where="/admin/statistics/play",
            on=records is not None,
            view=view,
            error=error,
            choices=fleet.choices(view.rule, counted, shelf, arrivals),
            write_to=write_to(view, now.date()),
            all=play_time.played(view, counted, seen, now),
            title=shelf.title,
            periods=play_time.periods(view, known, now.date()),
            versions=versions(arrivals, counted, now),
            shown=play_time.TOP,
            mondays=[day for day in fleet.play_weeks(now.date(), fleet.KEPT_WEEKS) if day >= known],
            sent=fleet.play_weeks(now.date())[0],
            sent_weeks=fleet.SENT_WEEKS,
            week_of=week_of,
        )

    @router.get("/statistics/consoles")
    async def statistics_consoles(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return await apart(partial(counted_page, request, session))

    def counted_page(request: Request, session: Session) -> Response:
        now = datetime.now(UTC)
        read = statistics_view(request, "/statistics/consoles", now)
        if isinstance(read, Response):
            return read
        view, error, arrivals = read
        records = admin.lantern.telemetry if admin.config.telemetry.enabled else None
        shelf = telemetry.Shelf.of(admin.runtime.projection)
        units = fleet.units(records, "statistics", now, shelf, shared_downloads()) if records is not None else []
        weeks = play_time.span(view, now.date())

        def minutes(unit: fleet.Unit) -> int | None:
            return play_time.minutes(unit, weeks)

        return admin.page(
            request,
            "statistics_consoles.html",
            session,
            active="statistics",
            tab="consoles",
            where="/admin/statistics/consoles",
            on=records is not None,
            view=view,
            error=error,
            choices=fleet.choices(view.rule, units, shelf, arrivals),
            counted=len(units),
            write_to=write_to(view, now.date()),
            list=fleet.listing(records, view, now, shelf, played=minutes, downloads=shared_downloads(), counted=units)
            if records is not None
            else None,
            minutes=minutes,
            weeks=weeks,
            week=timedelta(days=6),
        )

    def rankings_page(
        request: Request, session: Session, status: int = 200, error: str | None = None, done: str | None = None
    ) -> Response:
        plan, records = admin.config.telemetry, admin.lantern.telemetry
        on = records is not None and plan.enabled
        today = datetime.now(UTC).date()
        shelf = telemetry.Shelf.of(admin.runtime.projection)
        found = (
            rankings.board(records, admin.lantern.rankings(), today, admin.runtime.diary.whole_since())
            if records is not None and on and rankings.USE in records.settings.uses
            else None
        )
        catalog = admin.runtime.browser.catalog()
        ranked = {title_id for one in found.lists for title_id in one.games} if found is not None else set()
        return admin.page(
            request,
            "statistics_rankings.html",
            session,
            status=status,
            active="statistics",
            tab="rankings",
            on=on,
            view=fleet.View(today, today),
            plan=plan,
            board=found,
            unkept=rankings.DOWNLOADED in plan.rankings_kinds
            and admin.runtime.diary.kept_days < rankings.ACTIVITY_DAYS,
            activity_days=rankings.ACTIVITY_DAYS,
            titles=catalog.titles,
            icons=icons_of(ranked),
            title=shelf.title,
            message=admin.tr(request)(done) if done else None,
            error=error,
        )

    @router.get("/statistics/rankings")
    async def statistics_rankings(request: Request) -> Response:
        """The rankings as the accounts get them, and the games none shows."""
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        done = _DONE.get(request.query_params.get("m", ""))
        return await apart(partial(rankings_page, request, session, done=done))

    @router.post("/statistics/rankings/{what}")
    async def statistics_rankings_change(what: str, request: Request) -> Response:
        """Takes a game out of every list, or puts it back."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        title_id = fields.get("game", "").upper()
        if what not in ("remove", "restore") or not title_id:
            return Response("No such page.", 404, headers=_HEADERS)
        try:
            config = admin.file()
            without = [t for t in config.telemetry.rankings_without if t != title_id]
            config.telemetry = parse_telemetry(
                {
                    **config.telemetry.table(),
                    "rankings_without": [*without, title_id] if what == "remove" else without,
                }
            )
            done = admin.write(config)
        except ConfigError as error:
            return rankings_page(request, session, 400, str(error))
        except OSError as error:
            return rankings_page(request, session, 500, f"{error.strerror or error}")
        admin.audit(session, done, "saved")
        await admin.apply()
        return redirect(f"/statistics/rankings?m=ranking_{what}d", request)

    @router.get("/statistics/messages")
    async def statistics_messages(request: Request) -> Response:
        """The share of the announcements that was seen, by the way they are shown and by priority."""
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        store, on = admin.runtime.messages, admin.config.messages.views
        today = datetime.now(UTC).date()
        return admin.page(
            request,
            "statistics_messages.html",
            session,
            active="statistics",
            tab="messages",
            on=store is not None and on,
            view=fleet.View(today, today),
            weeks=views.WEEKS,
            days=admin.config.messages.days,
            all=views.summary(store, admin.lantern.every_message(), users(), datetime.now(UTC))
            if store is not None and on
            else None,
        )

    @router.get("/messages/with/{account}")
    async def conversation_get(account: str, request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return conversation_page(request, session, account)

    @router.post("/messages/with/{account}")
    async def conversation_answer(account: str, request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        accounts = admin.lantern.accounts
        if admin.runtime.messages is None or accounts is None or accounts.user(account) is None:
            return Response("No such conversation.", 404, headers=_HEADERS)
        wrong = send(session, fields, account)
        if wrong is not None:
            return conversation_page(
                request, session, account, status=400, error=admin.tr(request)(str(wrong)), form=fields
            )
        with contextlib.suppress(OutboxError):
            admin.runtime.messages.outbox.erase(fields.get("client_id", ""), session.name)
        return redirect(f"/messages/with/{account}?m=message_sent", request)

    @router.post("/messages/with/{account}/settle")
    async def conversation_settle(account: str, request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        store = admin.runtime.messages
        found = next((c for c in store.conversations() if c.user == account), None) if store is not None else None
        if store is None or found is None:
            return Response("No such conversation.", 404, headers=_HEADERS)
        # the message the page showed: one that came meanwhile still waits
        store.settle(account, fields.get("last", ""))
        return redirect("/messages?m=message_settled", request)

    # -- invitations -----------------------------------------------------------

    @router.get("/invitations")
    async def invitations_get(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        accounts, t = admin.lantern.accounts, admin.tr(request)
        listed: Listing[Invitation] = arrange(
            accounts.invitations() if accounts is not None else [],
            request.query_params,
            "/admin/invitations",
            {
                "name": Column(t("Account"), lambda i: i.user),
                "expires": Column(t("Expires"), lambda i: parse_time(i.expires)),
            },
            default="expires",
            text=lambda i: f"{i.user} {i.code} {i.note or ''}",
        )
        done = _DONE.get(request.query_params.get("m", ""))
        return admin.page(
            request,
            "invitations.html",
            session,
            active="invitations",
            list=listed,
            message=t(done) if done else None,
        )

    def invite_page(
        request: Request,
        session: Session,
        form: Mapping[str, str] | None = None,
        status: int = 200,
        error: str | None = None,
        *,
        known: User | None = None,
        faults: Mapping[str, str] | None = None,
        taken: str = "",
        better: str = "",
    ) -> Response:
        """The one form that brings a person in: a name, what they may do, and an invitation for their console.
        `known`: an account that exists, to which a console is added. `form`: what was typed, given back; `faults`: what
        is wrong, by field; `taken`: the account that has the name typed; `better`: a name close to it that fits."""
        given = form or {}
        ticked = tuple(s for s in presets.grantable(session.role) if given.get(f"scope.{s}"))
        return admin.page(
            request,
            "invite.html",
            session,
            status=status,
            active="invitations",
            known=known,
            held=account_values(known) if known is not None else None,
            values={
                "preset": given.get("preset", "full"),
                "scopes": ticked if form else presets.PRESETS["full"],
                "age": given.get("age", ""),
                "hide_unrated": bool(given.get("hide_unrated")),
            },
            choices=presets.grantable(session.role),
            form=given,
            faults=faults or {},
            taken=taken,
            better=better,
            error=error,
        )

    def person_of(fields: dict[str, str], role: str) -> tuple[str, tuple[str, ...], Any, dict[str, Any] | None]:
        """The name, the scopes and the rating cap of a new account, or what `invite_page` says is wrong with them.
        `Mia` is refused beside `mia`: nobody would tell which of the two a console belongs to."""
        name = fields.get("name", "").strip()
        scopes, cap, problem = described(fields, role)
        accounts = admin.lantern.accounts
        twin = next((u.name for u in accounts.users() if u.name.lower() == name.lower()), "") if accounts else ""
        if not name or len(name) > 64 or not set(name) <= _USER_CHARS:
            plain = unicodedata.normalize("NFKD", "-".join(name.split()))
            better = "".join(c for c in plain if c in _USER_CHARS)[:64]
            text = "An account name is letters, digits, - _ and . (64 at most)."
            return name, scopes, cap, {"faults": {"name": text}, "better": better if better.strip("-_.") else ""}
        if twin:
            return name, scopes, cap, {"faults": {"name": "An account has that name already."}, "taken": twin}
        if problem is not None:
            return name, scopes, cap, {"faults": {"age" if problem.startswith("An age") else "preset": problem}}
        return name, scopes, cap, None

    @router.get("/invitations/new")
    async def invite_get(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        accounts, name = admin.lantern.accounts, request.query_params.get("user", "")
        known = accounts.user(name) if accounts is not None and name else None
        if name and known is None:
            return redirect("/invitations/new", request)
        return invite_page(request, session, known=known)

    @router.post("/invitations")
    async def invitation_create(request: Request) -> Response:
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        t = admin.tr(request)
        accounts = admin.lantern.accounts
        if accounts is None:
            return redirect("/", request)
        name = fields.get("user", "").strip()  # an account that exists, or else the `name` of a new one
        user = accounts.user(name) if name else None
        if name and user is None:
            return redirect("/invitations/new", request)

        def wrong(problem: str, status: int = 400) -> Response:
            return invite_page(request, session, fields, status, t(problem), known=user)

        try:
            devices, days = int(fields.get("devices", "1")), int(fields.get("days", "7"))
        except ValueError:
            devices, days = 0, 0
        if not 1 <= devices <= 20 or days not in (1, 7, 30):
            faults = {"devices": "Choose a number of devices from 1 to 20."}
            return invite_page(request, session, fields, 400, known=user, faults=faults)
        if user is None:
            name, scopes, cap, bad = person_of(fields, session.role)
            if bad is not None:
                return invite_page(request, session, fields, 400, **bad)
            try:
                user = people.add_account(
                    accounts, admin.runtime, name, scopes, cap, role=session.role, actor=session.name
                )
            except actions.Refused as error:
                return invite_page(request, session, fields, 400, t(error.text))
        try:
            invitation = people.invite(
                accounts,
                admin.runtime,
                user,
                devices=devices,
                days=days,
                note=fields.get("note", "").strip(),
                role=session.role,
                actor=session.name,
            )
        except actions.Refused as error:  # it hands its holder the account's scopes: not more than its author may give
            return wrong(error.text, 403)
        return redirect(f"/invitations/{invitation.id}", request)

    @router.get("/invitations/{invitation_id}")
    async def invitation_get(invitation_id: str, request: Request) -> Response:
        """What to give the person: the address, the code and the link as a QR code, then the consoles that came by it.
        The store forgets an invitation once it is used up, revoked or over: only its consoles still name it."""
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        accounts = admin.lantern.accounts
        found = next((i for i in accounts.invitations() if i.id == invitation_id), None) if accounts else None
        came = [d for d in accounts.devices() if d.invitation == invitation_id] if accounts else []
        done = _DONE.get(request.query_params.get("m", ""))
        return invitation_view(request, session, invitation_id, found, came, message=done)

    def invitation_view(
        request: Request,
        session: Session | None,
        invitation_id: str,
        found: Invitation | None,
        came: Sequence[Device],
        *,
        message: str | None = None,
        error: str | None = None,
        status: int = 200,
    ) -> Response:
        t = admin.tr(request)
        fragment = bool(request.query_params.get("fragment"))
        base, link = admin.address(request), ""
        if found is not None and base:
            link = f"{base}/pair?{admin.asked_of(found)}"
        return admin.page(
            request,
            "_invitation.html" if fragment else "invitation.html",
            session,
            status=status if fragment or found is not None or came else 404,
            active="invitations",
            id=invitation_id,
            invitation=found,
            devices=came,
            person=found.user if found is not None else came[0].user if came else None,
            address=base,
            link=link,
            code=qr.draw(link) if link and not fragment else None,
            mails=admin.runtime.mail is not None and admin.runtime.mail.on,
            message=t(message) if message else None,
            error=error,
        )

    @router.post("/invitations/{invitation_id}/mail")
    async def invitation_mail(invitation_id: str, request: Request) -> Response:
        """Sends an invitation to the address typed, which is kept no longer than it takes."""
        session, fields, refused = await authed(request)
        if refused is not None:
            return refused
        accounts, mail, t = admin.lantern.accounts, admin.runtime.mail, admin.tr(request)
        found = next((i for i in accounts.invitations() if i.id == invitation_id), None) if accounts else None
        if found is None or mail is None or not mail.on:
            return redirect(f"/invitations/{invitation_id}", request)
        to, lang = parse_mailbox(fields.get("to", "")), fields.get("lang", "")
        if to is None:
            return invitation_view(request, session, invitation_id, found, (), error=t(settings.MAILBOX), status=400)
        if wait := admin.mails.hit(found.user):
            error = t("Too many tries: wait {wait} s.", wait=f"{wait:.0f}")
            return invitation_view(request, session, invitation_id, found, (), error=error, status=429)
        until = parse_time(found.expires)
        try:
            sent = mail.send_invitation(
                to,
                lang if lang in LANGUAGES else "en",
                code=admin.asked_of(found),
                shown=found.code,
                until=until.timestamp() if until is not None else time.time(),
                server=admin.config.mail.site,
            )
        except MAIL_FAILS:
            sent = False
        if not sent:
            error = t("The message could not be written: the logs say why.")
            return invitation_view(request, session, invitation_id, found, (), error=error, status=503)
        return redirect(f"/invitations/{invitation_id}?m=mailed", request)

    @router.post("/invitations/{invitation_id}/revoke")
    async def invitation_revoke(invitation_id: str, request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        accounts = admin.lantern.accounts
        found = next((i for i in accounts.invitations() if i.id == invitation_id), None) if accounts else None
        if accounts is not None and found is not None:
            people.uninvite(accounts, admin.runtime, found, actor=session.name)
        return redirect("/invitations?m=invitation_revoked", request)

    # -- diagnostic ------------------------------------------------------------

    @router.get("/status")
    async def status_page(request: Request) -> Response:
        """What is wrong and what to do about it (health_page.py), then the services as the accounts read them, with the
        names of the sources and the way to each one's details."""
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        return await asyncio.to_thread(health_view, request, session)

    def health_view(request: Request, session: Session | None) -> Response:
        role = session.role if session is not None else None
        around, board = health_page.Around(admin.runtime, admin.ring, role), admin.runtime.services.look()
        return admin.page(
            request,
            "_health.html" if request.query_params.get("fragment") else "status.html",
            session,
            active="status",
            board=board,
            troubles=health_page.troubles(admin.runtime, waiting_for(role), around),
            around=health_page.past(board, around),
            kinds=words.EVENTS,
        )

    # -- maintenance -----------------------------------------------------------

    def maintenance_view(
        request: Request,
        session: Session,
        fields: Mapping[str, str] | None = None,
        status: int = 200,
        *,
        wrong: composer.ComposeError | None = None,
        error: str | None = None,
    ) -> Response:
        """The form, as it stands or as it was refused, beside what a console shows."""
        keeper, network = admin.runtime.maintenance, admin.runtime.network
        if keeper is None:
            raise HTTPException(404)
        now, window, lang = keeper.clock(), keeper.window, admin.lang(request)
        active = window is not None and window.active(now)
        form = dict(fields) if fields is not None else maintenance_page.filled(window, active, now, lang)
        graces = sorted({*maintenance_page.GRACES, *([window.grace // 60] if window is not None else [])})
        return admin.page(
            request,
            "_maintenance_now.html" if request.query_params.get("fragment") else "maintenance.html",
            session,
            status,
            active="maintenance",
            window=window,
            going=active,
            locked=keeper.store.locked is not None,
            last=keeper.last,
            now=now,
            form=form,
            when=outgoing.shown_when(form),
            zone=words.zone(now),
            lengths=maintenance_page.LENGTHS,
            graces=graces,
            warnings=maintenance_page.warnings(form),
            hearing=len(admin.events.notices.store.readers("account", "maintenance")),
            mirrored=keeper.mirrored(),
            others=any(told for name, told in form.items() if name.startswith("text-")),
            spoken=form.get("spoken") if form.get("spoken") in LANGUAGES else "en",
            downloads=network.downloading() if network is not None else 0,
            consoles=keeper.consoles(),
            wrong=wrong,
            error=error,
            message=admin.tr(request)(_DONE[done]) if (done := request.query_params.get("m", "")) in _DONE else None,
        )

    @router.get("/maintenance")
    async def maintenance(request: Request) -> Response:
        session, _, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        return maintenance_view(request, session)

    @router.get("/maintenance/bar")
    async def maintenance_bar(request: Request) -> Response:
        """The bar of the pages alone, for one that is open already; `own`: for the page of the maintenance."""
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        own = "own" in request.query_params
        return admin.page(request, "_maintenance_bar.html", session, active="maintenance" if own else "")

    async def on_maintenance(
        request: Request, act: Callable[[Keeper, str, int, Mapping[str, str]], str], *, stay: bool = True
    ) -> Response:
        """Does what a button asks, on the maintenance its page showed (`seen`), and goes back to that page. `act` gives
        the word for what was done."""
        session, fields, refused = await authed(request)
        if refused is not None or session is None:
            return refused or redirect("/login", request)
        keeper, t = admin.runtime.maintenance, admin.tr(request)
        if keeper is None:
            raise HTTPException(404)
        seen = int(ident) if (ident := fields.get("seen", "")).isascii() and ident.isdigit() and len(ident) < 16 else -1
        back = fields.get("next", "")
        if not (stay and back.startswith("/admin") and not set(back) & set("\\?#\r\n") and "//" not in back):
            back = maintenance_page.PATH
        try:
            done = await asyncio.to_thread(act, keeper, session.name, seen, fields)
        except composer.ComposeError as wrong:
            return maintenance_view(request, session, fields, 400, wrong=wrong)
        except MaintenanceMoved:
            done, back = "work_moved", maintenance_page.PATH
        except MaintenanceError:  # what the form cannot ask, but for a week that is over
            return maintenance_view(request, session, None, 400, error=t("A maintenance lasts seven days at most."))
        except (MaintenanceOff, sqlite3.Error):
            return maintenance_view(request, session, None, 503, error=t(_NOT_KEPT))
        return redirect(f"{back.removeprefix('/admin')}?m={done}", request)

    @router.post("/maintenance")
    async def maintenance_plan(request: Request) -> Response:
        def plan(keeper: Keeper, by: str, seen: int, fields: Mapping[str, str]) -> str:
            was = keeper.window
            window = keeper.plan(**maintenance_page.asked(fields, was, keeper.clock()), by=by, seen=seen)
            return "work_changed" if was is not None else "work_begun" if window.begun else "work_planned"

        return await on_maintenance(request, plan, stay=False)

    @router.post("/maintenance/longer")
    async def maintenance_longer(request: Request) -> Response:
        def extend(keeper: Keeper, by: str, seen: int, _: Mapping[str, str]) -> str:
            keeper.extend(maintenance_page.MORE, by, seen=seen)
            return "work_longer"

        return await on_maintenance(request, extend)

    @router.post("/maintenance/end")
    async def maintenance_end(request: Request) -> Response:
        def end(keeper: Keeper, by: str, seen: int, _: Mapping[str, str]) -> str:
            window = keeper.stop(by, seen=seen)
            return "work_off" if window is not None and window.start > keeper.clock() else "work_over"

        return await on_maintenance(request, end)

    @router.get("/diagnostic")
    async def diagnostic_page(request: Request) -> Response:
        """The state of the bridge as text, to paste in a support request."""
        session, _, refused = await authed(request)
        if refused is not None:
            return refused
        full = request.query_params.get("full") == "1"
        return admin.page(
            request, "diagnostic.html", session, active="diagnostic", report=admin.report(full), full=full
        )

    @router.get("/diagnostic.json")
    async def diagnostic(request: Request) -> Response:
        _, _, refused = await authed(request)
        if refused is not None:
            return refused
        body = json.dumps(admin.diagnostic(), indent=2, ensure_ascii=False)
        return Response(
            body,
            media_type="application/json",
            headers={**_HEADERS, "Content-Disposition": 'attachment; filename="lantern-bridge-diagnostic.json"'},
        )

    app.include_router(router)
