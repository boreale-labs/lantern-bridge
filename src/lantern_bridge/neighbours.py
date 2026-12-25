# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The other Lantern servers this bridge was let in, and how it asks one to.

The bridge asks as a console does (SPEC.md § 5.2): it shows a code that somebody approves over there, or it gives the
code of an invitation, which was approved beforehand. It asks for the right to see the library and no other, and its
token only works with a key made for that server.

``links.json`` (0600) holds an entry for each source: the address and the uid of the server, in clear, and the token
with the key, sealed together (`sealing`) for that source. The settings hold none of it: a copy of ``config.toml``, or
its export, lets nobody in. A token that does not open any more is as if it was not there: the pages ask to connect
again.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lantern import LanternError
from lantern.errors import Gone
from lantern.models import ClientApp

from lantern_bridge import __version__
from lantern_bridge.sealing import Sealer, SealError
from lantern_bridge.sources.lantern import NO_LIBRARY, SCOPE, LanternShop
from lantern_bridge.sources.tinfoil import CertificateBlocked, UpstreamError, Withdrawn

log = logging.getLogger("lantern_bridge.neighbours")

FILE = "links.json"
SCHEMA = 1

REFUSED = "the code was refused over there, or it is too old: ask again"
NOT_KEPT = "the connection could not be written: see the logs"
STOPPED = "the connection was given up"
CERTIFICATE = "its certificate is not accepted: nothing was sent to it"
#: What an attempt that failed says in words the pages translate.
SAID = (REFUSED, NOT_KEPT, STOPPED, CERTIFICATE)


@dataclass(frozen=True, slots=True)
class Link:
    """What the bridge keeps of a server it was let in."""

    source: str
    url: str  # the origin the token was given by, and the only one it goes to
    uid: str
    name: str
    token: str = field(repr=False)
    key: str | None = field(repr=False)
    paired: str = ""


class _Stopped(Exception):
    """Nobody waits for the answer any more."""


@dataclass(slots=True)
class Attempt:
    """The bridge asking a server to let it in."""

    source: str
    invited: bool
    state: str = "asking"  # then `waiting` (for the code to be approved), and `done` or `failed`
    code: str = ""
    verify: str = ""
    fingerprint: str = ""
    until: float = 0.0  # when the code is too old (unix time)
    error: str = ""
    _stop: threading.Event = field(default_factory=threading.Event, repr=False)

    @property
    def going(self) -> bool:
        return self.state in ("asking", "waiting")

    def wait(self, seconds: float) -> None:
        if self._stop.wait(min(seconds, 1.0) if self.invited else seconds):
            raise _Stopped


