# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A backup of the settings and of what the bridge worked out, and its restoration.

The archive is a zip with `manifest.json` (`schema` 1: the bridge's version, the time, the id), `config.toml`, and the
three databases, copied through SQLite's own backup so they are consistent while the bridge runs: `index.sqlite3` (the
hashes: hours of work on a large library) and `activity.sqlite3` (the days, the devices seen, when each version
arrived) and `statistics.sqlite3` (how many consoles had what each day, of nobody in particular); `associations.json`,
the games chosen by hand for the files that do not say theirs; `sheet-edits.json`, what was written for the sheets of
games; `message-templates.json`, the texts to start a message from;
`pinned-games.json`, the games always kept here; and the server's logo, when the pages keep one
(`server-icon/…`). Pairings and accounts are not in it: a copy of them is a secret to guard, so they are only in the
complete copy, which is sealed (complete.py).

A scheduled backup (`[backup]` in the settings, off by default) writes the same archive to a folder, reads it back
as a restoration would (`verify`: the manifest, the settings, each database's integrity) before keeping it, and
only then deletes the oldest ones beyond `keep`. With a recovery key in the settings, what the schedule writes is the
complete copy instead, in the same folder and under the same rules. A failure is a line of the journal and a warning of
the health.

A restoration is done with the bridge stopped (`lantern-bridge restore FILE`): it refuses an archive of a newer
schema or with a name it does not know, and keeps what it replaces beside it as `<name>.before-restore`.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable, Collection
from datetime import datetime, timedelta
from pathlib import Path

from lantern_bridge import __version__
from lantern_bridge.about import KEPT
from lantern_bridge.config import BackupPlan, ConfigError, load
from lantern_bridge.copies import Record
from lantern_bridge.offsite import Sender
from lantern_bridge.sheet_images import FOLDER as IMAGES
from lantern_bridge.sheet_images import KEPT as IMAGE

log = logging.getLogger("lantern_bridge.backup")

SCHEMA = 1
DATABASES = ("index.sqlite3", "activity.sqlite3", "statistics.sqlite3")
#: The files the pages write in the state folder that no scan gives back.
CHOICES = (
    "associations.json",
    "cleanup.json",
    "message-templates.json",
    "pinned-games.json",
    "homebrew-choices.json",
    "roles.json",
    "sheet-edits.json",
)
MANIFEST = "manifest.json"
CONFIG = "config.toml"
#: What an archive may hold (and the logo, `about.KEPT`, and the images put by hand, `sheet_images.KEPT`), nothing else
#: is written to disk.
NAMES = frozenset({MANIFEST, CONFIG, *CHOICES, *DATABASES})
#: The most an archive may unpack to (a sanity limit against a bad file, not a limit of the bridge).
MAX_BYTES = 64 << 30


class BackupError(Exception):
    """The archive cannot be used, said in a sentence."""


def _copy_database(source: Path, dest: Path) -> None:
    # `with connection` only ends a transaction: the connections are closed here, or Windows keeps the files locked.
    with (
        contextlib.closing(sqlite3.connect(f"file:{source}?mode=ro", uri=True)) as src,
        contextlib.closing(sqlite3.connect(dest)) as out,
    ):
        src.backup(out)


def make(state_dir: Path, config_path: Path, dest: Path, now: float | None = None) -> list[str]:
    """Write the archive to `dest`; returns the names it holds."""
    config = load(config_path)
    names = [MANIFEST, CONFIG]
    # The settings (a shop's address may hold its secret) and the index are for the owner: the file is 0600, like the
    # settings it holds, even when it replaces an older one made with looser rights.
    fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.chmod(dest, 0o600)
    with (
        os.fdopen(fd, "wb") as out,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive,
        tempfile.TemporaryDirectory() as scratch,
    ):
        manifest = {
            "schema": SCHEMA,
            "bridge": {"uid": config.uid, "version": __version__},
            "created": int(time.time() if now is None else now),
        }
        archive.writestr(MANIFEST, json.dumps(manifest, indent=2))
        archive.write(config_path, CONFIG)
        icon = config.about.icon
        if icon is not None and KEPT.fullmatch(icon) and (config_path.parent / icon).is_file():
            archive.write(config_path.parent / icon, icon)
            names.append(icon)
        for name in DATABASES:
            source = state_dir / name
            if source.exists():
                copy = Path(scratch) / name
                _copy_database(source, copy)
                archive.write(copy, name)
                names.append(name)
        for name in CHOICES:
            with contextlib.suppress(FileNotFoundError):  # written whole then renamed: always consistent
                archive.write(state_dir / name, name)
                names.append(name)
        with contextlib.suppress(FileNotFoundError):
            for path in sorted((state_dir / IMAGES).iterdir()):
                name = f"{IMAGES}/{path.name}"
                if IMAGE.fullmatch(name):
                    with contextlib.suppress(FileNotFoundError):  # taken off meanwhile
                        archive.write(path, name, zipfile.ZIP_STORED)
                        names.append(name)
    return names


def _validated(archive: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    """The archive's members when it is one this version restores; raises `BackupError` otherwise. Writes nothing."""
    infos = {i.filename: i for i in archive.infolist()}
    if MANIFEST not in infos or CONFIG not in infos:
        raise BackupError("not a lantern-bridge backup: no manifest or no settings")
    if unknown := sorted(n for n in infos if n not in NAMES and not KEPT.fullmatch(n) and not IMAGE.fullmatch(n)):
        raise BackupError(f"the archive holds files this version does not restore: {', '.join(unknown)}")
    if sum(i.file_size for i in infos.values()) > MAX_BYTES:
        raise BackupError("the archive is too large to be a backup")
    try:
        manifest = json.loads(archive.read(MANIFEST))
    except ValueError as error:
        raise BackupError("the manifest is not readable") from error
    schema = manifest.get("schema") if isinstance(manifest, dict) else None
    if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1:
        raise BackupError("the manifest has no schema")
    if schema > SCHEMA:
        raise BackupError(f"the backup has schema {schema}, this version reads up to {SCHEMA}: update lantern-bridge")
    # The settings must load before anything is replaced.
    with tempfile.TemporaryDirectory() as scratch:
        probe = Path(scratch) / CONFIG
        probe.write_bytes(archive.read(CONFIG))
        try:
            load(probe)
        except ConfigError as error:
            raise BackupError(f"the settings in the backup are not valid: {error}") from error
    return infos


def _logos(infos: dict[str, zipfile.ZipInfo]) -> list[str]:
    return [name for name in infos if KEPT.fullmatch(name)]


def _images(infos: dict[str, zipfile.ZipInfo]) -> list[str]:
    return [name for name in infos if IMAGE.fullmatch(name)]


def _open(archive_path: Path) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(archive_path)
    except (zipfile.BadZipFile, OSError) as error:
        raise BackupError(f"not a backup: {error}") from error


def verify(archive_path: Path) -> list[str]:
    """A restoration without the writing: what `restore` would check, and each database opened and checked.

    Returns the names the archive holds; raises `BackupError` when a restoration would fail or put a broken
    database in place. Nothing is written outside a scratch folder.
    """
    with _open(archive_path) as archive:
        infos = _validated(archive)
        if (bad := archive.testzip()) is not None:
            raise BackupError(f"{bad} is damaged in the archive")
        with tempfile.TemporaryDirectory() as scratch:
            for name in DATABASES:
                if name not in infos:
                    continue
                copy = Path(scratch) / name
                copy.write_bytes(archive.read(name))
                try:
                    with contextlib.closing(sqlite3.connect(f"file:{copy}?mode=ro", uri=True)) as db:
                        result = db.execute("PRAGMA integrity_check").fetchone()
                except sqlite3.Error as error:
                    raise BackupError(f"{name} cannot be read: {error}") from error
                if result is None or result[0] != "ok":
                    raise BackupError(f"{name} fails its integrity check")
        return [
            name for name in (MANIFEST, CONFIG, *CHOICES, *DATABASES, *_logos(infos), *_images(infos)) if name in infos
        ]


def restore(archive_path: Path, state_dir: Path, config_path: Path) -> list[str]:
    """Put the archive's files in place; returns the names restored. Nothing is written if the archive is refused."""
    with _open(archive_path) as archive:
        infos = _validated(archive)
        done: list[str] = []
        for name in (CONFIG, *CHOICES, *DATABASES, *_logos(infos), *_images(infos)):
            if name not in infos:
                continue
            # the logo goes beside the settings that name it
            target = (
                config_path if name == CONFIG else (config_path.parent if KEPT.fullmatch(name) else state_dir) / name
            )
            target.parent.mkdir(parents=True, exist_ok=True)
            staging = target.with_name(f".{target.name}.restoring")
            # 0600, as the files it replaces were made (the default rights would open the settings to every user)
            with (
                archive.open(name) as source,
                os.fdopen(os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as out,
            ):
                shutil.copyfileobj(source, out)
            if target.exists() and not KEPT.fullmatch(name) and not IMAGE.fullmatch(name):  # named by bytes: the same
                os.replace(target, target.with_name(f"{target.name}.before-restore"))
            os.replace(staging, target)
            for suffix in ("-wal", "-shm"):  # a leftover journal of the old database would be replayed on the new
                target.with_name(f"{target.name}{suffix}").unlink(missing_ok=True)
            done.append(name)
    return done


# --- The scheduled backup -------------------------------------------------------------------------------------------

PREFIX = "lantern-bridge-backup-"
#: Only files of this form are ever listed or deleted by the schedule.
_ARCHIVE = re.compile(rf"{PREFIX}\d{{8}}-\d{{6}}\.(zip|age)")
#: One is made at a time, whoever asked for it: a server put in place of another shares it.
_MAKING = threading.Lock()
RETRY = 3600.0  # seconds before a failed scheduled backup is tried again


def folder(plan: BackupPlan, config_path: Path) -> Path:
    """Where the scheduled archives go: the plan's folder (a relative one from the settings'), else `backups`."""
    base = config_path.parent
    return (base / plan.directory) if plan.directory else base / "backups"


def archives(directory: Path) -> list[Path]:
    """The scheduled archives of a folder, oldest first (their names carry the time)."""
    try:
        return sorted(p for p in directory.iterdir() if _ARCHIVE.fullmatch(p.name) and p.is_file())
    except OSError:
        return []


def prune(directory: Path, keep: int) -> list[str]:
    """Deletes the oldest scheduled archives, sealed or not, beyond `keep`; returns their names."""
    gone: list[str] = []
    for path in archives(directory)[: max(0, len(archives(directory)) - max(1, keep))]:
        try:
            path.unlink()
        except OSError as error:
            log.warning("the old backup %s could not be deleted: %s", path.name, error)
            continue
        gone.append(path.name)
    return gone


def last_slot(plan: BackupPlan, now: float) -> float:
    """The latest moment a scheduled backup should have run by `now` (local time)."""
    moment = datetime.fromtimestamp(now)
    slot = moment.replace(hour=plan.hour, minute=0, second=0, microsecond=0)
    if plan.every == "weekly":
        slot -= timedelta(days=slot.weekday())  # Monday
    if slot > moment:
        slot -= timedelta(days=7 if plan.every == "weekly" else 1)
    return slot.timestamp()


class Scheduled:
    """The schedule: when a backup is due, makes it, checks it, keeps the newest ones.

    What was last done is read from the folder (the newest archive's time), so a restart forgets nothing; a
    failure is remembered in memory and tried again an hour later.
    """

    def __init__(
        self,
        plan: BackupPlan,
        state_dir: Path,
        config_path: Path,
        event: Callable[..., None] | None = None,
        *,
        uid: str = "",
        own_port: int | None = None,
        own_names: Collection[str] = (),
    ) -> None:
        self.plan, self.state_dir, self.config_path = plan, state_dir, config_path
        self.directory = folder(plan, config_path)
        self._event = event
        self.error: str | None = None
        self.failed: float | None = None
        self.record = Record(state_dir)
        self._access: str | None = None  # what the accesses beside the copies were made of
        #: Sends the sealed copies off this machine; None: nowhere to, or no recovery key to seal them.
        self.sender = (
            Sender(plan.offsite, state_dir, self.directory, uid, event, own_port=own_port, own_names=own_names)
            if plan.offsite is not None and plan.key is not None
            else None
        )

    def last(self) -> float | None:
        """When the newest archive was written (from its name). With a recovery key, only a complete copy counts."""
        found = [p for p in archives(self.directory) if self.plan.key is None or p.suffix == ".age"]
        if not found:
            return None
        stamp = Path(found[-1].name).stem.removeprefix(PREFIX)  # the name carries the local time
        try:
            return time.mktime(time.strptime(stamp, "%Y%m%d-%H%M%S"))
        except (ValueError, OverflowError):
            return None

    def count(self) -> int:
        return len(archives(self.directory))

    def due(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        if self.failed is not None and now - self.failed < RETRY:
            return False
        last = self.last()
        return last is None or last < last_slot(self.plan, now)

    @property
    def running(self) -> bool:
        return _MAKING.locked()

    def run_once(self, now: float | None = None) -> str | None:
        """Makes one backup; returns the archive's name, or None after a failure (said in `error` and the journal)."""
        with _MAKING:
            return self._make(now)

    def start(self, actor: str) -> threading.Thread | None:
        """Makes one now, beside, for `actor`; None when one is being made already."""
        if not _MAKING.acquire(blocking=False):
            return None

        def work() -> None:
            try:
                self._make(actor=actor)
            finally:
                _MAKING.release()

        thread = threading.Thread(target=work, name="lantern-bridge-backup-asked", daemon=True)
        try:
            thread.start()
        except RuntimeError:  # no thread to be had
            _MAKING.release()
            raise
        return thread

    def _make(self, now: float | None = None, actor: str = "") -> str | None:
        stamp = time.time() if now is None else now
        ending = "age" if self.plan.key else "zip"
        name = f"{PREFIX}{time.strftime('%Y%m%d-%H%M%S', time.localtime(stamp))}.{ending}"
        final = self.directory / name
        partial = self.directory / f".{name}.partial"
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            if self.plan.key:
                holds = self._complete(partial, self.plan.key, stamp)
                size = partial.stat().st_size
                os.replace(partial, final)
                entry = {"at": stamp, "name": name, "size": size, "holds": holds}
                self.record.set(copy=entry, checked={"at": time.time() if now is None else now, "name": name})
            else:
                make(self.state_dir, self.config_path, partial, now=stamp)
                verify(partial)
                os.replace(partial, final)
        except (BackupError, ConfigError, OSError, sqlite3.Error, zipfile.BadZipFile) as error:
            with contextlib.suppress(OSError):
                partial.unlink(missing_ok=True)
            self.error, self.failed = str(error) or type(error).__name__, stamp
            log.warning("the backup failed: %s", self.error)
            if self._event is not None:
                self._event("backup_failed", detail=self.error, actor=actor)
            return None
        self.error = self.failed = None
        if self.sender is not None:
            self.sender.wake.set()
        gone = prune(self.directory, self.plan.keep)
        log.info("a backup was written: %s (%d old one(s) deleted)", name, len(gone))
        if self._event is not None:
            self._event("backup_done", subject=name, detail=f"{len(archives(self.directory))} kept", actor=actor)
        return name

    def _complete(self, partial: Path, key: str, stamp: float) -> dict[str, int]:
        """A complete copy, then its restoration in a scratch folder; what it holds."""
        from lantern_bridge import complete  # here: it reads this module

        opens = complete.make(
            self.state_dir, self.config_path, partial, key, app_backups=self.plan.app_backups, now=stamp
        )
        return dict(complete.check(partial, self.state_dir, file_key=opens).copy.holds)

    def refresh_access(self) -> bool:
        """Writes the accesses beside the copies when they changed; whether it did."""
        from lantern_bridge import complete

        if self.plan.key is None:
            return False
        try:
            now = complete.access_digest(self.state_dir)
            if now == self._access and (self.directory / complete.ACCESS).exists():
                return False
            complete.write_access(self.state_dir, self.config_path, self.directory, self.plan.key)
        except (ConfigError, OSError, sqlite3.Error) as error:
            log.warning("the accesses beside the copies could not be written: %s", error)
            return False
        self._access = now
        return True

    def run(self, stop: threading.Event) -> None:
        """The background loop: looks every minute whether a backup is due, and whether the accesses changed."""
        from lantern_bridge import complete

        complete.sweep(self.state_dir)
        sending = None
        if self.sender is not None:  # beside: a long send holds up neither the next copy nor the accesses
            sending = threading.Thread(target=self.sender.run, args=(stop,), name="lantern-bridge-offsite", daemon=True)
            sending.start()
        while not stop.is_set():
            changed = self.refresh_access()
            if self.plan.enabled and self.due():
                changed = self.run_once() is not None or changed
            if changed and self.sender is not None:
                self.sender.wake.set()
            stop.wait(60.0)
        if sending is not None and self.sender is not None:
            self.sender.wake.set()
            sending.join(timeout=10)
