# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""WebDAV (Nextcloud and others), over httpx, with a user and a password (of an application, where the server makes
them). The address is the folder's. A file is sent beside its name, then moved onto it."""

from __future__ import annotations

import base64
import contextlib
from collections.abc import Callable, Iterable, Iterator, Mapping
from functools import partial
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

import httpx

from lantern_bridge.remote import (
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
    plain_name,
)
from lantern_bridge.remote import lookup as default_lookup
from lantern_bridge.remote.http import Calls, byte_range, failed, file_part, pieces, seconds, the_part, xml

_ASK = (
    b'<?xml version="1.0" encoding="utf-8"?><d:propfind xmlns:d="DAV:">'
    b"<d:prop><d:resourcetype/><d:getcontentlength/><d:getlastmodified/><d:getetag/></d:prop></d:propfind>"
)


class WebDavStore:
    def __init__(self, target: Target, resolve: Resolve = default_lookup) -> None:
        self.target = target
        self.calls = Calls(target, resolve)
        self.folder = unquote(urlsplit(target.url).path).rstrip("/") + "/"

    def close(self) -> None:
        self.calls.close()

    def _path(self, path: str) -> str:
        return quote(path, safe="/-_.~")

    def _send(
        self,
        method: str,
        path: str,
        headers: Mapping[str, str] | None = None,
        content: bytes | Callable[[], Iterable[bytes]] | None = None,
    ) -> httpx.Response:
        sent = dict(headers or {})
        if self.target.user or self.target.secret:
            pair = f"{self.target.user}:{self.target.secret}".encode()
            sent["Authorization"] = f"Basic {base64.b64encode(pair).decode()}"
        return self.calls.send(method, self._path(path).encode("ascii"), sent, content)

    def list(self) -> list[Entry]:
        reply = self._send("PROPFIND", self.folder, {"Depth": "1", "Content-Type": "application/xml"}, _ASK)
        if reply.status_code == 404:
            reply.close()
            return []
        if reply.status_code != 207:
            raise failed(reply)
        found = []
        for item in xml(self.calls.body(reply)).iter("{DAV:}response"):
            href = unquote(urlsplit(item.findtext("{DAV:}href") or "").path)
            size = item.findtext(".//{DAV:}getcontentlength") or ""
            folder, _, name = href.rpartition("/")
            if name and f"{folder}/" == self.folder and item.find(".//{DAV:}collection") is None and size.isdigit():
                found.append(Entry(plain_name(name), int(size)))
        return found

    def walk(self) -> Iterator[Found]:
        folders, count = [("", 0)], 0
        for inner, depth in folders:  # breadth first: the list grows while it is read
            path = self.folder + inner
            reply = self._send("PROPFIND", path, {"Depth": "1", "Content-Type": "application/xml"}, _ASK)
            if reply.status_code != 207:  # the folder itself not there, or one that went: no part of a list is given
                raise failed(reply)
            for item in xml(self.calls.body(reply)).iter("{DAV:}response"):
                href = unquote(urlsplit(item.findtext("{DAV:}href") or "").path)
                folder, _, name = href.rstrip("/").rpartition("/")
                if f"{folder}/" != path or not name or name.startswith(".") or "\\" in name or "\0" in name:
                    continue  # the folder itself, a stranger's, a hidden file
                if item.find(".//{DAV:}collection") is not None:
                    if depth >= MAX_DEPTH or len(folders) >= MAX_FOLDERS:
                        raise StoreError("protocol", "too many folders")
                    folders.append((f"{inner}{name}/", depth + 1))
                    continue
                size = item.findtext(".//{DAV:}getcontentlength") or ""
                if not size.isdigit():
                    continue
                count += 1
                if count > MAX_FILES:
                    raise StoreError("protocol", "too many files")
                modified = seconds(item.findtext(".//{DAV:}getlastmodified") or "")
                yield Found(f"{inner}{name}", int(size), modified, item.findtext(".//{DAV:}getetag") or "")

    def size(self, name: str) -> int | None:
        return next((entry.size for entry in self.list() if entry.name == name), None)

    def read(self, name: str, start: int = 0, length: int | None = None, stamp: Stamp | None = None) -> Iterator[bytes]:
        ranged = byte_range(start, length)
        reply = self._send("GET", self.folder + inside(name), ranged)
        the_part(reply, start, bool(ranged), stamp)
        yield from pieces(reply)

    def _make_folders(self) -> None:
        parts = [p for p in self.folder.split("/") if p]
        for depth in range(1, len(parts) + 1):
            try:  # one that is there answers 405; one above what the user may touch, 403
                self._send("MKCOL", "/" + "/".join(parts[:depth]) + "/").close()
            except StoreError as error:
                if error.why != "refused" or depth == len(parts):
                    raise

    def put(self, name: str, path: Path, stop: Callable[[], bool] = lambda: False) -> None:
        name = plain_name(name)
        partial_name, total = f".{name}.partial", path.stat().st_size
        headers = {"Content-Length": str(total), "Content-Type": "application/octet-stream"}
        body = partial(file_part, path, 0, total, stop)
        self._make_folders()
        done = False
        try:
            reply = self._send("PUT", self.folder + partial_name, headers, body)
            if reply.status_code not in (200, 201, 204):
                raise failed(reply)
            reply.close()
            there = self.calls.base.copy_with(raw_path=self._path(self.folder + name).encode("ascii"))
            reply = self._send("MOVE", self.folder + partial_name, {"Destination": str(there), "Overwrite": "T"})
            if reply.status_code not in (200, 201, 204):
                raise failed(reply)
            reply.close()
            done = True
        finally:
            if not done:
                with contextlib.suppress(StoreError):
                    self.delete(partial_name)

    def delete(self, name: str) -> None:
        reply = self._send("DELETE", self.folder + plain_name(name))
        if reply.status_code not in (200, 202, 204, 404):
            raise failed(reply)
        reply.close()
