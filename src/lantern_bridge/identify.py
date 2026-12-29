# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Identify a Switch package from its file name: ``Name [0100ABCD00010000][v65536].nsp``.

The title id and the version come from the name; a file that does not carry
them is not guessed at (reading the package itself comes later). A package cut in parts (``.nsp.00``, a folder
named ``….nsp``: see ``split.py``) is identified as the whole.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

from lantern.profiles import switch_ids

from lantern_bridge.split import logical

_FORMATS = frozenset({"nsp", "nsz", "xci", "xcz"})
_ID = re.compile(r"\[([0-9A-Fa-f]{16})\]")
_VERSION = re.compile(r"\[v(\d{1,10})\]")
_TAGS = re.compile(r"\s*\[[^\]]*\]|\s*\([^)]*\)")


_APP_ID = re.compile(r"[0-9A-F]{16}")
#: Switch 1 application ids start with 01, Switch 2 ones with 04 (Mario Kart World is 0400C3F00006E000).
#: A Switch 2 Edition of a Switch 1 game may keep its 01 id: the id says what the package is, not what it
#: runs best on.
SWITCH_1, SWITCH_2 = "switch1", "switch2"


def console_of(title_id: str) -> str | None:
    """`switch1` or `switch2` from the title id, None for a prefix the bridge does not know."""
    return {"01": SWITCH_1, "04": SWITCH_2}.get(title_id[:2])


def edition_title(app_id: str) -> str | None:
    """The title id of the Switch game a Switch 2 Edition's program (`04…001`) is listed under (SPEC.md Annex
    A.1), None for any other id. The program is a `base`, and the edition shares the sheet of its game."""
    if not _APP_ID.fullmatch(app_id):
        return None
    title_id, kind = switch_ids(app_id)
    return title_id if kind == "base" and title_id != app_id else None


#: The longest `version_name` a sheet allows.
VERSION_NAME_MAX = 64


@dataclass(frozen=True, slots=True)
class Identity:
    app_id: str
    title_id: str
    type: str
    version_code: int
    name: str
    format: str
    version_name: str | None = None
    #: The tokens a device must provide to use the package (`sd-launcher` for a NUP) and the versions it holds.
    requires: tuple[str, ...] = ()
    includes: tuple[tuple[str, int], ...] = ()
    #: How the identity is known: `name` (the file name only), `sure` (the package says the same as the name),
    #: `package` (the name says nothing, the package does) or `conflict` (the name says another file than the
    #: package: the package wins and `problem` says what differs), see `package_facts.reconcile`; or `hand` (neither
    #: says, a person did: `associations`).
    confidence: str = "name"
    problem: str = ""
    #: What the contents take once installed, when the package was read (None: not read).
    installed_size: int | None = None
    installed_exact: bool = False
    #: The system version the package asks of a console (`18.1.0`), when the package says it: `system_exact` when a
    #: `*.cnmt.xml` states it, else a floor from the ticket's key generation. Served as `min_system`.
    system: str | None = None
    system_exact: bool = False

    @property
    def versions(self) -> tuple[tuple[str, int], ...]:
        """Every version the file holds (application id, version code), its own first."""
        return ((self.app_id, self.version_code), *self.includes)

    @property
    def priority(self) -> int:
        """Bases first, then updates, then DLC (the order of the hashing queue)."""
        return {"base": 0, "update": 1}.get(self.type, 2)


def clean_name(stem: str) -> str:
    """A file name without its ``[title id]``, ``[v65536]`` and other bracketed marks."""
    return _TAGS.sub("", stem).strip()


def identify(path: str) -> Identity | None:
    """What the name says, or None when it does not say enough.

    The name is the last path segment; a shop address that carries its name after a ``#`` (the way
    Tinfoil indexes do) gives the part after it.
    """
    file = PurePosixPath(logical(path.rsplit("#", 1)[-1]))  # a package cut in parts is named as the whole
    fmt = file.suffix.lstrip(".").lower()
    if fmt not in _FORMATS:
        return None
    stem = file.stem
    found = _ID.search(stem)
    if found is None:
        return None
    app_id = found.group(1).upper()
    version = _VERSION.search(stem)
    return build(app_id, int(version.group(1)) if version else 0, clean_name(stem), fmt)


def build(app_id: str, version_code: int, name: str, fmt: str) -> Identity:
    """The identity of an application id (16 hex digits, upper case): its type and title id follow from the id."""
    low = int(app_id, 16) & 0xFFF
    if (game := edition_title(app_id)) is not None:
        kind, title_id = "base", game
    elif low == 0x000:
        kind, title_id = "base", app_id
    elif low == 0x800:
        kind, title_id = "update", app_id[:13] + "000"
    else:
        kind = "dlc"
        title_id = f"{(int(app_id, 16) & ~0xFFF) - 0x1000:016X}"
    return Identity(
        app_id=app_id, title_id=title_id, type=kind, version_code=version_code, name=name or app_id, format=fmt
    )


def name_parts(path: str) -> tuple[str, str, int | None, str] | None:
    """(application id or "", name, version or None, format) the file name gives, None for a file that is not a
    package. The id is "" when the name does not carry one."""
    file = PurePosixPath(logical(path.rsplit("#", 1)[-1]))
    fmt = file.suffix.lstrip(".").lower()
    if fmt not in _FORMATS:
        return None
    stem = file.stem
    found = _ID.search(stem)
    version = _VERSION.search(stem)
    return (
        found.group(1).upper() if found else "",
        clean_name(stem),
        int(version.group(1)) if version else None,
        fmt,
    )
