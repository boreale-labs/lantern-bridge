# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the server says of itself to the Lantern apps (SPEC.md § 4.2, `about`): who provides it, a text, a logo, a
website and the page where people manage their account.

All of it is public, before any pairing, and a server publishes only what its owner chose (`L-4.2-12`): the form
comes filled in (`suggested`) but the `[about]` table of the settings, which is what is published, stays empty until
the operator saves it. The logo is a file: the one the pages receive, or the one picked among those the bridge comes
with (``logos/``), is kept beside the settings, in ``server-icon/``, under its SHA-256, so that taking the last change
of the settings back finds the logo it names. Its checks (`lantern.icon`) read its headers and never decode it.
"""

from __future__ import annotations

import base64
import binascii
import logging
import os
import re
import stat
from collections.abc import Callable, Iterable
from functools import cache
from pathlib import Path

from lantern.digest import sha256_hex
from lantern.icon import ICON_LIMIT, ICON_SIDES, image_shape
from lantern.server import ServerAbout
from lantern.server.about import ICON_EXTENSIONS

from lantern_bridge.config import About, ConfigError, parse_about

log = logging.getLogger("lantern_bridge.about")

FOLDER = "server-icon"
#: A logo the pages kept, as the settings and a backup name it.
KEPT = re.compile(rf"{FOLDER}/([0-9a-f]{{64}})\.(?:png|jpg)")
#: The most a form with a logo may weigh: its base64 (4/3), whose every character may be escaped (3), and the texts.
FORM_LIMIT = ICON_LIMIT * 4 + 65536

#: The logos the bridge comes with, and what each shows; the first is the one suggested. ``logos/`` holds each as the
#: drawing (SVG), which the form shows, and as the PNG the apps get.
LOGOS = {
    "lantern": "Lantern",
    "bridge": "Bridge",
    "home": "House",
    "shelf": "Shelf",
    "controller": "Controller",
    "moon": "Moon",
    "mountain": "Mountain",
    "leaf": "Leaf",
    "cat": "Cat",
    "rocket": "Rocket",
    "planet": "Planet",
    "gem": "Gem",
}
_LOGOS_FOLDER = Path(__file__).parent / "logos"
#: The description suggested, in the language of the pages.
WELCOME = "Games and homebrew for your console. Sign in to see what is shared with you."

TOO_BIG = "The logo is bigger than 256 KiB."
NOT_AN_IMAGE = "The logo is not a PNG or a JPEG."
ANIMATED = "The logo is animated: give a still image."
NOT_SQUARE = "The logo is a square of 64 to 512 pixels a side."
UNREADABLE = "The logo file cannot be read."
NOT_LISTED = "That logo is not in the list."
#: The sentences the pages translate.
FIXED = frozenset({TOO_BIG, NOT_AN_IMAGE, ANIMATED, NOT_SQUARE, UNREADABLE, NOT_LISTED})


def check_icon(data: bytes) -> str:
    """The type of a logo a client accepts (`L-4.2-13`); ConfigError says what is wrong with another."""
    if len(data) > ICON_LIMIT:
        raise ConfigError(TOO_BIG)
    shape = image_shape(data)
    if shape is None:
        raise ConfigError(NOT_AN_IMAGE)
    if shape.animated:
        raise ConfigError(ANIMATED)
    if shape.width != shape.height or not ICON_SIDES[0] <= shape.width <= ICON_SIDES[1]:
        raise ConfigError(NOT_SQUARE)
    return shape.type


def read_icon(config_path: Path, icon: str) -> bytes:
    """The logo the settings name (a relative path is read from their folder), checked."""
    try:
        with open(config_path.parent / icon, "rb", opener=_no_wait) as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                raise ConfigError(UNREADABLE)
            data = file.read(ICON_LIMIT + 1)
    except (OSError, ValueError) as error:
        raise ConfigError(UNREADABLE) from error
    check_icon(data)
    return data


def _no_wait(path: str, flags: int) -> int:
    return os.open(path, flags | getattr(os, "O_NONBLOCK", 0))  # a named pipe would block for ever


def decode_icon(text: str) -> bytes:
    """The bytes of a logo as the form sends it (base64)."""
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ConfigError(NOT_AN_IMAGE) from error


def keep_icon(config_path: Path, data: bytes) -> str:
    """Writes a logo beside the settings, once checked; gives the name the settings hold."""
    name = f"{FOLDER}/{sha256_hex(data)}.{ICON_EXTENSIONS[check_icon(data)]}"
    target = config_path.parent / name
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = target.with_name(f".{target.name}.new")
    staging.write_bytes(data)
    os.replace(staging, target)
    return name


def logo(name: str, extension: str = "png") -> bytes:
    """A logo the bridge comes with; ConfigError for a name that is not one."""
    if name not in LOGOS:
        raise ConfigError(NOT_LISTED)
    return (_LOGOS_FOLDER / f"{name}.{extension}").read_bytes()


@cache
def _digests() -> dict[str, str]:
    return {sha256_hex(logo(name)): name for name in LOGOS}


def picked(icon: str | None) -> str | None:
    """Which of the bridge's own logos the settings name; None for another image, or none."""
    kept = KEPT.fullmatch(icon or "")
    return _digests().get(kept[1]) if kept else None


def suggested(name: str, account_page: str, translate: Callable[[str], str]) -> About:
    """What the form comes filled in with while nothing is published: the server's name, a text, and the accounts'
    page at the address the operator reads this one by. No website: the bridge knows none."""
    found = About(text=translate(WELCOME))
    for key, value in (("provider", name), ("account_url", account_page)):
        try:
            setattr(found, key, getattr(parse_about({key: value}), key))
        except ConfigError:
            continue  # not something the handshake may say: left to the operator
    return found


def prune(config_path: Path, named: Iterable[str | None]) -> None:
    """Deletes the logos kept beside the settings that none of `named` is."""
    wanted = set(named)
    try:
        found = list((config_path.parent / FOLDER).iterdir())
    except OSError:
        return
    for path in found:
        name = f"{FOLDER}/{path.name}"
        if KEPT.fullmatch(name) and name not in wanted:
            try:
                path.unlink(missing_ok=True)
            except OSError as error:
                log.warning("an old logo could not be deleted: %s", error.strerror or error)


def server_about(about: About, config_path: Path) -> ServerAbout | None:
    """What the handshake says; None when the settings say nothing. A logo that cannot be served is left out: a
    server is never stopped by its logo."""
    icon = None
    if about.icon is not None:
        try:
            icon = read_icon(config_path, about.icon)
        except ConfigError as error:
            log.warning("the logo is not served: %s", error)
    found = ServerAbout(
        provider=about.provider, text=about.text, icon=icon, website=about.website, account_url=about.account_url
    )
    return found if found != ServerAbout() else None
