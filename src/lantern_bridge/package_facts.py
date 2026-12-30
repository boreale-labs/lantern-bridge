# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What a package says of itself, put before what its file name says.

The name of a file is the last thing to trust: it is typed by a person or a tool. The package carries its own proof,
readable without a key (`lantern_bridge.package`): the **ticket** of a NSP (its rights id starts with the application
id) and the ``*.cnmt.xml`` that some tools leave in it (id, type, version exact). `reconcile` puts the two together:

* `sure`: the package and the name say the same id;
* `package`: the name says no id, the package does (a file that was ignored until now is a game of the library);
* `name`: the package says nothing of the id (a plain NSP without ticket nor xml): the name stands;
* `conflict`: the name says another id, or another version, than the package. The package wins and the finding is
  put in the list of things to check.

The facts read are kept in ``packages.sqlite3`` (`schema` 1), keyed by file, size and date: a file that did not change
is not read again, a changed one is read at the next pass. A newer `schema` is read as absent and never written over.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from lantern_bridge import package as pkg
from lantern_bridge.identify import VERSION_NAME_MAX, Identity, build, name_parts

log = logging.getLogger("lantern_bridge.package_facts")

SCHEMA = 1
#: A package states at most this many `*.cnmt.xml` (a game with its add-ons); more are not read.
MAX_XML = 16
TYPES = {"application": "base", "patch": "update", "addoncontent": "dlc"}


@dataclass(frozen=True, slots=True)
class Facts:
    """The readable facts of one package file, as they are kept."""

    #: The application ids of the tickets (16 hex digits each).
    tickets: tuple[str, ...] = ()
    #: What each `*.cnmt.xml` states: id, type (as the xml writes it), version, required system version (numbers).
    xml: tuple[dict[str, str], ...] = ()
    installed_size: int = 0
    installed_exact: bool = False
    #: What the ``*.nacp.xml`` says (`package.nacp_facts`): `display_version`, `titles`, `languages`. A package
    #: holds one at most; added to `schema` 1 (a record without it reads as empty).
    nacp: dict[str, Any] = field(default_factory=dict)
    #: The first system version a ticket's key generation implies (e.g. "15.0.0"), the highest of the tickets.
    min_system: str | None = None
    problems: tuple[str, ...] = ()
    #: A file of a shop only: why its header does not say what it is (`shop_headers`). Added to `schema` 1.
    doubt: str = ""
    #: A ``.nup`` of a shop only: what it says of itself (`nup.NupInfo.record`), or `problem`, why it is not a valid
    #: one. Added to `schema` 1.
    nup: dict[str, Any] = field(default_factory=dict)
    #: A file of another Lantern server only: what that server says of it beside its name (`shop_headers.Said`). Added
    #: to `schema` 1.
    said: dict[str, Any] = field(default_factory=dict)

    def dump(self) -> str:
        return json.dumps(asdict(self), separators=(",", ":"))

    @classmethod
    def load(cls, text: str) -> Facts | None:
        try:
            raw = json.loads(text)
            return cls(
                tickets=tuple(str(t) for t in raw["tickets"]),
                xml=tuple({str(k): str(v) for k, v in x.items()} for x in raw["xml"]),
                installed_size=int(raw["installed_size"]),
                installed_exact=bool(raw["installed_exact"]),
                nacp=_nacp_of(raw.get("nacp")),
                min_system=raw.get("min_system"),
                problems=tuple(str(p) for p in raw.get("problems", ())),
                doubt=str(raw.get("doubt", "")),
                nup=dict(raw.get("nup") or {}),
                said=dict(raw.get("said") or {}),
            )
        except (ValueError, KeyError, TypeError, AttributeError):
            return None


def _nacp_of(raw: object) -> dict[str, Any]:
    """The kept `nacp` record as it is read back: only the three known keys, each of its type; else empty."""
    if not isinstance(raw, dict):
        return {}
    found: dict[str, Any] = {}
    if isinstance(raw.get("display_version"), str):
        found["display_version"] = raw["display_version"]
    titles = raw.get("titles")
    if isinstance(titles, list):
        found["titles"] = [
            {k: str(t.get(k, "")) for k in ("language", "name", "publisher")} for t in titles if isinstance(t, dict)
        ]
    languages = raw.get("languages")
    if isinstance(languages, list):
        found["languages"] = [str(language) for language in languages]
    return found


def read(path: Path) -> Facts:
    """Read the package at `path` (the first part of a cut one). Raises `PackageError` or `OSError`."""
    return read_source(pkg.open_path(path))[1]


