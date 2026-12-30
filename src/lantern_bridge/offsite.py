# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The sealed copies sent off this machine (`[backup.offsite]`): S3 and alike, WebDAV, SFTP (the package `remote`).

**Only sealed files leave**: the complete copies (`.age`, complete.py) and the accesses beside them. The zips of a
schedule without a recovery key hold the settings, and are never sent. There, they are named after the bridge
(`lantern-bridge-<id>-<date>-<time>.age`, `lantern-bridge-<id>-access.age`), so that several may share a folder and none
erases the other's.

A copy sent is **read back** whole and compared before anything older is deleted. What the folder of this bridge holds
beyond `keep` copies is then deleted. A send that fails is tried again after 5 minutes, 30, then every hour.

``offsite.json`` (0600, ``schema`` 1) keeps the password or secret key, sealed with `seal.key` for this very destination
(a changed address or user asks for it again), and how the last send went. It is in the complete copy, so a restored
bridge goes on sending. A file of a newer schema is left alone: nothing is sent then.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Collection
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lantern_bridge import remote, sealing
from lantern_bridge.config import Offsite

log = logging.getLogger("lantern_bridge.offsite")

FILE = "offsite.json"
SCHEMA = 1
#: Seconds before a send that failed is tried again, by how many failed in a row.
RETRIES = (300.0, 1800.0, 3600.0)
#: Failures a person settles by agreeing to something.
AGREEMENTS = ("local_address", "certificate", "host_key")
_REMOTE = re.compile(r"lantern-bridge-([0-9a-z]{8})-(\d{8}-\d{6})\.age")


def short(uid: str) -> str:
    """The bridge's mark in the names of its copies there."""
    return hashlib.sha256(uid.encode()).hexdigest()[:8]


def access_name(mark: str) -> str:
    return f"lantern-bridge-{mark}-access.age"


def copy_name(mark: str, local: str) -> str:
    return local.replace("lantern-bridge-backup-", f"lantern-bridge-{mark}-", 1)


def about(plan: Offsite, field: str) -> str:
    return f"offsite:{field}:{plan.kind}:{plan.url}:{plan.user}"


class State:
    """``offsite.json``, read each time it is asked for."""

    _lock = threading.Lock()

    def __init__(self, state_dir: Path) -> None:
        self.path = state_dir / FILE
        self.sealer = sealing.Sealer(state_dir)

    def _read(self) -> tuple[dict[str, Any], bool]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}, True
        except (OSError, ValueError):
            return {}, False
        schema = data.get("schema") if isinstance(data, dict) else None
        if not isinstance(schema, int) or isinstance(schema, bool) or not 1 <= schema <= SCHEMA:
            return {}, False
        return dict(data), True

    @property
    def usable(self) -> bool:
        return self._read()[1]

    def get(self, name: str) -> Any:
        return self._read()[0].get(name)

    def set(self, **entries: Any) -> bool:
        """Writes these entries (None takes one away) and leaves the others; whether it did."""
        with self._lock:
            data, writable = self._read()
            if not writable:
                log.warning("%s is left as it is: this version cannot read it", FILE)
                return False
            data.update(entries)
            data = {k: v for k, v in data.items() if v is not None}
            tmp = self.path.with_name(f".{FILE}.tmp")
            try:
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump({**data, "schema": SCHEMA}, handle, indent=2)
                os.replace(tmp, self.path)
            except OSError as error:
                log.error("%s cannot be written: %s", FILE, type(error).__name__)
                return False
        return True

    def keep_secret(self, plan: Offsite, field: str, value: str) -> None:
        """Seals `value` ("secret" or "private_key") for this destination; empty takes it away."""
        self.set(**{field: self.sealer.seal(value, about(plan, field)) if value else None})

    def secret(self, plan: Offsite, field: str) -> str:
        """What was typed, or "" when nothing was, or for another destination."""
        sealed = self.get(field)
        if not isinstance(sealed, str):
            return ""
        return self.sealer.open(sealed, about(plan, field)) or ""


def target(
    plan: Offsite, state: State, *, own_port: int | None = None, own_names: Collection[str] = ()
) -> remote.Target:
    secret = os.environ.get(plan.secret_env, "") if plan.secret_env else state.secret(plan, "secret")
    return remote.Target(
        plan.kind,
        plan.url,
        plan.user,
        secret,
        state.secret(plan, "private_key") if plan.kind == remote.SFTP else "",
        plan.region,
        plan.pin,
        plan.host_key,
        plan.agreed,
        own_port,
        own_names,
    )


def _digest_file(path: Path) -> tuple[str, int]:
    seen, size = hashlib.sha256(), 0
    with path.open("rb") as file:
        while chunk := file.read(remote.CHUNK):
            seen.update(chunk)
            size += len(chunk)
    return seen.hexdigest(), size


