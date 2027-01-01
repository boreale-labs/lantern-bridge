# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A complete copy of the bridge, accounts and pairings included, sealed for its operator; and its restoration.

**The copy** is a zip written straight into an age file (age.py): `manifest.json` (`schema` 1, `kind` "complete": the
bridge's id and version, the time, what it holds, what it leaves out), `config.toml`, and every file of the state that
nothing gives back (`DATABASES`, `DOCUMENTS`, `FOLDERS`, the key of the sealed secrets). It is made with the public key
of the settings alone: neither the bridge nor whoever takes its disk can open the copies of before. Without the private
key, which only the operator has, nobody can.

What is left out is so on purpose (`LEFT_OUT`): what the bridge finds or fetches again, and the console keys and other
secrets the operator put beside it. A test makes a bridge write all its files and refuses one that is neither held nor
left out.

**The accesses** are also written alone, much smaller, in `ACCESS` beside the copies, within a minute of a change: who
has an account, a pairing, a token, a link. Restored with an older copy, they keep closed what was closed since, and
keep the consoles paired since. Without that file (or when asked), the invitations and first-access links of the copy
are closed, since nobody can say which were used or taken back, and the restoration says what it cannot know.

**The restoration** builds the whole state beside the present one, settles it (`_settle`: what was waiting to leave may
have left already, so it does not leave again; the counters start higher than any the consoles have seen), opens every
database, and only then swaps, keeping what it replaces as `<name>.before-restore`. `check` is that same restoration
in a scratch folder, without the swap: it is done after each copy is written, and on demand with the operator's key.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import time
import zipfile
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from lantern.server.accounts import utc
from lantern.server.sync import new_generation

from lantern_bridge import __version__, age, sealing, sheet_images
from lantern_bridge.about import KEPT
from lantern_bridge.backup import CONFIG, MANIFEST, MAX_BYTES, BackupError, _copy_database
from lantern_bridge.config import Config, ConfigError, load, parse_text
from lantern_bridge.copies import Record, when

log = logging.getLogger("lantern_bridge.backup")

SCHEMA = 1
COMPLETE, ACCESSES = "complete", "access"
#: The accesses alone, beside the copies.
ACCESS = "lantern-bridge-access.age"

ACCOUNTS, TOKENS, FEEDS = "accounts.sqlite3", "api-tokens.sqlite3", "feeds.sqlite3"
MAIL, HOOKS, OUTBOX, SENDINGS = "mail.sqlite3", "api-events.sqlite3", "outbox.sqlite3", "sendings.sqlite3"
NOTICES, SYNC, MESSAGES, INDEX = "notices.sqlite3", "sync.sqlite3", "messages.sqlite3", "index.sqlite3"
MAINTENANCE, PICKUPS, LINE = "maintenance.sqlite3", "pickups.sqlite3", "line.sqlite3"
#: The lists of their games people made on web sites (`kept_lists`).
SITE_LISTS = "site-lists.sqlite3"
#: What was signed for the days without this bridge (`passes`): a copy would not know the passes given since, and could
#: never withdraw them. It is left out, and taken away by a restoration: everything is then signed with a new key.
OFFLINE = "offline.sqlite3"
DATABASES = (
    ACCOUNTS,
    TOKENS,
    FEEDS,
    "diary.sqlite3",
    MESSAGES,
    SENDINGS,
    OUTBOX,
    "requests.sqlite3",
    SYNC,
    PICKUPS,
    SITE_LISTS,
    "telemetry.sqlite3",
    NOTICES,
    "push.sqlite3",
    MAIL,
    HOOKS,
    MAINTENANCE,
    LINE,
    "activity.sqlite3",
    "statistics.sqlite3",
    INDEX,
    "packages.sqlite3",
    "upstream.sqlite3",
    "problems.sqlite3",
    "inbox.sqlite3",  # what was filed from the arrival folder, and can be taken back
)
#: Who signs in, and the roles each holds. `ADMIN` is the operators of before the accounts held the roles: a copy made
#: then still has it, and the bridge takes it over when it starts (`takeover.py`, with which this entry goes).
PEOPLE, ADMIN = "people.json", "admin.json"
#: The roles made in the pages, which operators and groups name.
ROLES = "roles.json"
#: What each linked bridge may see: its account never goes anywhere without it.
SHARES = "shares.json"
#: Who looks after whose account.
FAMILY = "family.json"
#: What the grants are signed with. A restoration has it drawn again (`OFFLINE`): the mirrors learn it by themselves.
SECRETS = "secrets.json"
DOCUMENTS = (
    PEOPLE,
    ADMIN,
    ROLES,
    "messages-handled.json",
    "news.json",
    "associations.json",
    "cleanup.json",
    "sheet-edits.json",
    "message-templates.json",
    "pinned-games.json",
    "homebrew-choices.json",
    "links.json",
    "mirrors.json",
    SHARES,
    FAMILY,
    "deposits.json",
    "copied.json",
    "offsite.json",  # where the copies go, and its password, sealed: a restored bridge goes on sending
    SECRETS,
)
#: The saves of the AeroFoil source, and what the consoles' apps keep here: files that do not change once written, named
#: by an index. What is still being sent (`saves/uploads`) is not one.
APP_BACKUPS = "app-backups"
FOLDERS = {"saves": "archives", APP_BACKUPS: "data"}
#: The images put by hand on the sheets: a folder of files named by content, with no index of its own.
IMAGES = sheet_images.FOLDER
KEY = sealing.FILE
#: Who may come in, and with what.
ACCESS_DATABASES, ACCESS_DOCUMENTS = (ACCOUNTS, TOKENS, FEEDS), (PEOPLE, ADMIN, ROLES, SHARES, FAMILY)

#: Left out on purpose. The first part is found or fetched again, the second is the operator's to keep.
LEFT_OUT = (
    "groups.sqlite3",  # the play time the consoles share: they send again what the server lost
    "cache", "cache.sqlite3", "atlas.json", "atlas-*.json", "atlas-images", "nlib", "shop-images", "homebrew",
    "ages.json", "network.sqlite3", "status.sqlite3", "compress-ratios.json", "backups", "copies.json",
    "config.toml.previous",
    "prod.keys", "keys.txt", "secrets.json.lock", "inbox.lock",
    "mirroring.json",  # the copies of another bridge, which says again what it wants
    "mirroring-withdrawn.json",  # and what it withdrew
    OFFLINE,
    "deposits", "stand-ins",  # those other bridges leave here, sealed: they send them again
    "standby.json", "standby",  # what this very machine knows of those it leaves
    "before-one-account-*",  # what `takeover.py` kept of the files it changed, to put back with the old version
)  # fmt: skip

_PART = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*")
_CHUNK = 1 << 20
#: Added to every counter of a restored database: the consoles, and what follows the events, may have seen numbers
#: given after the copy, and ask only for what comes after them.
LEAP = 1_000_000


class OtherKey(BackupError):
    """The copy was sealed for another key than the one given."""


@dataclass(frozen=True, slots=True)
class Copy:
    """What the manifest of a copy says."""

    kind: str
    uid: str
    version: str
    created: float
    holds: Mapping[str, int] = field(default_factory=dict)
    restored: int = 0  # how many restorations its bridge came from
    whole: bool = True  # the apps' backups are in it
    #: Of the copy its bridge came from: when it was made, and its accesses, and whether it was whole. None: from none.
    came_made: float | None = None
    came_access: float | None = None
    came_whole: bool = True


@dataclass(frozen=True, slots=True)
class Restored:
    """What a restoration did, or would do."""

    copy: Copy
    names: list[str]
    #: When the accesses put back were written; None: they are those of the copy.
    access: float | None = None
    closed: int = 0  # invitations and first-access links closed, since nobody knows which still held
    gone: int = 0  # accounts of the copy deleted since, erased here too
    dropped: int = 0  # messages, calls and letters that were waiting, and do not leave


# -- making ----------------------------------------------------------------------------------------------------------


@contextlib.contextmanager
def _scratch(state_dir: Path) -> Iterator[Path]:
    """A folder of the state itself: what is copied there is as well guarded as where it comes from."""
    state_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".copying-", dir=state_dir, ignore_cleanup_errors=True) as folder:
        yield Path(folder)


