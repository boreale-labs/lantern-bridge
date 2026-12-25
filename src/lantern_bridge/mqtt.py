# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The bridge on an MQTT broker: its state, retained, and a few orders it takes.

Topics, under `<prefix>/<uid>` (the prefix is `lantern-bridge` unless the settings say otherwise):

- `state`: a JSON document, `schema` 1, retained, published every 30 seconds. A reader skips the keys it does not
  know and treats a newer `schema` as absent.
- `event`: one JSON line per journal entry as it happens (`schema`, `ts`, `kind`, `subject`, `detail`; no path, no
  title). Not retained: a reader that was away does not get the past, it has `state`.
- `availability`: `online` while the bridge runs, `offline` (the last will, and what it publishes on a clean
  stop). Retained.
- `order/rescan`: any payload reads every source again now. Orders are not retained; one that arrives retained
  is ignored.

No path, no address, no device name is published: a source is its id and its kind.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import paho.mqtt.client as paho
from paho.mqtt.enums import CallbackAPIVersion

from lantern_bridge import __version__, health
from lantern_bridge.config import Mqtt, kind_of
from lantern_bridge.connections import MQTT
from lantern_bridge.history import Event

if TYPE_CHECKING:
    from lantern_bridge.runtime import Runtime

log = logging.getLogger("lantern_bridge.mqtt")

SCHEMA = 1
EVERY = 30.0
PATIENCE = 5.0  # seconds a trial waits for the broker
#: Why the broker does not take the bridge.
REFUSED, CUT = "The broker refuses the bridge.", "The broker does not answer."

ClientFactory = Callable[[str], Any]


def _client(client_id: str) -> Any:
    return paho.Client(CallbackAPIVersion.VERSION2, client_id=client_id)


def state(runtime: Runtime, now: float | None = None) -> dict[str, Any]:
    """The document published on `state`."""
    index, stats, traffic = runtime.index, runtime.stats, runtime.traffic
    counts = index.counts()
    apps, titles = runtime.projection.served()
    checks = health.run(runtime)
    updates = runtime.updates
    document = {
        "schema": SCHEMA,
        "ts": int(time.time() if now is None else now),
        "bridge": {"uid": runtime.config.uid, "name": runtime.config.name, "version": __version__},
        "status": health.overall(checks),
        "checks": [{"name": c.name, "status": c.status} for c in checks],
        "problems": sum(c.status != health.OK for c in checks),
        "library": {"titles": titles, "apps": apps},
        "files": {"hashed": counts["hashed"], "pending": counts["pending"], "pending_bytes": index.pending_bytes()},
        "traffic": {
            "requests": traffic.totals.requests,
            "sent_bytes": traffic.totals.sent,
            "errors": traffic.totals.errors,
            "refused": traffic.totals.refused,
            "transfers": len(traffic.active),
        },
        "sources": [
            {
                "id": s.id,
                "kind": kind_of(s),
                "up": bool(stats.sources.get(s.id) and stats.sources[s.id].reachable),
                "degraded": bool(stats.sources.get(s.id) and stats.sources[s.id].degraded),
                "latency": stats.sources[s.id].latency if s.id in stats.sources else None,
                "free": stats.sources[s.id].free if s.id in stats.sources else None,
            }
            for s in runtime.config.sources
        ],
        "uptime": int((time.time() if now is None else now) - stats.started),
        # The index file: `ok` while it reads sound, `rebuilt` when a damaged one was set aside at start.
        "index": {"ok": not runtime.index_problems, "rebuilt": runtime.index_aside is not None},
    }
    if (schedule := runtime.backups) is not None:  # only when scheduled backups are on
        last = schedule.last()
        document["backup"] = {
            "last": None if last is None else int(last),  # when the newest archive was written (epoch seconds)
            "ok": schedule.error is None,  # false while the last attempt has failed
            "count": schedule.count(),
        }
    if updates is not None and updates.checked is not None:  # only when the settings allow the check
        document["update"] = {"available": updates.available, "latest": updates.latest}
    return document


