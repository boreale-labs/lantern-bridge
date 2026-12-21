# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""AeroFoil's block cipher, for reading only: the one place of the bridge that knows AES in ECB mode.

AeroFoil encrypts the index it serves the way Tinfoil reads it (``app/shop.py``): AES-128 in ECB mode, under a
key wrapped with RSA-OAEP. That is a format of AeroFoil's, which neither the bridge nor its owner can change: a
different mode would make the index unreadable to Tinfoil, and to the bridge.

So the bridge only ever **decrypts** it, with an AES key it has just unwrapped with its own private RSA key, to
read a library its owner runs. There is no encrypting function here, and nothing of the bridge's own is
encrypted this way: its own files are protected by their mode (0600) and by the modes of PyCryptodome that
authenticate (AES-GCM in ``push.py``). CodeQL's ``py/weak-cryptographic-algorithm`` alert stays on this module,
justified and confined to it (``SECURITY.md``); a test (``test_aerofoil_ecb_is_confined``) keeps it the only one.
"""

from __future__ import annotations

from Crypto.Cipher import AES

BLOCK = 16


def read_blocks(aes_key: bytes, body: bytes) -> bytes:
    """`body`, AeroFoil's AES-128-ECB data, decrypted with `aes_key` (ValueError if the key or the length is not
    AES's: sixteen bytes, and whole blocks)."""
    if len(body) % BLOCK:
        raise ValueError("the data is not whole AES blocks")
    return AES.new(aes_key, AES.MODE_ECB).decrypt(body)