def sweep(state_dir: Path) -> None:
    """The folders a bridge stopped in the middle of a copy left behind."""
    for left in state_dir.glob(".copying-*"):
        shutil.rmtree(left, ignore_errors=True)


def _files(state_dir: Path, folder: str) -> Iterator[str]:
    """Its index first: a file it names may go before it is read, never come after."""
    base = state_dir / folder
    if (base / "index.json").is_file():
        yield f"{folder}/index.json"
    with contextlib.suppress(OSError):
        for path in sorted((base / FOLDERS[folder]).iterdir()):
            if path.is_file() and _PART.fullmatch(path.name):
                yield f"{folder}/{FOLDERS[folder]}/{path.name}"


def size_of(state_dir: Path, folder: str = APP_BACKUPS) -> int:
    """How many bytes a folder adds to a copy."""
    total = 0
    for name in _files(state_dir, folder):
        with contextlib.suppress(OSError):
            total += (state_dir / name).stat().st_size
    return total


def _count(database: Path, table: str, where: str = "") -> int:
    if not database.exists():
        return 0
    with contextlib.closing(sqlite3.connect(database)) as db:
        if table not in _tables(db):
            return 0
        return int(db.execute(f"SELECT count(*) FROM {table} {where}").fetchone()[0])  # noqa: S608