class Publisher:
    def __init__(self, runtime: Runtime, mqtt: Mqtt, factory: ClientFactory = _client) -> None:
        self.runtime = runtime
        self.base = f"{mqtt.prefix}/{runtime.config.uid}"
        self.state_topic, self.availability = f"{self.base}/state", f"{self.base}/availability"
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._client = factory(f"lantern-bridge-{runtime.config.uid[:8]}")
        if mqtt.user is not None and mqtt.password_env is not None:
            self._client.username_pw_set(mqtt.user, os.environ.get(mqtt.password_env, ""))
        if mqtt.tls:
            self._client.tls_set()
        self._client.will_set(self.availability, "offline", qos=1, retain=True)
        self._client.on_connect = self._on_connect
        self._client.on_message = self._on_message
        self._client.on_disconnect = self._on_disconnect
        self._client.on_connect_fail = self._on_disconnect  # nobody at that address
        self.connected: bool | None = None  # None: no answer from the broker yet
        self._mqtt = mqtt
        self.event_topic = f"{self.base}/event"
        runtime.history.listeners.append(self._on_event)

    def start(self) -> None:
        self._client.connect_async(self._mqtt.host, self._mqtt.port)
        self._client.loop_start()
        self._thread = threading.Thread(target=self._loop, name="lantern-bridge-mqtt", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        with contextlib.suppress(RuntimeError, ValueError):  # never connected
            self._client.publish(self.availability, "offline", qos=1, retain=True).wait_for_publish(timeout=2)
        self._client.disconnect()
        self._client.loop_stop()

    def publish(self) -> None:
        payload = json.dumps(state(self.runtime), separators=(",", ":"))
        self._client.publish(self.state_topic, payload, qos=1, retain=True)

    def _on_event(self, event: Event) -> None:
        document = {
            "schema": SCHEMA,
            "ts": int(event.ts),
            "kind": event.kind,
            "subject": event.subject,
            "detail": event.detail,
            "actor": event.actor,
        }
        self._client.publish(self.event_topic, json.dumps(document, separators=(",", ":")), qos=1, retain=False)

    def _loop(self) -> None:
        while not self._stop.wait(EVERY):
            try:
                self.publish()
                if self._up():
                    self._note(None)
            except Exception:
                log.exception("the state could not be published")

    def _on_connect(self, client: Any, _userdata: Any, _flags: Any, reason: Any, *_: Any) -> None:
        self.connected = not getattr(reason, "is_failure", False)
        if not self.connected:
            log.warning("the MQTT broker refused the connection: %s", reason)
            self._note(REFUSED)
            return
        self._note(None)
        log.info("connected to the MQTT broker at %s:%s", self._mqtt.host, self._mqtt.port)
        client.publish(self.availability, "online", qos=1, retain=True)
        client.subscribe(f"{self.base}/order/+", qos=1)
        self.publish()

    def _on_disconnect(self, *_: Any) -> None:
        self.connected = False
        self._note(CUT)

    def _note(self, error: str | None) -> None:
        if not self._stop.is_set():  # the bridge that leaves by itself is no news
            self.runtime.connections.note(MQTT, error)

    def _up(self) -> bool:
        return self.connected is True

    def test(self) -> str | None:
        """Publishes the state now and waits for the broker to say that it has it; why not, otherwise."""
        try:
            if not self._up():
                self._client.reconnect()  # the network's own error, at once
                until = time.monotonic() + PATIENCE
                while not self._up():
                    if time.monotonic() > until:
                        return self.runtime.connections.error(MQTT) or CUT
                    time.sleep(0.1)
            sent = self._client.publish(self.state_topic, json.dumps(state(self.runtime)), qos=1, retain=True)
            sent.wait_for_publish(timeout=PATIENCE)
            error = None if sent.is_published() else CUT
        except (OSError, ValueError, RuntimeError) as problem:
            log.info("the trial of the MQTT broker failed: %s", problem)
            error = CUT
        self._note(error)
        return error

    def _on_message(self, _client: Any, _userdata: Any, message: Any) -> None:
        if getattr(message, "retain", False):
            return
        order = str(message.topic).rsplit("/", 1)[-1]
        if order == "rescan":
            log.info("rescan ordered over MQTT")
            self.runtime.rescan()