def send_verified(store: remote.Store, name: str, path: Path, stop: Callable[[], bool] = lambda: False) -> int:
    """Sends a sealed file and reads it back whole; the size. What does not come back as it left is deleted."""
    from lantern_bridge import complete

    if not complete.sealed(path):  # nothing leaves this machine in clear, whatever asked
        raise remote.StoreError("unsealed")
    digest, size = _digest_file(path)
    log.debug("sending %s (%d bytes)", name, size)
    store.put(name, path, stop)
    seen, got = hashlib.sha256(), 0
    for chunk in store.read(name):
        if stop():
            raise remote.StoreError("stopped")
        seen.update(chunk)
        got += len(chunk)
    if got != size or seen.hexdigest() != digest:
        store.delete(name)
        raise remote.StoreError("mismatch", f"{got} bytes read back for {size} sent")
    log.debug("%s was read back as it was sent", name)
    return size


def copies(store: remote.Store, mark: str | None = None) -> list[tuple[str, str, int]]:
    """(name, bridge's mark, size) of the copies of the folder, oldest first; of one bridge when `mark` is given."""
    found = []
    for entry in store.list():
        match = _REMOTE.fullmatch(entry.name)
        if match and (mark is None or match[1] == mark):
            found.append((match[2], entry.name, match[1], entry.size))
    return [(name, owner, size) for _, name, owner, size in sorted(found)]


def prune(store: remote.Store, mark: str, keep: int) -> list[str]:
    old = copies(store, mark)
    gone = [name for name, _, _ in old[: max(0, len(old) - max(1, keep))]]
    for name in gone:
        store.delete(name)
    return gone


def probe(store: remote.Store, folder: Path) -> None:
    """Writes a small file of random bytes there, reads it back and deletes it: that the folder takes copies, gives
    them back and lets the old ones go. Nothing of the bridge is in it. `folder`: a scratch one of this machine."""
    name = f".lantern-bridge-test-{os.urandom(6).hex()}"
    sent = os.urandom(64 << 10)
    local = folder / name
    local.write_bytes(sent)
    store.list()
    store.put(name, local)
    try:
        if b"".join(store.read(name)) != sent:
            raise remote.StoreError("mismatch")
    finally:
        store.delete(name)


@dataclass(frozen=True, slots=True)
class Fetched:
    copy: Path
    mark: str
    access: bool


