# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What an administrator does to the library: the pages and the API (api/writing.py) both call these, so that a rule is
written once. Each writes its line in the journal, with who asked.

A refusal is a `Refused`: a code to test, and a sentence in English that the pages translate.
"""

from __future__ import annotations

import logging
import os
import tempfile
import threading
import time
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from lantern_bridge import keeping
from lantern_bridge.compress import CONVERSIONS, QueueFull
from lantern_bridge.config import FolderSource, RommSource, Source
from lantern_bridge.identify import build as build_identity
from lantern_bridge.open_source import SourceError
from lantern_bridge.sources.lantern import LanternShop
from lantern_bridge.sources.romm import Romm
from lantern_bridge.sources.tinfoil import CertificateBlocked, Outdated, UpstreamError, Withdrawn
from lantern_bridge.split import is_head, parts_of

if TYPE_CHECKING:
    from lantern_bridge.compress import Job
    from lantern_bridge.runtime import Ignored, Runtime
    from lantern_bridge.sources.certificates import Guard

log = logging.getLogger("lantern_bridge.actions")

#: Asked for again within these seconds, the same reading is the one already asked for.
AGAIN = 10.0
#: Seconds between two backups that are asked for: each one deletes the oldest.
BACKUP_AGAIN = 600.0
NOT_READY = {
    "no_tool": "The nsz tool is not installed.",
    "no_keys": "No prod.keys in the configuration folder.",
}
#: One file is deleted at a time: the index is written again from what it holds.
_DELETING = threading.Lock()


class Refused(Exception):
    """What was asked is not done. `code`: `read_only`, `gone`, `failed`, `not_ready`, `busy`, `full`, `exists`,
    `unsupported`, `changed` or `contradicted`."""

    def __init__(self, code: str, text: str, **values: str) -> None:
        super().__init__(text.format(**values) if values else text)
        self.code, self.text, self.values = code, text, values


# -- the settings and the backups -----------------------------------------------------------------------


def unwritable(folder: str | Path) -> str:
    """Why the bridge cannot write in a folder, which is made if it is not there; empty when it can."""
    try:
        where = Path(folder)
        where.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=where):
            pass
    except (OSError, ValueError) as error:
        return getattr(error, "strerror", None) or str(error) or type(error).__name__
    return ""


def make_backup(runtime: Runtime, *, actor: str = "") -> int:
    """Makes a backup now, in the folder of the scheduled ones, unless one is being made. Too soon after the last, the
    seconds to wait."""
    held = runtime.archiver
    last = held.last()
    if not held.running and last is not None and 0 <= (since := time.time() - last) < BACKUP_AGAIN:
        return max(1, round(BACKUP_AGAIN - since))
    if held.start(actor) is not None:
        log.info("a backup was asked for")
    return 0


# -- the kept games -------------------------------------------------------------------------------------


def pin(runtime: Runtime, title_id: str, on: bool, *, actor: str = "") -> bool:
    """Keeps a game here whatever happens, or lets go of it; whether that changed anything."""
    keeper = runtime.keeper
    if on and not keeper.holds(title_id):
        raise Refused("gone", "No shop and no slow folder has this game: there is nothing to keep.")
    if on and title_id not in keeper.pins.all() and len(keeper.pins.all()) >= keeping.MOST:
        raise Refused("full", "Too many games are pinned: unpin some first.")
    try:
        changed = keeper.pins.set(title_id, on)
    except OSError as error:
        log.warning("%s cannot be written: %s", keeper.pins.path.name, error.strerror or error)
        raise Refused("failed", "The list of the pinned games cannot be written.") from error
    if changed:
        keeper.plan()
        runtime.history.event("pinned" if on else "unpinned", title_id, actor=actor)
    return changed


def fill(runtime: Runtime, *, actor: str = "") -> None:
    """Reads what is to be kept ahead now, without waiting for the hours of the settings."""
    if runtime.cache is not None and not _asked(runtime, "fill"):
        runtime.keeper.plan()
        runtime.cache.now()
        runtime.history.event("read_ahead", actor=actor)


# -- reading and hashing -------------------------------------------------------------------------------


def _asked(runtime: Runtime, what: str) -> bool:
    """Whether this was asked for a moment ago; notes that it is now."""
    now = time.monotonic()
    before = runtime.asked.get(what)
    if before is not None and now - before < AGAIN:
        return True
    runtime.asked[what] = now
    return False


def read_again(runtime: Runtime, source: str | None = None, *, actor: str = "") -> None:
    """Reads a source again now, or all of them."""
    if _asked(runtime, f"read {source or ''}"):
        return
    if source is None:
        runtime.rescan()
    else:
        runtime.read_now(source)
    log.info("a new reading was asked for (%s)", source or "all sources")
    runtime.history.event("read_again", source or "", actor=actor)


def read_atlas(runtime: Runtime, *, actor: str = "") -> None:
    """Reads Atlas's files again now, whole."""
    if runtime.atlas is None or _asked(runtime, "atlas"):
        return
    runtime.atlas.ask()
    log.info("a new reading of Atlas was asked for")
    runtime.history.event("read_again", "Atlas", actor=actor)


