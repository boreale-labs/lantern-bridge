# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A folder on another machine: S3 and what speaks like it, WebDAV (Nextcloud), SFTP.

One `Store` per folder: list it, ask a file's size, read a file in pieces from any point, put a file there, delete one.
It knows nothing of backups (offsite.py does), so that anything that reads files from such a place can use it.

A call that does not work raises `StoreError` with a `why` the pages translate. Neither the message nor the log ever
holds a password, a key or the address's path.

The address an operator typed is judged as a webhook's is (addresses.py), each time it is resolved, and the connection
goes to that very address: never link-local nor a cloud's metadata, never the bridge itself, an address of the house
only once agreed to, and HTTP only there.
"""

from __future__ import annotations

import socket
from collections.abc import Callable, Collection, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol
from urllib.parse import urlsplit

from lantern_bridge import addresses

if TYPE_CHECKING:
    from lantern_bridge.sources.certificates import Door

S3, WEBDAV, SFTP = "s3", "webdav", "sftp"
KINDS = (S3, WEBDAV, SFTP)
#: Bytes read or written at a time.
CHUNK = 1 << 20

Resolve = Callable[[str, int], Sequence[str]]


class StoreError(Exception):
    """A call did not work. `why`: a short code; `seen`: what a person may agree to (the addresses of the house, or
    the fingerprint of an unknown key)."""

    def __init__(self, why: str, detail: str = "", *, seen: tuple[str, ...] = ()) -> None:
        super().__init__(f"{why}: {detail}" if detail else why)
        self.why, self.detail, self.seen = why, detail, seen


@dataclass(frozen=True, slots=True)
class Entry:
    name: str
    size: int


@dataclass(frozen=True, slots=True)
class Found:
    """A file somewhere under the folder: its path from there (`/` between names), its size, when it was last changed
    (whole seconds) and the tag the server gives this version of it (an ETag; empty when it gives none)."""

    path: str
    size: int
    modified: int = 0
    tag: str = ""


@dataclass(frozen=True, slots=True)
class Stamp:
    """The version of a file a read is for: it fails with `changed` when the server has another one."""

    size: int
    modified: int = 0  # 0: not known
    tag: str = ""


#: The most files and folders a walk takes, and how deep it goes.
MAX_FILES = 200_000
MAX_FOLDERS = 10_000
MAX_DEPTH = 16


@dataclass(frozen=True, slots=True)
class Target:
    """Where a folder is and how to get in. `secret` (a password, an S3 secret key) and `private_key` (SFTP, in PEM or
    OpenSSH form) are never written anywhere by this package."""

    kind: str
    url: str
    user: str = ""
    secret: str = ""
    private_key: str = ""
    region: str = "us-east-1"
    pin: str | None = None  # the key of an HTTPS certificate no authority vouches for (`lantern.spki`)
    host_key: str | None = None  # the SFTP server's key, as `SHA256:…`
    agreed: Collection[str] = ()  # addresses of the house a person agreed to
    own_port: int | None = None  # the one the bridge listens on
    own_names: Collection[str] = ()  # the names its own proxy answers to
    door: Door | None = None  # what decides on the certificate, instead of `pin` alone (a source of games)

    def __repr__(self) -> str:  # never the secrets
        return f"Target({self.kind}, {urlsplit(self.url).hostname})"


class Store(Protocol):
    def list(self) -> list[Entry]:
        """The files directly in the folder; an empty list when the folder is not there yet."""
        ...

    def walk(self) -> Iterator[Found]:
        """Every file under the folder, the folders inside included; names that start with a dot are left out.
        A folder that is not there, or a listing that stops half-way, raises: a part of a list is never given."""
        ...

    def size(self, name: str) -> int | None:
        """A file's size; None when it is not there."""
        ...

    def read(self, name: str, start: int = 0, length: int | None = None, stamp: Stamp | None = None) -> Iterator[bytes]:
        """A file in pieces, or the part of it that starts at `start`. `name` may be a path from the folder; with a
        `stamp`, only that very version of the file is given."""
        ...

    def put(self, name: str, path: Path, stop: Callable[[], bool] = lambda: False) -> None:
        """Sends a file under `name`. It appears whole, or not at all as far as the server allows."""
        ...

    def delete(self, name: str) -> None: ...

    def close(self) -> None: ...


def lookup(host: str, port: int) -> list[str]:
    return [str(info[4][0]) for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]


def judged(target: Target, host: str, port: int, *, encrypted: bool, resolve: Resolve = lookup) -> tuple[str, ...]:
    """The addresses that may be called for `host`; raises `StoreError` when there is none."""
    names = {n.strip().lower().rstrip(".") for n in target.own_names}
    if host.lower().rstrip(".") in names and port in (80, 443, target.own_port):
        raise StoreError(addresses.ITSELF)
    try:
        found = resolve(host, port)
    except (OSError, UnicodeError):
        raise StoreError("dns") from None
    verdict = addresses.judge(found, port, https=encrypted, agreed=target.agreed, own_port=target.own_port)
    if verdict.why is not None:
        raise StoreError(verdict.why, seen=verdict.local if verdict.why == addresses.NOT_AGREED else ())
    return verdict.usable


def checked_url(kind: str, url: str) -> str:
    """The address as it is kept; raises `ValueError` on one that cannot serve."""
    url = url.strip()
    parts = urlsplit(url)
    schemes = ("sftp",) if kind == SFTP else ("https", "http")
    if parts.scheme not in schemes or not parts.hostname or parts.query or parts.fragment:
        raise ValueError("address")
    if parts.username is not None or parts.password is not None:
        raise ValueError("userinfo")
    _ = parts.port  # raises on a port that is none
    if kind == S3 and not parts.path.strip("/"):
        raise ValueError("bucket")
    if any(c in url for c in "\r\n\0"):
        raise ValueError("address")
    return url


def open_store(target: Target, resolve: Resolve = lookup) -> Store:
    if target.kind == S3:
        from lantern_bridge.remote.s3 import S3Store

        return S3Store(target, resolve)
    if target.kind == WEBDAV:
        from lantern_bridge.remote.webdav import WebDavStore

        return WebDavStore(target, resolve)
    if target.kind == SFTP:
        from lantern_bridge.remote.sftp import SftpStore

        return SftpStore(target, resolve)
    raise StoreError("kind")


def inside(path: str) -> str:
    """A path from the folder that cannot leave it, or `StoreError`."""
    for part in path.split("/"):
        plain_name(part)
    return path


def plain_name(name: str) -> str:
    """A name of a file directly in the folder, or `StoreError`: what a server lists is a stranger's."""
    if not name or name in {".", ".."} or "/" in name or "\\" in name or "\0" in name:
        raise StoreError("protocol", "a name that is no file of the folder")
    return name
