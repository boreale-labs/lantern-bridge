# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""S3 and what speaks like it (MinIO, Garage, Ceph, Backblaze, R2…): Signature Version 4 over httpx, path style.

The address is `https://host[:port]/bucket[/folder]`. A file larger than `PART` goes in parts. The body is not signed
(`UNSIGNED-PAYLOAD`): whoever sends a file reads it back.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import datetime
from functools import partial
from pathlib import Path
from urllib.parse import quote, unquote, unquote_plus, urlsplit
from xml.sax.saxutils import escape

import httpx

from lantern_bridge.remote import MAX_FILES, Entry, Found, Resolve, Stamp, StoreError, Target, inside, plain_name
from lantern_bridge.remote import lookup as default_lookup
from lantern_bridge.remote.http import Calls, byte_range, failed, file_part, pieces, the_part, xml

PART = 64 << 20
UNSIGNED = "UNSIGNED-PAYLOAD"
EMPTY = hashlib.sha256(b"").hexdigest()


def signature(
    method: str,
    path: str,
    query: Mapping[str, str],
    headers: Mapping[str, str],
    payload: str,
    *,
    user: str,
    secret: str,
    region: str,
    now: float,
) -> dict[str, str]:
    """The headers that sign a request (`path` already percent-encoded). `headers` are those signed, `Host` included."""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))
    scope = f"{stamp[:8]}/{region}/s3/aws4_request"
    signed = {k.lower(): v.strip() for k, v in headers.items()}
    signed |= {"x-amz-date": stamp, "x-amz-content-sha256": payload}
    names = ";".join(sorted(signed))
    canonical = "\n".join(
        (method, path, canonical_query(query), "".join(f"{k}:{signed[k]}\n" for k in sorted(signed)), names, payload)
    )
    to_sign = "\n".join(("AWS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()))
    key = f"AWS4{secret}".encode()
    for part in scope.split("/"):
        key = hmac.digest(key, part.encode(), "sha256")
    signed_with = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    return {
        "x-amz-date": stamp,
        "x-amz-content-sha256": payload,
        "Authorization": f"AWS4-HMAC-SHA256 Credential={user}/{scope}, SignedHeaders={names}, Signature={signed_with}",
    }


def _seconds(date: str) -> int:
    """`2026-01-02T03:04:05.000Z` as whole seconds; 0 when it is none."""
    try:
        return int(datetime.fromisoformat(date).timestamp())
    except ValueError:
        return 0


def canonical_query(query: Mapping[str, str]) -> str:
    return "&".join(f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}" for k, v in sorted(query.items()))


class S3Store:
    def __init__(self, target: Target, resolve: Resolve = default_lookup, part: int = PART) -> None:
        self.target, self.part = target, part
        self.calls = Calls(target, resolve)
        bucket, _, folder = unquote(urlsplit(target.url).path).strip("/").partition("/")
        self.bucket = bucket
        self.folder = f"{folder.strip('/')}/" if folder.strip("/") else ""

    def close(self) -> None:
        self.calls.close()

    def _send(
        self,
        method: str,
        key: str,
        query: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        content: bytes | Callable[[], Iterable[bytes]] | None = None,
    ) -> httpx.Response:
        query = query or {}
        path = "/" + quote(f"{self.bucket}/{key}" if key else self.bucket, safe="/-_.~")
        host = self.calls.base.netloc.decode("ascii")
        payload = UNSIGNED if content is not None else EMPTY
        signed = signature(
            method,
            path,
            query,
            {"Host": host},
            payload,
            user=self.target.user,
            secret=self.target.secret,
            region=self.target.region,
            now=time.time(),
        )
        raw = path + (f"?{canonical_query(query)}" if query else "")
        return self.calls.send(method, raw.encode("ascii"), {**(headers or {}), **signed}, content)

    def list(self) -> list[Entry]:
        found: list[Entry] = []
        for name, size, _modified, _tag in self._listing(deep=False):
            if name and "/" not in name:
                found.append(Entry(plain_name(name), size))
        return found

    def walk(self) -> Iterator[Found]:
        count = 0
        for name, size, modified, tag in self._listing(deep=True):
            parts = name.split("/")
            if any(not p or p.startswith(".") or "\\" in p or "\0" in p for p in parts):
                continue  # a folder's own object, a hidden file, a name no path can hold
            count += 1
            if count > MAX_FILES:
                raise StoreError("protocol", "too many files")
            yield Found(name, size, modified, tag)

    def _listing(self, *, deep: bool) -> Iterator[tuple[str, int, int, str]]:
        """(name from the folder, size, date, tag) of each object, page after page."""
        token = ""
        for _ in range(MAX_FILES // 1000 + 1):
            query = {"list-type": "2", "prefix": self.folder, "encoding-type": "url"}
            if not deep:
                query["delimiter"] = "/"
            if token:
                query["continuation-token"] = token
            reply = self._send("GET", "", query)
            if reply.status_code != 200:
                raise failed(reply)
            root = xml(self.calls.body(reply))
            space = root.tag[: root.tag.index("}") + 1] if root.tag.startswith("{") else ""
            encoded = root.findtext(f"{space}EncodingType") == "url"
            for item in root.iter(f"{space}Contents"):
                key = item.findtext(f"{space}Key") or ""
                if encoded:  # a space may come as `+`; a real `+` comes as `%2B`
                    key = unquote_plus(key)
                elif "%" in key:
                    key = unquote(key)
                size = item.findtext(f"{space}Size") or ""
                if key.startswith(self.folder) and size.isdigit():
                    modified = _seconds(item.findtext(f"{space}LastModified") or "")
                    yield key.removeprefix(self.folder), int(size), modified, item.findtext(f"{space}ETag") or ""
            if root.findtext(f"{space}IsTruncated") != "true":
                return
            token = root.findtext(f"{space}NextContinuationToken") or ""
            if not token:
                break
        raise StoreError("protocol", "a listing that does not end")

    def size(self, name: str) -> int | None:
        reply = self._send("HEAD", self.folder + plain_name(name))
        if reply.status_code == 404:
            reply.close()
            return None
        if reply.status_code != 200:
            raise failed(reply)
        reply.close()
        length = reply.headers.get("content-length", "")
        return int(length) if length.isdigit() else None

    def read(self, name: str, start: int = 0, length: int | None = None, stamp: Stamp | None = None) -> Iterator[bytes]:
        ranged = byte_range(start, length)
        asked = {**ranged, "If-Match": stamp.tag} if stamp is not None and stamp.tag else ranged
        reply = self._send("GET", self.folder + inside(name), headers=asked)
        the_part(reply, start, bool(ranged), stamp)
        yield from pieces(reply)

    def put(self, name: str, path: Path, stop: Callable[[], bool] = lambda: False) -> None:
        key, total = self.folder + plain_name(name), path.stat().st_size
        if total <= self.part:
            self._put(key, {}, path, 0, total, stop=stop)
            return
        reply = self._send("POST", key, {"uploads": ""}, content=b"")
        if reply.status_code != 200:
            raise failed(reply)
        root = xml(self.calls.body(reply))
        upload = next((e.text for e in root.iter() if e.tag.rsplit("}", 1)[-1] == "UploadId"), None)
        if not upload:
            raise StoreError("protocol", "no upload id")
        done = False
        try:
            size = max(self.part, -(-total // 10_000))
            tags: list[str] = []
            for number, start in enumerate(range(0, total, size), 1):
                query = {"partNumber": str(number), "uploadId": upload}
                tags.append(self._put(key, query, path, start, min(size, total - start), stop=stop))
            body = "".join(
                f"<Part><PartNumber>{n}</PartNumber><ETag>{escape(tag)}</ETag></Part>" for n, tag in enumerate(tags, 1)
            )
            complete = f"<CompleteMultipartUpload>{body}</CompleteMultipartUpload>".encode()
            reply = self._send("POST", key, {"uploadId": upload}, content=complete)
            if reply.status_code != 200:
                raise failed(reply)
            if xml(self.calls.body(reply)).tag.rsplit("}", 1)[-1] == "Error":  # an error may come with a 200
                raise StoreError("status", "the parts were not put together")
            done = True
        finally:
            if not done:  # parts left behind take room, and are billed
                with contextlib.suppress(StoreError):
                    self._send("DELETE", key, {"uploadId": upload}).close()

    def _put(
        self,
        key: str,
        query: Mapping[str, str],
        path: Path,
        start: int,
        length: int,
        *,
        stop: Callable[[], bool],
    ) -> str:
        reply = self._send(
            "PUT", key, query, {"Content-Length": str(length)}, partial(file_part, path, start, length, stop)
        )
        if reply.status_code != 200:
            raise failed(reply)
        reply.close()
        return str(reply.headers.get("etag", ""))

    def delete(self, name: str) -> None:
        reply = self._send("DELETE", self.folder + plain_name(name))
        if reply.status_code not in (200, 204, 404):
            raise failed(reply)
        reply.close()