def renew_atlas_images(runtime: Runtime, *, actor: str = "") -> None:
    """Takes Atlas's covers and artworks again; those there are stay until the new ones come."""
    if runtime.atlas_images is None or _asked(runtime, "atlas images"):
        return
    runtime.atlas_images.renew()
    runtime.wake()
    log.info("Atlas's images are to be taken again")
    runtime.history.event("read_again", "Atlas images", actor=actor)


def check_homebrew(runtime: Runtime, repo: str | None = None, *, actor: str = "") -> None:
    """Asks GitHub again for the last release of a repository; without one, of all, and reads the sources again."""
    if runtime.releases is None or _asked(runtime, f"homebrew {repo or ''}"):
        return
    runtime.releases.recheck(repo)
    if repo is None and runtime.homebrew_sources is not None:
        runtime.homebrew_sources.recheck()
    runtime.history.event("read_again", "homebrew", repo or "", actor=actor)


def check_homebrew_source(runtime: Runtime, key: str, *, actor: str = "") -> None:
    """Reads a homebrew source again now, and tries again what failed of it."""
    service = runtime.homebrew_sources
    if service is None or key not in service.shelves or _asked(runtime, f"homebrew source {key}"):
        return
    service.recheck(key)
    runtime.history.event("read_again", "homebrew", service.shelves[key].name, actor=actor)


def choose_homebrew(runtime: Runtime, key: str, ident: str, *, actor: str = "") -> None:
    """Offers a homebrew of a source to the consoles, with the risks its source gives now. SourceError when its sheet
    cannot be read, OSError when the choice cannot be kept."""
    if (service := runtime.homebrew_sources) is None:
        raise SourceError("This source is not in the settings, or it is turned off.")
    sheet = service.choose(key, ident)
    detail = ", ".join(sorted(sheet.grave))
    runtime.history.event("homebrew_chosen", service.identity(service.shelf(key), ident), detail, actor=actor)


def leave_homebrew_out(runtime: Runtime, key: str, ident: str, *, actor: str = "") -> None:
    """Offers a homebrew of a source no longer."""
    if (service := runtime.homebrew_sources) is None:
        raise SourceError("This source is not in the settings, or it is turned off.")
    name = service.identity(service.shelf(key), ident)
    service.leave_out(key, ident)
    runtime.history.event("homebrew_left_out", name, actor=actor)


def rehash_source(runtime: Runtime, source: str | None, *, actor: str = "") -> int:
    """Hashes every file of a source again (of all of them without one); how many. They leave the library until then."""
    count = runtime.index.rehash(source)
    log.info("rehash requested: %d hashes forgotten (%s)", count, source or "all sources")
    if count:
        runtime.history.event("rehash", source or "", f"{count} files", actor=actor)
    runtime.browser.forget()
    runtime.wake()
    return count


