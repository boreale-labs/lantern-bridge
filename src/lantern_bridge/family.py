# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Who looks after whose account: an operator names, for a child, the accounts that do.

From their own pages, whoever looks after an account sees its consoles, its latest downloads and the games it asks for;
sets its age limit, never beyond their own; pauses it; and says yes or no to what it asks for. Nothing else is opened to
them: not the messages, the wishes, the backups, nor what its consoles share. The child's pages name them, and say so.

An account that is looked after looks after nobody. The age limit itself is the account's own (`User.rating_cap`): it is
written once, there, whoever sets it. A pause is the account frozen, with a note here of who did it: an operator who
freezes it takes the note away, and only an operator then thaws it.

``family.json`` (0600, `schema` 1) names each account with the moment it was made: another one made later under the same
name inherits nothing. The command line writes it too, so it is read again when it changed. A file that cannot be read,
or comes from a newer version, is left as it is, and nobody then looks after anybody.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lantern.server.accounts import User

log = logging.getLogger("lantern_bridge.family")

FILE = "family.json"
SCHEMA = 1
#: Those who may look after one account.
MOST = 6

Who = tuple[str, str]  # an account's name, and the moment it was made


@dataclass(frozen=True, slots=True)
class Care:
    """One account that is looked after."""

    child: Who
    parents: tuple[Who, ...]
    paused_by: str = ""  # who paused it from their pages; an operator's freeze has nobody here
    agreed: Mapping[str, str] = field(default_factory=dict)  # a game request -> who said yes to it


def _who(row: object) -> Who | None:
    if isinstance(row, dict) and isinstance(row.get("account"), str) and isinstance(row.get("created"), str):
        return row["account"], row["created"]
    return None


def _row(who: Who) -> dict[str, str]:
    return {"account": who[0], "created": who[1]}


def of(user: User) -> Who:
    return user.name, user.created


