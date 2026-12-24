# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A password manager for the tests: makes passkeys and signs with them, as a browser hands it over to the pages."""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass, field
from typing import Any

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, mldsa
from webauthn.helpers import base64url_to_bytes as _bytes
from webauthn.helpers import bytes_to_base64url as _text

ONE_PASSWORD = "bada5566-a7aa-401f-bd96-45619a55120d"
_PRESENT, _VERIFIED, _SYNCABLE, _SYNCED, _NEW = 1, 4, 8, 16, 64


@dataclass
class Manager:
    """`verifies`: whether it checks its person. `counts`: whether it counts, as a security key does."""

    aaguid: str = ONE_PASSWORD
    verifies: bool = True
    counts: bool = False
    quantum: bool = False
    held: dict[str, dict[str, Any]] = field(default_factory=dict)

    def _data(self, rp: str, count: int, more: bytes = b"", flags: int = 0) -> bytes:
        flags |= _PRESENT | (_VERIFIED if self.verifies else 0) | (0 if self.counts else _SYNCABLE | _SYNCED)
        return hashlib.sha256(rp.encode()).digest() + bytes([flags]) + count.to_bytes(4, "big") + more

    @staticmethod
    def _client(kind: str, challenge: str, origin: str) -> bytes:
        return json.dumps({"type": kind, "challenge": challenge, "origin": origin, "crossOrigin": False}).encode()

    def create(self, asked: str, origin: str) -> str:
        options = json.loads(asked)
        ident, rp = secrets.token_bytes(16), options["rp"]["id"]
        offered = [one["alg"] for one in options["pubKeyCredParams"]]
        key: Any
        if self.quantum:
            assert -49 in offered
            key = mldsa.MLDSA65PrivateKey.generate()
            public = {1: 7, 3: -49, -1: key.public_key().public_bytes_raw()}
        else:
            assert -7 in offered
            key = ec.generate_private_key(ec.SECP256R1())
            at = key.public_key().public_numbers()
            public = {1: 2, 3: -7, -1: 1, -2: at.x.to_bytes(32, "big"), -3: at.y.to_bytes(32, "big")}
        attested = bytes.fromhex(self.aaguid.replace("-", "")) + len(ident).to_bytes(2, "big") + ident
        data = self._data(rp, 0, attested + cbor2.dumps(public), _NEW)
        self.held[_text(ident)] = {"key": key, "rp": rp, "user": options["user"], "count": 0}
        response = {
            "clientDataJSON": _text(self._client("webauthn.create", options["challenge"], origin)),
            "attestationObject": _text(cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": data})),
            "transports": ["internal", "hybrid"],
        }
        return json.dumps({"id": _text(ident), "response": response})

    def get(self, asked: str, origin: str, ident: str | None = None) -> str:
        options = json.loads(asked)
        named = [one["id"] for one in options.get("allowCredentials", [])] or list(self.held)
        ident = ident or next(one for one in named if one in self.held and self.held[one]["rp"] == options["rpId"])
        one = self.held[ident]
        one["count"] += self.counts
        data = self._data(options["rpId"], one["count"])
        client = self._client("webauthn.get", options["challenge"], origin)
        signed = data + hashlib.sha256(client).digest()
        signature = one["key"].sign(signed) if self.quantum else one["key"].sign(signed, ec.ECDSA(hashes.SHA256()))
        response = {
            "clientDataJSON": _text(client),
            "authenticatorData": _text(data),
            "signature": _text(signature),
            "userHandle": _text(_bytes(one["user"]["id"])),
        }
        return json.dumps({"id": ident, "response": response})
