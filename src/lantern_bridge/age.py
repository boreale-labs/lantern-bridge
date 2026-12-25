# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Files sealed for the holder of a key: the age format, version 1 (https://age-encryption.org/v1), X25519 only.

Nothing here is an invention of the bridge. Each file has a random key of its own, wrapped for one public key (X25519,
HKDF-SHA256, ChaCha20-Poly1305), a header under HMAC-SHA256, then the content in chunks of 64 KiB, each one
authenticated, with its place and whether it is the last. Whoever seals needs only the public key (`age1…`), so what
makes the copies cannot open those of before; opening needs the private one (`AGE-SECRET-KEY-1…`). The `age` tool reads
what is written here, and the other way round (tests/test_age.py).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import io
import os
import secrets
from typing import BinaryIO

from Crypto.Cipher import ChaCha20_Poly1305
from Crypto.Hash import SHA256
from Crypto.Protocol.DH import import_x25519_private_key, import_x25519_public_key, key_agreement
from Crypto.Protocol.KDF import HKDF

INTRO = b"age-encryption.org/v1\n"
_X25519 = b"age-encryption.org/v1/X25519"
_PUBLIC, _PRIVATE = "age", "age-secret-key-"
CHUNK = 64 * 1024
_TAG = 16
_HEADER = 64 * 1024  # the longest header that is read
_ALPHABET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


class AgeError(ValueError):
    """The file, or the key, cannot be used."""


class WrongKey(AgeError):
    """The file is not sealed for this key."""


# -- the keys as text (Bech32, BIP 173) ----------------------------------------------------------------------------


def _polymod(values: list[int]) -> int:
    check = 1
    for value in values:
        top = check >> 25
        check = (check & 0x1FFFFFF) << 5 ^ value
        for i, generator in enumerate((0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)):
            check ^= generator if (top >> i) & 1 else 0
    return check


def _expanded(prefix: str) -> list[int]:
    return [ord(c) >> 5 for c in prefix] + [0] + [ord(c) & 31 for c in prefix]


def _regroup(data: list[int], of: int, to: int, pad: bool) -> list[int]:
    held = bits = 0
    out: list[int] = []
    for value in data:
        held = held << of | value
        bits += of
        while bits >= to:
            bits -= to
            out.append(held >> bits & ((1 << to) - 1))
        held &= (1 << bits) - 1
    if pad and bits:
        out.append(held << (to - bits) & ((1 << to) - 1))
    elif not pad and (bits >= of or held):
        raise AgeError("this is not a key")
    return out


def _bech32(prefix: str, raw: bytes) -> str:
    data = _regroup(list(raw), 8, 5, True)
    check = _polymod([*_expanded(prefix), *data, 0, 0, 0, 0, 0, 0]) ^ 1
    return prefix + "1" + "".join(_ALPHABET[v] for v in [*data, *(check >> 5 * (5 - i) & 31 for i in range(6))])


def _unbech32(prefix: str, text: str) -> bytes:
    text = "".join(text.split())
    if text not in (text.lower(), text.upper()):
        raise AgeError("this is not a key")
    head, one, tail = text.lower().rpartition("1")
    if not one or head != prefix or len(tail) < 6 or any(c not in _ALPHABET for c in tail):
        raise AgeError("this is not a key")
    data = [_ALPHABET.index(c) for c in tail]
    if _polymod([*_expanded(prefix), *data]) != 1:
        raise AgeError("this key has a letter wrong")
    raw = bytes(_regroup(data[:-6], 5, 8, False))
    if len(raw) != 32:
        raise AgeError("this is not a key")
    return raw


def new_key() -> str:
    """A private key. It opens everything sealed for its public one."""
    return _bech32(_PRIVATE, secrets.token_bytes(32)).upper()


def public_of(private: str) -> str:
    """The public key, to seal with, of a private one."""
    key = import_x25519_private_key(_unbech32(_PRIVATE, private))
    return _bech32(_PUBLIC, key.public_key().export_key(format="raw"))


def checked_public(text: str) -> str:
    """A public key, tidied; raises AgeError for what is not one."""
    return _bech32(_PUBLIC, _unbech32(_PUBLIC, text))