def rehash_files(runtime: Runtime, files: Collection[tuple[str, str]], subject: str = "", *, actor: str = "") -> int:
    """Hashes these files again, first in line; how many. `subject`: their title, when they are all of one."""
    count = runtime.rehash(sorted(files)) if files else 0
    log.info("rehash requested: %d file(s) of %s", count, subject or "several titles")
    if count:
        runtime.history.event("rehash", subject, f"{count} files", actor=actor)
    return count


# -- the files of an open folder -----------------------------------------------------------------------


def open_file(runtime: Runtime, source: str, path: str) -> Path:
    """The file on disk behind a file of the library, which may be changed. Refused `read_only` or `gone`.

    It has to be in a folder the settings allow changes in (the running settings: an allowance saved but not applied
    does not count), and it has to be a regular file inside that folder."""
    allowed = any(x.id == source and isinstance(x, FolderSource) and x.writable for x in runtime.config.sources)
    root = runtime.roots.get(source)
    if not allowed or root is None:
        raise Refused("read_only", "This folder is not open to changes: allow it in the sources.")
    target = root.joinpath(*path.split("/"))
    if target.is_symlink() or not target.is_file() or not target.resolve().is_relative_to(root.resolve()):
        raise Refused("gone", "The file is not there any more, or is not a plain file of the folder.")
    return target


def delete_file(runtime: Runtime, title_id: str, source: str, path: str, *, actor: str = "") -> None:
    """Deletes a file of a title from the disk, with all its parts when it is cut. Refused as `open_file`, or
    `failed`."""
    with _DELETING:
        target = open_file(runtime, source, path)
        root = runtime.roots[source]
        parts = (parts_of(root, path) or []) if is_head(path) else []
        try:
            for file in [root.joinpath(*p.path.split("/")) for p in parts] or [target]:
                file.unlink()
        except OSError as error:
            log.warning("a file of %s could not be deleted: %s", title_id, error.strerror or error)
            raise Refused("failed", "The file could not be deleted: the folder may be mounted read-only.") from None
        log.info("a file of %s was deleted (source %s)", title_id, source)
        runtime.history.event("deleted", subject=title_id, detail="1 file", actor=actor)
        runtime.forget_file(source, path)


def convert_file(
    runtime: Runtime,
    title_id: str,
    source: str,
    path: str,
    *,
    level: int,
    block: bool,
    delete_original: bool,
    actor: str = "",
) -> Job:
    """Queues the compression (or the decompression) of a file. Asked for again while it waits or runs, it is the task
    already there. Refused as `open_file`, or `not_ready`, `unsupported`, `exists`, `busy` (it is being converted
    another way) or `full`."""
    target = open_file(runtime, source, path)
    if (becomes := CONVERSIONS.get(target.suffix[1:].lower())) is None:
        raise Refused("unsupported", "This format cannot be converted.")
    compressor = runtime.compressor
    status = compressor.status() if compressor is not None else "no_tool"
    if compressor is None or status != "ready":
        raise Refused("not_ready", NOT_READY[status])
    if target.with_name(f"{target.stem}.{becomes[0]}").exists():
        raise Refused("exists", "A file of that name is already there: nothing was replaced.")
    try:
        job, new = compressor.ask(
            source,
            path,
            title_id,
            level=level,
            block=block,
            delete_original=delete_original,
            size=target.stat().st_size,
            actor=actor,
        )
    except QueueFull:
        raise Refused("full", "Too many conversions are waiting: ask again when some are done.") from None
    except OSError:
        raise Refused("gone", "The file is not there any more, or is not a plain file of the folder.") from None
    if job is None:
        raise Refused("busy", "This file is already being converted, in another way.")
    if new:
        log.info("a conversion of %s was queued (job %d, %s)", title_id, job.id, job.action)
        runtime.history.event("converting", title_id, f"{job.format}→{job.target}", actor=actor)
    return job


