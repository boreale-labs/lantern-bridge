# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Web Push: a notification on a device while no page of the bridge is open. The first channel of `notices.py`.

A browser somebody turned notifications on in subscribes to its push service (the one of its maker: Google, Mozilla,
Apple, Microsoft) and gives the bridge the address of the subscription and two keys. The bridge then sends the push
service messages that only that browser can read: encrypted with the browser's own keys (RFC 8291, `aes128gcm`) and
signed with the bridge's VAPID key (RFC 8292), so that nobody else can push to the subscription. No account anywhere
is needed. The push service sees that a message goes by, never what it says.

`push.sqlite3` (0600, `schema` 1 as `user_version`, sealed in the copies) holds the VAPID key and the devices, each with
whose it is. The key, and what a device gave, are sealed (`sealing.py`): the address of a subscription is a
capability, which lets anyone who has the keys push to that browser. It is never logged and never shown in a page. A
file of a newer schema is left alone and push stays off.

Only the push services of the browsers are called (a subscription for another host is refused): the address comes
from a browser, and the bridge must not become a way to reach any address of its network.

A message has the form of Safari's declarative push (`web_push` 8030), which shows it even when it did not wake our
service worker; for the other browsers, `sw.js` reads the same form.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import heapq
import itertools
import json
import logging
import os
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from Crypto.Cipher import AES
from Crypto.Hash import SHA256
from Crypto.Protocol.DH import key_agreement
from Crypto.Protocol.KDF import HKDF
from Crypto.PublicKey import ECC
from Crypto.Random import get_random_bytes
from Crypto.Signature import DSS

from lantern_bridge.notices import Reader, words
from lantern_bridge.sealing import Sealer, SealError
from lantern_bridge.webhooks import retry_after

log = logging.getLogger("lantern_bridge.push")

FILE = "push.sqlite3"
SCHEMA = 1
TIMEOUT = 8.0
#: The push services of the browsers; a host is allowed when it is one of these or a subdomain of one.
SERVICES = ("fcm.googleapis.com", "push.services.mozilla.com", "notify.windows.com", "push.apple.com")
MAX_DEVICES = 10  # of one person: past it, the one not heard of for the longest makes room
MAX_ENDPOINT = 1024
MAX_NAME = 64
VAPID_SUBJECT = "https://github.com/boreale-labs/lantern-bridge"  # RFC 8292: a contact the push service can look at
TTL = 86400  # seconds a push service keeps a message for a device that is off
TTL_URGENT = 4 * 3600
WORKERS = 4
#: Seconds before each new try, when a push service is busy or cannot be reached.
STEPS = (60.0, 600.0, 3600.0)
RETRY_MAX = 6 * 3600.0
MAX_WAITING = 20_000


def b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _point(public: bytes) -> ECC.EccKey:
    """A P-256 public key from its 65 bytes (uncompressed form). ValueError when it is not a point of the curve
    (RFC 8291 section 7: a key that is not checked can give away a private key), the point at infinity included."""
    if len(public) != 65 or public[0] != 4:
        raise ValueError("not an uncompressed P-256 point")
    key = ECC.construct(
        curve="P-256", point_x=int.from_bytes(public[1:33], "big"), point_y=int.from_bytes(public[33:], "big")
    )
    if key.pointQ.is_point_at_infinity():  # (0, 0) is how the library spells it
        raise ValueError("the point at infinity is not a key")
    return key


def _raw(key: ECC.EccKey) -> bytes:
    return b"\x04" + int(key.pointQ.x).to_bytes(32, "big") + int(key.pointQ.y).to_bytes(32, "big")