class Links:
    """``links.json``, and the attempts of this moment. Shared by the settings' reloads; safe between threads."""

    def __init__(self, state_dir: Path, sealer: Sealer) -> None:
        self.path, self._sealer = state_dir / FILE, sealer
        self._lock = threading.RLock()
        #: Why the file cannot be used (then no server is known, and nothing is written), or None.
        self.locked: str | None = None
        self._document: dict[str, Any] = {}
        self._rows: dict[str, dict[str, Any]] = {}  # source -> its entry as it is in the file, unknown keys included
        self._open: dict[str, Link | None] = {}
        self._attempts: dict[str, Attempt] = {}
        #: Told of a source that was just connected; set by the application, again after each reload.
        self.told: Callable[[str], object] = lambda _source: None
        self._load()

    # -- the file --------------------------------------------------------------------------------------------

    def _load(self) -> None:
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as error:
            self._lock_out(f"it cannot be read ({type(error).__name__})")
            return
        schema = document.get("schema") if isinstance(document, dict) else None
        rows = document.get("links") if isinstance(document, dict) else None
        if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1 or not isinstance(rows, list):
            self._lock_out("it is not a file of links")
            return
        if schema > SCHEMA:
            self._lock_out(f"it has schema {schema}, this version reads up to {SCHEMA}")
            return
        self._document = {k: v for k, v in document.items() if k not in ("schema", "links")}
        self._rows = {r["source"]: r for r in rows if isinstance(r, dict) and isinstance(r.get("source"), str)}

    def _lock_out(self, why: str) -> None:
        self.locked = why
        log.error("%s is left as it is: %s; the other Lantern servers are not read", self.path.name, why)

    def _write(self, rows: dict[str, dict[str, Any]]) -> None:
        if self.locked is not None:
            raise OSError(f"{self.path.name} is left as it is: {self.locked}")
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                links = [rows[source] for source in sorted(rows)]
                json.dump({**self._document, "schema": SCHEMA, "links": links}, handle, indent=2, ensure_ascii=False)
            tmp.replace(self.path)
        finally:
            tmp.unlink(missing_ok=True)

    @staticmethod
    def _about(source: str) -> str:
        return f"link:{source}"

    def get(self, source: str) -> Link | None:
        """The server this source was let in, None before."""
        with self._lock:
            if source not in self._open:
                self._open[source] = self._read(source)
            return self._open[source]

    def _read(self, source: str) -> Link | None:
        row = self._rows.get(source)
        if row is None:
            return None
        url, uid, sealed = row.get("url"), row.get("uid"), row.get("sealed")
        if not (isinstance(url, str) and isinstance(uid, str) and isinstance(sealed, str)):
            log.error("source %s: its entry in %s is incomplete", source, self.path.name)
            return None
        try:
            secret = json.loads(self._sealer.open(sealed, self._about(source)) or "null")
        except ValueError:
            secret = None
        token = secret.get("token") if isinstance(secret, dict) else None
        key = secret.get("key") if isinstance(secret, dict) else None
        if not isinstance(token, str) or not token or not isinstance(key, str | None):
            log.error("source %s: its token cannot be opened: connect the bridge again", source)
            return None
        return Link(source, url, uid, str(row.get("name") or ""), token, key, str(row.get("paired") or ""))

    def keep(self, link: Link) -> None:
        """Keeps a link in the place of the one this source had. Raises `OSError` or `SealError`: nothing is changed."""
        secret = json.dumps({"token": link.token, "key": link.key})
        with self._lock:
            row = {
                **self._rows.get(link.source, {}),
                "source": link.source,
                "url": link.url,
                "uid": link.uid,
                "name": link.name,
                "paired": link.paired,
                "sealed": self._sealer.seal(secret, self._about(link.source)),
            }
            rows = {**self._rows, link.source: row}
            self._write(rows)
            self._rows = rows
            self._open[link.source] = link

    def forget(self, source: str) -> Link | None:
        """Forgets a link, and returns it. Raises `OSError` when that cannot be written."""
        self.give_up(source)
        with self._lock:
            link = self.get(source)
            self._attempts.pop(source, None)
            if source in self._rows:
                rows = {k: v for k, v in self._rows.items() if k != source}
                self._write(rows)
                self._rows = rows
            self._open.pop(source, None)
            return link

    # -- being let in ----------------------------------------------------------------------------------------

    def attempt(self, source: str) -> Attempt | None:
        with self._lock:
            return self._attempts.get(source)

    def begin(self, source: str, shop: LanternShop, device: str, invitation: str | None = None) -> Attempt:
        """Asks the server of `shop` to let the bridge in, in a thread; `shop` is closed at the end. An attempt already
        going on for this source is given up."""
        self.give_up(source)
        attempt = Attempt(source, invitation is not None)
        with self._lock:
            self._attempts[source] = attempt
        threading.Thread(
            target=self._ask,
            args=(attempt, shop, device, invitation),
            name=f"lantern-bridge-connect-{source}",
            daemon=True,
        ).start()
        return attempt

    def give_up(self, source: str) -> None:
        with self._lock:
            attempt = self._attempts.get(source)
        if attempt is not None:
            attempt._stop.set()

    def _ask(self, attempt: Attempt, shop: LanternShop, device: str, invitation: str | None) -> None:
        source = attempt.source
        try:
            link = self._paired(attempt, shop, device, invitation)
            before = self.get(source)
            with self._lock:
                if attempt._stop.is_set() or self._attempts.get(source) is not attempt:
                    raise _Stopped
                self.keep(link)
                attempt.state = "done"
            log.info("source %s: the server let the bridge in", source)
            if before is not None and before.token != link.token:
                self._sign_out(before, shop)
            self.told(source)
        except _Stopped:
            attempt.state, attempt.error = "failed", STOPPED
        except (OSError, SealError) as error:
            log.error("source %s: the connection cannot be kept: %s", source, error)
            attempt.state, attempt.error = "failed", NOT_KEPT
        except CertificateBlocked:  # the page shows it, with what can be done
            attempt.state, attempt.error = "failed", CERTIFICATE
        except UpstreamError as error:
            refused = isinstance(error.__cause__, Gone)
            attempt.state, attempt.error = "failed", REFUSED if refused else str(error)
            log.warning("source %s: the server did not let the bridge in: %s", source, attempt.error)
        except Exception:
            log.exception("source %s: connecting to the server failed", source)
            attempt.state, attempt.error = "failed", NOT_KEPT
        finally:
            shop.close()

    @staticmethod
    def _paired(attempt: Attempt, shop: LanternShop, device: str, invitation: str | None) -> Link:
        api = shop.stranger()
        shop.greet(api)
        with shop.asking():
            pairing = api.pair(
                device, [SCOPE], invitation=invitation, app=ClientApp(name="lantern-bridge", version=__version__)
            )
            attempt.code, attempt.verify = pairing.code, pairing.verify_complete
            attempt.fingerprint = pairing.fingerprint or ""
            attempt.until = time.time() + pairing.document.expires
            attempt.state = "waiting"
            record = api.wait_for_pairing(pairing, sleep=attempt.wait)
        if SCOPE not in record.scopes:
            raise Withdrawn(NO_LIBRARY)
        return Link(attempt.source, record.url, record.uid, record.name, record.token, record.key, record.paired)

    @staticmethod
    def _sign_out(link: Link, shop: LanternShop) -> bool:
        try:
            return shop.stranger(link.token, link.key).sign_out()
        except (LanternError, ValueError) as error:
            log.debug("source %s: the server could not be told: %s", link.source, type(error).__name__)
            return False

    def leave(self, link: Link, shop: LanternShop) -> None:
        """Gives the access back to the server, in a thread; `shop` is closed at the end. The link is forgotten here
        already: a server that does not answer keeps an access nobody has the token of."""

        def tell() -> None:
            try:
                left = self._sign_out(link, shop)
                log.info("source %s: %s", link.source, "signed out" if left else "the server could not be told")
            finally:
                shop.close()

        threading.Thread(target=tell, name=f"lantern-bridge-leave-{link.source}", daemon=True).start()

    def close(self) -> None:
        with self._lock:
            attempts = list(self._attempts.values())
        for attempt in attempts:
            attempt._stop.set()
