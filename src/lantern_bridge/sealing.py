# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Secrets the bridge has to read again (a hash will not do), sealed before they are written.

AES-256-GCM, with a key of its own in ``seal.key`` (0600), made the first time something is sealed. The key is in no
backup and no export: a copy of a file that holds a sealed secret does not give the secret. ``LANTERN_BRIDGE_SEAL_KEY``
names another file for the key, a Docker secret for instance, to keep it off the disk of the state. A sealed text says
what it is ``about`` (whose, and for what): moved to somebody else's entry, it does not open.
"""

from __future__ import annotations

import base64
import binascii
import hmac
import logging
import os
import secrets
import threading
from pathlib import Path

from Crypto.Cipher import AES

log = logging.getLogger(__name__)

FILE = "seal.key"
VARIABLE = "LANTERN_BRIDGE_SEAL_KEY"
_KEY = 32
_NONCE = 12
_TAG = 16
_VERSION = "v1."  # AES-256-GCM: nonce, tag, then what is sealed


class SealError(RuntimeError):
    """The key is not usable: nothing is sealed, and nothing is written in its place."""


class Sealer:
    """Seals and opens with the key of this bridge. Safe between threads, and between processes for the key's making."""

    def __init__(self, state_dir: Path) -> None:
        named = os.environ.get(VARIABLE)
        self.path = Path(named) if named else state_dir / FILE
        self._own = not named  # a file somebody named is theirs to make
        self._lock = threading.Lock()
        self._key: bytes | None = None

    def _load(self, make: bool) -> bytes | None:
        with self._lock:
            if self._key is not None:
                return self._key
            if make and self._own:
                self._make()
            try:
                key = base64.b64decode(self.path.read_text("ascii").strip(), validate=True)
            except FileNotFoundError:
                return None
            except (OSError, ValueError) as error:
                raise SealError(f"{self.path} cannot be read ({type(error).__name__}): it is left as it is") from None
            if len(key) != _KEY:
                raise SealError(f"{self.path} does not hold a key of {_KEY} bytes in base64: it is left as it is")
            self._key = key
            return key

    def _make(self) -> None:
        """Writes a new key beside its place, whole, and puts it there unless another process was first."""
        if self.path.exists():
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.{secrets.token_hex(4)}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as handle:
                handle.write(base64.b64encode(secrets.token_bytes(_KEY)).decode() + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.link(tmp, self.path)  # never over one that is there
            except FileExistsError:
                pass
            except OSError:  # a disk without hard links
                if not self.path.exists():
                    tmp.replace(self.path)
        except OSError as error:
            raise SealError(f"{self.path} cannot be written ({type(error).__name__})") from None
        finally:
            tmp.unlink(missing_ok=True)

    def seal(self, text: str, about: str) -> str:
        """`text`, sealed for `about` (such as ``two-factor:operator:boss``): the same words are needed to open it."""
        key = self._load(make=True)
        if key is None:
            raise SealError(f"{self.path} is not there")
        nonce = secrets.token_bytes(_NONCE)
        cipher = AES.new(key, AES.MODE_GCM, nonce=nonce, mac_len=_TAG)
        cipher.update(about.encode())
        body, tag = cipher.encrypt_and_digest(text.encode())
        return _VERSION + base64.b64encode(nonce + tag + body).decode()

    def derive(self, about: str) -> bytes:
        """32 bytes that only this key gives for `about`, the same after a restart. A key that cannot be used gives some
        that last as long as the process."""
        try:
            key = self._load(make=True)
        except SealError as error:
            log.error("%s: what is made from it lasts until the bridge stops", error)
            key = None
        return hmac.digest(key or secrets.token_bytes(_KEY), f"derive:{about}".encode(), "sha256")

    def open(self, sealed: str, about: str) -> str | None:
        """What was sealed; None when this key, or these words, do not open it. The caller then refuses: a secret
        that cannot be read is never taken for one that is not there."""
        try:
            key = self._load(make=False)
            if key is None or not sealed.startswith(_VERSION):
                return None
            raw = base64.b64decode(sealed[len(_VERSION) :], validate=True)
            nonce, tag, body = raw[:_NONCE], raw[_NONCE : _NONCE + _TAG], raw[_NONCE + _TAG :]
            cipher = AES.new(key, AES.MODE_GCM, nonce=nonce, mac_len=_TAG)
            cipher.update(about.encode())
            return cipher.decrypt_and_verify(body, tag).decode()
        except SealError as error:
            log.error("a sealed secret cannot be opened: %s", error)
            return None
        except (ValueError, binascii.Error):
            log.error("a sealed secret does not open with the key of this bridge (%s)", self.path.name)
            return None
