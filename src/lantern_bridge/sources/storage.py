# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A folder of an S3, a WebDAV or an SFTP server as a source (the package `remote`): a shop with no index of its own.

Nothing is ever written there. The files are listed, read once to be hashed, then read again in pieces for those who
take them. A file is known by its path, size, date and, where the server gives one, ETag: one that changed is hashed
again, and every read asks for the version that was listed. That only says the server says it is the same file; the
SHA-256 of the pieces is what proves it, on what is kept (game_cache.py).
"""

from __future__ import annotations

import logging
import threading
import zlib
from collections.abc import Callable, Iterator
from urllib.parse import quote, unquote

from lantern.server.file_index import Entry

from lantern_bridge import remote
from lantern_bridge.identify import Identity, identify, name_parts
from lantern_bridge.nup import is_nup
from lantern_bridge.sources.tinfoil import (
    CertificateBlocked,
    Changed,
    Later,
    LeftOut,
    Listed,
    Shop,
    Undecided,
    UpstreamError,
)
from lantern_bridge.split import classify, logical

log = logging.getLogger("lantern_bridge.storage")

_PACKAGES = (".nsp", ".nsz", ".xci", ".xcz", ".nup")
_ARCHIVES = (".zip", ".7z", ".rar")
#: Seconds before a read that stopped is taken up again, when nothing came of the last try.
RESUME = (1.0, 3.0, 10.0)

#: What is said of each failure (the pages translate these, admin/words.py).
WHY = {
    "refused": "the storage refused the login",
    "local_address": "this address is on your own network: allow it on the Sources page",
    "https_required": "the storage has to be reached over https",
    "forbidden_address": "the bridge does not call this address",
    "itself": "this address is the one of this bridge",
    "host_key": "the key of the SFTP server is not known yet: check it on the Sources page",
    "host_key_changed": "the key of the SFTP server changed: check it on the Sources page",
    "private_key": "the private key cannot be read",
    "not_found": "the folder or the file is not there",
    "redirect": "the storage sends the bridge elsewhere",
    "changed": "the file changed on the storage",
    "protocol": "what the storage sends is not a list of files",
}
_UNREACHED = ("connect", "timeout", "dns", "tls")
#: What waits for a person, and what they then allow: the field of the source, or nothing for them to press.
AGREEMENTS = {"host_key": "host_key", "host_key_changed": "host_key", "local_address": "agreed"}


def error_of(error: remote.StoreError) -> UpstreamError:
    if error.why == "certificate":
        return CertificateBlocked(f"its certificate is not recognised ({error.detail}): decide on the Sources page")
    if error.why in AGREEMENTS:
        return Undecided(WHY[error.why])
    if error.why == "changed":
        return Changed(WHY["changed"])
    if error.why == "later":
        return Later("the storage asked for time", float(error.detail or 60))
    if error.why in _UNREACHED:
        return UpstreamError(f"the storage cannot be reached ({error.why})")
    return UpstreamError(WHY.get(error.why, f"the storage answered an error ({error.why} {error.detail})".rstrip()))


def stamped(modified: int, tag: str) -> int:
    """The date the index keeps for a version: the seconds of its date, and its ETag in what is left of the second, so
    that a file replaced within a second, or with its old date, is seen all the same."""
    return modified * 1_000_000_000 + (zlib.crc32(tag.encode()) % 1_000_000_000 if tag else 0)


def key_of(path: str) -> str:
    """The key of a file in the index: its path, `#`, the name it goes by (as a shop's)."""
    name = path.rsplit("/", 1)[-1].replace("#", "_")
    return f"{quote(path, safe='/ !$&()+,;=@[]-._~{}')}#{name}"


class Storage(Shop):
    """`target`: where and how; `most`: the pieces read at once. `trouble` keeps what a person may agree to."""

    def __init__(
        self,
        target: Callable[[], remote.Target],
        *,
        most: int | None = None,
        resolve: remote.Resolve = remote.lookup,
    ) -> None:
        self._target, self._resolve = target, resolve
        self.url = ""
        self.most = most
        self.door = None
        self.known: Callable[[str, int, int], Identity | None] = lambda path, _size, _mtime_ns: identify(path)
        self.trouble: remote.StoreError | None = None
        self._tags: dict[str, str] = {}  # key -> the ETag of the last list
        self._store: remote.Store | None = None
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._seen: tuple[int, int, int] | None = None  # files, bytes and left out of the last list said

    def store(self) -> remote.Store:
        with self._lock:
            if self._closed.is_set():
                raise remote.StoreError("stopped")
            if self._store is None:
                self._store = remote.open_store(self._target(), self._resolve)
            return self._store

    def close(self) -> None:
        self._closed.set()
        with self._lock:
            store, self._store = self._store, None
        if store is not None:
            store.close()

    def _files(self) -> Iterator[remote.Found]:
        try:
            yield from self.store().walk()
        except remote.StoreError as error:
            if error.why == "host_key_changed":
                log.error("the key of the SFTP server changed: nothing is read until it is checked on the Sources page")
            elif error.why == "private_key":
                log.error("the private key of the SFTP source cannot be read: nothing is read from it")
            elif error.why in AGREEMENTS or error.why == "certificate":
                log.warning("a storage waits for a decision on the Sources page (%s)", error.why)
            else:
                log.debug("a storage could not be listed (%s %s)", error.why, error.detail)
            self.trouble = error
            raise error_of(error) from None
        self.trouble = None

    def listing(self) -> Iterator[Listed]:
        for found in self._files():
            if found.path.lower().endswith(_PACKAGES):
                yield Listed(found.path, found.path.rsplit("/", 1)[-1], found.size)

    def scan(self) -> Iterator[Entry]:
        entries: list[Entry] = []
        unnamed: list[Entry] = []
        left: list[LeftOut] = []
        tags: dict[str, str] = {}
        for found in self._files():
            lower = found.path.lower()
            name = found.path.rsplit("/", 1)[-1]
            if classify(found.path) is not None:
                left.append(LeftOut(found.path, found.size, "parts"))
                continue
            if lower.endswith((*_ARCHIVES, ".nro")):
                left.append(LeftOut(found.path, found.size, "homebrew" if lower.endswith(".nro") else "archive"))
                continue
            if not lower.endswith(_PACKAGES):
                continue
            path, mtime_ns = key_of(found.path), stamped(found.modified, found.tag)
            if found.tag:
                tags[path] = found.tag
            identity = self.known(path, found.size, mtime_ns)
            if identity is not None:
                entries.append(Entry(path, found.size, mtime_ns, identity.priority))
            elif is_nup(name) or (name_parts(name) is not None and logical(name) == name):
                unnamed.append(Entry(path, found.size, mtime_ns))
        self._tags, self.unnamed, self.left_out = tags, unnamed, left
        seen = (len(entries) + len(unnamed), sum(e.size for e in (*entries, *unnamed)), len(left))
        level = logging.DEBUG if seen == self._seen else logging.INFO  # a list that says the same is not news
        log.log(level, "a storage lists %d package files, %d bytes, and %d left out", *seen)
        self._seen = seen
        yield from entries

    def stream(
        self, path: str, first: int = 0, length: int | None = None, stamp: remote.Stamp | None = None
    ) -> Iterator[bytes]:
        """The bytes of a file. A read that stops half-way is taken up where it was, the same version only."""
        name = unquote(path.rsplit("#", 1)[0])
        done, tries = 0, 0
        while True:
            left = None if length is None else length - done
            log.debug("reading %s from byte %d (%s)", name, first + done, "the rest" if left is None else left)
            try:
                for chunk in self.store().read(name, first + done, left, stamp):
                    piece = chunk if length is None else chunk[: length - done]
                    done += len(piece)
                    tries = 0
                    yield piece
                if length is not None:
                    complete = done >= length
                else:
                    complete = stamp is None or first + done >= stamp.size
                if complete:
                    return
                failure = remote.StoreError("protocol", "the file stopped early")
            except remote.StoreError as error:
                failure = error
            if failure.why not in (*_UNREACHED, "protocol", "status") or tries >= len(RESUME) or self._closed.is_set():
                log.debug("the read of %s is given up after %d bytes (%s)", name, done, failure.why)
                raise error_of(failure) from None
            log.warning("the read of %s stopped after %d bytes (%s): it is taken up again", name, done, failure.why)
            self._closed.wait(RESUME[tries])
            tries += 1

    def stamp(self, path: str, size: int, mtime_ns: int) -> remote.Stamp:
        """The version the index knows as (size, mtime_ns)."""
        modified = mtime_ns // 1_000_000_000
        tag = self._tags.get(path, "")
        return remote.Stamp(size, modified, tag if tag and stamped(modified, tag) == mtime_ns else "")

    def reader(self, path: str, size: int, mtime_ns: int) -> Callable[[int, int | None], Iterator[bytes]]:
        def read(first: int, length: int | None = None) -> Iterator[bytes]:
            return self.stream(path, first, length, self.stamp(path, size, mtime_ns))

        return read
