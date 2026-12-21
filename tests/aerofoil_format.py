# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""AeroFoil's encrypted index, built the way AeroFoil builds it, for the tests only: the bridge never encrypts
(src/lantern_bridge/sources/aerofoil_ecb.py), so the one ECB encryption of the repository is this helper's."""

from __future__ import annotations

import json
import secrets
from collections.abc import Mapping

import zstandard
from Crypto.Cipher import AES, PKCS1_OAEP
from Crypto.Hash import SHA256
from Crypto.PublicKey import RSA


def encrypt_like_aerofoil(shop: Mapping[str, object], public_pem: bytes) -> bytes:
    """AeroFoil's `encrypt_shop` (app/shop.py), step for step."""
    aes = secrets.token_bytes(16)
    packed = zstandard.ZstdCompressor(level=6).compress(json.dumps(shop).encode())
    size = len(packed)
    session = PKCS1_OAEP.new(RSA.import_key(public_pem), hashAlgo=SHA256, label=b"").encrypt(aes)
    body = AES.new(aes, AES.MODE_ECB).encrypt(packed + b"\x00" * (0x10 - (size % 0x10)))
    return b"TINFOIL" + (0xFD).to_bytes(1, "little") + session + size.to_bytes(8, "little") + body
