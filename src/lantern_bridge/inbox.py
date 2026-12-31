# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The arrival folder (`[inbox]`): what a person drops there is checked, named and filed in a folder of the library.

Only what was dropped there moves, and **nothing is ever deleted or written over**:

* a file is left alone until it stayed unchanged for `wait` seconds, under a name that is not one of a copy under way;
  a package that does not hold all its header announces waits `INCOMPLETE_AFTER` before it is set aside;
* the content is compared with what the package announces (`content.py`): a mismatch is not believed before the file
  stayed unchanged for `DAMAGED_AFTER`;
* what cannot be filed goes to ``_a-voir/`` of the arrival folder, with the reason in the journal. A person puts it
  back at the root of the arrival folder to have it looked at again;
* every move is written in ``inbox.sqlite3`` (`schema` 1) **before** a file is touched, so that a stop in the middle
  is finished at the next start (`Inbox.recover`). A newer `schema` is never written over: nothing moves then;
* across two volumes, the file is copied into a hidden work folder of the destination, read back and compared, renamed
  into place, and only then is the original removed;
* in `ask` mode nothing moves before somebody says so (`Inbox.approve`);
* what was set aside can be looked at again (`Inbox.retry`), with what a person decided of it: file it although its
  content does not match, under another name, or as a game they picked. The decision holds for that file only;
* a filed move can be taken back (`Inbox.undo`): the file goes to ``_a-voir/``, only if it is still where it was put,
  unchanged.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import logging
import os
import re
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath

from lantern.server.file_index import IndexStore

from lantern_bridge import content, nup, package_facts, split
from lantern_bridge import package as pkg
from lantern_bridge.config import Config, FolderSource, InboxPlan
from lantern_bridge.game_cache import Pieces
from lantern_bridge.identify import Identity, build, console_of
from lantern_bridge.rows import identify_row

log = logging.getLogger("lantern_bridge.inbox")

SCHEMA = 1
#: The journal, in the folder of the settings.
JOURNAL = "inbox.sqlite3"
LOCK = "inbox.lock"
#: Where what cannot be filed goes, in the arrival folder.
ASIDE = "_a-voir"
#: The work folder of a copy from one volume to another, in the destination (`compress.WORK`: never scanned).
WORK = ".lantern-work-inbox"
#: A package that is still incomplete after this long without a change is set aside.
INCOMPLETE_AFTER = 3600.0
#: A content that does not match is damaged only if the file still did not change after this long: a copy that reserves
#: the whole size first and then stalls looks the same.
DAMAGED_AFTER = 900.0
#: A move that failed is tried again after this long.
RETRY = 3600.0
#: The longest name of a game in a path, in bytes of UTF-8.
NAME_BYTES = 100

#: Why a file was set aside, or an undo was made.
REASONS = {
    "not_a_package": "Not a game package",
    "incomplete": "Incomplete or damaged",
    "damaged": "Damaged or modified: the content is not what the package announces",
    "unknown": "Neither the file nor its name says which game it is",
    "duplicate": "The same file is already in the library",
    "same_version": "Another file of the same version is already in the library",
    "name_taken": "A file of that name is already there",
    "undone": "Filing undone",
}
_PACKAGE = re.compile(r"\.(nsp|nsz|xci|xcz|nup)$", re.IGNORECASE)
#: Names a copy under way has, and what a system leaves in a folder: left where they are.
_TEMPORARY = (".part", ".tmp", ".filepart", ".crdownload", ".partial", "~")
_SYSTEM = frozenset({"thumbs.db", "desktop.ini"})
_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f\[\]]+')
_RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\.|$)", re.IGNORECASE)
_CHUNK = 1 << 20
#: The reasons a person may override, with what overriding them does: file the file anyway, or under another name.
OVERRIDABLE = frozenset({"damaged", "same_version", "name_taken"})


class InboxError(Exception):
    """What was asked is not done; the message says why."""


class _Stopped(Exception):
    """The bridge stops: the move is finished at the next start."""


@dataclass(frozen=True, slots=True)
class Known:
    """A file the library already has."""

    path: Path
    size: int
    sha256: str | None = None
    #: (application id, version) of each version it holds.
    versions: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True, slots=True)
class Unit:
    """What moves together: one file, or all the parts of a cut package."""

    key: str  # its path as a whole, relative to the arrival folder
    files: tuple[tuple[str, int, int], ...]  # (relative path, size, mtime_ns)
    cut: bool = False

    @property
    def head(self) -> str:
        return self.files[0][0]

    @property
    def size(self) -> int:
        return sum(f[1] for f in self.files)


@dataclass(frozen=True, slots=True)
class Decision:
    """What is to be done with a unit: `action` is ``wait``, ``file`` or ``aside``."""

    unit: Unit
    action: str
    reason: str = ""
    detail: str = ""
    identity: Identity | None = None
    name: str = ""
    sha256: str = ""
    #: The SHA-256 of each file of the unit.
    parts: tuple[str, ...] = ()
    targets: tuple[Path, ...] = ()
    #: How far the content was looked at (`content.CHECKED` or `content.STRUCTURE`); empty when it was not read.
    checked: str = ""


@dataclass(frozen=True, slots=True)
class _Reading:
    """What one read of a unit gave, kept while the unit does not change."""

    unit: Unit
    age: float  # how long the unit had been unchanged when it was read
    sha256: str
    parts: tuple[str, ...]
    pieces: bytes
    checked: str
    detail: str
    compressed: bool


@dataclass(frozen=True, slots=True)
class Override:
    """What a person decided of a file put back to be looked at again."""

    size: int
    mtime_ns: int
    allow: frozenset[str] = frozenset()
    #: The game picked for a file that says none.
    app_id: str = ""
    version: int = 0
    name: str = ""