def fetch(store: remote.Store, folder: Path, mark: str | None = None, name: str | None = None) -> Fetched:
    """Brings the newest copy (or `name`) and the accesses beside it into `folder`, for a restoration."""
    found = copies(store, mark)
    if name is not None:
        found = [row for row in found if row[0] == name]
    if not found:
        raise remote.StoreError("no_copy")
    if len({owner for _, owner, _ in found}) > 1:
        raise remote.StoreError("several_bridges", seen=tuple(sorted({owner for _, owner, _ in found})))
    newest, owner, _ = found[-1]
    stamp = newest.removeprefix(f"lantern-bridge-{owner}-")
    copy = folder / f"lantern-bridge-backup-{stamp}"

    def bring(there: str, here: Path) -> None:
        fd = os.open(here, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as out:
            for chunk in store.read(there):
                out.write(chunk)

    bring(newest, copy)
    access = store.size(access_name(owner)) is not None
    if access:
        from lantern_bridge import complete

        bring(access_name(owner), folder / complete.ACCESS)
    return Fetched(copy, owner, access)


class Sender:
    """Sends what the schedule writes: looks at its folder, sends the newest sealed copy and the accesses when they are
    not there yet, and says how it went."""

    def __init__(
        self,
        plan: Offsite,
        state_dir: Path,
        directory: Path,
        uid: str,
        event: Callable[..., None] | None = None,
        *,
        own_port: int | None = None,
        own_names: Collection[str] = (),
        resolve: remote.Resolve = remote.lookup,
    ) -> None:
        self.plan, self.state_dir, self.directory = plan, state_dir, directory
        self.mark = short(uid)
        self.state = State(state_dir)
        self._event, self.own_port, self.own_names, self.resolve = event, own_port, own_names, resolve
        self.wake = threading.Event()
        self._busy = threading.Lock()

    def open(self) -> remote.Store:
        return remote.open_store(
            target(self.plan, self.state, own_port=self.own_port, own_names=self.own_names), self.resolve
        )

    @property
    def running(self) -> bool:
        return self._busy.locked()

    @property
    def error(self) -> str | None:
        """Why the last send failed; None when it did not."""
        failed = self.state.get("failed")
        return str(failed.get("why", "")) if isinstance(failed, dict) and failed.get("url") == self.plan.url else None

    @property
    def sent(self) -> dict[str, Any]:
        """The last copy sent there: `name` (the local one), `at`, `size`; empty when none was."""
        sent = self.state.get("sent")
        return dict(sent) if isinstance(sent, dict) and sent.get("url") == self.plan.url else {}

    def newest(self) -> Path | None:
        from lantern_bridge import backup

        sealed = [p for p in backup.archives(self.directory) if p.suffix == ".age"]
        return sealed[-1] if sealed else None

    def _waiting(self) -> tuple[Path | None, str | None]:
        """What has to leave: the copy, and the digest of the accesses."""
        from lantern_bridge import complete

        copy = self.newest()
        if copy is not None and copy.name <= str(self.sent.get("name", "")):
            copy = None
        access = self.directory / complete.ACCESS
        digest = None
        if access.is_file():
            digest = _digest_file(access)[0]
            if self.state.get("access") == f"{digest} {self.plan.url}":
                digest = None
        return copy, digest

    def due(self, now: float | None = None) -> bool:
        if not self.state.usable:
            return False
        failed = self.state.get("failed")
        if isinstance(failed, dict) and failed.get("url") == self.plan.url:
            wait = RETRIES[min(int(failed.get("times", 1)), len(RETRIES)) - 1]
            if (time.time() if now is None else now) - float(failed.get("at", 0)) < wait:
                return False
        copy, access = self._waiting()
        return copy is not None or access is not None

    def run_once(self, stop: threading.Event | None = None, actor: str = "", *, again: bool = False) -> bool:
        """Sends what waits (with `again`, the newest copy even if it left already); whether all of it went."""
        halted = stop.is_set if stop is not None else (lambda: False)
        with self._busy:
            copy, waiting = self._waiting()
            if again:
                copy = self.newest()
            if copy is None and waiting is None:
                return True
            started = time.monotonic()
            try:
                with closing(self.open()) as store:
                    if waiting is not None:
                        self._send_access(store, halted)
                    if copy is not None:
                        name = copy_name(self.mark, copy.name)
                        size = send_verified(store, name, copy, halted)
                        self.state.set(sent={"name": copy.name, "at": time.time(), "size": size, "url": self.plan.url})
                        gone = prune(store, self.mark, self.plan.keep)
                        log.info(
                            "a copy of %d bytes was sent off this machine and read back in %.1f s (%d old deleted)",
                            size,
                            time.monotonic() - started,
                            len(gone),
                        )
            except (remote.StoreError, OSError) as error:
                why = error.why if isinstance(error, remote.StoreError) else "local"
                if why == "stopped":
                    return False
                self._failed(why, str(error) if isinstance(error, remote.StoreError) else type(error).__name__, actor)
                return False
            if self.error is not None:
                log.info("the copies leave this machine again")
            self.state.set(failed=None)
            if copy is not None and self._event is not None:
                self._event("backup_sent", subject=copy.name, actor=actor)
            return True

    def _send_access(self, store: remote.Store, stop: Callable[[], bool]) -> None:
        """The accesses are written again within a minute of a change: what is sent, and compared, is a copy taken
        now."""
        from lantern_bridge import complete

        with tempfile.TemporaryDirectory(prefix=".copying-", dir=self.state_dir) as scratch:
            taken = Path(scratch) / complete.ACCESS
            shutil.copyfile(self.directory / complete.ACCESS, taken)
            send_verified(store, access_name(self.mark), taken, stop)
            self.state.set(access=f"{_digest_file(taken)[0]} {self.plan.url}")

    def _failed(self, why: str, said: str, actor: str) -> None:
        before = self.state.get("failed")
        same = isinstance(before, dict) and before.get("url") == self.plan.url
        times = int(before.get("times", 0)) + 1 if same and isinstance(before, dict) else 1
        self.state.set(failed={"why": why, "at": time.time(), "times": times, "url": self.plan.url})
        log.warning("the copy could not be sent off this machine (try %d): %s", times, said)
        # the first failure of a row is a line of the journal and an alert; the tries that follow are not. A
        # destination being set up, which still waits for somebody to agree to it, is no failure to alert of
        setting_up = why in AGREEMENTS and not self.sent
        if self._event is not None and times == 1 and not setting_up:
            self._event("backup_failed", detail=f"sending it off this machine: {said}", actor=actor)

    def run(self, stop: threading.Event) -> None:
        log.debug("sending the copies to a %s folder", self.plan.kind)
        while not stop.is_set():
            if self.due():
                self.run_once(stop)
            else:
                log.log(5, "nothing to send off this machine")
            self.wake.wait(60.0)
            self.wake.clear()
