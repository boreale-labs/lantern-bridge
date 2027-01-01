# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The page *Connections*: everything the bridge talks to beside its sources, how it does, when the last exchange was,
and a trial of what can be tried.

How each one does is what ``health.py`` found, and what to do about it is said by the same words as on the page
*Health* (``health_page.advice``): the two pages cannot disagree. A connection that is off is only a line that leads to
its settings. To add one: its check in ``health.py`` when it can fail, its row here, its page in ``settings.py``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from lantern_bridge import health
from lantern_bridge import services as registry
from lantern_bridge.admin import health_page
from lantern_bridge.api.tokens import TokensOff
from lantern_bridge.connections import MAIL, METRICS, MQTT, NTFY, SIGNIN
from lantern_bridge.feeds.store import FeedsOff
from lantern_bridge.mail.store import SENT

if TYPE_CHECKING:
    from lantern_bridge.admin import Admin

#: How a row stands: on and well, on without an exchange yet, to be looked at, off.
OK, IDLE, WAIT, OFF = "ok", "idle", "wait", "off"
_ORDER = {WAIT: 0, OK: 1, IDLE: 2, OFF: 3}
#: What each trial says once it went well (English, translated by the page).
TRIED = {
    MQTT: "The broker took the state of the bridge.",
    NTFY: "Sent: look at your phone.",
    SIGNIN: "The provider answers.",
    "webhooks": "A trial is on its way to each webhook: what they answer shows here.",
}
_MANUAL = "https://github.com/boreale-labs/lantern-bridge/blob/main/docs/administration.md#signing-in-through-a-proxy-or-a-provider"


@dataclass(frozen=True, slots=True)
class Row:
    key: str
    name: str  # English, as `what`
    icon: str
    href: str  # its settings
    what: str  # what it is for: said of one that is off
    state: str = OFF
    about: str = ""  # with whom, or how many: said in the reader's language already
    why: str = ""  # what is wrong, as health.py has it
    advice: str = ""  # English
    at: float | None = None  # the last exchange
    day: bool = False  # only the day of the last exchange is kept
    since: float | None = None  # when the trouble began
    tries: bool = False


def _host(address: str) -> str:
    return urlsplit(address).hostname or address


def rows(admin: Admin, t: Callable[..., str], n: Callable[..., str]) -> list[Row]:
    """Every connection: those to look at first, then those that work, then those that are off."""
    runtime, config = admin.runtime, admin.config
    checks = {check.name: check for check in health.run(runtime)}

    def judged(row: Row, check: str, *, on: bool, key: str = "") -> Row:
        """The row as its check has it. Without one it cannot fail: it had an exchange or not. `key`: how the last
        exchange went is held under it (`connections.py`)."""
        if not on:
            return replace(row, state=OFF)
        link = runtime.connections.of(key) if key else None
        at = link.at if link is not None else row.at
        found = checks.get(check)
        if found is not None and found.status != health.OK:
            why = (link.error if link is not None else None) or found.detail
            since = link.since if link is not None else None
            return replace(row, state=WAIT, why=why, advice=health_page.advice(check), at=at, since=since)
        return replace(row, state=OK if at is not None or row.state == OK else IDLE, at=at)

    oidc = config.sign_in.oidc if config.sign_in is not None else None
    found = [
        judged(
            Row(
                MQTT,
                "Home Assistant (MQTT)",
                "home",
                "/admin/config/integrations",
                "Home Assistant shows the state of the bridge, and can ask for a scan.",
                about=config.mqtt.host if config.mqtt is not None else "",
                tries=True,
            ),
            "mqtt",
            on=config.mqtt is not None,
            key=MQTT,
        ),
        judged(
            Row(
                METRICS,
                "Prometheus",
                "gauge",
                "/admin/config/integrations#f-metrics",
                "Its measurements, for the charts of Grafana.",
                about="/metrics",
            ),
            "",
            on=config.metrics,
            key=METRICS,
        ),
        judged(_api(admin, n), "", on=config.api.enabled),
        judged(_webhooks(admin, n), "webhooks", on=_hooked(admin)),
        judged(
            Row(
                NTFY,
                "ntfy",
                "bell",
                "/admin/config/notifications",
                "What needs you, on your phone.",
                about=_host(config.notify) if config.notify else "",
                tries=True,
            ),
            "alerts",
            on=bool(config.notify),
            key=NTFY,
        ),
        judged(_mail(admin), "mail", on=config.mail.enabled),
        judged(_devices(admin, n), "", on=True),
        judged(_feeds(admin, n), "", on=config.feeds.enabled),
        judged(
            Row(
                "sites",
                "Web sites",
                "site",
                "/admin/config/sites",
                "People send a site the list of their games, when they choose to.",
                state=OK,
                about=n("{count} site", "{count} sites", len(config.sites.origins)),
            ),
            "",
            on=registry.on(config, "site-lists") and bool(config.sites.origins),
        ),
        judged(
            Row(
                SIGNIN,
                "Sign-in with your usual account",
                "key",
                _MANUAL,
                "Sign in here with Authentik, Keycloak, Pocket ID or another OpenID provider.",
                about=(oidc.label or _host(oidc.issuer)) if oidc is not None else "",
                tries=True,
            ),
            "signin",
            on=oidc is not None,
            key=SIGNIN,
        ),
    ]
    settled = [replace(row, state=OFF) if row.key == "sites" and not config.sites.origins else row for row in found]
    return sorted((_off(row) for row in settled), key=lambda row: _ORDER[row.state])