def _tables(db: sqlite3.Connection) -> set[str]:
    return {str(name) for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in db.execute(f"PRAGMA table_info({table})")}


def _listed(path: Path, key: str) -> list[Any]:
    try:
        found = json.loads(path.read_text(encoding="utf-8")).get(key)
    except (OSError, ValueError, AttributeError):
        return []
    return found if isinstance(found, list) else []


def _holds(copied: Path, state_dir: Path, app_backups: bool) -> dict[str, int]:
    """What a person wants to know of a copy, counted in the files that go in it."""
    kept = _listed(state_dir / APP_BACKUPS / "index.json", "backups") if app_backups else []
    return {
        "accounts": _count(copied / ACCOUNTS, "users"),
        "consoles": _count(copied / ACCOUNTS, "devices"),
        "operators": len(_listed(copied / ADMIN, "operators"))
        + sum(1 for one in _listed(copied / PEOPLE, "people") if isinstance(one, dict) and one.get("roles")),
        "messages": _count(copied / MESSAGES, "messages"),
        "app_backups": len(kept),
        "app_backup_bytes": size_of(state_dir) if app_backups else 0,
        "hashes": _count(copied / INDEX, "files", "WHERE sha256 IS NOT NULL"),
    }


def _seal_key(state_dir: Path) -> bytes | None:
    """The key of the sealed secrets, wherever it is kept; None when nothing was ever sealed."""
    path = sealing.Sealer(state_dir).path
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _write(dest: Path, public: str, fill: Callable[[zipfile.ZipFile], None]) -> bytes:
    """Fills a zip sealed for `public` in `dest`; returns the key of this one file, to read it back."""
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as out:
        os.chmod(dest, 0o600)
        sealed = age.Sealing(out, public)
        with zipfile.ZipFile(sealed, "w", zipfile.ZIP_DEFLATED) as archive:
            fill(archive)
        sealed.finish()
        out.flush()
        os.fsync(out.fileno())
    return sealed.file_key


def _manifest(kind: str, uid: str, now: float, **more: Any) -> str:
    bridge = {"uid": uid, "version": __version__}
    return json.dumps({"schema": SCHEMA, "kind": kind, "bridge": bridge, "created": now, **more}, indent=2)


def make(
    state_dir: Path, config_path: Path, dest: Path, public: str, *, app_backups: bool = True, now: float | None = None
) -> bytes:
    """Writes a complete copy sealed for `public` to `dest`; returns what opens this file alone (for `check`)."""
    config = load(config_path)
    stamp = time.time() if now is None else now
    icon = config.about.icon
    with _scratch(state_dir) as scratch:
        # Who may come in is copied first: a message of an account that is not there yet is worth less than an account.
        for name in DATABASES:
            if (state_dir / name).exists():
                _copy_database(state_dir / name, scratch / name)
        for name in DOCUMENTS:
            with contextlib.suppress(FileNotFoundError):  # written whole then renamed: always consistent
                shutil.copyfile(state_dir / name, scratch / name)
        folders = [name for name in FOLDERS if app_backups or name != APP_BACKUPS]

        def fill(archive: zipfile.ZipFile) -> None:
            holds = _holds(scratch, state_dir, app_backups)
            left = [] if app_backups else [APP_BACKUPS]
            record = Record(state_dir)
            came = record.get("restored") or {}
            more: dict[str, Any] = {"restored": record.restorations, "holds": holds, "without": left}
            if (since := when(came, "made")) is not None:
                access = max(since, when(came, "access") or 0.0)
                more["came"] = {"made": since, "access": access, "whole": came.get("whole") is not False}
            manifest = _manifest(COMPLETE, config.uid, stamp, **more)
            archive.writestr(MANIFEST, manifest)
            archive.write(config_path, CONFIG)
            if icon is not None and KEPT.fullmatch(icon) and (config_path.parent / icon).is_file():
                archive.write(config_path.parent / icon, icon)
            if (key := _seal_key(state_dir)) is not None:
                archive.writestr(KEY, key)
            for path in sorted(scratch.iterdir()):
                archive.write(path, path.name)
            for folder in folders:
                for name in _files(state_dir, folder):
                    with contextlib.suppress(FileNotFoundError):  # erased meanwhile
                        archive.write(state_dir / name, name, zipfile.ZIP_STORED)  # they are sealed or packed already
            with contextlib.suppress(OSError):
                for path in sorted((state_dir / IMAGES).iterdir()):
                    if sheet_images.NAME.fullmatch(path.name):
                        with contextlib.suppress(FileNotFoundError):  # taken off meanwhile
                            archive.write(path, f"{IMAGES}/{path.name}", zipfile.ZIP_STORED)

        return _write(dest, public, fill)