def read_source(source: pkg.ReadAt, *, unpacked: bool = True) -> tuple[pkg.Package, Facts]:
    """Read a package wherever it is (`unpacked`: see `package.inspect`). Raises `PackageError`."""
    package = pkg.inspect(source, unpacked=unpacked)
    xml: list[dict[str, str]] = []
    for entry in package.of_kind("cnmt.xml")[:MAX_XML]:
        try:
            found = pkg.cnmt_facts(pkg.read_member(source, package, entry))
        except pkg.PackageError as error:
            package.problems.append(f"{entry.name}: {error}")
            continue
        if "id" in found:
            xml.append(found)
    nacp: dict[str, Any] = {}
    for entry in package.of_kind("nacp.xml")[:1]:
        try:
            nacp = pkg.nacp_facts(pkg.read_member(source, package, entry))
        except pkg.PackageError as error:
            package.problems.append(f"{entry.name}: {error}")
    floor = max((t.key_generation for t in package.tickets), default=None)
    min_system = (
        pkg.SYSTEM_VERSION_OF_GENERATION[floor]
        if floor is not None and floor < len(pkg.SYSTEM_VERSION_OF_GENERATION)
        else None
    )
    return package, Facts(
        tickets=tuple(dict.fromkeys(t.title_id for t in package.tickets)),
        xml=tuple(xml),
        installed_size=package.installed_size,
        installed_exact=package.installed_exact,
        nacp=nacp,
        min_system=min_system,
        problems=tuple(package.problems),
    )


def reconcile(path: str, facts: Facts | None) -> Identity | None:
    """The identity of a file from its name and its facts; None when neither says what it is."""
    parts = name_parts(path)
    if parts is None:
        return None
    named_id, name, named_version, fmt = parts
    if facts is None:
        return build(named_id, named_version or 0, name, fmt) if named_id else None
    found = _pick(named_id, facts)
    if found is None:  # the package does not say which game it is: the name stands, with the size installed
        if not named_id:
            return None
        base = build(named_id, named_version or 0, name, fmt)
        return enriched(base, facts, None)
    app_id, version, kind = found
    problems: list[str] = []
    if named_id and named_id != app_id:
        problems.append(f"the name says {named_id}, the package {app_id}")
    if named_version is not None and version is not None and named_version != version:
        problems.append(f"the name says version {named_version}, the package {version}")
    base = build(app_id, version if version is not None else (named_version or 0), name, fmt)
    if kind is not None and kind != base.type:
        problems.append(f"the package says {kind}, its id says {base.type}")
    confidence = "conflict" if problems else ("sure" if named_id else "package")
    chosen = next((x for x in facts.xml if x["id"] == app_id), None)
    return enriched(replace(base, confidence=confidence, problem="; ".join(problems)), facts, chosen)


def _pick(named_id: str, facts: Facts) -> tuple[str, int | None, str | None] | None:
    """(application id, version, type) the package states: the xml first (id, type and version exact), else its
    ticket. When several games are in it (a base and its add-ons), the one the name points at; else none."""
    xml = {x["id"]: x for x in facts.xml}
    if xml:
        chosen = xml.get(named_id) if named_id in xml else (next(iter(xml.values())) if len(xml) == 1 else None)
        if chosen is not None:
            version = int(chosen["version"]) if "version" in chosen else None
            return chosen["id"], version, TYPES.get(chosen.get("type", "").lower())
        return None
    if named_id in facts.tickets:
        return named_id, None, None
    if len(facts.tickets) == 1:
        return facts.tickets[0], None, None
    return None


def enriched(identity: Identity, facts: Facts, xml: dict[str, str] | None) -> Identity:
    """The identity with what the package adds to it: the size installed, the version people read (the display
    version of the `*.nacp.xml`) and the system version the game asks of the console. The system version is **exact**
    when a `*.cnmt.xml` states it; else it is the floor a ticket's key generation implies (never exact)."""
    if facts.installed_size:
        identity = replace(identity, installed_size=facts.installed_size, installed_exact=facts.installed_exact)
    version_name = facts.nacp.get("display_version")
    if isinstance(version_name, str) and version_name and identity.type != "dlc" and identity.version_name is None:
        identity = replace(identity, version_name=version_name[:VERSION_NAME_MAX])
    asked = pkg.required_system(xml) if xml is not None else 0
    if (named := pkg.system_version_name(asked)) is not None:
        return replace(identity, system=named, system_exact=True)
    if facts.min_system not in (None, "1.0.0") and identity.type != "dlc":  # a floor of 1.0.0 asks for nothing
        return replace(identity, system=facts.min_system, system_exact=False)
    return identity


