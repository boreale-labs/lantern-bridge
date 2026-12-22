# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A shop whose HTTPS certificate no authority vouches for: warn, then trust its key, pin it or refuse it.

These rules are the bridge's own, between it and the shops it reads. They are not part of the Lantern specification,
whose § 5.3 is about a client and a Lantern server; only the fingerprint is made the same way (the SHA-256 of the
certificate's key, `lantern.spki`).

A shop's connections go through a `Door`, the TLS context given to httpx and to the websocket client:

- nothing decided: the usual check (authorities, dates, host name), as for any HTTPS client. When it fails, the door
  looks at the certificate in a handshake of its own, which carries no request, and notes the key for the pages;
- a key pinned in the settings, or trusted until the bridge stops: that key, and only that one, is accepted, whatever
  the authorities say of the certificate. Another key is noted and refused, until someone decides again.

The check is made on the finished handshake, in `wrap_socket`, so before the caller gets a connection to write on:
no address, login or cookie is ever sent to a server whose key was not accepted. `Guard` holds what was seen and what
is trusted for now; it lives as long as the process, through the reloads of the settings.
"""

from __future__ import annotations

import contextlib
import logging
import socket
import ssl
import threading
import weakref
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import httpx
from lantern.spki import CertificateError, short, spki_sha256

log = logging.getLogger("lantern_bridge.certificates")

#: Seconds the look at a certificate may take when the connection it follows had no limit of its own.
LOOK = 10.0
#: What OpenSSL answered (its X509_V_ERR_* codes) -> why, in words the pages translate.
SELF_SIGNED = "it is self-signed"
_REASONS = {
    18: SELF_SIGNED,
    19: "no authority the bridge knows signed it",
    20: "no authority the bridge knows signed it",
    21: "no authority the bridge knows signed it",
    9: "it is not valid yet",
    10: "it has expired",
    62: "it was made for another name",
    64: "it was made for another address",
}
OTHER = "it does not pass the usual check"
#: Every reason a page may show.
REASONS = (*dict.fromkeys(_REASONS.values()), OTHER)

#: A source and the server it names: a decision never follows a source to another address.
Key = tuple[str, str, int]


class Untrusted(ssl.SSLCertVerificationError):
    """The shop's certificate was not accepted; the message is for the pages and the log."""

    def __str__(self) -> str:  # an SSLError with no error number would show its arguments as a tuple
        return str(self.args[0])


@dataclass(frozen=True, slots=True)
class Seen:
    """A certificate that was not accepted."""

    spki: str
    reason: str  # one of REASONS; empty when `changed`
    changed: bool = False  # another key was pinned or trusted
    recognised: bool = False  # `changed`, and this one passes the usual check


class Guard:
    """What the bridge saw of the shops' certificates, and the keys trusted until it stops."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen: dict[Key, Seen] = {}
        self._trusted: dict[Key, str] = {}
        self._open: dict[Key, weakref.WeakSet[ssl.SSLSocket]] = {}

    def seen(self, key: Key) -> Seen | None:
        with self._lock:
            return self._seen.get(key)

    def note(self, key: Key, seen: Seen | None) -> None:
        """The certificate that was just refused, or None once one was accepted."""
        with self._lock:
            if seen is None:
                self._seen.pop(key, None)
            else:
                self._seen[key] = seen

    def trusted(self, key: Key) -> str | None:
        with self._lock:
            return self._trusted.get(key)

    def trust(self, key: Key, spki: str) -> None:
        """Accept this key until the process stops."""
        with self._lock:
            self._trusted[key] = spki

    def opened(self, key: Key, connection: ssl.SSLSocket) -> None:
        with self._lock:
            self._open.setdefault(key, weakref.WeakSet()).add(connection)

    def forget(self, key: Key, *, cut: bool = True) -> None:
        """Take back what was trusted for now; `cut`: also end the connections an accepted key opened."""
        with self._lock:
            self._trusted.pop(key, None)
            self._seen.pop(key, None)
            connections = list(self._open.pop(key, ())) if cut else []
        for connection in connections:
            with contextlib.suppress(OSError):
                # The plain socket's own shutdown: SSLSocket.shutdown drops the encryption first, and a thread
                # that is writing just then would write in the clear.
                socket.socket.shutdown(connection, socket.SHUT_RDWR)


class Door(ssl.SSLContext):
    """The TLS context of one shop. Only `wrap_socket` opens a connection with an unusual certificate."""

    def __new__(cls, *_: Any, **__: Any) -> Door:
        return super().__new__(cls, ssl.PROTOCOL_TLS_CLIENT)

    def __init__(self, guard: Guard, key: Key, pin: str | None = None, refused: str | None = None) -> None:
        self.guard, self.key, self.pin, self.refused = guard, key, pin, refused
        self._usual = httpx.create_ssl_context()  # what httpx itself uses: a recognised shop sees no difference
        # Takes any certificate, so that its key can be read: used by `_by_key`, which compares the key before it
        # hands the connection over, and by `_look`, which closes it at once.
        self._any = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self._any.check_hostname = False
        self._any.verify_mode = ssl.CERT_NONE

    def set_alpn_protocols(self, alpn_protocols: Iterable[str]) -> None:
        protocols = list(alpn_protocols)
        self._usual.set_alpn_protocols(protocols)
        self._any.set_alpn_protocols(protocols)

    def accepted(self) -> set[str]:
        """The keys someone decided to accept; empty: the usual check applies."""
        return {spki for spki in (self.pin, self.guard.trusted(self.key)) if spki is not None}

    def wrap_socket(  # noqa: PLR0917 (the signature of ssl.SSLContext)
        self,
        sock: socket.socket,
        server_side: bool = False,
        do_handshake_on_connect: bool = True,
        suppress_ragged_eofs: bool = True,
        server_hostname: str | bytes | None = None,
        session: ssl.SSLSession | None = None,
    ) -> ssl.SSLSocket:
        """A connection whose certificate was checked, the handshake done; Untrusted otherwise."""
        if server_side or not do_handshake_on_connect:
            raise ValueError("a door only opens connections to a shop, their handshake done")
        accepted = self.accepted()
        if accepted:
            return self._by_key(sock, server_hostname, accepted)
        peer = sock.getpeername()
        timeout = sock.gettimeout()
        try:
            made = self._usual.wrap_socket(sock, server_hostname=server_hostname)
        except ssl.SSLCertVerificationError as error:
            spki = self._look(peer, timeout, server_hostname)
            if spki is None:
                raise
            raise self._refuse(Seen(spki, _REASONS.get(error.verify_code, OTHER))) from error
        self.guard.note(self.key, None)
        return made

    def wrap_bio(self, *args: Any, **kw: Any) -> ssl.SSLObject:
        """TLS inside TLS (a proxy itself reached over HTTPS): the handshake is the caller's, so a key cannot be
        compared before the first byte. The usual check applies, and nothing else is accepted."""
        if self.accepted():
            raise Untrusted("a pinned certificate cannot be checked through an HTTPS proxy")
        return self._usual.wrap_bio(*args, **kw)

    def _by_key(self, sock: socket.socket, name: str | bytes | None, accepted: set[str]) -> ssl.SSLSocket:
        peer, timeout = sock.getpeername(), sock.gettimeout()
        made = self._any.wrap_socket(sock, server_hostname=name)
        spki = _spki(made)
        if spki is not None and spki in accepted:
            self.guard.note(self.key, None)
            self.guard.opened(self.key, made)
            return made
        made.close()
        if spki is None:
            raise Untrusted("the key of its certificate cannot be read")
        raise self._refuse(Seen(spki, "", changed=True, recognised=self._passes(peer, timeout, name)))

    def _refuse(self, seen: Seen) -> Untrusted:
        self.guard.note(self.key, seen)
        if seen.spki == self.refused:
            return Untrusted(f"its certificate was refused (key {short(seen.spki)})")
        if seen.changed:
            return Untrusted(f"its certificate changed (key {short(seen.spki)}): decide on the Sources page")
        return Untrusted(
            f"its certificate is not recognised, {seen.reason} (key {short(seen.spki)}): decide on the Sources page"
        )

    def _look(self, peer: Any, timeout: float | None, name: str | bytes | None) -> str | None:
        """The key the server shows, read in a handshake that is closed at once."""
        try:
            with (
                socket.create_connection(peer[:2], timeout=timeout or LOOK) as plain,
                self._any.wrap_socket(plain, server_hostname=name) as made,
            ):
                return _spki(made)
        except OSError as error:
            log.debug("source %s: its certificate cannot be looked at (%s)", self.key[0], type(error).__name__)
            return None

    def _passes(self, peer: Any, timeout: float | None, name: str | bytes | None) -> bool:
        """Whether the certificate passes the usual check, in a handshake that is closed at once."""
        try:
            with (
                socket.create_connection(peer[:2], timeout=timeout or LOOK) as plain,
                self._usual.wrap_socket(plain, server_hostname=name),
            ):
                return True
        except OSError:
            return False


def _spki(connection: ssl.SSLSocket) -> str | None:
    der = connection.getpeercert(binary_form=True)
    try:
        return spki_sha256(der) if der else None
    except CertificateError:
        return None


@dataclass(frozen=True, slots=True)
class Standing:
    """Where a shop stands, for the pages."""

    #: "pinned", "trusted" (until the bridge stops), "unknown", "changed" or "refused"
    state: str
    spki: str
    reason: str = ""
    recognised: bool = False
    pinned: str | None = None  # the pinned key, when it is another one than `spki`

    @property
    def short(self) -> str:
        return short(self.spki)

    @property
    def pinned_short(self) -> str | None:
        return short(self.pinned) if self.pinned else None

    @property
    def blocked(self) -> bool:
        return self.state in ("unknown", "changed", "refused")


def standing(guard: Guard, key: Key, pin: str | None, refused: str | None) -> Standing | None:
    """What was decided or is to decide for a shop; None when its certificate passes the usual check (or was not
    seen yet)."""
    seen, trusted = guard.seen(key), guard.trusted(key)
    if seen is not None:
        state = "refused" if seen.spki == refused else "changed" if seen.changed else "unknown"
        return Standing(state, seen.spki, seen.reason, seen.recognised, pin)
    if trusted is not None:
        return Standing("trusted", trusted, pinned=pin)
    return Standing("pinned", pin) if pin is not None else None