@dataclass(frozen=True, slots=True)
class Filed:
    """A line of the journal."""

    id: int
    at: float
    kind: str  # filed or aside
    reason: str
    detail: str
    actor: str
    state: str  # pending, done, undoing, undone, returning, returned or failed
    title_id: str
    name: str
    files: tuple[tuple[str, str], ...]  # (where it was, under the arrival folder; where it went)
    checked: str = ""


# -- the arrival folder -----------------------------------------------------------------------------------


def _skipped(name: str) -> bool:
    lower = name.lower()
    return name.startswith((".", "~$")) or lower.endswith(_TEMPORARY) or lower in _SYSTEM


def _walk(root: Path) -> Iterator[tuple[str, int, int]]:
    """The regular files of the arrival folder, but what is set aside, hidden, temporary or a system's own (the
    recycle bin and the previews of a NAS start with ``#`` or ``@``). Symbolic links are not followed."""
    for directory, folders, names in os.walk(root, followlinks=False):
        here = Path(directory)
        folders[:] = sorted(
            d
            for d in folders
            if not (d.startswith((".", "@", "#")) or (here == root and d == ASIDE) or (here / d).is_symlink())
        )
        for name in sorted(names):
            if _skipped(name):
                continue
            file = here / name
            try:
                if file.is_symlink() or not file.is_file():
                    continue
                info = file.stat()
                relative = file.relative_to(root).as_posix()
                relative.encode("utf-8")
            except (OSError, UnicodeEncodeError):
                continue  # a name that is not text cannot be written in the journal: the file stays
            yield relative, info.st_size, info.st_mtime_ns


def units(root: Path) -> list[Unit]:
    """What is in the arrival folder, the parts of a cut package together."""
    found: dict[tuple[bool, str], list[tuple[int, tuple[str, int, int]]]] = {}
    for entry in _walk(root):
        path = entry[0]
        part = split.classify(path)
        if part is not None:
            key, number = (True, part[0]), part[1]
        elif nup.whole_of(path) != path:
            key, number = (True, nup.whole_of(path)), int(path.rsplit(".", 1)[1])
        else:
            key, number = (False, path), 0
        found.setdefault(key, []).append((number, entry))
    return [
        Unit(key, tuple(entry for _, entry in sorted(entries)), cut)
        for (cut, key), entries in sorted(found.items(), key=lambda item: item[0][1])
    ]


def unit_key(path: str) -> str:
    """The key of the unit a file belongs to: its own, or that of the package it is a part of."""
    if (part := split.classify(path)) is not None:
        return part[0]
    return nup.whole_of(path)


def signature(unit: Unit) -> str:
    """What says a unit is the one that was looked at."""
    return f"{unit.size}-{max(f[2] for f in unit.files)}"


def set_aside(line: Filed) -> bool:
    """Whether the files of this move are in the folder of what is set aside, for all the journal knows."""
    return (line.kind == "aside" and line.state == "done") or (line.kind == "filed" and line.state == "undone")


def held(lines: Iterable[Filed]) -> list[Filed]:
    """The moves whose files still wait for somebody in the folder of what is set aside."""
    return [line for line in lines if set_aside(line) and os.path.lexists(line.files[0][1])]


# -- names -----------------------------------------------------------------------------------------------


def safe_name(name: str) -> str:
    """A name of a game as a file name every system takes; empty when nothing is left of it."""
    clean = " ".join(_FORBIDDEN.sub(" ", name).split()).strip(" .")
    clean = clean.encode("utf-8", "ignore")[:NAME_BYTES].decode("utf-8", "ignore").strip(" .")
    if _RESERVED.match(clean):
        clean = f"_{clean}"
    return clean


def render(template: str, identity: Identity, name: str) -> PurePosixPath:
    """The path `template` gives, relative to the destination folder."""
    values = {
        "name": safe_name(name) or identity.app_id,
        "title_id": identity.title_id,
        "app_id": identity.app_id,
        "version": str(identity.version_code),
        "type": identity.type,
        "console": console_of(identity.title_id) or "switch",
        "ext": identity.format,
    }
    return PurePosixPath(re.sub(r"\{(\w+)\}", lambda m: values[m[1]], template))


def _targets(
    root: Path, unit: Unit, template: str, identity: Identity, name: str, *, number: int = 1
) -> tuple[Path, ...]:
    """Where each file of the unit goes. A NUP keeps its name; the parts of a cut package keep their numbers. With a
    `number` above 1 the file is told apart from the one that has its name: ``Name (2) [id][v0].nsp``."""
    wanted = render(template, identity, name)
    if number > 1:
        head, mark, tail = wanted.name.partition(" [")
        wanted = wanted.with_name(f"{head} ({number}){mark}{tail}")
    if identity.format == "nup":
        folder = root.joinpath(*wanted.parent.parts)
        return tuple(folder / PurePosixPath(path).name for path, _, _ in unit.files)
    base = root.joinpath(*wanted.parts)
    if not unit.cut:
        return (base,)
    targets = []
    for path, _, _ in unit.files:
        if path.lower().startswith(f"{unit.key.lower()}/"):  # a folder of parts, …nsp/00
            targets.append(base / PurePosixPath(path).name)
        elif path.lower().startswith(f"{unit.key.lower()}."):  # …nsp.00
            targets.append(base.with_name(base.name + path[len(unit.key) :]))
        else:  # the old …xc0, …ns0
            targets.append(base.with_suffix(PurePosixPath(path).suffix))
    return tuple(targets)


# -- the journal -----------------------------------------------------------------------------------------

_COLUMNS = "id, at, kind, reason, detail, actor, state, title_id, name"