def _off(row: Row) -> Row:
    """A row nobody turned on, or that counts nobody, says what it is for and nothing else."""
    return Row(row.key, row.name, row.icon, row.href, row.what) if row.state == OFF or row.about == "0" else row


def _api(admin: Admin, n: Callable[..., str]) -> Row:
    row = Row(
        "api", "API", "code", "/admin/config/api", "Your scripts and other programs read the bridge, and act on it."
    )
    try:
        count, used = admin.tokens.standing() if admin.tokens is not None else (0, None)
    except (TokensOff, sqlite3.Error):
        return row  # its page says that the file cannot be used
    return replace(row, about=n("{count} token", "{count} tokens", count), at=used, day=True)


def _hooked(admin: Admin) -> bool:
    return admin.runtime.webhooks is not None and bool(admin.runtime.webhooks.store.destinations())


def _webhooks(admin: Admin, n: Callable[..., str]) -> Row:
    store = admin.runtime.webhooks.store if admin.runtime.webhooks is not None else None
    held = store.destinations() if store is not None else []
    last = [found.last_at for one in held if store is not None and (found := store.last(one.id)) is not None]
    return Row(
        "webhooks",
        "Webhooks",
        "hook",
        "/admin/config/webhooks",
        "Another program is called when something happens here.",
        about=n("{count} webhook", "{count} webhooks", len(held)),
        at=max((at for at in last if at is not None), default=None),
        tries=any(one.enabled for one in held),
    )


def _mail(admin: Admin) -> Row:
    plan, mail = admin.config.mail, admin.runtime.mail
    link = admin.runtime.connections.of(MAIL)
    at = link.at if link is not None else None
    if at is None and mail is not None:
        try:  # since the start nothing left, but before it something may have
            at = next((letter.last_at for letter in mail.store.recent(50) if letter.state == SENT), None)
        except sqlite3.Error:
            at = None
    return Row(
        MAIL,
        "E-mail",
        "mail",
        "/admin/config/mail",
        "Links to sign in, and what each person chose to be told.",
        about="Resend" if plan.way == "resend" else plan.host,
        at=at,
    )


def _devices(admin: Admin, n: Callable[..., str]) -> Row:
    count, told = admin.events.push.store.standing()
    return Row(
        "devices",
        "Browsers and phones",
        "devices",
        "/admin/notifications",
        "Notifications of the browser, for each person who wants them.",
        state=OK,
        about=n("{count} device", "{count} devices", count) if count else "0",
        at=told,
    )


def _feeds(admin: Admin, n: Callable[..., str]) -> Row:
    row = Row("feeds", "RSS feeds", "feed", "/admin/config/feeds", "What is new, in a reader of news.")
    accounts = admin.lantern.accounts
    try:
        count, used = accounts.feeds.standing() if accounts is not None else (0, None)  # type: ignore[attr-defined]
    except (FeedsOff, sqlite3.Error):
        return row
    return replace(row, about=n("{count} feed", "{count} feeds", count), at=used, day=True)


def standing(found: list[Row], n: Callable[..., str], t: Callable[..., str]) -> tuple[str, str]:
    """What the first page of the settings says of them all."""
    wrong = sum(row.state == WAIT for row in found)
    if wrong:
        return n("{count} to check", "{count} to check", wrong), "wait"
    on = sum(row.state != OFF for row in found)
    return (n("{count} connection", "{count} connections", on) if on else t("None yet")), ""


def attempt(admin: Admin, key: str) -> str | None:
    """Tries a connection now, from here; why it did not go (English, short), or None. Waits for the network."""
    runtime = admin.runtime
    if key == MQTT and runtime.publisher is not None:
        return runtime.publisher.test()
    if key == NTFY and runtime.notifier is not None:
        runtime.notifier.test()
        return runtime.notifier.error
    if key == SIGNIN and admin.oidc is not None:
        return admin.oidc.look()
    if key == "webhooks" and runtime.webhooks is not None:
        for one in runtime.webhooks.store.destinations():
            if one.enabled:
                runtime.webhooks.test(one.id)
        return None
    raise KeyError(key)