def cancel_conversion(runtime: Runtime, job_id: int, *, actor: str = "") -> bool:
    """Stops a conversion that waits or runs; False when there is none of that number."""
    compressor = runtime.compressor
    job = next((j for j in compressor.jobs() if j.id == job_id), None) if compressor is not None else None
    if compressor is None or job is None:
        return False
    if job.cancel and job.state == "running":
        return True  # it is stopping
    if not compressor.cancel(job_id):
        return False
    runtime.history.event("conversion_cancelled", job.title_id, f"{job.format}→{job.target}", actor=actor)
    return True


# -- the game of a file nothing identifies ------------------------------------------------------------------


def choose_game(runtime: Runtime, file: Ignored, app_id: str, version: int, *, actor: str = "") -> None:
    """Keeps which game a person says a file is; the same choice again changes nothing. Refused `contradicted` when the
    file says otherwise itself, or `failed`."""
    if said := runtime.says(file, app_id, version):
        raise Refused(
            "contradicted",
            "The header of this file says it is {id}: it cannot be served as {chosen}.",
            id=said,
            chosen=app_id,
        )
    before = runtime.associations.get(file.source, file.path)
    same = before is not None and (before.app_id, before.version) == (app_id, version)
    if before is not None and same and before.fits(file.size, file.mtime_ns):
        return
    name = runtime.game_name(build_identity(app_id, 0, "", "nsp").title_id) or ""
    try:
        runtime.associate(file, app_id, version, name, actor)
    except OSError as error:
        log.warning("a choice could not be kept: %s", error.strerror or error)
        raise Refused("failed", "The choice could not be written: see the logs.") from None


def forget_game(runtime: Runtime, source: str, path: str, *, actor: str = "") -> bool:
    """Forgets which game a person said a file is; False when nobody said it. Refused `failed`."""
    try:
        return runtime.dissociate(source, path, actor)
    except OSError as error:
        log.warning("a choice could not be removed: %s", error.strerror or error)
        raise Refused("failed", "The choice could not be written: see the logs.") from None


# -- trying a source ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Trial:
    """What came of trying a source. `code`: `files`, `empty` (it answers and lists no file) or `sheets` (only its
    sheets are taken) when it can be read; `server` for a Lantern server that answers and that the bridge is not
    connected to; else `unreadable`, `certificate`, `outdated`, `access` (it does not let the bridge in) or
    `unreachable`."""

    code: str
    version: str = ""  # of a RomM
    error: str = ""  # what the shop said: for the pages only, it may quote an address

    @property
    def ok(self) -> bool:
        return self.code in ("files", "empty", "sheets", "server")


def try_source(runtime: Runtime, source: Source, guard: Guard | None = None) -> Trial:
    """Whether a source can be read: a folder is looked at, a shop is asked for its listing, which may take a while.
    `guard`: what remembers its certificate, for a source that is not in the settings."""
    if isinstance(source, FolderSource):
        return Trial("files" if source.path.is_dir() and os.access(source.path, os.R_OK | os.X_OK) else "unreadable")
    shop = runtime.open_shop(source, guard)

    def version() -> str:
        return str(shop.version) if isinstance(shop, Romm) else ""

    try:
        if isinstance(shop, LanternShop) and (guard is not None or runtime.links.get(source.id) is None):
            shop.greet()
            return Trial("server", shop.software or "")
        first = next(iter(shop.listing()), None)
    except CertificateBlocked:
        if guard is None:
            runtime.read_now(source.id)  # the source is down: the overview says so without waiting
        return Trial("certificate")
    except Outdated:
        return Trial("outdated", version())
    except UpstreamError as error:
        return Trial("access" if isinstance(error, Withdrawn) else "unreachable", error=str(error))
    finally:
        shop.close()
    if isinstance(source, RommSource) and not source.files:
        return Trial("sheets", version())
    return Trial("files" if first else "empty", version())