@dataclass(slots=True)
class Store:
    """``packages.sqlite3``: the facts of the files already read. Safe to share between threads."""

    path: Path
    _db: sqlite3.Connection | None = field(default=None, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _memory: dict[str, tuple[int, int, Facts | None]] = field(default_factory=dict, init=False, repr=False)
    _missing: dict[str, tuple[int, int]] = field(default_factory=dict, init=False, repr=False)
    #: A file written by a newer bridge is only read, never written over.
    readonly: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        try:
            db = sqlite3.connect(self.path, check_same_thread=False)
            db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
            row = db.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()
            if row is None:
                db.execute("INSERT INTO meta VALUES ('schema', ?)", (str(SCHEMA),))
            elif int(row[0]) > SCHEMA:
                self.readonly = True
                log.warning("%s is of a newer schema (%s): its facts are not used", self.path, row[0])
            db.execute(
                "CREATE TABLE IF NOT EXISTS facts (file TEXT PRIMARY KEY, size INTEGER, mtime_ns INTEGER, body TEXT)"
            )
            db.commit()
            self._db = db
        except (sqlite3.Error, ValueError, OSError) as error:
            log.warning("%s cannot be used (%s): the packages are read again at each start", self.path, error)
            self._db = None

    def get(self, file: str, size: int, mtime_ns: int) -> tuple[bool, Facts | None]:
        """(known, facts) of a file that did not change; `known` with no facts is a file that cannot be read."""
        with self._lock:
            hit = self._memory.get(file)
            if hit is not None and hit[:2] == (size, mtime_ns):
                return True, hit[2]
            if self._db is None or self.readonly or self._missing.get(file) == (size, mtime_ns):
                return False, None
            row = self._db.execute("SELECT size, mtime_ns, body FROM facts WHERE file = ?", (file,)).fetchone()
            if row is None or (row[0], row[1]) != (size, mtime_ns):
                if len(self._missing) >= 200_000:
                    self._missing.clear()
                self._missing[file] = (size, mtime_ns)
                return False, None
            facts = Facts.load(row[2]) if row[2] else None
            if facts is not None and facts.tickets and facts.min_system is None:
                return False, None  # read before its key generation was known: read it once more
            self._memory[file] = (size, mtime_ns, facts)
            return True, facts

    def put(self, file: str, size: int, mtime_ns: int, facts: Facts | None) -> None:
        with self._lock:
            if len(self._memory) >= 200_000:
                self._memory.clear()
            self._memory[file] = (size, mtime_ns, facts)
            self._missing.pop(file, None)
            if self._db is None or self.readonly:
                return
            try:
                self._db.execute(
                    "INSERT OR REPLACE INTO facts VALUES (?, ?, ?, ?)",
                    (file, size, mtime_ns, facts.dump() if facts is not None else ""),
                )
                self._db.commit()
            except sqlite3.Error as error:
                log.warning("the facts of %s cannot be kept: %s", file, error)

    def put_all(self, rows: list[tuple[str, int, int, Facts]]) -> None:
        """`put` for many files at once."""
        with self._lock:
            if len(self._memory) + len(rows) >= 200_000:
                self._memory.clear()
            for file, size, mtime_ns, facts in rows:
                self._memory[file] = (size, mtime_ns, facts)
                self._missing.pop(file, None)
            if self._db is None or self.readonly or not rows:
                return
            try:
                self._db.executemany(
                    "INSERT OR REPLACE INTO facts VALUES (?, ?, ?, ?)",
                    [(file, size, mtime_ns, facts.dump()) for file, size, mtime_ns, facts in rows],
                )
                self._db.commit()
            except sqlite3.Error as error:
                log.warning("the facts of %d files cannot be kept: %s", len(rows), error)

    def forget(self, files: list[str]) -> None:
        with self._lock:
            for file in files:
                self._memory.pop(file, None)
            if self._db is not None and not self.readonly and files:
                try:
                    self._db.executemany("DELETE FROM facts WHERE file = ?", [(f,) for f in files])
                    self._db.commit()
                except sqlite3.Error:
                    pass

    def names(self, prefix: str) -> list[str]:
        """The files kept whose name starts with `prefix`."""
        with self._lock:
            held = {file for file in self._memory if file.startswith(prefix)}
            if self._db is not None and not self.readonly:
                rows = self._db.execute(
                    "SELECT file FROM facts WHERE substr(file, 1, ?) = ?", (len(prefix), prefix)
                ).fetchall()
                held.update(row[0] for row in rows)
            return sorted(held)

    def count(self) -> int:
        with self._lock:
            if self._db is None:
                return 0
            return int(self._db.execute("SELECT COUNT(*) FROM facts").fetchone()[0])

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None


#: The store the process uses (set by the runtime); None in a tool that reads without keeping.
STORE: Store | None = None


def facts_of(root: Path, path: str, size: int, mtime_ns: int, *, read_now: bool) -> Facts | None:
    """The facts of a file: what is kept, else (with `read_now`) what the package says. A file that cannot be read
    is remembered as such until it changes."""
    file = str(root / path)
    store = STORE
    if store is not None:
        known, facts = store.get(file, size, mtime_ns)
        if known:
            return facts
    if not read_now:
        return None
    try:
        facts = read(root / path)
    except (pkg.PackageError, OSError) as error:
        log.debug("%s: the package cannot be followed: %s", file, error)
        facts = None
    if store is not None:
        store.put(file, size, mtime_ns, facts)
    return facts
