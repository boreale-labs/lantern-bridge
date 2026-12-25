# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Calls to other programs when something happens here.

Each destination has the events it chose and a secret of its own. What happens is told by the parts of the bridge
(`tell`, which only notes it and returns at once), gathered (`hook_events.py`), written down (`hook_store.py`), then
sent by one thread of its own. A receiver that is slow, dead or lying costs the bridge nothing but that thread:

- a call takes `TIMEOUT` seconds at most, everything included, and its answer is never read;
- `PARALLEL` calls at once, one per destination, and `STRUGGLING` at most for those whose last call failed, so that
  dead receivers never hold every place;
- a call that fails is made again after `STEPS`, about 18 hours in all; a destination that fails is left alone a little
  longer each time, up to `REST_MAX`, whatever waits for it;
- a destination is turned off when it answers 410, when it has taken nothing for `GIVE_UP` seconds, or when it keeps
  losing more calls than it takes (`hook_store.LOSING_DAYS`). The journal says so, hence whoever chose to be told.

The calls follow Standard Webhooks (https://www.standardwebhooks.com): `webhook-id`, `webhook-timestamp` and
`webhook-signature`, an HMAC-SHA256 of the two and of the body. The order is not promised; the id tells a double.

Where a call may go is decided on the address the name gives at that very moment, and the call goes to that address
(`addresses.py`). No redirect is followed, and no proxy of the environment is used: it would look the name up again.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import logging
import random
import socket
import sqlite3
import ssl
import threading
import time
from base64 import b64decode, b64encode
from collections.abc import Callable, Collection, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from lantern_bridge import __version__, addresses, health
from lantern_bridge.hook_events import FAMILIES, TEST, Gatherer, Group, Item, body, of_line
from lantern_bridge.hook_store import FILE, MAX_DESTINATIONS, OFF, Delivery, Destination, HookError, Store, check_url
from lantern_bridge.identify import identify

if TYPE_CHECKING:
    from lantern.server.file_index import SyncResult

    from lantern_bridge.compress import Job
    from lantern_bridge.history import Event
    from lantern_bridge.runtime import Runtime

log = logging.getLogger("lantern_bridge.webhooks")

TIMEOUT = 10.0
#: Seconds to open the connection to one address: a name may give several, and the first may be dead.
CONNECT = 4.0
PARALLEL = 4
STRUGGLING = 2
STEPS = (5.0, 300.0, 1800.0, 7200.0, 18000.0, 36000.0)
REST_MAX = 300.0
RETRY_AFTER_MAX = 36000.0
GIVE_UP = 5 * 86400.0
#: Failures in a row that are enough to judge a destination by, before the last try of any call: a dead one for which
#: much waits is tried so seldom that no call may ever have its last. Below, a first try that fails after days without
#: an event would be taken for days of failures.
ENOUGH = 50
#: Seconds the calls under way have to end when the bridge stops; one that is cut is made again at the next start.
GRACE = 2.0
PRUNE = 3600.0

Resolve = Callable[[str, int], Sequence[str]]


def lookup(host: str, port: int) -> list[str]:
    return [str(info[4][0]) for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]


def sign(secret: str, ident: str, timestamp: int, content: bytes) -> str:
    key = b64decode(secret.removeprefix("whsec_"))
    return (
        "v1," + b64encode(hmac.new(key, f"{ident}.{timestamp}.".encode() + content, hashlib.sha256).digest()).decode()
    )


def retry_after(value: str | None, now: float) -> float | None:
    """The seconds a receiver asks for (a number, or a date); None when it asks for nothing one can read."""
    if not value:
        return None
    try:
        if value.strip().isascii() and value.strip().isdigit():
            seconds = float(value.strip()[:9])
        else:
            seconds = parsedate_to_datetime(value).timestamp() - now
    except (ValueError, OverflowError, OSError):
        return None
    return min(max(seconds, 0.0), RETRY_AFTER_MAX)


def _parts(url: str) -> tuple[httpx.URL, str, int]:
    parsed = httpx.URL(url)
    return parsed, parsed.raw_host.decode("ascii"), parsed.port or (443 if parsed.scheme == "https" else 80)


@dataclass(frozen=True, slots=True)
class _Answer:
    code: int | None
    why: str | None  # None: it took the call
    after: float | None = None  # what it asked for in Retry-After


class _Refused(Exception):
    """The call is not made; `why` is one of the reasons of `addresses.py`, or `dns`."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


class Webhooks:
    """The engine. One for the life of the bridge: a settings reload gives it another runtime (`attach`), and what is
    under way goes on."""

    def __init__(
        self,
        state_dir: Path,
        *,
        port: int | None = None,
        gather: float | None = None,
        timeout: float = TIMEOUT,
        steps: Sequence[float] = STEPS,
        resolve: Resolve = lookup,
        tls: ssl.SSLContext | None = None,
    ) -> None:
        # httpx says the address of every request at INFO, and that of a webhook is often a secret
        for name in ("httpx", "httpcore"):
            logging.getLogger(name).setLevel(logging.WARNING)
        self.store = Store(state_dir / FILE)
        self.port = port  # the one the bridge itself listens on
        self.timeout, self.steps = timeout, tuple(steps)
        self.keep_all = False  # True: every event is written down, chosen by a destination or not (`keep`)
        self.heard: list[Callable[[], None]] = []  # told, from the thread, that events were written down
        self._resolve, self._tls = resolve, tls
        self._gathered = Gatherer() if gather is None else Gatherer(gather)
        self._runtime: Runtime | None = None
        self._health: str | None = None
        self._jitter = random.SystemRandom()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tick: asyncio.Event | None = None
        self._stop = threading.Event()
        self._running: dict[str, tuple[asyncio.Task[None], bool]] = {}  # destination -> its call, whether it struggles
        self._served: dict[str, float] = {}  # destination -> when it last had its turn
        self._names: dict[str, asyncio.Future[Sequence[str]]] = {}  # names being looked up
        self._pool: ThreadPoolExecutor | None = None
        self._pruned = 0.0

    # -- what happens in the bridge --------------------------------------------------------------------------------

    def wanted(self, kind: str) -> bool:
        """Whether anybody chose this type. What nobody chose is not written down: it often names a person."""
        return self.store.usable and (
            self.keep_all or any(d.enabled and kind in d.types for d in self.store.destinations())
        )

    def tell(self, kind: str, *items: Item, count: int | None = None) -> None:
        """Something happened. Never waits and never raises: it is called from requests and from the scan. `count`:
        how many things, when `items` are only some of them."""
        try:
            if self.wanted(kind) and self._gathered.add(kind, items, len(items) if count is None else count):
                self._wake()
        except Exception:
            log.exception("an event could not be noted")

    def attach(self, runtime: Runtime) -> None:
        """Hears of what this runtime does, from now on."""
        self._runtime = runtime
        runtime.webhooks = self
        runtime.history.listeners.append(self._on_line)
        runtime.tidy.append(lambda: self._check_health(runtime))

    def keep(self, everything: bool) -> None:
        """Whether every event is written down: while the API is on, for those who follow them in a stream."""
        self.keep_all = everything
        try:
            self.store.run(everything)
        except (sqlite3.Error, HookError) as error:  # the streams answer that they are not available
            log.error("the events cannot be followed: %s", type(error).__name__)

    def _on_line(self, line: Event) -> None:
        found = of_line(line)
        if found is not None:
            self.tell(found[0], found[1])

    def _check_health(self, runtime: Runtime) -> None:
        """At each pass of the bridge: tells when it is better or worse than at the last one."""
        states = [runtime.stats.sources.get(s.id) for s in runtime.config.sources]
        if any(s is None or (s.reachable is None and not s.degraded) for s in states):
            return  # a source is not read yet: nothing can be said
        status = health.overall(health.run(runtime))
        before, self._health = self._health, status
        if before is not None and before != status:
            self.tell("bridge.health_changed", {"status": status, "before": before})

    def scanned(self, runtime: Runtime, source: str, result: SyncResult) -> None:
        """What a scan found: how many files, and which versions of which games as far as their names say. Never of a
        friend's bridge: what it shares is not told outside."""
        if source in runtime.friends:
            return
        for kind, count, paths in (
            ("library.added", result.added, result.added_paths),
            ("library.updated", result.changed, result.changed_paths),
            ("library.removed", result.removed, result.removed_paths),
        ):
            if not count or not self.wanted(kind):
                continue
            items: list[Item] = []
            for found in filter(None, map(identify, paths)):
                items.append(
                    {
                        "source": source,
                        "title_id": found.title_id,
                        "app_id": found.app_id,
                        "type": found.type,
                        "version_code": found.version_code,
                        "name": runtime.game_name(found.title_id),  # never the file's: it is a part of its path
                    }
                )
            self.tell(kind, *items, count=count)

    def converted(self, job: Job) -> None:
        """A conversion ended."""
        if job.state in ("done", "failed"):
            self.tell(
                "task.finished" if job.state == "done" else "task.failed",
                {"task": "convert", "source": job.source, "title_id": job.title_id, "to": job.target},
            )

    def forget(self, account: str) -> None:
        """An account is deleted: what is kept or still to be sent no longer names it."""
        self._gathered.forget(account)
        if not self.store.usable:
            return
        try:
            self.store.forget(account)
        except (sqlite3.Error, HookError) as error:
            log.error("the events of a deleted account are still kept: %s", type(error).__name__)

    # -- for the pages ---------------------------------------------------------------------------------------------

    def look(self, url: str, agreed: Collection[str] = ()) -> addresses.Verdict:
        """Where an address leads now, for a person to agree to it before it is kept (`Verdict.local`). Looks the name
        up, so not from the server's own loop. HookError `dns` when it leads nowhere."""
        parsed, host, port = _parts(check_url(url))
        try:
            found = self._resolve(host, port)
        except (OSError, UnicodeError):
            raise HookError("dns") from None
        return self._judge(parsed, host, port, found, agreed)

    def test(self, ident: str) -> str:
        """Sends a trial to one destination, whatever it chose; returns the id of the event."""
        found = self.store.destination(ident)
        if found is None or not found.enabled:
            raise HookError("unknown_destination" if found is None else "turned_off")
        group = Group(TEST, time.time(), 0.0, count=1)
        event = self.store.record(TEST, group.at, body(group, self._bridge()), only=ident)
        self.changed()
        return event

    def resume(self, ident: str) -> bool:
        """Turns a destination on again: it hears of what happens from now on. One the bridge had turned off is sent a
        trial at once, to know whether it works; True then."""
        before = self.store.destination(ident)
        self.store.turn(ident, True)
        if before is not None and before.off_because is not None:
            self.test(ident)
            return True
        self.changed()
        return False

    def changed(self) -> None:
        """A destination was added or changed, or a delivery is to be made again: looks at once."""
        self._wake()
        self._shown()

    def _shown(self) -> None:
        """The pages that show the destinations are drawn again."""
        if self._runtime is not None:
            self._runtime.pulse.bump()

    def take_over(self, url: str) -> bool:
        """The single address the settings held before there were destinations, made into one that hears of the library.
        False when it has to be tried again later. An address of the house is not agreed to: the page asks."""
        try:
            if all(d.url != check_url(url) for d in self.store.destinations()):
                self.store.add("Webhook", url, FAMILIES["library"])
        except HookError as error:
            if error.code in ("off", "too_many"):
                log.warning("the webhook of the settings waits to be moved: %s", error.code)
                return False
            log.warning("the webhook of the settings is dropped: %s", error.code)
        except sqlite3.Error as error:
            log.warning("the webhook of the settings waits to be moved: %s", type(error).__name__)
            return False
        return True

    def in_trouble(self) -> list[Destination]:
        """The destinations the bridge turned off by itself: somebody is to look at them."""
        return [d for d in self.store.destinations() if d.off_because is not None]

    # -- the thread ------------------------------------------------------------------------------------------------

    def start(self) -> None:
        """Starts once; the reloads that follow change nothing."""
        if self._thread is not None or self._stop.is_set() or not self.store.usable:
            return
        self._thread = threading.Thread(target=self._run, name="lantern-bridge-webhooks", daemon=True)
        self._thread.start()
        self.tell("bridge.started", {"version": __version__})

    def close(self) -> None:
        """Writes down what was gathered (it leaves at the next start), and ends."""
        self._stop.set()
        self._wake()
        if self._thread is not None:
            self._thread.join(timeout=GRACE + 5)
            self._thread = None
        self._write_down(everything=True)
        self.store.close()

    def _wake(self) -> None:
        loop, tick = self._loop, self._tick
        if loop is not None and tick is not None:
            with contextlib.suppress(RuntimeError):  # it has just ended
                loop.call_soon_threadsafe(tick.set)

    def _run(self) -> None:
        self._pool = ThreadPoolExecutor(max_workers=MAX_DESTINATIONS, thread_name_prefix="webhook-dns")
        try:
            asyncio.run(self._main())
        except Exception:
            log.exception("the webhooks stopped")
        finally:
            self._loop = None
            self._pool.shutdown(wait=False, cancel_futures=True)

    async def _main(self) -> None:
        self._tick = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        tls: ssl.SSLContext = self._tls if self._tls is not None else await asyncio.to_thread(httpx.create_ssl_context)
        async with httpx.AsyncClient(
            verify=tls,
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(self.timeout, connect=min(CONNECT, self.timeout)),
            # A connection is never kept: it is known by its address alone, and would serve another name of the same
            # machine without its certificate being looked at.
            limits=httpx.Limits(max_keepalive_connections=0),
            headers={"User-Agent": f"lantern-bridge/{__version__}"},
        ) as client:
            while not self._stop.is_set():
                self._tick.clear()
                try:
                    wait = self._turn(client)
                except sqlite3.Error as error:  # a full disk: nothing is lost that is not in memory, try later
                    log.error("the webhooks cannot be read or written: %s", type(error).__name__)
                    wait = 30.0
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._tick.wait(), wait)
            tasks = [task for task, _ in self._running.values()]
            if tasks:
                await asyncio.wait(tasks, timeout=GRACE)
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    def _bridge(self) -> dict[str, str]:
        config = self._runtime.config if self._runtime is not None else None
        uid, name = (config.uid, config.name) if config is not None else ("", "")
        return {"uid": uid, "name": name, "version": __version__}

    def _write_down(self, *, everything: bool = False) -> None:
        for group in self._gathered.take(everything=everything):
            try:
                self.store.record(group.kind, group.at, body(group, self._bridge()))
            except (sqlite3.Error, HookError) as error:
                log.error("an event could not be written down: %s", type(error).__name__)
                self._gathered.give_back(group)
                continue
            for told in list(self.heard):
                told()

    def _turn(self, client: httpx.AsyncClient) -> float:
        """Writes down what is gathered, starts the calls that are due, and says how long to wait."""
        self._write_down()
        now = time.time()
        if time.monotonic() - self._pruned > PRUNE or not self._pruned:
            self._pruned = time.monotonic()
            gone = self.store.prune(now)
            log.debug("%d old events erased", gone)
        waits = [3600.0]
        if (gathered := self._gathered.wait()) is not None:
            waits.append(gathered)
        idle = [d for d in self.store.destinations() if d.enabled and d.id not in self._running]
        for one in sorted(idle, key=lambda d: self._served.get(d.id, 0.0)):
            due = self.store.next_time(one.id)
            if due is None:
                continue
            due = max(due, one.resume_at)
            if due > now:
                waits.append(due - now)
                continue
            struggles = one.failures > 0
            if len(self._running) >= PARALLEL or (
                struggles and sum(s for _, s in self._running.values()) >= STRUGGLING
            ):
                continue  # the end of a call makes another turn
            found = self.store.next_for(one.id, now)
            if found is None:
                continue
            self._served[one.id] = time.monotonic()
            task = asyncio.get_running_loop().create_task(self._deliver(client, one, *found))
            self._running[one.id] = (task, struggles)
        return max(0.01, min(waits))

    # -- a call ----------------------------------------------------------------------------------------------------

    async def _deliver(self, client: httpx.AsyncClient, one: Destination, delivery: Delivery, text: str) -> None:
        began = time.monotonic()
        try:
            try:
                async with asyncio.timeout(self.timeout):
                    answer = await self._call(client, one, delivery, text.encode())
            except TimeoutError:
                answer = _Answer(None, "timeout")
            except _Refused as error:
                answer = _Answer(None, error.why)
            except Exception as error:  # noqa: BLE001  (a receiver can do anything: it is a failure like another)
                log.warning("webhook %s: the call failed: %s", one.id, type(error).__name__)
                answer = _Answer(None, "failed")
            off = self._settle(one, delivery, answer, int((time.monotonic() - began) * 1000))
            if off is not None:  # those who hear of it may take their time
                await asyncio.to_thread(self._say_off, one, off)
        except sqlite3.Error as error:  # not written down: it is made again, and the id tells the double
            log.error("webhook %s: the outcome could not be written down: %s", one.id, type(error).__name__)
            await asyncio.sleep(30.0)
        finally:
            self._running.pop(one.id, None)
            if self._tick is not None:
                self._tick.set()
            self._shown()

    def _say_off(self, one: Destination, off: str) -> None:
        if self._runtime is not None:
            self._runtime.history.event("webhook_off", one.name, OFF[off])

    def _settle(self, one: Destination, delivery: Delivery, answer: _Answer, ms: int) -> str | None:
        """Writes down what became of a call; returns why its destination is turned off now, if it is."""
        now = time.time()
        if answer.why is None and answer.code is not None:
            self.store.taken(delivery, answer.code, ms, now)
            log.debug("webhook %s: %s taken (%d, %d ms)", one.id, delivery.type, answer.code, ms)
            return None
        gone = answer.code == 410
        last = gone or delivery.attempts >= len(self.steps)
        again = None if last else now + max(self._stretch(self.steps[delivery.attempts]), answer.after or 0.0)
        first = self.steps[0] if self.steps else STEPS[0]
        rest = max(self._stretch(min(first * 2 ** min(one.failures, 10), REST_MAX)), answer.after or 0.0)
        off = "gone" if gone else None
        judged = last or one.failures + 1 >= ENOUGH
        if judged and one.failing_since is not None and now - one.failing_since >= GIVE_UP:
            off = off or "failing"
        off = self.store.refused(
            delivery,
            one.url,
            why=answer.why or "status",
            code=answer.code,
            ms=ms,
            now=now,
            again=again,
            resume=now + rest,
            off=off,
        )
        log.info(
            "webhook %s: %s not taken (%s), try %d of %d",
            one.id,
            delivery.type,
            answer.code or answer.why,
            delivery.attempts + 1,
            len(self.steps) + 1,
        )
        if off is not None:
            log.warning("webhook %s is turned off: %s", one.id, OFF[off])
        return off

    def _stretch(self, seconds: float) -> float:
        """A fifth more or less, so that what failed together does not come back together."""
        return seconds * self._jitter.uniform(0.8, 1.2)

    async def _find(self, host: str, port: int) -> Sequence[str]:
        """The addresses of a name. A lookup that hangs is waited for by all who ask for that name, so there are never
        more of them than destinations."""
        key = f"{host}:{port}"
        found = self._names.get(key)
        if found is None:
            loop = asyncio.get_running_loop()
            found = loop.run_in_executor(self._pool, self._resolve, host, port)
            self._names[key] = found

            def ended(future: asyncio.Future[Sequence[str]]) -> None:
                self._names.pop(key, None)
                if not future.cancelled():
                    future.exception()  # read, or asyncio complains when nobody waits any more

            found.add_done_callback(ended)
        try:
            return await asyncio.shield(found)
        except (OSError, UnicodeError):
            raise _Refused("dns") from None

    def _judge(
        self, url: httpx.URL, host: str, port: int, found: Iterable[str], agreed: Collection[str]
    ) -> addresses.Verdict:
        config = self._runtime.config if self._runtime is not None else None
        names = {n.strip().lower().rstrip(".") for n in config.admin_hosts} if config is not None else set()
        if host.lower().rstrip(".") in names and port in (80, 443, self.port):  # through its own proxy
            return addresses.Verdict((), addresses.ITSELF, ())
        return addresses.judge(found, port, https=url.scheme == "https", agreed=agreed, own_port=self.port)

    async def _call(self, client: httpx.AsyncClient, one: Destination, delivery: Delivery, content: bytes) -> _Answer:
        url, host, port = _parts(one.url)
        verdict = self._judge(url, host, port, await self._find(host, port), one.agreed)
        if verdict.why is not None:
            raise _Refused(verdict.why)
        now = int(time.time())
        headers = {
            "Host": url.netloc.decode("ascii"),
            "Content-Type": "application/json",
            "webhook-id": delivery.event,
            "webhook-timestamp": str(now),
            "webhook-signature": " ".join(sign(s, delivery.event, now, content) for s in one.secrets(now)),
        }
        why = "connect"
        for address in verdict.usable:
            request = client.build_request(
                "POST",
                url.copy_with(host=address),  # the address that was judged, never the name again
                content=content,
                headers=headers,
                extensions={"sni_hostname": host},  # whose certificate is asked for, and checked
            )
            try:
                reply = await client.send(request, stream=True)
            except (httpx.ConnectError, httpx.ConnectTimeout) as error:
                why = _no_link(error)
                continue  # nothing was sent: the next address of the name
            except httpx.TimeoutException:
                return _Answer(None, "timeout")
            except httpx.HTTPError:
                return _Answer(None, "protocol")
            await reply.aclose()  # what it says is nobody's business here
            code = reply.status_code
            if 200 <= code < 300:
                return _Answer(code, None)
            after = retry_after(reply.headers.get("retry-after"), time.time()) if code in (429, 503) else None
            return _Answer(code, "redirect" if 300 <= code < 400 else "status", after)
        return _Answer(None, why)


#: What OpenSSL finds wrong with a certificate (X509_V_ERR_...), for what a person can act on.
_CERTIFICATES = {10: "tls_expired", 62: "tls_name", 18: "tls_unknown", 19: "tls_unknown", 20: "tls_unknown"}


def _no_link(error: BaseException | None) -> str:
    """Why there is no connection: `refused`, a word for its certificate, or `connect` when nothing more is known."""
    while error is not None:
        if isinstance(error, ssl.SSLCertVerificationError):
            return _CERTIFICATES.get(error.verify_code, "tls")
        if isinstance(error, ssl.SSLError):
            return "tls"
        if isinstance(error, ConnectionRefusedError):
            return "refused"
        error = error.__cause__ or error.__context__
    return "connect"