class Journal:
    """``inbox.sqlite3``. With `write` off nothing is made nor changed; a file of a newer `schema` is never written."""

    def __init__(self, path: Path, *, write: bool = True) -> None:
        self.path = path
        self.newer = False
        self._checked = False
        self._overrides = False
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        if not write and not path.exists():
            return
        if write:
            os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))  # SQLite gives its journal the same mode
        where = str(path) if write else f"{path.resolve().as_uri()}?mode=ro"
        db = sqlite3.connect(where, uri=not write, check_same_thread=False, timeout=30)
        version = int(db.execute("PRAGMA user_version").fetchone()[0])
        if version > SCHEMA or (version == 0 and not write):
            self.newer = version > SCHEMA
            db.close()
            return
        if version == 0:
            db.executescript(
                "BEGIN;"
                "CREATE TABLE IF NOT EXISTS moves (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, kind TEXT,"
                " reason TEXT, detail TEXT, actor TEXT, state TEXT, title_id TEXT, app_id TEXT, version INTEGER,"
                " name TEXT, sha256 TEXT);"
                "CREATE TABLE IF NOT EXISTS files (move INTEGER, seq INTEGER, relative TEXT, origin TEXT,"
                " destination TEXT, size INTEGER, mtime_ns INTEGER, sha256 TEXT, placed_mtime_ns INTEGER,"
                " undone_to TEXT, PRIMARY KEY (move, seq));"
                f"PRAGMA user_version = {SCHEMA};"
                "COMMIT;"
            )
        if write:
            with db:  # a table added keeps the `schema`
                db.execute(
                    "CREATE TABLE IF NOT EXISTS overrides (relative TEXT PRIMARY KEY, size INTEGER,"
                    " mtime_ns INTEGER, allow TEXT, app_id TEXT, version INTEGER, name TEXT)"
                )
        self._overrides = bool(
            db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'overrides'").fetchone()
        )
        #: `checked` came after the first journals: a column added keeps the `schema`.
        self._checked = any(row[1] == "checked" for row in db.execute("PRAGMA table_info(moves)"))
        if write and not self._checked:
            with db:
                db.execute("ALTER TABLE moves ADD COLUMN checked TEXT")
            self._checked = True
        self._db = db

    @property
    def ready(self) -> bool:
        return self._db is not None

    def _rows(self, sql: str, args: Iterable[object] = ()) -> list[tuple]:  # type: ignore[type-arg]
        if self._db is None:
            return []
        with self._lock:
            return self._db.execute(sql, tuple(args)).fetchall()

    def begin(self, decision: Decision, root: Path, actor: str) -> int:
        """Writes a move before anything is touched."""
        if self._db is None:
            raise InboxError("the journal cannot be written")
        identity = decision.identity
        with self._lock, self._db:
            ident = self._db.execute(
                "INSERT INTO moves (at, kind, reason, detail, actor, state, title_id, app_id, version, name, sha256,"
                " checked) VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?)",
                (
                    time.time(),
                    "filed" if decision.action == "file" else "aside",
                    decision.reason,
                    decision.detail,
                    actor,
                    identity.title_id if identity else "",
                    identity.app_id if identity else "",
                    identity.version_code if identity else 0,
                    decision.name,
                    decision.sha256,
                    decision.checked,
                ),
            ).lastrowid
            self._db.executemany(
                "INSERT INTO files (move, seq, relative, origin, destination, size, mtime_ns, sha256)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (ident, seq, path, str(root / path), str(target), size, mtime_ns,
                     decision.parts[seq] if decision.parts else "")
                    for seq, ((path, size, mtime_ns), target) in enumerate(
                        zip(decision.unit.files, decision.targets, strict=True)
                    )
                ],
            )  # fmt: skip
        assert ident is not None  # noqa: S101
        return ident

    def state(self, ident: int, state: str, detail: str | None = None) -> None:
        if self._db is None:
            return
        with self._lock, self._db:
            self._db.execute("UPDATE moves SET state = ? WHERE id = ?", (state, ident))
            if detail is not None:
                self._db.execute("UPDATE moves SET detail = ? WHERE id = ?", (detail, ident))

    def placed(self, ident: int, seq: int, mtime_ns: int) -> None:
        if self._db is not None:
            with self._lock, self._db:
                self._db.execute(
                    "UPDATE files SET placed_mtime_ns = ? WHERE move = ? AND seq = ?", (mtime_ns, ident, seq)
                )

    def override(self, relative: str) -> Override | None:
        if not self._overrides:
            return None
        rows = self._rows(
            "SELECT size, mtime_ns, allow, app_id, version, name FROM overrides WHERE relative = ?", (relative,)
        )
        if not rows:
            return None
        size, mtime_ns, allow, app_id, version, name = rows[0]
        return Override(size, mtime_ns, frozenset(filter(None, allow.split(","))), app_id, version, name)

    def set_override(self, relative: str, override: Override | None) -> None:
        if self._db is None or not self._overrides:
            return
        with self._lock, self._db:
            if override is None:
                self._db.execute("DELETE FROM overrides WHERE relative = ?", (relative,))
                return
            self._db.execute(
                "INSERT OR REPLACE INTO overrides VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    relative,
                    override.size,
                    override.mtime_ns,
                    ",".join(sorted(override.allow)),
                    override.app_id,
                    override.version,
                    override.name,
                ),
            )

    def returning(self, ident: int, current: list[str], mtimes: list[int], targets: list[Path], actor: str) -> None:
        """A move back to the arrival folder, from where the files are now."""
        if self._db is None:
            raise InboxError("the journal cannot be written")
        with self._lock, self._db:
            self._db.execute("UPDATE moves SET state = 'returning', actor = ? WHERE id = ?", (actor, ident))
            self._db.executemany(
                "UPDATE files SET destination = ?, placed_mtime_ns = ?, undone_to = ? WHERE move = ? AND seq = ?",
                [(current[seq], mtimes[seq], str(target), ident, seq) for seq, target in enumerate(targets)],
            )

    def not_returned(self, ident: int) -> None:
        if self._db is not None:
            with self._lock, self._db:
                self._db.execute("UPDATE files SET undone_to = destination WHERE move = ?", (ident,))

    def undoing(self, ident: int, targets: list[Path], actor: str) -> None:
        if self._db is None:
            raise InboxError("the journal cannot be written")
        with self._lock, self._db:
            self._db.execute("UPDATE moves SET state = 'undoing', actor = ? WHERE id = ?", (actor, ident))
            self._db.executemany(
                "UPDATE files SET undone_to = ? WHERE move = ? AND seq = ?",
                [(str(target), ident, seq) for seq, target in enumerate(targets)],
            )

    def files(self, ident: int) -> list[tuple]:  # type: ignore[type-arg]
        """(seq, relative, origin, destination, size, mtime_ns, sha256, placed_mtime_ns, undone_to) of a move."""
        return self._rows(
            "SELECT seq, relative, origin, destination, size, mtime_ns, sha256, placed_mtime_ns, undone_to"
            " FROM files WHERE move = ? ORDER BY seq",
            (ident,),
        )

    def _line(self, row: tuple) -> Filed:  # type: ignore[type-arg]
        files = tuple((f[1], f[8] or f[3]) for f in self.files(row[0]))
        ident, at, kind, reason, detail, actor, state, title_id, name = row
        checked = ""
        if self._checked:
            checked = str(self._rows("SELECT checked FROM moves WHERE id = ?", (ident,))[0][0] or "")
        return Filed(ident, at, kind, reason, detail, actor, state, title_id, name, files, checked)

    def get(self, ident: int) -> Filed | None:
        rows = self._rows(f"SELECT {_COLUMNS} FROM moves WHERE id = ?", (ident,))  # noqa: S608
        return self._line(rows[0]) if rows else None

    def lines(self, limit: int = 100) -> list[Filed]:
        """The latest moves, newest first."""
        rows = self._rows(f"SELECT {_COLUMNS} FROM moves ORDER BY id DESC LIMIT ?", (limit,))  # noqa: S608
        return [self._line(row) for row in rows]

    def unfinished(self) -> list[Filed]:
        states = "'pending', 'undoing', 'returning'"
        rows = self._rows(f"SELECT {_COLUMNS} FROM moves WHERE state IN ({states}) ORDER BY id")  # noqa: S608
        return [self._line(row) for row in rows]

    def name_of(self, title_id: str) -> str:
        """The name a game was last filed under, so that its update joins it."""
        rows = self._rows(
            "SELECT name FROM moves WHERE title_id = ? AND kind = 'filed' AND state = 'done' AND name != ''"
            " ORDER BY id DESC LIMIT 1",
            (title_id,),
        )
        return str(rows[0][0]) if rows else ""

    def sha256(self, ident: int) -> str:
        rows = self._rows("SELECT sha256 FROM moves WHERE id = ?", (ident,))
        return str(rows[0][0] or "") if rows else ""

    def known(self) -> list[Known]:
        """The files filed and still there: the library may not have read them yet."""
        rows = self._rows(
            "SELECT f.destination, SUM(f.size) OVER (PARTITION BY f.move), m.sha256, m.app_id, m.version, f.seq"
            " FROM moves m JOIN files f ON f.move = m.id WHERE m.kind = 'filed' AND m.state = 'done'"
        )
        return [
            Known(Path(destination), size, sha256, ((app_id, version),))
            for destination, size, sha256, app_id, version, seq in rows
            if seq == 0 and Path(destination).is_file()
        ]

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None


