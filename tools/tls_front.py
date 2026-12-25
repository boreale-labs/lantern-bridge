# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A reverse proxy with a certificate of its own, for the trials that need `https`: what an operator puts before a
bridge or a mirror. It passes every header, `Date` included, and says `X-Forwarded-Proto`."""

from __future__ import annotations

import ssl
import threading
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from ipaddress import ip_address
from pathlib import Path

import httpx
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route

PEM = serialization.Encoding.PEM
#: What says how one connection goes, and not what is in it (RFC 9110, § 7.6.1).
HOP = {b"connection", b"keep-alive", b"transfer-encoding", b"te", b"upgrade"}


class Front:
    """`https://127.0.0.1:<port>` before `http://127.0.0.1:<behind>`, in a thread of this process."""

    def __init__(self, folder: Path, port: int, behind: int) -> None:
        self.base, self.behind = f"https://127.0.0.1:{port}", f"http://127.0.0.1:{behind}"
        key, now = ec.generate_private_key(ec.SECP256R1()), datetime.now(UTC)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "trial")])
        made = x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        made = made.serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
        made = made.not_valid_after(now + timedelta(days=2))
        here = x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))])
        signed = made.add_extension(here, critical=False).sign(key, hashes.SHA256())
        public = serialization.PublicFormat.SubjectPublicKeyInfo
        self.spki = sha256(key.public_key().public_bytes(serialization.Encoding.DER, public)).hexdigest()
        folder.mkdir(parents=True, exist_ok=True)
        secret = key.private_bytes(PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        (folder / "key.pem").write_bytes(secret)
        (folder / "cert.pem").write_bytes(signed.public_bytes(PEM))
        self.trusted = ssl.create_default_context(cafile=str(folder / "cert.pem"))
        app = Starlette(routes=[Route("/{path:path}", self.pass_on, methods=["GET", "HEAD", "POST", "PUT", "DELETE"])])
        self.server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                log_level="error",
                ssl_keyfile=folder / "key.pem",
                ssl_certfile=folder / "cert.pem",
                date_header=False,
                server_header=False,
            )
        )
        self.client = httpx.AsyncClient(timeout=60, trust_env=False)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        while not self.server.started:
            time.sleep(0.02)

    async def pass_on(self, request: Request) -> Response:
        headers = [(k, v) for k, v in request.headers.raw if k not in HOP]
        headers.append((b"x-forwarded-proto", b"https"))
        url = httpx.URL(self.behind).copy_with(raw_path=request.scope["raw_path"] + self._query(request))
        asked = self.client.build_request(request.method, url, headers=headers, content=await request.body())
        try:
            answer = await self.client.send(asked, stream=True)
        except httpx.TransportError:
            return Response(status_code=502)

        async def body() -> AsyncIterator[bytes]:
            try:
                async for part in answer.aiter_raw():
                    yield part
            finally:
                await answer.aclose()

        passed = StreamingResponse(body(), status_code=answer.status_code)
        passed.raw_headers = [(k.lower(), v) for k, v in answer.headers.raw if k.lower() not in HOP]
        return passed

    @staticmethod
    def _query(request: Request) -> bytes:
        query: bytes = request.scope["query_string"]
        return b"?" + query if query else b""

    def close(self) -> None:
        self.server.should_exit = True
        self.thread.join(5)