def private_in(text: str) -> str:
    """The private key in what somebody typed, or in a key file: the one line that is not a comment."""
    lines = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
    key = "".join("".join(lines).split())
    _unbech32(_PRIVATE, key)
    return key.upper()


# -- the pieces ----------------------------------------------------------------------------------------------------


def _b64(raw: bytes) -> bytes:
    return base64.b64encode(raw).rstrip(b"=")


def _unb64(text: bytes) -> bytes:
    try:
        raw = base64.b64decode(text + b"=" * (-len(text) % 4), validate=True)
    except binascii.Error as error:
        raise AgeError("the header is damaged") from error
    if _b64(raw) != text:
        raise AgeError("the header is damaged")
    return raw


def _hkdf(secret: bytes, salt: bytes, info: bytes) -> bytes:
    out = HKDF(secret, 32, salt, SHA256, context=info)
    return out if isinstance(out, bytes) else b"".join(out)


def _shared(private: bytes, public: bytes) -> bytes:
    def as_it_is(raw: bytes) -> bytes:
        return raw

    try:
        shared: bytes = key_agreement(
            static_priv=import_x25519_private_key(private), static_pub=import_x25519_public_key(public), kdf=as_it_is
        )
    except ValueError as error:
        raise AgeError("the header is damaged") from error
    if not any(shared):
        raise AgeError("the header is damaged")
    return shared


def _wrap(file_key: bytes, public: bytes) -> tuple[bytes, bytes]:
    own = secrets.token_bytes(32)
    share: bytes = import_x25519_private_key(own).public_key().export_key(format="raw")
    key = _hkdf(_shared(own, public), share + public, _X25519)
    body, tag = ChaCha20_Poly1305.new(key=key, nonce=bytes(12)).encrypt_and_digest(file_key)
    return share, body + tag


def _unwrap(share: bytes, body: bytes, private: bytes) -> bytes | None:
    if len(share) != 32 or len(body) != 32:
        raise AgeError("the header is damaged")
    public: bytes = import_x25519_private_key(private).public_key().export_key(format="raw")
    key = _hkdf(_shared(private, share), share + public, _X25519)
    try:
        return ChaCha20_Poly1305.new(key=key, nonce=bytes(12)).decrypt_and_verify(body[:16], body[16:])
    except ValueError:
        return None


def _mac(file_key: bytes, header: bytes) -> bytes:
    return hmac.new(_hkdf(file_key, b"", b"header"), header, hashlib.sha256).digest()


def _nonce(place: int, last: bool) -> bytes:
    return place.to_bytes(11, "big") + (b"\x01" if last else b"\x00")


# -- writing -------------------------------------------------------------------------------------------------------


class Sealing(io.RawIOBase):
    """A file to write to: what goes in is sealed for `public` in `out`, as it comes. `finish` writes the last chunk;
    without it the file is not whole, and is refused. `out` stays open. `file_key` opens this one file, for whoever
    just wrote it to read it back."""

    def __init__(self, out: BinaryIO, public: str) -> None:
        super().__init__()
        self._out, self.file_key = out, secrets.token_bytes(16)
        share, body = _wrap(self.file_key, _unbech32(_PUBLIC, public))
        header = INTRO + b"-> X25519 " + _b64(share) + b"\n" + _b64(body) + b"\n---"
        nonce = secrets.token_bytes(16)
        out.write(header + b" " + _b64(_mac(self.file_key, header)) + b"\n" + nonce)
        self._key = _hkdf(self.file_key, nonce, b"payload")
        self._held, self._place = bytearray(), 0

    def writable(self) -> bool:
        return True

    def _chunk(self, data: bytes, last: bool) -> None:
        cipher = ChaCha20_Poly1305.new(key=self._key, nonce=_nonce(self._place, last))
        body, tag = cipher.encrypt_and_digest(data)
        self._out.write(body + tag)
        self._place += 1

    def write(self, data: bytes | bytearray | memoryview) -> int:  # type: ignore[override]
        self._held += data
        while len(self._held) > CHUNK:  # a full one is kept back: it may be the last
            self._chunk(bytes(self._held[:CHUNK]), False)
            del self._held[:CHUNK]
        return len(data)

    def finish(self) -> None:
        self._chunk(bytes(self._held), True)
        self.close()


