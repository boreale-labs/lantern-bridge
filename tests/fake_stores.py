# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Fake storages on this machine: an S3 and a WebDAV in one HTTP server, and an SFTP server. Files live in memory or in
a folder of the test; each can be told to lie (`spoil`), to be full, or to refuse."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import threading
from datetime import UTC, datetime
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, quote_plus, unquote, urlsplit
from xml.sax.saxutils import escape

import asyncssh

from lantern_bridge.remote.s3 import signature

KEY_ID, SECRET, USER, PASSWORD = "bridge-key", "bridge-secret", "lea", "app-password"


class FakeStore:
    """`files` by their full path (`/bucket/folder/name` or `/folder/name`)."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.folders: set[str] = {"/"}
        self.uploads: dict[str, dict[int, bytes]] = {}
        self.calls: list[tuple[str, str]] = []
        self.dated: dict[str, int] = {}  # path -> when it was changed, for those a test sets
        self.cut: int | None = None  # answers to a read stop after this many bytes, once each
        self.spoil = False  # what is stored is not what was sent
        self.full = False
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_: Any) -> None:
                pass

            def answer(self, code: int, body: bytes = b"", **headers: str) -> None:
                self.send_response(code)
                for name, value in headers.items():
                    self.send_header(name.replace("_", "-"), value)
                if "Content_Length" not in headers:
                    self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def body(self) -> bytes:
                return self.rfile.read(int(self.headers.get("Content-Length") or 0))

            def serve(self) -> Any:
                parts = urlsplit(self.path)
                path, query = unquote(parts.path), dict(parse_qsl(parts.query, keep_blank_values=True))
                fake.calls.append((self.command, path))
                body = self.body()
                auth = self.headers.get("Authorization", "")
                if auth.startswith("AWS4-HMAC-SHA256 "):
                    if not fake._signed(self, parts.path, query, auth):
                        return self.answer(403)
                    return fake._s3(self, path, query, body)
                if auth != "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode():
                    return self.answer(401)
                return fake._dav(self, path, body)

            do_GET = do_PUT = do_POST = do_DELETE = do_HEAD = do_PROPFIND = do_MKCOL = do_MOVE = serve

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def modified(self, path: str) -> int:
        return self.dated.get(path, 1_700_000_000)

    def etag(self, path: str) -> str:
        return f'"{hashlib.md5(self.files[path]).hexdigest()}"'

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def _signed(self, request: Any, path: str, query: dict[str, str], auth: str) -> bool:
        said = dict(part.strip().split("=", 1) for part in auth.removeprefix("AWS4-HMAC-SHA256 ").split(","))
        user, _, scope = said["Credential"].partition("/")
        headers = {
            name: request.headers[name]
            for name in said["SignedHeaders"].split(";")
            if name not in ("x-amz-date", "x-amz-content-sha256")
        }
        import calendar
        import time

        now = calendar.timegm(time.strptime(request.headers["x-amz-date"], "%Y%m%dT%H%M%SZ"))
        payload = request.headers["x-amz-content-sha256"]
        expected = signature(
            request.command, path, query, headers, payload,
            user=KEY_ID, secret=SECRET, region=scope.split("/")[1], now=now,
        )  # fmt: skip
        return user == KEY_ID and hmac.compare_digest(expected["Authorization"], auth)

    def _store(self, path: str, data: bytes) -> None:
        self.files[path] = data[:-1] + bytes([data[-1] ^ 1]) if self.spoil and data else data

    def _give(self, request: Any, path: str) -> Any:
        data = self.files.get(path)
        if data is None:
            return request.answer(404)
        said = {"ETag": self.etag(path), "Last_Modified": formatdate(self.modified(path), usegmt=True)}
        if (match := request.headers.get("If-Match")) and match != said["ETag"]:
            return request.answer(412)
        if request.command == "HEAD":
            return request.answer(200, Content_Length=str(len(data)), **said)
        code, body = 200, data
        if wanted := request.headers.get("Range"):
            first, _, last = wanted.removeprefix("bytes=").partition("-")
            code, body = 206, data[int(first) : int(last) + 1 if last else None]
            said["Content_Range"] = f"bytes {first}-{int(first) + len(body) - 1}/{len(data)}"
        if self.cut is not None and len(body) > self.cut:
            cut, self.cut = self.cut, None
            request.close_connection = True
            return request.answer(code, body[:cut], Content_Length=str(len(body)), **said)
        return request.answer(code, body, **said)

    def _s3(self, request: Any, path: str, query: dict[str, str], body: bytes) -> Any:
        method = request.command
        if method == "GET" and query.get("list-type") == "2":
            prefix = f"{path.rstrip('/')}/{query['prefix']}"
            stamp = "%Y-%m-%dT%H:%M:%S.000Z"
            items = "".join(
                f"<Contents><Key>{quote_plus(name.removeprefix(path.rstrip('/') + '/'), safe='/')}</Key>"
                f"<LastModified>{datetime.fromtimestamp(self.modified(name), UTC):{stamp}}</LastModified>"
                f"<ETag>{escape(self.etag(name))}</ETag><Size>{len(data)}</Size></Contents>"
                for name, data in sorted(self.files.items())
                if name.startswith(prefix) and not (query.get("delimiter") and "/" in name.removeprefix(prefix))
            )
            kind = "<EncodingType>url</EncodingType>"
            return request.answer(200, f"<ListBucketResult>{kind}{items}</ListBucketResult>".encode())
        if method == "POST" and "uploads" in query:
            upload = f"u{len(self.uploads) + 1}"
            self.uploads[upload] = {}
            return request.answer(200, f"<R><UploadId>{upload}</UploadId></R>".encode())
        if method == "PUT":
            if self.full:
                return request.answer(507)
            if "partNumber" in query:
                self.uploads[query["uploadId"]][int(query["partNumber"])] = body
                return request.answer(200, ETag=f'"{hashlib.md5(body).hexdigest()}"')
            self._store(path, body)
            return request.answer(200)
        if method == "POST" and "uploadId" in query:
            parts = self.uploads.pop(query["uploadId"])
            self._store(path, b"".join(parts[n] for n in sorted(parts)))
            return request.answer(
                200, f"<CompleteMultipartUploadResult>{escape(path)}</CompleteMultipartUploadResult>".encode()
            )
        if method == "DELETE":
            if "uploadId" in query:
                self.uploads.pop(query["uploadId"], None)
            else:
                self.files.pop(path, None)
            return request.answer(204)
        return self._give(request, path)

    def _dav(self, request: Any, path: str, body: bytes) -> Any:
        method, folder = request.command, path.rsplit("/", 1)[0] + "/"
        if method == "PROPFIND":
            if path not in self.folders:
                return request.answer(404)
            items = (
                f"<d:response><d:href>{quote(path)}</d:href><d:propstat><d:prop>"
                "<d:resourcetype><d:collection/></d:resourcetype></d:prop></d:propstat></d:response>"
            )
            for inner in sorted(self.folders):
                if inner != path and inner.rstrip("/").rsplit("/", 1)[0] + "/" == path:
                    items += (
                        f"<d:response><d:href>{quote(inner)}</d:href><d:propstat><d:prop>"
                        "<d:resourcetype><d:collection/></d:resourcetype></d:prop></d:propstat></d:response>"
                    )
            for name, data in sorted(self.files.items()):
                if name.rsplit("/", 1)[0] + "/" == path:
                    items += (
                        f"<d:response><d:href>{quote(name)}</d:href><d:propstat><d:prop><d:resourcetype/>"
                        f"<d:getcontentlength>{len(data)}</d:getcontentlength>"
                        f"<d:getetag>{escape(self.etag(name))}</d:getetag>"
                        f"<d:getlastmodified>{formatdate(self.modified(name), usegmt=True)}</d:getlastmodified>"
                        "</d:prop></d:propstat></d:response>"
                    )
            return request.answer(207, f'<d:multistatus xmlns:d="DAV:">{items}</d:multistatus>'.encode())
        if method == "MKCOL":
            if path in self.folders:
                return request.answer(405)
            self.folders.add(path)
            return request.answer(201)
        if method == "PUT":
            if self.full:
                return request.answer(507)
            if folder not in self.folders:
                return request.answer(409)
            self._store(path, body)
            return request.answer(201)
        if method == "MOVE":
            self.files[unquote(urlsplit(request.headers["Destination"]).path)] = self.files.pop(path)
            return request.answer(201)
        if method == "DELETE":
            return request.answer(204 if self.files.pop(path, None) is not None else 404)
        return self._give(request, path)


class FakeSftp:
    """A real SSH server of asyncssh, its files in `root`; the password or the key of `client_key` gets in."""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.client_key = asyncssh.generate_private_key("ssh-ed25519")
        self.host_key = asyncssh.generate_private_key("ssh-ed25519")
        self.fingerprint = self.host_key.get_fingerprint("sha256")
        self.tried_passwords: list[str] = []
        fake = self

        class Server(asyncssh.SSHServer):
            def begin_auth(self, username: str) -> bool:
                return True

            def password_auth_supported(self) -> bool:
                return True

            def validate_password(self, username: str, password: str) -> bool:
                fake.tried_passwords.append(password)
                return (username, password) == (USER, PASSWORD)

            def public_key_auth_supported(self) -> bool:
                return True

            def validate_public_key(self, username: str, key: asyncssh.SSHKey) -> bool:
                return username == USER and key == fake.client_key.convert_to_public()

        class Files(asyncssh.SFTPServer):
            def __init__(self, chan: asyncssh.SSHServerChannel[bytes]) -> None:
                super().__init__(chan, chroot=bytes(root))

        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

        async def listen() -> asyncssh.SSHAcceptor:
            return await asyncssh.listen(
                "127.0.0.1", 0, server_factory=Server, server_host_keys=[self.host_key], sftp_factory=Files
            )

        self.acceptor = asyncio.run_coroutine_threadsafe(listen(), self.loop).result(10)
        self.port = self.acceptor.get_port()
        self.url = f"sftp://127.0.0.1:{self.port}"

    def close(self) -> None:
        self.loop.call_soon_threadsafe(self.acceptor.close)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