# -- moving ----------------------------------------------------------------------------------------------


@contextlib.contextmanager
def _locked(path: Path) -> Iterator[bool]:
    """One mover at a time, the server's or a command's; yields False when another holds the folder."""
    handle = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
        else:
            yield True
    finally:
        os.close(handle)  # the lock goes with it


def _digest(path: Path, stop: Callable[[], bool], *also: Callable[[bytes], object]) -> str:
    """The SHA-256 of a file; `also` are given its bytes on the way."""
    own = hashlib.sha256()
    with path.open("rb") as handle:
        while data := handle.read(_CHUNK):
            if stop():
                raise _Stopped
            own.update(data)
            for take in also:
                take(data)
    return own.hexdigest()


def _rename(source: Path, target: Path) -> None:
    """Gives a file its new name on the same volume, never over another (FileExistsError). OSError EXDEV across
    volumes."""
    try:
        os.link(source, target)  # fails when the target is there, unlike a rename
    except FileExistsError:
        raise
    except OSError as error:
        if error.errno == errno.EXDEV:
            raise
        # no hard links here (SMB, exFAT…): the bridge is the only one that files into this folder
        if os.path.lexists(target):
            raise FileExistsError(errno.EEXIST, "a file is already there", str(target)) from None
        os.rename(source, target)
        return
    try:
        source.unlink()
    except OSError:
        target.unlink()  # the second name only: the file stays where it was
        raise


def _copy(source: Path, target: Path, work: Path, sha256: str, stop: Callable[[], bool]) -> None:
    """Moves across volumes: copy, read back, compare, rename, and only then remove the original."""
    before = source.stat()
    work.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(work.parent).free < before.st_size:
        raise OSError(errno.ENOSPC, "not enough room on the destination")
    try:
        with source.open("rb") as come, work.open("wb") as go:
            while data := come.read(_CHUNK):
                if stop():
                    raise _Stopped
                go.write(data)
            go.flush()
            os.fsync(go.fileno())
        os.utime(work, ns=(before.st_atime_ns, before.st_mtime_ns))
        if _digest(work, stop) != (sha256 or _digest(source, stop)):
            raise OSError(errno.EIO, "the copy does not match the file")
        _rename(work, target)
    finally:
        work.unlink(missing_ok=True)
    try:
        after = source.stat()
    except FileNotFoundError:
        return  # taken away by somebody meanwhile: the copy is all there is, it stays
    try:
        if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
            raise OSError(errno.EBUSY, "the file changed while it was copied")
        source.unlink()
    except OSError:
        target.unlink(missing_ok=True)  # our copy: the original stays
        raise