def encrypt(
    plaintext: bytes,
    ua_public: bytes,
    auth_secret: bytes,
    *,
    salt: bytes | None = None,
    as_private: ECC.EccKey | None = None,
) -> bytes:
    """The body of a push message (RFC 8291, a single `aes128gcm` record) for the browser with this public key and
    authentication secret. `salt` and `as_private` are only given by the test of the RFC's example."""
    if len(plaintext) > 3993:
        raise ValueError("a push message holds at most 3993 bytes")
    ua = _point(ua_public)
    sender = as_private or ECC.generate(curve="P-256")
    as_public = _raw(sender)
    salt = salt or get_random_bytes(16)

    shared = key_agreement(static_priv=sender, eph_pub=ua, kdf=lambda z: z)
    # RFC 8291 3.3: the shared secret and the authentication secret make the input keying material
    secret = HKDF(shared, 32, auth_secret, SHA256, 1, context=b"WebPush: info\x00" + ua_public + as_public)
    cek = HKDF(secret, 16, salt, SHA256, 1, context=b"Content-Encoding: aes128gcm\x00")
    nonce = HKDF(secret, 12, salt, SHA256, 1, context=b"Content-Encoding: nonce\x00")
    cipher = AES.new(cek, AES.MODE_GCM, nonce=nonce)
    body, tag = cipher.encrypt_and_digest(plaintext + b"\x02")  # the delimiter of the last (only) record
    header = salt + (4096).to_bytes(4, "big") + bytes([len(as_public)]) + as_public
    return header + body + tag


def decrypt(message: bytes, ua_private: ECC.EccKey, auth_secret: bytes) -> bytes:
    """What a browser does with a message (for the tests): the plaintext, or ValueError."""
    salt, size, idlen = message[:16], int.from_bytes(message[16:20], "big"), message[20]
    as_public = message[21 : 21 + idlen]
    body = message[21 + idlen :]
    if size < len(body) or not body:
        raise ValueError("a single record is expected")
    ua_public = _raw(ua_private)
    shared = key_agreement(static_priv=ua_private, eph_pub=_point(as_public), kdf=lambda z: z)
    secret = HKDF(shared, 32, auth_secret, SHA256, 1, context=b"WebPush: info\x00" + ua_public + as_public)
    cek = HKDF(secret, 16, salt, SHA256, 1, context=b"Content-Encoding: aes128gcm\x00")
    nonce = HKDF(secret, 12, salt, SHA256, 1, context=b"Content-Encoding: nonce\x00")
    plain = AES.new(cek, AES.MODE_GCM, nonce=nonce).decrypt_and_verify(body[:-16], body[-16:])
    if not plain.endswith(b"\x02"):
        raise ValueError("the padding delimiter is not there")
    return plain[:-1]