# -- reading -------------------------------------------------------------------------------------------------------


def _header(source: BinaryIO) -> tuple[list[tuple[list[bytes], bytes]], bytes, bytes]:
    """The stanzas (their words, their body), what the MAC is of, and the MAC."""
    head, stanzas = bytearray(), list[tuple[list[bytes], bytes]]()

    def line() -> bytes:
        got = source.readline(_HEADER)
        if not got.endswith(b"\n") or len(head) + len(got) > _HEADER:
            raise AgeError("the header is damaged")
        return got

    if source.read(len(INTRO)) != INTRO:
        raise AgeError("this file is not sealed in the age format")
    head += INTRO
    got = line()
    while got.startswith(b"-> "):
        words, body = got[3:-1].split(b" "), b""
        head += got
        while True:
            got = line()
            head += got
            body += got[:-1]
            if len(got) < 65:  # a short line ends the body
                break
        stanzas.append((words, _unb64(body)))
        got = line()
    if not got.startswith(b"--- ") or not stanzas:
        raise AgeError("the header is damaged")
    return stanzas, bytes(head) + b"---", _unb64(got[4:-1])


def _file_key(stanzas: list[tuple[list[bytes], bytes]], private: str) -> bytes:
    raw = _unbech32(_PRIVATE, private)
    for words, body in stanzas:
        if words[0] == b"X25519" and len(words) == 2:
            found = _unwrap(_unb64(words[1]), body, raw)
            if found is not None:
                return found
    raise WrongKey("this key does not open this file")


class Opened(io.RawIOBase):
    """What is in a sealed file, to read from anywhere in it. Nothing is given that was not authenticated, and a file
    cut short is refused at once. `source` (seekable) is closed with it."""

    def __init__(self, source: BinaryIO, private: str | None = None, *, file_key: bytes | None = None) -> None:
        super().__init__()
        self._source = source
        stanzas, head, mac = _header(source)
        if file_key is None:
            if private is None:
                raise WrongKey("a key is needed to open this file")
            file_key = _file_key(stanzas, private)
        if not hmac.compare_digest(_mac(file_key, head), mac):
            raise AgeError("the header is damaged")
        nonce = source.read(16)
        self._start = source.tell()
        size = source.seek(0, os.SEEK_END) - self._start
        whole = CHUNK + _TAG
        self._chunks = max(1, -(-size // whole))
        self.size = size - self._chunks * _TAG
        if len(nonce) != 16 or self.size < 0 or (self._chunks > 1 and size % whole in range(1, _TAG + 1)):
            raise AgeError("the file is cut short")
        self._key = _hkdf(file_key, nonce, b"payload")
        self._at, self._have, self._data = 0, -1, b""
        self._load(self._chunks - 1)

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._at

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        at = offset + {os.SEEK_SET: 0, os.SEEK_CUR: self._at, os.SEEK_END: self.size}[whence]
        if at < 0:
            raise ValueError("before the start of the file")
        self._at = at
        return at

    def _load(self, place: int) -> None:
        if place == self._have:
            return
        self._source.seek(self._start + place * (CHUNK + _TAG))
        got = self._source.read(CHUNK + _TAG)
        cipher = ChaCha20_Poly1305.new(key=self._key, nonce=_nonce(place, place == self._chunks - 1))
        try:
            self._data = cipher.decrypt_and_verify(got[:-_TAG], got[-_TAG:])
        except ValueError as error:
            raise AgeError("the file is damaged, or cut short") from error
        self._have = place

    def readinto(self, into: bytearray | memoryview) -> int:  # type: ignore[override]
        if self._at >= self.size or not len(into):
            return 0
        place, inside = divmod(self._at, CHUNK)
        self._load(place)
        part = self._data[inside : inside + len(into)]
        into[: len(part)] = part
        self._at += len(part)
        return len(part)

    def check(self) -> None:
        """Reads every chunk; raises AgeError for one that was changed."""
        for place in range(self._chunks):
            self._load(place)

    def close(self) -> None:
        if not self.closed:
            self._source.close()
            super().close()