# -- the engine ------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Inbox:
    """The engine. `step` is one pass; it is called by the runtime every few seconds."""

    plan: InboxPlan
    #: The destination: the folder of the source `plan.to`.
    library: Path
    state: Path
    #: The files the library already has.
    known: Callable[[], Iterable[Known]] = tuple
    #: The name the bridge has for a game, by its title id (its sheet's, Atlas's), else None.
    name_of: Callable[[str], str | None] = lambda _title_id: None
    #: Whether nothing may move now (a maintenance).
    paused: Callable[[], bool] = lambda: False
    stopped: Callable[[], bool] = lambda: False
    #: The folders of every source: the arrival folder is in none of them, whatever links say.
    others: tuple[Path, ...] = ()
    #: Writes a line of the general journal: (kind, title id, detail, actor). Never a path nor a file name.
    tell: Callable[[str, str, str, str], None] = lambda *_: None
    #: A file of the library came or left.
    changed: Callable[[], None] = lambda: None
    #: Given what was read of a file just filed, so that the library does not read it again: (first file, size of the
    #: whole, date, SHA-256, digests of its pieces).
    learn: Callable[[Path, int, int, str, bytes], None] | None = None
    clock: Callable[[], float] = time.monotonic
    journal: Journal | None = None
    #: Why nothing moves, said on the status; empty when all is well.
    problem: str = field(default="", init=False)
    #: What the last pass made of each unit that is in the arrival folder, by its key.
    looked: dict[str, Decision] = field(default_factory=dict, init=False)
    _approved: dict[str, Unit] = field(default_factory=dict, init=False, repr=False)
    _seen: dict[str, tuple[Unit, float]] = field(default_factory=dict, init=False, repr=False)
    _failed: dict[str, float] = field(default_factory=dict, init=False, repr=False)
    _read_of: dict[str, _Reading] = field(default_factory=dict, init=False, repr=False)

    def check(self) -> str:
        """Why the two folders cannot be used; empty when they can."""
        root, library = self.plan.path, self.library
        if not root.is_dir():
            return "the arrival folder is not there"
        if not library.is_dir():
            return "the destination folder is not there"
        real, there, state = root.resolve(), library.resolve(), self.state.resolve()
        for folder in (there, *(other.resolve() for other in self.others)):
            if real.is_relative_to(folder) or folder.is_relative_to(real):
                return "the arrival folder and a folder of the library contain one another"
        if state.is_relative_to(real) or real.is_relative_to(state):
            return "the arrival folder and the folder of the settings contain one another"
        if (root / ASIDE).is_symlink():
            return f"{ASIDE} is a link"
        return ""

    def _ready(self) -> bool:
        self.problem = self.check()
        if not self.problem:
            if self.journal is None:
                try:
                    self.journal = Journal(self.state / JOURNAL)
                except (OSError, sqlite3.Error) as error:
                    self.problem = f"the journal cannot be opened: {error}"
                    return False
            if self.journal.newer:
                self.problem = "the journal is of a newer version: nothing is moved"
            # an unmounted volume looks like an empty folder: the games the library has there would be missing
            elif not any(self.library.iterdir()) and any(k.path.is_relative_to(self.library) for k in self.known()):
                self.problem = "the destination folder is empty while the library has files in it"
        return not self.problem

    # -- looking

    def override_of(self, unit: Unit) -> Override | None:
        """What a person decided of this unit, if it is still the file they decided of."""
        found = self.journal.override(unit.key) if self.journal is not None else None
        if found is None or (found.size, found.mtime_ns) != (unit.size, max(f[2] for f in unit.files)):
            return None
        return found

    def judge(self, unit: Unit, age: float) -> Decision:
        """What is to be done with a unit that stayed unchanged for `age` seconds."""
        override = self.override_of(unit)
        allow: frozenset[str] = frozenset()
        if override is not None:  # looked at before: it is not being copied
            allow, age = override.allow, max(age, INCOMPLETE_AFTER, self.plan.wait)
        if age < self.plan.wait:
            return Decision(unit, "wait", "copying")
        head = self.plan.path / unit.head
        if not _PACKAGE.search(unit.key):
            return Decision(unit, "aside", "not_a_package")
        identity, packaged, why, package = self._read(unit, head)
        if why:
            if age < max(INCOMPLETE_AFTER, self.plan.wait):
                return Decision(unit, "wait", "incomplete", why)
            return Decision(unit, "aside", "incomplete", why)
        if identity is None and override is not None and override.app_id:
            suffix = PurePosixPath(unit.key).suffix[1:].lower()
            identity = replace(build(override.app_id, override.version, override.name, suffix), confidence="hand")
        if identity is None:
            return Decision(unit, "aside", "unknown")
        assert self.journal is not None  # noqa: S101
        name = self.name_of(identity.title_id) or self.journal.name_of(identity.title_id) or packaged or identity.name
        read = self._read_of.get(unit.key)
        # a mismatch read early is read once more before it is believed: the file may have been written since, under
        # the size and date it already had
        if read is None or read.unit != unit or (read.checked == content.DAMAGED and read.age < DAMAGED_AFTER <= age):
            read = self._whole(unit, age, package)
            if read is None:
                return Decision(unit, "wait", "copying")
            self._read_of[unit.key] = read
        found = Decision(
            unit, "file", identity=identity, name=name, sha256=read.sha256, parts=read.parts, checked=read.checked
        )
        clash = self._clash(unit, read.sha256, identity)
        if clash and clash[0] == "duplicate":
            return replace(found, action="aside", reason=clash[0], detail=clash[1])
        if read.compressed and read.checked == content.STRUCTURE:
            read = self._verify(read)
            found = replace(found, checked=read.checked)
        if read.checked == content.DAMAGED and "damaged" not in allow:
            if age < max(DAMAGED_AFTER, self.plan.wait):
                return Decision(unit, "wait", "damaged", read.detail)
            return replace(found, action="aside", reason="damaged", detail=read.detail)
        if clash and "same_version" not in allow:
            return replace(found, action="aside", reason=clash[0], detail=clash[1])
        targets = _targets(self.library, unit, self.plan.template, identity, name)
        number = 1
        while taken := next((t for t in targets if os.path.lexists(t)), None):
            if number < 100 and allow & {"same_version", "name_taken"}:
                number += 1
                other = _targets(self.library, unit, self.plan.template, identity, name, number=number)
                if other != targets:
                    targets = other
                    continue
            return replace(found, action="aside", reason="name_taken", detail=str(taken))
        return replace(found, targets=targets)

    def _whole(self, unit: Unit, age: float, package: pkg.Package | None) -> _Reading | None:
        """Reads the unit once, for its SHA-256 and the check of its NCA; None when it changed meanwhile."""
        whole, check = hashlib.sha256(), content.NcaCheck(package)
        pieces = Pieces() if self.learn is not None else None
        also = [whole.update, check.update, *([pieces.update] if pieces is not None else [])]
        parts = []
        for path, size, mtime_ns in unit.files:
            parts.append(_digest(self.plan.path / path, self.stopped, *also))
            info = (self.plan.path / path).stat()
            if (info.st_size, info.st_mtime_ns) != (size, mtime_ns):
                return None
        checked, detail = check.verdict()
        return _Reading(
            unit,
            age,
            whole.hexdigest(),
            tuple(parts),
            pieces.digests() if pieces is not None else b"",
            checked,
            detail,
            check.compressed,
        )

    def _verify(self, read: _Reading) -> _Reading:
        """Asks ``nsz`` for the compressed contents, when it can: one file (not parts), named as what it is."""
        unit, tool = read.unit, content.nsz_tool(self.state)
        if tool is None or unit.cut or not unit.head.endswith((".nsz", ".xcz")):
            return read
        try:
            checked, detail = content.verify_compressed(tool, self.state, self.plan.path / unit.head, self.stopped)
        except content.Stopped:
            raise _Stopped from None
        info = (self.plan.path / unit.head).stat()
        if (info.st_size, info.st_mtime_ns) != unit.files[0][1:]:
            raise OSError(errno.EBUSY, "the file changed while it was verified")
        read = replace(read, checked=checked, detail=detail, compressed=False)
        self._read_of[unit.key] = read
        return read

    def _read(self, unit: Unit, head: Path) -> tuple[Identity | None, str, str, pkg.Package | None]:
        """(identity, the name the package gives, why it is not whole, the package)."""
        try:
            if nup.is_nup(unit.key):
                info = nup.read_nup(head)
                found = nup.identity_of(info, PurePosixPath(unit.key).name)
                return found, found.name, "", None
            if unit.cut and (split.classify(unit.head) is None or split.parts_of(self.plan.path, unit.head) is None):
                return None, "", "a part is missing", None
            package, facts = package_facts.read_source(pkg.open_path(head))
        except (pkg.PackageError, nup.NupError) as error:
            return None, "", str(error), None
        if cut := next((p for p in package.problems if "cut short" in p), ""):
            return None, "", cut, None
        identity = package_facts.reconcile(unit.head, facts)
        titles = facts.nacp.get("titles") or []
        packaged = next((t["name"] for t in titles if t.get("language") == "AmericanEnglish" and t.get("name")), "")
        return identity, packaged or next((t["name"] for t in titles if t.get("name")), ""), "", package

    def _clash(self, unit: Unit, sha256: str, identity: Identity) -> tuple[str, str] | None:
        """Why the library has this file or this version already, and where."""
        assert self.journal is not None  # noqa: S101
        version = (identity.app_id, identity.version_code)
        other = ""
        for known in [*self.known(), *self.journal.known()]:
            same_version = version in known.versions
            if known.size != unit.size and not same_version:
                continue
            if not known.path.is_file():
                continue
            if known.size == unit.size:
                theirs = known.sha256 or self._hash(known.path)
                if theirs == sha256:
                    return "duplicate", str(known.path)
            if same_version:
                other = str(known.path)
        return ("same_version", other) if other else None

    def _hash(self, path: Path) -> str:
        """The SHA-256 of a file of the library that has none yet, the parts of a cut one end to end."""
        root = path.parent.parent if re.search(r"\.(nsp|nsz|xci|xcz)$", path.parent.name, re.I) else path.parent
        whole = hashlib.sha256()
        try:
            chunks = nup.read_all(path) if nup.is_first_part(path.name) else split.read_all(
                root, path.relative_to(root).as_posix()
            )  # fmt: skip
            for data in chunks:
                if self.stopped():
                    raise _Stopped
                whole.update(data)
        except OSError:
            return ""
        return whole.hexdigest()

    def preview(self) -> list[Decision]:
        """What would be done with what is there now, without waiting for the copies to settle and without moving
        anything. `journal` is then one opened to be read."""
        if why := self.check():
            raise InboxError(why)
        if self.journal is None:
            self.journal = Journal(self.state / JOURNAL, write=False)
        found = []
        for unit in units(self.plan.path):
            age = time.time() - max(f[2] for f in unit.files) / 1e9
            try:
                found.append(self.judge(unit, max(age, 0.0)))
            except OSError as error:
                found.append(Decision(unit, "wait", "unreadable", error.strerror or str(error)))
        return found

    # -- moving

    def step(self) -> int:
        """One pass: finishes what was left, then files or sets aside what is ready; how many moves."""
        if self.paused():
            return 0
        with _locked(self.state / LOCK) as free:
            if not free or not self._ready():
                return 0
            try:
                return self._recover() + self._pass()
            except _Stopped:
                return 0

    def _pass(self) -> int:
        assert self.journal is not None  # noqa: S101
        busy = {relative for line in self.journal.unfinished() for relative, _ in line.files}
        now, moved = self.clock(), 0
        seen: dict[str, tuple[Unit, float]] = {}
        looked: dict[str, Decision] = {}
        for unit in units(self.plan.path):
            before = self._seen.get(unit.key)
            since = before[1] if before is not None and before[0] == unit else now
            seen[unit.key] = (unit, since)
            if busy.intersection(f[0] for f in unit.files):
                continue
            if self.paused() or self.stopped():
                break
            failed = self._failed.get(unit.key)
            if failed is not None and since < failed and now - failed < RETRY and self._approved.get(unit.key) != unit:
                continue
            try:
                decision = looked[unit.key] = self.judge(unit, now - since)
                if decision.action != "wait" and self._may_move(unit):
                    moved += self._move(decision)
                    del looked[unit.key]
            except OSError as error:
                log.warning("a file of the arrival folder cannot be read or moved: %s", error.strerror or error)
                self._failed[unit.key] = now
            except _Stopped:
                raise
            except Exception:  # one odd file holds nothing else back
                log.exception("a file of the arrival folder cannot be handled")
                self._failed[unit.key] = now
        self._seen = seen
        self.looked = looked
        self._approved = {k: v for k, v in self._approved.items() if k in looked}
        self._read_of = {k: v for k, v in self._read_of.items() if k in seen}
        self._failed = {k: v for k, v in self._failed.items() if k in seen}
        return moved

    def _may_move(self, unit: Unit) -> bool:
        return self.plan.mode != "ask" or self._approved.get(unit.key) == unit or self.override_of(unit) is not None

    def approve(self, key: str, seen: str) -> None:
        """Lets the next pass move a unit that waits for a click. `seen` is `signature` of what the person saw."""
        unit = next((u for u in units(self.plan.path) if u.key == key), None)
        if unit is None or signature(unit) != seen:
            raise InboxError("the file changed since: look at it again")
        self._approved[key] = unit

    def approved(self, unit: Unit) -> bool:
        return self._approved.get(unit.key) == unit

    def _aside(self, relative: list[str]) -> tuple[Path, ...]:
        """Free places in ``_a-voir`` for these files, under their own names."""
        base = self.plan.path / ASIDE
        number = 1
        while True:
            folder = base if number == 1 else base / str(number)
            targets = tuple(folder.joinpath(*path.split("/")) for path in relative)
            if not any(os.path.lexists(t) for t in targets):
                return targets
            number += 1

    def _move(self, decision: Decision) -> int:
        assert self.journal is not None  # noqa: S101
        if decision.action == "aside":
            decision = replace(decision, targets=self._aside([f[0] for f in decision.unit.files]))
        ident = self.journal.begin(decision, self.plan.path, "")
        if not self._carry(ident):
            return 0
        self._approved.pop(decision.unit.key, None)
        if decision.action == "file":
            self.journal.set_override(decision.unit.key, None)
        read = self._read_of.pop(decision.unit.key, None)
        if read is not None and self.learn is not None and decision.action == "file":
            self._tell_read(ident, read)
        return 1

    def _tell_read(self, ident: int, read: _Reading) -> None:
        assert self.journal is not None and self.learn is not None  # noqa: S101, PT018
        files = self.journal.files(ident)
        placed = max(f[7] for f in files)
        self.learn(Path(files[0][3]), read.unit.size, placed, self.journal.sha256(ident), read.pieces)

    def _carry(self, ident: int, *, recovering: bool = False) -> bool:
        """Makes (or finishes) the moves of a line of the journal; whether they are all made."""
        assert self.journal is not None  # noqa: S101
        line = self.journal.get(ident)
        assert line is not None  # noqa: S101
        returning = line.state == "returning"
        undo = returning or line.state == "undoing"
        root = self.plan.path if undo or line.kind == "aside" else self.library
        for seq, _, origin, destination, size, mtime_ns, sha256, placed, undone_to in self.journal.files(ident):
            source, target, seen = Path(origin), Path(destination), mtime_ns
            if undo:
                source, target, seen = Path(destination), Path(undone_to), placed
            work = root / WORK / f"{ident}-{seq}.part"
            try:
                self._carry_one(
                    source, target, root=root, work=work, seen=(size, seen), sha256=sha256, recovering=recovering
                )
            except InboxError as error:
                log.warning("move %d of the arrival folder cannot be finished: %s", ident, error)
                self.journal.state(ident, "failed", str(error))
                return False
            except OSError as error:
                if seq == 0:  # nothing moved: it is looked at (or asked) again later
                    before = "undone" if returning and line.kind == "filed" else "done"
                    if returning:
                        self.journal.not_returned(ident)
                    self.journal.state(
                        ident, before if undo else "failed", None if undo else str(error.strerror or error)
                    )
                raise
            if not undo:
                self.journal.placed(ident, seq, target.stat().st_mtime_ns)
        with contextlib.suppress(OSError):
            (root / WORK).rmdir()  # ours, and empty
        self.journal.state(ident, "returned" if returning else "undone" if undo else "done")
        if returning:
            return True  # the next pass says what became of it
        kind = "inbox_undone" if undo else "inbox_filed" if line.kind == "filed" else "inbox_aside"
        self.tell(kind, line.title_id, line.reason, line.actor)
        if line.kind == "filed":
            self.changed()
        return True

    def _carry_one(
        self,
        source: Path,
        target: Path,
        *,
        root: Path,
        work: Path,
        seen: tuple[int, int],
        sha256: str,
        recovering: bool,
    ) -> None:
        """One file, whatever was done of it before a stop."""
        there, gone = os.path.lexists(target), not os.path.lexists(source)
        if there and gone:
            return
        if gone:
            raise InboxError("the file is not there any more")
        if there:
            if not recovering:
                raise InboxError("another file took the place: nothing is written over")
            if os.path.samefile(source, target):
                source.unlink()  # its second name was given: the first one goes
            elif sha256 and _digest(source, self.stopped) == sha256 == _digest(target, self.stopped):
                source.unlink()  # the copy was made and compared: the original goes
            else:
                raise InboxError("another file took the place: both are left as they are")
            return
        info = source.stat()
        if (info.st_size, info.st_mtime_ns) != seen:
            raise InboxError("the file changed since")
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.parent.resolve().is_relative_to(root.resolve()):
            raise InboxError("the place leaves the folder through a link")
        work.unlink(missing_ok=True)  # a copy a stop left half made: the original is here
        try:
            _rename(source, target)
        except OSError as error:
            if error.errno != errno.EXDEV:
                raise
            _copy(source, target, work, sha256, self.stopped)

    def _recover(self) -> int:
        assert self.journal is not None  # noqa: S101
        finished = 0
        for line in self.journal.unfinished():
            try:
                finished += self._carry(line.id, recovering=True)
            except OSError as error:
                log.warning("move %d of the arrival folder is still to finish: %s", line.id, error.strerror or error)
        return finished

    def undo(self, ident: int, actor: str = "") -> Filed:
        """Takes a filing back: the files go to ``_a-voir``. `InboxError` when that cannot be done safely."""
        if self.paused():
            raise InboxError("the bridge is in maintenance: nothing moves")
        with _locked(self.state / LOCK) as free:
            if not free:
                raise InboxError("files are being moved right now: try again in a moment")
            if not self._ready():
                raise InboxError(self.problem)
            assert self.journal is not None  # noqa: S101
            line = self.journal.get(ident)
            if line is None or line.kind != "filed" or line.state != "done":
                raise InboxError("there is no filing of that number to take back")
            files = self.journal.files(ident)
            for _, _, _, destination, size, _, _, placed, _ in files:
                path = Path(destination)
                if path.is_symlink() or not path.is_file():
                    raise InboxError("the file was moved by another tool: it is not where it was put")
                info = path.stat()
                if (info.st_size, info.st_mtime_ns) != (size, placed):
                    raise InboxError("the file changed since it was filed")
            targets = [self.plan.path.joinpath(ASIDE, *f[1].split("/")) for f in files]
            if any(os.path.lexists(t) for t in targets):
                raise InboxError(f"a file of that name is already in {ASIDE}")
            self.journal.undoing(ident, targets, actor)
            try:
                self._carry(ident)
            except OSError as error:
                raise InboxError(f"the file cannot be moved: {error.strerror or error}") from error
            done = self.journal.get(ident)
            assert done is not None  # noqa: S101
            if done.state != "undone":
                raise InboxError(done.detail)
            return done

    def retry(self, ident: int, actor: str = "", *, game: tuple[str, int, str] | None = None) -> None:
        """Puts what was set aside (or a filing taken back) at the root of the arrival folder again, to be filed. The
        reason it was set aside for is overridden when that can be (`OVERRIDABLE`); `game` is (application id,
        version, name) for a file that says none."""
        if self.paused():
            raise InboxError("the bridge is in maintenance: nothing moves")
        with _locked(self.state / LOCK) as free:
            if not free:
                raise InboxError("files are being moved right now: try again in a moment")
            if not self._ready():
                raise InboxError(self.problem)
            assert self.journal is not None  # noqa: S101
            line = self.journal.get(ident)
            if line is None or not set_aside(line):
                raise InboxError("there is nothing set aside under that number")
            files = self.journal.files(ident)
            current, mtimes = [], []
            for _, _, _, destination, size, mtime_ns, _, placed, undone_to in files:
                path = Path(undone_to if line.state == "undone" else destination)
                if path.is_symlink() or not path.is_file():
                    raise InboxError("the file is not there any more")
                info = path.stat()
                if (info.st_size, info.st_mtime_ns) != (size, placed or mtime_ns):
                    raise InboxError("the file changed since it was set aside")
                current.append(str(path))
                mtimes.append(info.st_mtime_ns)
            targets = [self.plan.path.joinpath(*f[1].split("/")) for f in files]
            if any(os.path.lexists(t) for t in targets):
                raise InboxError("a file of that name is already in the arrival folder")
            relative = [f[1] for f in files]
            key = unit_key(relative[0])
            size, newest = sum(f[4] for f in files), max(mtimes)
            before = self.journal.override(key)
            if before is not None and (before.size, before.mtime_ns) != (size, newest):
                before = None
            allow = before.allow if before else frozenset()
            if line.kind == "aside" and line.reason in OVERRIDABLE:
                allow |= {line.reason}
            app_id, version, name = game or ((before.app_id, before.version, before.name) if before else ("", 0, ""))
            self.journal.set_override(key, Override(size, newest, allow, app_id, version, name))
            self.journal.returning(ident, current, mtimes, targets, actor)
            try:
                self._carry(ident)
            except OSError as error:
                raise InboxError(f"the file cannot be moved: {error.strerror or error}") from error
            done = self.journal.get(ident)
            assert done is not None  # noqa: S101
            if done.state != "returned":
                raise InboxError(done.detail)

    def close(self) -> None:
        if self.journal is not None:
            self.journal.close()
            self.journal = None


# -- with the bridge ---------------------------------------------------------------------------------------


def known_in(index: IndexStore, roots: Mapping[str, Path]) -> list[Known]:
    """The files of the folders, as the index has them."""
    found = []
    for source, root in roots.items():
        for row in index.rows(source):
            identity = identify_row(root, row.path, row.size, row.mtime_ns, shop=source)
            versions = identity.versions if identity is not None else ()
            found.append(Known(root / row.path, row.size, row.sha256, versions))
    return found


def library_of(config: Config) -> Path:
    """The folder of the source the arrivals are filed in (`parse_inbox` made sure there is one)."""
    assert config.inbox is not None  # noqa: S101
    return next(s.path for s in config.sources if isinstance(s, FolderSource) and s.id == config.inbox.to)
