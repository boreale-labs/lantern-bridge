# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""SFTP, with asyncssh, on an event loop of the store's own.

The address is `sftp://host[:port]/folder`; a folder that starts with `/~/` is read from the user's own. The server's
key is checked during the handshake, before any password or signature is sent: it has to be the one agreed to.
Nothing of the machine's own SSH settings, keys or agent is used.
"""

from __future__ import annotations

import asyncio
import contextlib
import posixpath
import threading
from collections.abc import Callable, Coroutine, Iterator
from pathlib import Path
from typing import Any, cast
from urllib.parse import unquote, urlsplit

import asyncssh

from lantern_bridge.remote import (
    CHUNK,
    MAX_DEPTH,
    MAX_FILES,
    MAX_FOLDERS,
    Entry,
    Found,
    Resolve,
    Stamp,
    StoreError,
    Target,
    inside,
    judged,
    plain_name,
)
from lantern_bridge.remote import lookup as default_lookup

PORT = 22
TIMEOUT = 60.0


class _Check(asyncssh.SSHClient):
    def __init__(self, expected: str | None) -> None:
        self.expected, self.seen = expected, ""

    def validate_host_public_key(self, host: str, addr: str, port: int, key: asyncssh.SSHKey) -> bool:
        self.seen = key.get_fingerprint("sha256")
        return self.seen == self.expected


class SftpStore:
    def __init__(self, target: Target, resolve: Resolve = default_lookup) -> None:
        self.target, self.resolve = target, resolve
        parts = urlsplit(target.url)
        self.host, self.port = parts.hostname or "", parts.port or PORT
        path = unquote(parts.path).rstrip("/")
        self.folder = path[3:] if path.startswith("/~/") else (path if path != "/~" else "")
        self.folder = self.folder or "."
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._connection: asyncssh.SSHClientConnection | None = None
        self._sftp: asyncssh.SFTPClient | None = None
        self._starting = threading.Lock()  # one loop, whoever asks first
        self._connecting: asyncio.Lock | None = None

    def _run[T](self, work: Coroutine[Any, Any, T]) -> T:
        with self._starting:
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
                self._thread = threading.Thread(target=self._loop.run_forever, name="lantern-bridge-sftp", daemon=True)
                self._thread.start()
        try:
            return asyncio.run_coroutine_threadsafe(work, self._loop).result()
        except StoreError:
            raise
        except asyncssh.PermissionDenied:
            raise StoreError("refused") from None
        except asyncssh.SFTPNoSuchFile:
            raise StoreError("not_found") from None
        except asyncssh.SFTPPermissionDenied:
            raise StoreError("refused") from None
        except (asyncssh.SFTPNoSpaceOnFilesystem, asyncssh.SFTPQuotaExceeded):
            raise StoreError("full") from None
        except TimeoutError:
            raise StoreError("timeout") from None
        except asyncssh.Error as error:
            if isinstance(error, asyncssh.DisconnectError | asyncssh.SFTPConnectionLost | asyncssh.SFTPNoConnection):
                self._drop()
            raise StoreError("protocol", type(error).__name__) from None
        except OSError as error:
            self._drop()
            raise StoreError("connect", type(error).__name__) from None

    def _drop(self) -> None:
        """A connection that broke is let go of: the next call opens another."""
        connection, self._connection, self._sftp = self._connection, None, None
        if connection is not None and self._loop is not None:
            self._loop.call_soon_threadsafe(connection.close)

    async def _client(self) -> asyncssh.SFTPClient:
        if self._connecting is None:
            self._connecting = asyncio.Lock()
        async with self._connecting:
            return await self._connect()

    async def _connect(self) -> asyncssh.SFTPClient:
        if self._sftp is not None:
            return self._sftp
        usable = judged(self.target, self.host, self.port, encrypted=True, resolve=self.resolve)
        keys = None
        if self.target.private_key:
            try:
                keys = [asyncssh.import_private_key(self.target.private_key, self.target.secret or None)]
            except (asyncssh.KeyImportError, asyncssh.KeyEncryptionError, ValueError):
                raise StoreError("private_key") from None
        check = _Check(self.target.host_key)
        failure: BaseException | None = None
        for address in usable:
            try:
                self._connection, _ = await asyncssh.create_connection(
                    lambda: check,
                    address,
                    self.port,
                    username=self.target.user,
                    password=None if keys else self.target.secret,
                    client_keys=keys,
                    known_hosts=([], [], []),  # nothing is known: `_Check` decides
                    agent_path=None,
                    config=[],
                    gss_host=None,
                    connect_timeout=10,
                    login_timeout=30,
                    keepalive_interval=15,
                )
                break
            except asyncssh.HostKeyNotVerifiable:
                why = "host_key_changed" if self.target.host_key else "host_key"
                raise StoreError(why, seen=(check.seen,)) from None
            except OSError as error:
                failure = error
        else:
            raise failure or StoreError("connect")
        self._sftp = await self._connection.start_sftp_client()
        return self._sftp

    def close(self) -> None:
        if self._loop is None:
            return

        async def shut() -> None:
            if self._connection is not None:
                self._connection.close()
                await self._connection.wait_closed()

        with contextlib.suppress(Exception):
            asyncio.run_coroutine_threadsafe(shut(), self._loop).result(10)
        self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(10)
        self._loop.close()
        self._loop = self._connection = self._sftp = self._connecting = None

    def _path(self, name: str) -> str:
        return posixpath.join(self.folder, name)

    def list(self) -> list[Entry]:
        async def work() -> list[Entry]:
            sftp = await self._client()
            found = []
            try:
                async for item in sftp.scandir(self.folder):
                    name = item.filename if isinstance(item.filename, str) else item.filename.decode("utf-8", "replace")
                    regular = item.attrs.type == asyncssh.FILEXFER_TYPE_REGULAR
                    if regular and name not in {".", ".."} and item.attrs.size is not None:
                        found.append(Entry(plain_name(name), item.attrs.size))
            except asyncssh.SFTPNoSuchFile:
                return []
            return found

        return self._run(work())

    def walk(self) -> Iterator[Found]:
        async def one(path: str) -> list[asyncssh.SFTPName]:
            sftp = await self._client()
            return [item async for item in sftp.scandir(path)]

        folders, count = [("", 0)], 0
        for inner, depth in folders:  # breadth first: the list grows while it is read
            path = self._path(inner) if inner else self.folder
            for item in self._run(one(path)):
                name = item.filename if isinstance(item.filename, str) else item.filename.decode("utf-8", "replace")
                if name.startswith(".") or "/" in name or "\\" in name or "\0" in name or "\ufffd" in name:
                    continue
                if item.attrs.type == asyncssh.FILEXFER_TYPE_DIRECTORY:  # a link is not followed
                    if depth >= MAX_DEPTH or len(folders) >= MAX_FOLDERS:
                        raise StoreError("protocol", "too many folders")
                    folders.append((f"{inner}{name}/", depth + 1))
                elif item.attrs.type == asyncssh.FILEXFER_TYPE_REGULAR and item.attrs.size is not None:
                    count += 1
                    if count > MAX_FILES:
                        raise StoreError("protocol", "too many files")
                    yield Found(f"{inner}{name}", item.attrs.size, int(item.attrs.mtime or 0))

    def size(self, name: str) -> int | None:
        name = plain_name(name)
        return next((entry.size for entry in self.list() if entry.name == name), None)

    def read(self, name: str, start: int = 0, length: int | None = None, stamp: Stamp | None = None) -> Iterator[bytes]:
        path = self._path(inside(name))

        async def begin() -> asyncssh.SFTPClientFile:
            opened = await (await self._client()).open(path, "rb")
            if stamp is not None:
                found = await opened.stat()
                if found.size != stamp.size or (stamp.modified and int(found.mtime or 0) != stamp.modified):
                    await opened.close()
                    raise StoreError("changed")
            return opened

        file = self._run(begin())

        async def piece(offset: int, size: int) -> bytes:
            data = await asyncio.wait_for(file.read(size, offset), TIMEOUT)
            return cast("bytes", data)  # opened in binary

        try:
            offset, left = start, length
            while left is None or left > 0:
                data = self._run(piece(offset, CHUNK if left is None else min(CHUNK, left)))
                if not data:
                    return
                offset += len(data)
                left = None if left is None else left - len(data)
                yield data
        finally:

            async def end() -> None:
                await file.close()

            with contextlib.suppress(StoreError):
                self._run(end())

    def put(self, name: str, path: Path, stop: Callable[[], bool] = lambda: False) -> None:
        name = plain_name(name)
        partial, final = self._path(f".{name}.partial"), self._path(name)

        async def work() -> None:
            sftp = await self._client()
            if self.folder != ".":
                await sftp.makedirs(self.folder, exist_ok=True)
            done = False
            try:
                # 0600 where the server obeys; the content is sealed anyway
                async with sftp.open(partial, "wb", asyncssh.SFTPAttrs(permissions=0o600)) as out:
                    with path.open("rb") as file:
                        while chunk := file.read(CHUNK):
                            if stop():
                                raise StoreError("stopped")
                            await asyncio.wait_for(out.write(chunk), TIMEOUT)
                try:
                    await sftp.posix_rename(partial, final)
                except asyncssh.SFTPOpUnsupported:
                    with contextlib.suppress(asyncssh.SFTPNoSuchFile):
                        await sftp.remove(final)
                    await sftp.rename(partial, final)
                done = True
            finally:
                if not done:
                    with contextlib.suppress(asyncssh.Error, OSError):
                        await sftp.remove(partial)

        self._run(work())

    def delete(self, name: str) -> None:
        path = self._path(plain_name(name))

        async def work() -> None:
            with contextlib.suppress(asyncssh.SFTPNoSuchFile):
                await (await self._client()).remove(path)

        self._run(work())