def vapid_header(key: ECC.EccKey, endpoint: str, now: float | None = None) -> str:
    """The `Authorization` value of RFC 8292 for a push service: a JWT (ES256) for the origin of the endpoint,
    valid for twelve hours, with the public key beside it."""
    parts = urlsplit(endpoint)
    claims = {
        "aud": f"{parts.scheme}://{parts.netloc}",
        "exp": int((time.time() if now is None else now) + 12 * 3600),
        "sub": VAPID_SUBJECT,
    }
    head = b64e(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    text = head + "." + b64e(json.dumps(claims, separators=(",", ":")).encode())
    signature = DSS.new(key, "fips-186-3").sign(SHA256.new(text.encode()))  # r || s, 64 bytes
    return f"vapid t={text}.{b64e(signature)}, k={b64e(_raw(key))}"


def allowed(endpoint: str, services: tuple[str, ...] = SERVICES) -> bool:
    """Whether this is the address of the push service of a browser: https, no credentials, no odd port."""
    if not endpoint or len(endpoint) > MAX_ENDPOINT:
        return False
    try:
        parts = urlsplit(endpoint)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != "https" or parts.username or parts.password or port not in (None, 443):
        return False
    return any(host == s or host.endswith("." + s) for s in services)


def subscription(endpoint: str, p256dh: str, auth: str, services: tuple[str, ...] = SERVICES) -> bool:
    """Whether a browser may have given this: the address of a push service, a real key, a secret of the right size."""
    if not allowed(endpoint, services):
        return False
    try:
        _point(b64d(p256dh))
        return len(b64d(auth)) == 16
    except (ValueError, TypeError):
        return False


@dataclass(frozen=True, slots=True)
class Device:
    """A browser that takes notifications."""

    id: str
    who: Reader
    name: str
    lang: str
    added: float
    seen: float  # when it last opened the page
    told: float | None  # when a push service last took a message for it
    origin: str  # the address of the bridge as this browser knows it
    endpoint: str = field(repr=False)
    p256dh: str = field(repr=False)
    auth: str = field(repr=False)

    @property
    def used(self) -> float:
        return max(self.seen, self.told or 0.0)


_TABLES = """
CREATE TABLE IF NOT EXISTS vapid (one INTEGER PRIMARY KEY CHECK (one = 1), key TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS devices (id TEXT PRIMARY KEY, mark TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
    name TEXT NOT NULL, created TEXT NOT NULL, title TEXT NOT NULL, lang TEXT NOT NULL, origin TEXT NOT NULL,
    added REAL NOT NULL, seen REAL NOT NULL, told REAL, sealed TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS devices_reader ON devices (kind, name, created);
"""
_DEVICE = "id, kind, name, created, title, lang, origin, added, seen, told, sealed"


def _mark(endpoint: str) -> str:
    return hashlib.sha256(endpoint.encode()).hexdigest()


class DeviceStore:
    """The devices and the key. Safe from several threads, and beside another process (the command line)."""

    def __init__(self, path: Path, sealer: Sealer) -> None:
        self._sealer = sealer
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        self._vapid: ECC.EccKey | None = None
        db: sqlite3.Connection | None = None
        try:
            os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
            db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
            if db.execute("PRAGMA user_version").fetchone()[0] > SCHEMA:
                log.warning("push is off: %s was written by a newer version", path.name)
                db.close()
                return
            db.execute("PRAGMA secure_delete = ON")
            db.executescript(_TABLES)
            db.execute(f"PRAGMA user_version = {SCHEMA}")
        except (OSError, sqlite3.Error) as error:
            log.warning("push is off: %s cannot be used (%s)", path.name, type(error).__name__)
            if db is not None:
                db.close()
            return
        self._db = db

    @property
    def usable(self) -> bool:
        return self._db is not None

    @contextlib.contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if self._db is None:
                raise sqlite3.OperationalError("the file is not usable")
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def key(self) -> ECC.EccKey | None:
        """The VAPID key, made at the first need. None when it cannot be kept, or no longer be read: the devices were
        subscribed with it, so another one is not put in its place while they are there."""
        with self._lock:
            if self._vapid is not None or self._db is None:
                return self._vapid
            try:
                row = self._db.execute("SELECT key FROM vapid").fetchone()
                if row is not None:
                    kept = self._sealer.open(str(row[0]), "push:vapid")
                    if kept is not None:
                        self._vapid = ECC.construct(curve="P-256", d=int.from_bytes(b64d(kept), "big"))
                        return self._vapid
                    log.warning(
                        "the key of the notifications does not open any more: every device has to be added again"
                    )
                made = ECC.generate(curve="P-256")
                sealed = self._sealer.seal(b64e(int(made.d).to_bytes(32, "big")), "push:vapid")
                with self._write() as db:  # what was subscribed with the lost key takes nothing any more
                    db.execute("DELETE FROM devices")
                    db.execute("INSERT OR REPLACE INTO vapid VALUES (1, ?)", (sealed,))
            except (sqlite3.Error, SealError, ValueError) as error:
                log.warning("push is off: its key cannot be kept (%s)", type(error).__name__)
                return None
            self._vapid = made
            return made

    def _device(self, row: tuple[object, ...]) -> Device | None:
        ident = str(row[0])
        opened = self._sealer.open(str(row[10]), f"push:device:{ident}")
        if opened is None:
            return None
        endpoint, p256dh, auth = json.loads(opened)
        return Device(
            id=ident,
            who=Reader(str(row[1]), str(row[2]), str(row[3])),
            name=str(row[4]),
            lang=str(row[5]),
            origin=str(row[6]),
            added=float(str(row[7])),
            seen=float(str(row[8])),
            told=float(str(row[9])) if row[9] is not None else None,
            endpoint=endpoint,
            p256dh=p256dh,
            auth=auth,
        )

    def of(self, who: Reader) -> list[Device]:
        """The devices of a person, the last added first."""
        with self._lock:
            if self._db is None:
                return []
            rows = self._db.execute(
                f"SELECT {_DEVICE} FROM devices WHERE kind = ? AND name = ? AND created = ? ORDER BY added DESC",  # noqa: S608
                (who.kind, who.name, who.created),
            ).fetchall()
        return [d for d in map(self._device, rows) if d is not None]

    def has(self, who: Reader) -> bool:
        with self._lock:
            return self._db is not None and (
                self._db.execute(
                    "SELECT 1 FROM devices WHERE kind = ? AND name = ? AND created = ? LIMIT 1",
                    (who.kind, who.name, who.created),
                ).fetchone()
                is not None
            )

    def standing(self) -> tuple[int, float | None]:
        """How many devices there are, and when one was last told something."""
        with self._lock:
            if self._db is None:
                return 0, None
            count, told = self._db.execute("SELECT count(*), max(told) FROM devices").fetchone()
        return count, told

    def everyone(self) -> list[Reader]:
        with self._lock:
            rows = self._db.execute("SELECT DISTINCT kind, name, created FROM devices").fetchall() if self._db else []
        return [Reader(*row) for row in rows]

    def keep(
        self, who: Reader, endpoint: str, p256dh: str, auth: str, *, title: str, lang: str, origin: str
    ) -> tuple[str, bool]:
        """Adds the device of a subscription, or renews it; its id, and whether it is new to this person. A browser is
        one person's at a time: the last to turn notifications on in it."""
        now, mark = time.time(), _mark(endpoint)
        ident = "nd_" + secrets.token_urlsafe(9)
        with self._write() as db:
            before = db.execute("SELECT id, kind, name, created, title, added FROM devices WHERE mark = ?", (mark,))
            row = before.fetchone()
            same = row is not None and (row[1], row[2], row[3]) == (who.kind, who.name, who.created)
            if same:
                ident, title = row[0], row[4]
            sealed = self._sealer.seal(json.dumps([endpoint, p256dh, auth]), f"push:device:{ident}")
            db.execute("DELETE FROM devices WHERE mark = ?", (mark,))
            db.execute(
                "INSERT INTO devices (id, mark, kind, name, created, title, lang, origin, added, seen, sealed) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    ident,
                    mark,
                    who.kind,
                    who.name,
                    who.created,
                    title[:MAX_NAME],
                    lang[:12],
                    origin[:300],
                    row[5] if same else now,
                    now,
                    sealed,
                ),
            )
            db.execute(
                "DELETE FROM devices WHERE id IN (SELECT id FROM devices WHERE kind = ? AND name = ? AND created = ? "
                "ORDER BY MAX(seen, COALESCE(told, 0)) DESC LIMIT -1 OFFSET ?)",
                (who.kind, who.name, who.created, MAX_DEVICES),
            )
        return ident, not same

    def owns(self, who: Reader, endpoint: str) -> bool:
        """Whether this subscription is one of theirs."""
        with self._lock:
            return self._db is not None and (
                self._db.execute(
                    "SELECT 1 FROM devices WHERE mark = ? AND kind = ? AND name = ? AND created = ?",
                    (_mark(endpoint), who.kind, who.name, who.created),
                ).fetchone()
                is not None
            )

    def rename(self, who: Reader, ident: str, title: str) -> bool:
        with self._write() as db:
            done = db.execute(
                "UPDATE devices SET title = ? WHERE id = ? AND kind = ? AND name = ? AND created = ?",
                (title[:MAX_NAME], ident, who.kind, who.name, who.created),
            )
        return done.rowcount > 0

    def drop(self, who: Reader, ident: str) -> bool:
        with self._write() as db:
            done = db.execute(
                "DELETE FROM devices WHERE id = ? AND kind = ? AND name = ? AND created = ?",
                (ident, who.kind, who.name, who.created),
            )
        return done.rowcount > 0

    def there(self, device: Device) -> bool:
        with self._lock:
            return self._db is not None and (
                self._db.execute("SELECT 1 FROM devices WHERE id = ?", (device.id,)).fetchone() is not None
            )

    def gone(self, device: Device) -> None:
        """The browser dropped the subscription."""
        with self._write() as db:
            db.execute("DELETE FROM devices WHERE id = ? AND mark = ?", (device.id, _mark(device.endpoint)))

    def told(self, device: Device) -> None:
        with self._write() as db:
            db.execute("UPDATE devices SET told = ? WHERE id = ?", (time.time(), device.id))

    def forget(self, who: Reader) -> None:
        with self._write() as db:
            db.execute(
                "DELETE FROM devices WHERE kind = ? AND name = ? AND created = ?", (who.kind, who.name, who.created)
            )

    def forget_name(self, kind: str, name: str) -> None:
        with self._write() as db:
            db.execute("DELETE FROM devices WHERE kind = ? AND name = ?", (kind, name))

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None