class Family:
    """``family.json``. Shared by the settings' reloads; safe between threads."""

    def __init__(self, state_dir: Path) -> None:
        self.path = state_dir / FILE
        self._lock = threading.RLock()
        #: Why the file cannot be used (then nobody looks after anybody), or None.
        self.locked: str | None = None
        self._document: dict[str, Any] = {}
        self._rows: dict[Who, dict[str, Any]] = {}  # an entry as it is in the file, unknown keys included
        self._cares: dict[Who, Care] = {}
        self._by_parent: dict[Who, tuple[Who, ...]] = {}
        self._mark: tuple[int, int, int] | None = None
        with self._lock:
            self._fresh()

    # -- the file --------------------------------------------------------------------------------------------

    def _signature(self) -> tuple[int, int, int] | None:
        try:
            found = self.path.stat()
        except OSError:
            return None
        return found.st_mtime_ns, found.st_size, found.st_ino

    def _fresh(self) -> None:
        """Reads the file when it is not the one read last. With the lock."""
        mark = self._signature()
        if mark == self._mark and mark is not None:
            return
        self._mark, self.locked, self._document, rows = mark, None, {}, dict[Who, dict[str, Any]]()
        try:
            document = json.loads(self.path.read_text(encoding="utf-8")) if mark is not None else {"schema": SCHEMA}
        except (OSError, ValueError) as error:
            self._lock_out(f"it cannot be read ({type(error).__name__})")
            return
        schema = document.get("schema") if isinstance(document, dict) else None
        listed = document.get("children", []) if isinstance(document, dict) else None
        if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1 or not isinstance(listed, list):
            self._lock_out("it is not a file of families")
            return
        if schema > SCHEMA:
            self._lock_out(f"it has schema {schema}, this version reads up to {SCHEMA}")
            return
        for row in listed:
            if (who := _who(row)) is not None:
                rows[who] = row
        self._document = {k: v for k, v in document.items() if k not in ("schema", "children")}
        self._read(rows)

    def _lock_out(self, why: str) -> None:
        self.locked = why
        self._read({})
        log.error("%s is left as it is: %s; nobody looks after an account until it is mended", self.path.name, why)

    def _read(self, rows: dict[Who, dict[str, Any]]) -> None:
        cares, by_parent = dict[Who, Care](), dict[Who, tuple[Who, ...]]()
        for child, row in rows.items():
            listed, agreed = row.get("parents"), row.get("agreed")
            parents = tuple(w for x in listed if (w := _who(x)) is not None) if isinstance(listed, list) else ()
            yes = {k: v for k, v in agreed.items() if isinstance(v, str)} if isinstance(agreed, dict) else {}
            paused = row.get("paused_by")
            cares[child] = Care(child, parents, paused if isinstance(paused, str) else "", yes)
            for parent in parents:
                by_parent[parent] = (*by_parent.get(parent, ()), child)
        self._rows, self._cares, self._by_parent = rows, cares, by_parent

    def _write(self, rows: dict[Who, dict[str, Any]]) -> None:
        """Raises `OSError`: nothing is changed then."""
        if self.locked is not None:
            raise OSError(f"{self.path.name} is left as it is: {self.locked}")
        document = {**self._document, "schema": SCHEMA, "children": [rows[k] for k in sorted(rows)]}
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        try:
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as handle:
                json.dump(document, handle, indent=2, ensure_ascii=False)
            tmp.replace(self.path)
        finally:
            tmp.unlink(missing_ok=True)
        self._mark = self._signature()
        self._read(rows)

    # -- who looks after whom --------------------------------------------------------------------------------

    @property
    def any(self) -> bool:
        with self._lock:
            self._fresh()
            return bool(self._cares)

    def care(self, child: User) -> Care | None:
        """Who looks after this account; None when nobody does."""
        with self._lock:
            self._fresh()
            return self._cares.get(of(child))

    def children(self, parent: User) -> tuple[Who, ...]:
        """The accounts this one looks after, by name."""
        with self._lock:
            self._fresh()
            return tuple(sorted(self._by_parent.get(of(parent), ()), key=lambda who: who[0].casefold()))

    def looks_after(self, parent: User, child: User) -> bool:
        return of(child) in self.children(parent)

    def paused_by(self, child: User) -> str:
        """Who paused this account from their pages; nobody when it is not frozen, or when an operator froze it."""
        found = self.care(child) if child.state != "active" else None
        return found.paused_by if found is not None else ""

    def _change(self, child: Who, **what: Any) -> None:
        self._fresh()
        row = {**self._rows.get(child, {}), **_row(child), **what}
        self._write({**self._rows, child: {k: v for k, v in row.items() if v not in (None, "", {})}})

    def give(self, child: User, parent: User) -> None:
        """`parent` looks after `child` from now on. Raises `OSError`."""
        with self._lock:
            self._fresh()
            found = self._cares.get(of(child))
            parents = found.parents if found is not None else ()
            if of(parent) not in parents:
                self._change(of(child), parents=[_row(who) for who in (*parents, of(parent))])

    def take(self, child: User, name: str) -> bool:
        """This account does not look after `child` any more. A pause of theirs stays until somebody lifts it."""
        with self._lock:
            self._fresh()
            found = self._cares.get(of(child))
            left = [who for who in found.parents if who[0] != name] if found is not None else []
            if found is None or len(left) == len(found.parents):
                return False
            if left:
                self._change(of(child), parents=[_row(who) for who in left])
            else:
                self._write({k: v for k, v in self._rows.items() if k != of(child)})
            return True

    def pause(self, child: User, parent: str) -> None:
        with self._lock:
            self._change(of(child), paused_by=parent)

    def settled(self, names: Collection[str]) -> None:
        """An operator froze or thawed these accounts: no pause of their family holds any more."""
        with self._lock:
            self._fresh()
            held = {k for k, v in self._cares.items() if v.paused_by and k[0] in names}
            if held:
                rows = dict(self._rows)
                for child in held:
                    rows[child] = {k: v for k, v in rows[child].items() if k != "paused_by"}
                self._write(rows)

    def agree(self, child: User, request: str, parent: str, waiting: Iterable[str]) -> None:
        """`parent` is for this request of `child`; `waiting`: those of the child nobody answered, the others go."""
        with self._lock:
            self._fresh()
            found, still = self._cares.get(of(child)), set(waiting)
            if found is not None and request in still:
                kept = {k: v for k, v in found.agreed.items() if k in still}
                self._change(of(child), agreed={**kept, request: parent})

    def agreed(self) -> dict[str, str]:
        """Every request somebody of the family said yes to, with who."""
        with self._lock:
            self._fresh()
            return {k: v for care in self._cares.values() for k, v in care.agreed.items()}

    # -- the accounts that are gone --------------------------------------------------------------------------

    def _without(self, gone: Callable[[Who], bool]) -> None:
        rows = dict[Who, dict[str, Any]]()
        for child, row in self._rows.items():
            parents = self._cares[child].parents
            left = [_row(who) for who in parents if not gone(who)]
            if not gone(child) and left:
                rows[child] = row if len(left) == len(parents) else {**row, "parents": left}
        if rows != self._rows:
            self._write(rows)

    def forget(self, name: str) -> None:
        """An account is deleted: nobody looks after it, and it looks after nobody."""
        with self._lock:
            self._fresh()
            if self.locked is None:
                self._without(lambda who: who[0] == name)

    def settle(self, accounts: Iterable[User]) -> None:
        """Forgets the accounts deleted while the bridge was off."""
        with self._lock:
            self._fresh()
            here = {of(user) for user in accounts}
            if self.locked is None:
                self._without(lambda who: who not in here)