# -- the accesses ------------------------------------------------------------------------------------------------------

#: What changes at every visit, and says nothing of who may come in.
_RESTLESS = {ACCOUNTS: ("devices", "last_used"), TOKENS: ("tokens", "used"), FEEDS: ("feeds", "used")}


def access_digest(state_dir: Path) -> str:
    """What changes whenever who may come in does."""
    digest = hashlib.sha256()
    for name in ACCESS_DATABASES:
        if not (state_dir / name).exists():
            continue
        with contextlib.closing(sqlite3.connect(f"file:{state_dir / name}?mode=ro", uri=True, timeout=5)) as db:
            for table in sorted(_tables(db)):
                columns = sorted(c for c in _columns(db, table) if (table, c) != _RESTLESS[name])
                asked = ", ".join(f'"{c}"' for c in columns)
                digest.update(f"{name}/{table}\0".encode())
                for row in db.execute(f'SELECT {asked} FROM "{table}" ORDER BY 1, 2'):  # noqa: S608
                    digest.update(repr(row).encode())
    for path in (*(state_dir / name for name in ACCESS_DOCUMENTS), sealing.Sealer(state_dir).path):
        with contextlib.suppress(OSError):
            digest.update(path.name.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def write_access(state_dir: Path, config_path: Path, directory: Path, public: str, now: float | None = None) -> None:
    """Puts the accesses as they are now in the folder of the copies."""
    uid = load(config_path).uid
    stamp = time.time() if now is None else now
    directory.mkdir(parents=True, exist_ok=True)
    partial = directory / f".{ACCESS}.partial"
    with _scratch(state_dir) as scratch:
        for name in ACCESS_DATABASES:
            if (state_dir / name).exists():
                _copy_database(state_dir / name, scratch / name)
        for name in ACCESS_DOCUMENTS:
            with contextlib.suppress(FileNotFoundError):
                shutil.copyfile(state_dir / name, scratch / name)

        def fill(archive: zipfile.ZipFile) -> None:
            archive.writestr(MANIFEST, _manifest(ACCESSES, uid, stamp))
            if (key := _seal_key(state_dir)) is not None:
                archive.writestr(KEY, key)
            for path in sorted(scratch.iterdir()):
                archive.write(path, path.name)

        try:
            _write(partial, public, fill)
            os.replace(partial, directory / ACCESS)
        finally:
            partial.unlink(missing_ok=True)


# -- reading -----------------------------------------------------------------------------------------------------------


def sealed(path: Path) -> bool:
    """Whether a file is a sealed one, whatever its name."""
    try:
        with path.open("rb") as file:
            return file.read(len(age.INTRO)) == age.INTRO
    except OSError:
        return False


def _known(name: str) -> bool:
    """Whether a member is one of those a copy holds. Nothing else is ever written to disk."""
    if (
        name in {MANIFEST, CONFIG, KEY, *DATABASES, *DOCUMENTS}
        or KEPT.fullmatch(name)
        or sheet_images.KEPT.fullmatch(name)
    ):
        return True
    parts = PurePosixPath(name).parts
    if "/".join(parts) != name or not parts or parts[0] not in FOLDERS:
        return False
    if len(parts) == 2:
        return parts[1] == "index.json"
    return len(parts) == 3 and parts[1] == FOLDERS[parts[0]] and _PART.fullmatch(parts[2]) is not None


@contextlib.contextmanager
def _opened(
    path: Path, private: str | None, file_key: bytes | None, kind: str
) -> Iterator[tuple[zipfile.ZipFile, Copy]]:
    """The archive in a sealed file, and its manifest, when it is one this version restores."""
    if private is None and file_key is None:
        raise BackupError("this copy is sealed: it takes the recovery key")
    try:
        with path.open("rb") as file:
            opened = age.Opened(file, private, file_key=file_key)
            with zipfile.ZipFile(opened) as archive:
                yield archive, _described(archive, kind)
    except age.WrongKey as error:
        raise OtherKey("this key does not open this copy: it was sealed for another one") from error
    except (age.AgeError, zipfile.BadZipFile, EOFError) as error:
        raise BackupError(f"the copy is damaged, or is not whole: {error}") from error
    except OSError as error:  # the disk it is read from, or the one it is written to
        raise BackupError(str(error)) from error


def _described(archive: zipfile.ZipFile, kind: str) -> Copy:
    infos = archive.infolist()
    if MANIFEST not in archive.namelist():
        raise BackupError("not a copy of lantern-bridge: no manifest")
    try:
        manifest = json.loads(archive.read(MANIFEST))
    except ValueError as error:
        raise BackupError("the manifest is not readable") from error
    schema = manifest.get("schema") if isinstance(manifest, dict) else None
    if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1:
        raise BackupError("the manifest has no schema")
    if schema > SCHEMA:
        raise BackupError(f"the copy has schema {schema}, this version reads up to {SCHEMA}: update lantern-bridge")
    if manifest.get("kind") != kind:
        raise BackupError("this file is not a complete copy" if kind == COMPLETE else "this file is not the accesses")
    if unknown := sorted(i.filename for i in infos if not _known(i.filename)):
        raise BackupError(f"the copy holds files this version does not restore: {', '.join(unknown[:5])}")
    if sum(i.file_size for i in infos) > MAX_BYTES * 16:
        raise BackupError("the copy is too large to be one")
    bridge, holds = manifest.get("bridge"), manifest.get("holds")
    bridge = bridge if isinstance(bridge, dict) else {}
    counts = holds if isinstance(holds, dict) else {}
    restored, came = manifest.get("restored"), manifest.get("came")
    came, without = came if isinstance(came, dict) else {}, manifest.get("without")
    return Copy(
        kind,
        str(bridge.get("uid", "")),
        str(bridge.get("version", "")),
        when(manifest, "created") or 0.0,
        {str(k): v for k, v in counts.items() if isinstance(v, int) and not isinstance(v, bool)},
        restored if isinstance(restored, int) and not isinstance(restored, bool) else 0,
        not (isinstance(without, list) and APP_BACKUPS in without),
        when(came, "made"),
        when(came, "access"),
        came.get("whole") is not False,
    )


def settings_in(path: Path, private: str) -> tuple[Copy, Config]:
    """What a copy says of itself, and its settings, without reading the rest."""
    with _opened(path, private, None, COMPLETE) as (archive, copy):
        try:
            return copy, parse_text(archive.read(CONFIG).decode("utf-8"))
        except (ConfigError, KeyError, UnicodeDecodeError) as error:
            raise BackupError(f"the settings in the copy are not valid: {error}") from error


def ours(path: Path, private: str, state_dir: Path, kind: str = COMPLETE) -> bool:
    """Whether a copy that was in the hands of somebody else was made by this bridge, or by the one that stood in for
    it. Anybody seals a file for a public key; only these two hold the key of the sealed secrets, which is in each."""
    mine = _seal_key(state_dir)
    with _opened(path, private, None, kind) as (archive, _):
        its = archive.read(KEY) if KEY in archive.namelist() else None
    return mine is not None and its is not None and hmac.compare_digest(mine.strip(), its.strip())


def _take_out(archive: zipfile.ZipFile, stage: Path, folders: bool) -> None:
    """Writes the members in `stage`. `folders` False: the files of the folders are read whole, and not kept."""
    for info in archive.infolist():
        name = info.filename
        if name == MANIFEST:
            continue
        with archive.open(info) as source:
            if not folders and PurePosixPath(name).parts[0] in FOLDERS:
                while source.read(_CHUNK):  # its last read compares the checksum
                    pass
                continue
            target = stage / name
            target.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as out:
                shutil.copyfileobj(source, out, _CHUNK)


# -- restoring ---------------------------------------------------------------------------------------------------------


def _sound(stage: Path) -> None:
    for path in sorted(stage.glob("*.sqlite3")):
        try:
            with contextlib.closing(sqlite3.connect(path)) as db:
                result = db.execute("PRAGMA integrity_check").fetchone()
        except sqlite3.Error as error:
            raise BackupError(f"{path.name} cannot be read: {error}") from error
        if result is None or result[0] != "ok":
            raise BackupError(f"{path.name} fails its integrity check")


def _people_of(accounts: Path) -> set[tuple[str, str]]:
    with contextlib.closing(sqlite3.connect(accounts)) as db:
        return {(str(n), str(c)) for n, c in db.execute("SELECT name, created FROM users")}


def _erase_gone(stage: Path, newer: Path) -> int:
    """The accounts of the copy that are no longer in the accesses are deleted, as the pages would: everywhere."""
    from lantern_bridge import accounts, hook_store
    from lantern_bridge.game_requests import open_requests

    if not (stage / ACCOUNTS).exists():
        return 0
    held = _people_of(stage / ACCOUNTS)
    gone = held - (_people_of(newer / ACCOUNTS) if (newer / ACCOUNTS).exists() else set())
    if not gone:
        return 0
    with accounts.opened(stage, stage / CONFIG) as store:
        store.requests = open_requests(stage, lambda _: None)
        try:
            for name, _ in sorted(gone):
                store.delete_user(name)
        finally:
            if store.requests is not None:
                store.requests.close()
    if (stage / HOOKS).exists():
        hooks = hook_store.Store(stage / HOOKS)
        try:
            for name, _ in sorted(gone):
                hooks.forget(name)
        finally:
            hooks.close()
    return len(gone)


def _newer_access(stage: Path, copy: Copy, private: str, places: list[Path]) -> tuple[float | None, int]:
    """Puts the accesses in the place of the copy's when a file beside it holds newer ones of the same bridge.
    Returns when they were written, and how many accounts were gone."""
    best: tuple[float, Path] | None = None
    for path in dict.fromkeys(place if place.is_file() else place / ACCESS for place in places):
        if not path.is_file():
            continue
        try:
            with _opened(path, private, None, ACCESSES) as (_, access):
                if access.uid == copy.uid and access.created > max(copy.created, best[0] if best else 0.0):
                    best = (access.created, path)
        except BackupError as error:
            log.warning("%s is not used: %s", path, error)
    if best is None:
        return None, 0
    newer = stage / ".access"
    newer.mkdir()
    with _opened(best[1], private, None, ACCESSES) as (archive, _):
        _take_out(archive, newer, True)
    _sound(newer)
    gone = _erase_gone(stage, newer)
    for name in (*ACCESS_DATABASES, *ACCESS_DOCUMENTS):
        for suffix in ("", "-wal", "-shm"):
            (stage / f"{name}{suffix}").unlink(missing_ok=True)
        if (newer / name).exists():
            os.replace(newer / name, stage / name)
    if (newer / KEY).exists():
        os.replace(newer / KEY, stage / KEY)
    shutil.rmtree(newer)
    return best[0], gone


def _close_doors(stage: Path) -> int:
    """The invitations and the first-access links of the copy: some may have been used or taken back since."""
    closed = 0
    if (stage / ACCOUNTS).exists():
        with contextlib.closing(sqlite3.connect(stage / ACCOUNTS)) as db, db:
            if "invitations" in _tables(db):
                closed += db.execute("DELETE FROM invitations").rowcount
    with contextlib.suppress(OSError, ValueError):
        data = json.loads((stage / PEOPLE).read_text(encoding="utf-8"))
        people = data.get("people") if isinstance(data, dict) else None
        links = [p for p in people if isinstance(p, dict) and p.get("link")] if isinstance(people, list) else []
        for entry in links:
            del entry["link"]
        if links:
            (stage / PEOPLE).write_text(json.dumps(data, indent=2), encoding="utf-8")
        closed += len(links)
    return closed


#: Why something of before the restoration did not leave: a word of `mail.ways.WHY`, and a text of the outbox.
WHY = "restored"
MISSED = "The bridge was put back from a backup: it may have left already."


def _settle_mail(db: sqlite3.Connection, now: float) -> int:
    stopped = db.execute(
        "UPDATE letters SET state = 'failed', why = ?, content = NULL, last_at = ? "
        "WHERE state IN ('waiting', 'sending')",
        (WHY, now),
    ).rowcount
    tables = _tables(db)
    if "mailings" in tables:
        db.execute("UPDATE mailings SET stopped = 1, goes_on = 0, content = NULL, over = ? WHERE over IS NULL", (now,))
        db.execute("UPDATE mailing_to SET state = 'out' WHERE state IN ('waiting', 'going')")
    db.execute("DELETE FROM codes")
    return stopped


def _settle_hooks(db: sqlite3.Connection, now: float) -> int:
    dropped = db.execute("DELETE FROM deliveries WHERE state = 'waiting'").rowcount
    db.execute("UPDATE destinations SET failures = 0, failing_since = NULL, resume_at = 0")
    if "since" in _columns(db, "destinations"):  # what was dropped does not count against whoever is called
        db.execute("UPDATE destinations SET since = ?", (now,))
    return dropped


def _settle_outbox(db: sqlite3.Connection, now: float) -> int:
    return db.execute(
        "UPDATE outbox SET missed = ?, started = NULL, held = 0 WHERE leaves IS NOT NULL AND missed IS NULL", (MISSED,)
    ).rowcount


def _settle_sendings(db: sqlite3.Connection, now: float) -> int:
    return db.execute(
        "UPDATE sendings SET ended = ?, draft = NULL, image = NULL WHERE until IS NOT NULL AND ended IS NULL", (utc(),)
    ).rowcount


def _settle_notices(db: sqlite3.Connection, now: float) -> int:
    dropped = db.execute("UPDATE lines SET sent = 1 WHERE sent = 0").rowcount
    db.execute("UPDATE digests SET since = ?", (now,))
    return dropped


def _settle_sync(db: sqlite3.Connection, now: float) -> int:
    """A console compares what it has with a generation: a new one makes it read everything again."""
    for (user,) in db.execute("SELECT user FROM accounts").fetchall():
        db.execute("UPDATE accounts SET generation = ? WHERE user = ?", (new_generation(), user))
    return 0


def _settle_pickups(db: sqlite3.Connection, now: float) -> int:
    """A game that waited then may be installed since, or its person may have taken it back: no console gets it now."""
    return db.execute("DELETE FROM pickups WHERE state IN ('waiting', 'seen', 'queued')").rowcount


def _settle_maintenance(db: sqlite3.Connection, now: float) -> int:
    """Who restores the bridge wants it to work: the maintenance of then is over, one planned for later still comes."""
    db.execute("UPDATE windows SET ended = ? WHERE ended IS NULL AND start <= ?", (now, now))
    if any(row[1] == "state" for row in db.execute("PRAGMA table_info(windows)")):
        db.execute("UPDATE windows SET state = NULL WHERE ended IS NOT NULL")  # nobody is told of its end
    return 0


def _settle_line(db: sqlite3.Connection, now: float) -> int:
    """Nobody waits any more where they stood then. Who always goes first, and the passes spent, stay."""
    db.execute("DELETE FROM seats")
    return 0


_SETTLED: dict[str, tuple[str, Callable[[sqlite3.Connection, float], int]]] = {
    MAIL: ("letters", _settle_mail),
    HOOKS: ("deliveries", _settle_hooks),
    OUTBOX: ("outbox", _settle_outbox),
    SENDINGS: ("sendings", _settle_sendings),
    NOTICES: ("lines", _settle_notices),
    SYNC: ("accounts", _settle_sync),
    PICKUPS: ("pickups", _settle_pickups),
    MAINTENANCE: ("windows", _settle_maintenance),
    LINE: ("seats", _settle_line),
}


def _settle(stage: Path, now: float) -> int:
    """Makes the state of then one that can live now; returns how much was waiting to leave and will not."""
    dropped = 0
    for path in sorted(stage.glob("*.sqlite3")):
        with contextlib.closing(sqlite3.connect(path)) as db:
            with db:
                tables = _tables(db)
                table, settle = _SETTLED.get(path.name, ("", None))
                if settle is not None and table in tables:
                    dropped += settle(db, now)
                if "sqlite_sequence" in tables:
                    db.execute("UPDATE sqlite_sequence SET seq = seq + ?", (LEAP,))
            db.execute("PRAGMA journal_mode = DELETE").fetchall()  # one file again, for the move
    return dropped


def _same_key(stage: Path, state_dir: Path, path: Path) -> None:
    """The secrets of the copy open with its key: a key named by the environment must be that one."""
    if not (stage / KEY).exists() or path == state_dir / KEY or not path.exists():
        return
    try:
        same = base64.b64decode(path.read_text("ascii").strip()) == base64.b64decode((stage / KEY).read_text("ascii"))
    except (OSError, ValueError, binascii.Error) as error:
        raise BackupError(f"{path} cannot be read ({type(error).__name__})") from error
    if not same:
        raise BackupError(
            f"{path} ({sealing.VARIABLE}) holds another key than the one of the copy, whose sealed secrets would be "
            "lost: move that file away, and the restoration writes the right one there"
        )


def _staged(
    path: Path, stage: Path, private: str | None, file_key: bytes | None, *, folders: bool, now: float,
    beside: list[Path] | None,
) -> Restored:  # fmt: skip
    """The state a copy gives, whole and settled, in `stage`. `beside`: where newer accesses may be; None: nowhere."""
    with _opened(path, private, file_key, COMPLETE) as (archive, copy):
        if CONFIG not in archive.namelist():
            raise BackupError("not a copy of lantern-bridge: no settings")
        _take_out(archive, stage, folders)
    try:
        config = load(stage / CONFIG)
    except ConfigError as error:
        raise BackupError(f"the settings in the copy are not valid: {error}") from error
    _sound(stage)
    for name, table in (("accounts", "users"), ("consoles", "devices")):
        found = _count(stage / ACCOUNTS, table)
        if found != copy.holds.get(name, found):
            raise BackupError(f"the copy says it holds {copy.holds[name]} {name}, and gives {found}")
    written, gone = None, 0
    if beside is not None and private is not None:
        plan = config.backup.directory  # an absolute folder, on a machine that reaches it as the old one did
        places = [*beside, Path(plan)] if plan and Path(plan).is_absolute() else beside
        written, gone = _newer_access(stage, copy, private, places)
    closed = _close_doors(stage) if written is None else 0
    dropped = _settle(stage, now)
    return Restored(copy, sorted(p.name for p in stage.iterdir()), written, closed, gone, dropped)


def check(
    path: Path, state_dir: Path, private: str | None = None, *, file_key: bytes | None = None, now: float | None = None
) -> Restored:
    """The restoration of a copy in a scratch folder: every byte is read, every database opened, every step done but
    the swap. Raises `BackupError` when it would not come back."""
    with _scratch(state_dir) as stage:
        return _staged(
            path, stage, private, file_key, folders=False, now=time.time() if now is None else now, beside=None
        )


def _aside(path: Path) -> Path:
    return path.with_name(f"{path.name}.before-restore")


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _swap(stage: Path, state_dir: Path, config_path: Path, key: Path) -> None:
    """Puts the state of `stage` in place. What is replaced, or was not in the copy, is kept as `.before-restore`; a
    failure half-way puts everything back."""
    moves: list[tuple[Path, Path]] = []  # what to put, where
    away: list[Path] = []
    for name in (CONFIG, KEY, *DATABASES, OFFLINE, *DOCUMENTS, *FOLDERS, IMAGES):
        target = config_path if name == CONFIG else key if name == KEY else state_dir / name
        source = stage / name
        if source.exists():
            moves.append((source, target))
        elif name == KEY:
            continue  # nothing in the copy is sealed: the key harms nobody
        if target.exists() and not (name == KEY and source.exists() and target.read_bytes() == source.read_bytes()):
            away.append(target)
        elif name == KEY and target.exists():
            moves.pop()
    logos = [(p, config_path.parent / p.relative_to(stage)) for p in stage.rglob("*") if p.is_file()]
    moves += [(p, to) for p, to in logos if KEPT.fullmatch(to.relative_to(config_path.parent).as_posix())]
    undo: list[tuple[Path, Path]] = []
    try:
        for path in away:
            for suffix in ("", "-wal", "-shm"):  # a journal stays with its database: it may hold its last lines
                old = path.with_name(path.name + suffix)
                kept = _aside(path).with_name(_aside(path).name + suffix)
                _remove(kept)
                if old.exists():
                    os.replace(old, kept)
                    undo.append((kept, old))
        for source, target in moves:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(source, target)  # the settings, or the key, may be on another disk
            undo.append((target, source))
    except OSError as error:
        for now, before in reversed(undo):
            with contextlib.suppress(OSError):
                shutil.move(now, before)
        if isinstance(error, PermissionError):  # Windows gives no file that a running bridge holds
            raise BackupError(
                f"{error.filename} cannot be moved: is the bridge stopped, and may this user write there? "
                "Nothing was changed"
            ) from error
        raise


def restore(
    path: Path, state_dir: Path, config_path: Path, private: str, *, as_it_was: bool = False, now: float | None = None,
    number: int = 0, access: Path | None = None, own_key: bool = False,
) -> Restored:  # fmt: skip
    """Puts a complete copy in place, with the bridge stopped. Nothing changes when it is refused.

    `as_it_was`: the accesses are those of the copy, even when newer ones are beside it. `number`: the least this
    restoration counts for, when another bridge of the same name is known to count more than the copy. `access`: one
    more file of accesses. `own_key`: the key of the sealed secrets goes in the state, wherever that of this machine is.
    """
    stamp = time.time() if now is None else now
    seal = state_dir / KEY if own_key else sealing.Sealer(state_dir).path
    with _scratch(state_dir) as stage:
        beside = None if as_it_was else [path.resolve().parent, state_dir / "backups", *([access] if access else [])]
        done = _staged(path, stage, private, None, folders=True, now=stamp, beside=beside)
        _same_key(stage, state_dir, seal)
        _swap(stage, state_dir, config_path, seal)
    record = Record(state_dir)
    entry = {
        "at": stamp,
        "copy": path.name,
        "made": done.copy.created,
        "access": done.access,
        "closed": done.closed,
        "count": max(done.copy.restored + 1, record.restorations + 1, number),
        "whole": done.copy.whole,
        "quiet": True,  # until the sources were read once: see `Runtime`
        "seen": False,
    }
    record.set(restored=entry)
    return done