@dataclass(order=True, slots=True)
class _Job:
    due: float
    turn: int
    device: Device = field(compare=False)
    body: bytes = field(compare=False)
    topic: str = field(compare=False)
    urgent: bool = field(compare=False)
    tries: int = field(compare=False, default=0)


class Push:
    """The channel. One for the life of the bridge: what is on its way goes on through a settings reload."""

    key = "push"
    label = "On my devices"

    def __init__(
        self,
        store: DeviceStore,
        name: str,
        *,
        client: httpx.Client | None = None,
        services: tuple[str, ...] = SERVICES,
        steps: tuple[float, ...] = STEPS,
        counter: Callable[[str], Callable[..., str]] = lambda _lang: (
            lambda one, many, n: (one if n == 1 else many).format(count=n)
        ),
    ) -> None:
        # httpx logs the address of every request at INFO; the address of a subscription is a capability (see above)
        logging.getLogger("httpx").setLevel(logging.WARNING)
        self.store = store
        self.name = name  # the bridge's, the title of every notification
        self.services, self.steps = services, steps
        self.counter = counter  # the texts, in the language of each device (`i18n.counter`)
        self._client = client or httpx.Client(timeout=TIMEOUT, follow_redirects=False)
        self._jobs: list[_Job] = []
        self._turns = itertools.count()
        self._ready = threading.Condition()
        self._closing = False
        self._threads: list[threading.Thread] = []
        self.error: str | None = None

    @property
    def on(self) -> bool:
        return self.store.key() is not None

    def public_key(self) -> str | None:
        """The key a browser subscribes with (`applicationServerKey`), in base64url; None when push is off."""
        key = self.store.key()
        return b64e(_raw(key)) if key is not None else None

    def subscribe(
        self, who: Reader, endpoint: str, p256dh: str, auth: str, *, title: str, lang: str = "en", origin: str = ""
    ) -> tuple[str, bool] | None:
        """Keeps a device (or renews it): its id and whether it is new. None when it is not acceptable."""
        if not self.on or not subscription(endpoint, p256dh, auth, self.services):
            return None
        try:
            return self.store.keep(who, endpoint, p256dh, auth, title=title, lang=lang, origin=origin)
        except (sqlite3.Error, SealError) as error:
            log.warning("a device could not be kept: %s", type(error).__name__)
            return None

    # -- the channel ---------------------------------------------------------------------------------------------

    def ready(self, who: Reader) -> bool:
        return self.on and self.store.has(who)

    def send(self, who: Reader, subject: str, facts: Mapping[str, str], key: str) -> None:
        for device in self.store.of(who):
            said = words(who, subject, facts, self.counter(device.lang))
            self._put(
                _Job(
                    0.0,
                    next(self._turns),
                    device,
                    self._body(device, f"{said.body} {said.span}".rstrip(), said.page, subject),
                    f"lb-{subject}",
                    said.urgent,
                )
            )

    def _body(self, device: Device, text: str, page: str, tag: str) -> bytes:
        shown = {
            "title": self.name,
            "body": text,
            "navigate": device.origin + page,
            "lang": device.lang,
            "tag": f"lb-{tag}",
        }
        return json.dumps({"web_push": 8030, "notification": shown}, ensure_ascii=False).encode()

    def test(self, device: Device, text: str, page: str) -> str | None:
        """Sends a trial and waits for the answer of the push service: None when it took it, else why not (`gone`
        when the browser dropped the subscription, `busy`, or `failed`)."""
        code, _ = self._call(_Job(0.0, 0, device, self._body(device, text, page, "test"), "lb-test", True))
        if code in (404, 410):
            return "gone"
        if code is not None and code < 300:
            return None
        return "busy" if code is None or code == 429 or code >= 500 else "failed"

    # -- sending -------------------------------------------------------------------------------------------------

    def _put(self, job: _Job) -> None:
        with self._ready:
            if self._closing:
                return
            if len(self._jobs) >= MAX_WAITING:
                log.warning("too many notifications wait: one is left in the list only")
                return
            heapq.heappush(self._jobs, job)
            if len(self._threads) < WORKERS:
                worker = threading.Thread(target=self._work, name="lantern-bridge-push", daemon=True)
                self._threads.append(worker)
                worker.start()
            self._ready.notify()

    def _work(self) -> None:
        while True:
            with self._ready:
                while not self._jobs or self._jobs[0].due > time.monotonic():
                    if self._closing:
                        return
                    self._ready.wait(max(self._jobs[0].due - time.monotonic(), 0.01) if self._jobs else None)
                job = heapq.heappop(self._jobs)
            try:
                self._deliver(job)
            except Exception:
                log.exception("a notification could not be sent")

    def _deliver(self, job: _Job) -> None:
        if job.tries and not self.store.there(job.device):
            return  # taken away while it waited
        code, after = self._call(job)
        if (code is None or code == 429 or code >= 500) and job.tries < len(self.steps):
            wait = max(self.steps[job.tries], after or 0.0)
            if wait <= RETRY_MAX:
                job.tries, job.due = job.tries + 1, time.monotonic() + wait
                self._put(job)

    def _call(self, job: _Job) -> tuple[int | None, float | None]:
        """One call to a push service: its answer (None: there was none) and the seconds it asks to wait."""
        device, key = job.device, self.store.key()
        if key is None:
            return 503, None
        try:
            reply = self._client.post(
                device.endpoint,
                content=encrypt(job.body, b64d(device.p256dh), b64d(device.auth)),
                headers={
                    "Authorization": vapid_header(key, device.endpoint),
                    "Content-Encoding": "aes128gcm",
                    "Content-Type": "application/octet-stream",
                    "TTL": str(TTL_URGENT if job.urgent else TTL),
                    "Urgency": "high" if job.urgent else "normal",
                    "Topic": job.topic,  # a newer one takes the place of one the device did not get yet
                },
            )
        except (httpx.HTTPError, ValueError) as error:
            self.error = type(error).__name__
            log.warning("a push was not sent: %s", self.error)  # the address is a capability: it is not logged
            return None, None
        code = reply.status_code
        try:
            if code in (404, 410):  # the browser dropped the subscription
                self.store.gone(device)
                log.info("a device that no longer takes notifications was removed")
            elif code >= 300:
                self.error = str(code)
                log.warning("a push service refused a message: %s", code)
            else:
                self.error = None
                self.store.told(device)
        except sqlite3.Error as error:
            log.warning("the devices could not be updated: %s", type(error).__name__)
        return code, retry_after(reply.headers.get("Retry-After"), time.time())

    def close(self) -> None:
        """Sends what can leave now, and ends. What waits for a new try is still in the lists of the pages."""
        with self._ready:
            self._closing = True
            self._jobs = [j for j in self._jobs if j.due <= time.monotonic()]
            heapq.heapify(self._jobs)
            self._ready.notify_all()
        for thread in self._threads:
            thread.join(timeout=TIMEOUT + 2)
        self._client.close()
        self.store.close()
