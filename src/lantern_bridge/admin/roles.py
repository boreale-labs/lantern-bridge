# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The roles one makes, beside the four built in: a name and a set of permissions, in ``roles.json``.

A role is named where it is given (an operator's entry, ``sign_in.roles``), so its name is what it is: it is not
renamed, and it is not deleted while someone holds it. What passes around as "the role" of whoever asks is a
`Granted`: the name, or several names when the groups of a single sign-on give more than one, and what they add up to.

``roles.json`` is 0600 and versioned by ``schema``. A file of a newer version counts as absent and is never written;
keys and permissions this version does not know stay in it.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lantern_bridge.admin.permissions import PERMISSIONS, ROLE_PERMISSIONS, complete

SCHEMA = 1
MAX_NAME = 40
MAX_ROLES = 100
#: Between the names of a `Granted` that adds roles up; a name holds no comma.
JOINED = ", "
#: Names a new role cannot take: the built-in ones, and what the pages call them.
_TAKEN = frozenset({*ROLE_PERMISSIONS, "read-only", "read only", "administrator"})

BAD_NAME = "Pick a name of 40 characters at most, without a comma."
TAKEN = "A role has that name already."
TOO_MANY = "There are too many roles already."
UNKNOWN = "No such role."
FIXED = "The built-in roles cannot be changed: duplicate one."
UNWRITABLE = "roles.json comes from a newer version of the bridge or cannot be read: it is left as it is."
BEYOND = "This role holds rights that yours does not: somebody who has them does it."


class Granted(str):
    """The name of what somebody holds, with its permissions. It reads as the plain name wherever one is expected."""

    permissions: frozenset[str]
    names: tuple[str, ...]

    def __new__(cls, names: Iterable[str], permissions: Collection[str]) -> Granted:
        kept = tuple(names)
        found = super().__new__(cls, JOINED.join(kept))
        found.names, found.permissions = kept, frozenset(permissions)
        return found


def covers(actor: Granted | None, target: Granted | None) -> bool:
    """Whether `actor` holds everything `target` does, so may give it, take it away or touch who has it. An owner holds
    what later versions add too: only an owner covers one. A `target` nobody knows holds nothing."""
    if target is None:
        return True
    if actor is None or ("owner" in target.names and "owner" not in actor.names):
        return False
    return target.permissions <= actor.permissions


@dataclass(frozen=True, slots=True)
class Role:
    name: str
    permissions: frozenset[str]
    builtin: bool = False


BUILT_IN = tuple(Role(name, held, True) for name, held in ROLE_PERMISSIONS.items())


class RoleStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()

    def _read(self) -> dict[str, Any] | None:
        """The document, empty when there is none; None when it is not this version's to read or write."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        schema = data.get("schema")
        if not isinstance(schema, int) or isinstance(schema, bool) or not 1 <= schema <= SCHEMA:
            return None
        return data

    @staticmethod
    def _entries(data: dict[str, Any] | None) -> list[dict[str, Any]]:
        found = (data or {}).get("roles")
        if not isinstance(found, list):
            return []
        return [e for e in found if isinstance(e, dict) and isinstance(e.get("name"), str) and e["name"]]

    @property
    def writable(self) -> bool:
        return self._read() is not None

    def custom(self) -> list[Role]:
        """The roles made here, by name."""
        found = []
        for entry in self._entries(self._read()):
            held = entry.get("permissions")
            known = {p for p in held if isinstance(p, str)} & PERMISSIONS if isinstance(held, list) else set()
            if entry["name"] not in ROLE_PERMISSIONS:
                found.append(Role(entry["name"], complete(known)))
        return sorted(found, key=lambda r: r.name.casefold())

    def every(self) -> list[Role]:
        return [*BUILT_IN, *self.custom()]

    def resolve(self, role: str | None) -> Granted | None:
        """What `role` (a name, or names `JOINED`) gives; None when none of its names is a role."""
        if not role:
            return None
        known = {r.name: r.permissions for r in self.every()}
        names = [n for n in str(role).split(JOINED) if n in known]
        return Granted(names, frozenset().union(*(known[n] for n in names))) if names else None

    def combine(self, names: Iterable[str]) -> Granted | None:
        """Several roles as one, without those another of them holds already."""
        found = [r for r in (self.resolve(n) for n in dict.fromkeys(names)) if r is not None]
        kept: list[Granted] = []
        for one in sorted(found, key=lambda r: -len(r.permissions)):
            if not any(covers(other, one) for other in kept):
                kept.append(one)
        return self.resolve(JOINED.join(sorted(kept))) if kept else None

    def _write(self, data: dict[str, Any], entries: list[dict[str, Any]]) -> None:
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({**data, "schema": SCHEMA, "roles": entries}, handle, indent=2)
            tmp.replace(self.path)
        finally:
            tmp.unlink(missing_ok=True)

    def create(self, name: str, held: Collection[str], *, by: Granted | None = None) -> str | None:
        """A new role; the error to show, or None when it is done. `by`: what who asks holds (None: the machine)."""
        name = name.strip()
        if not name or len(name) > MAX_NAME or not name.isprintable() or "," in name:
            return BAD_NAME
        wanted = complete(set(held) & PERMISSIONS)
        with self._lock:
            data = self._read()
            if data is None:
                return UNWRITABLE
            entries = self._entries(data)
            taken = {*_TAKEN, *(e["name"].casefold() for e in entries)}
            if name.casefold() in taken:
                return TAKEN
            if len(entries) >= MAX_ROLES:
                return TOO_MANY
            if by is not None and not wanted <= by.permissions:
                return BEYOND
            self._write(data, [*entries, {"name": name, "permissions": sorted(wanted)}])
            return None

    def update(self, name: str, held: Collection[str], *, by: Granted | None = None) -> str | None:
        """Other permissions for a role; whoever holds it has them from their next request."""
        wanted = complete(set(held) & PERMISSIONS)
        with self._lock:
            data = self._read()
            if data is None:
                return UNWRITABLE
            entries = self._entries(data)
            found = next((e for e in entries if e["name"] == name), None)
            current = self.resolve(name)
            if name in ROLE_PERMISSIONS:
                return FIXED
            if found is None or current is None:
                return UNKNOWN
            if by is not None and not (covers(by, current) and wanted <= by.permissions):
                return BEYOND
            later = [p for p in found.get("permissions", []) if isinstance(p, str) and p not in PERMISSIONS]
            found["permissions"] = sorted({*wanted, *later})
            self._write(data, entries)
            return None

    def delete(self, name: str, *, by: Granted | None = None) -> str | None:
        """Takes a role away. Whether someone holds it is the caller's to check."""
        with self._lock:
            data = self._read()
            if data is None:
                return UNWRITABLE
            entries = self._entries(data)
            if name in ROLE_PERMISSIONS:
                return FIXED
            if not any(e["name"] == name for e in entries):
                return UNKNOWN
            if by is not None and not covers(by, self.resolve(name)):
                return BEYOND
            self._write(data, [e for e in entries if e["name"] != name])
            return None
