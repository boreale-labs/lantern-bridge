# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A bridge started here in the place of one that died, from the last copy it left (`deposits`).

It takes a person, with the recovery key: two bridges cannot tell "the other is dead" from "I do not see it any more",
so nothing takes over by itself, and one that still answers is not replaced unless somebody insists. The copy is
restored in ``stand-ins/<device>/state`` with a number above the last one heard, and the bridge runs from there, in a
process of its own on a port of its own: it has its own identity, accounts and pages, and shares nothing with this one
but the machine. The key is not kept.

It stops with this bridge and starts again with it. It is told by the end of its standard input, which works everywhere
and holds when this bridge dies without a word. When a higher number is heard, the first bridge is back: the process
stops for good, and its folder stays until somebody erases it.

``stand-ins/list.json`` (0600, `schema` 1) says which there are. None of it is in a copy of this bridge.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from math import inf
from pathlib import Path
from typing import Any

import httpx

from lantern_bridge import age, complete, nearby, sealing, standby, twins
from lantern_bridge.backup import BackupError
from lantern_bridge.config import Config, ConfigError, LanternSource, load
from lantern_bridge.deposits import ACCESS, Deposit, Deposits
from lantern_bridge.history import History

log = logging.getLogger("lantern_bridge.standin")

FOLDER, FILE = "stand-ins", "list.json"
SCHEMA = 1
#: The first port proposed.
PORT = 8090
#: Seconds before one that stopped by itself is started again, at first and at most.
AGAIN = (5.0, 300.0)
#: Seconds given to a process to end by itself.
ENDING = 6.0

#: Why the place of a bridge is not taken, in words the pages translate.
WRONG_KEY = "This key does not open the copies of this bridge."
NOTHING = "This bridge left no copy here yet."
STILL_THERE = "This bridge still answers: stop it first, or say that you take its place all the same."
NO_PORT = "This port is taken, or not one a program may use: choose another."
ALREADY = "This machine already stands in for this bridge."


class Refused(Exception):
    """The place is not taken; the text says why."""


@dataclass(eq=False, slots=True)
class StandIn:
    """A bridge that runs here for another one. Its state: `on`, `stopped` (by somebody) or `back` (it is done)."""

    device: str
    name: str = ""
    uid: str = ""
    port: int = PORT
    number: int = 0
    state: str = "on"
    since: float = 0.0
    made: float = 0.0  # when the copy it started from was
    missing: list[str] = field(default_factory=list)  # the secrets its settings name and this machine does not have
    extra: dict[str, Any] = field(default_factory=dict)
    # of now
    process: subprocess.Popen[bytes] | None = None
    ready: bool = False
    failures: int = 0
    due: float = -inf

    def row(self) -> dict[str, Any]:
        return {**self.extra, **{k: getattr(self, k) for k in _KEPT}}


_KEPT = ("device", "name", "uid", "port", "number", "state", "since", "made", "missing")


def loopback(host: str | None) -> str:
    """Where a program of this machine reaches a server that listens on `host`."""
    if host in (None, "", "0.0.0.0", "::"):  # noqa: S104
        return "127.0.0.1"
    return f"[{host}]" if ":" in str(host) else str(host)


def free(host: str | None, port: int) -> bool:
    family = socket.AF_INET6 if host and ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as probe:
        if os.name != "nt":  # a server that just left does not count; on Windows this would let two have one port
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host or "127.0.0.1", port))
        except (OSError, OverflowError):
            return False
    return True


def secrets_named(config: Config) -> list[str]:
    """The variables of the environment these settings read a secret from."""

    def walk(value: Any) -> list[str]:
        if isinstance(value, dict):
            named = [str(v) for k, v in value.items() if str(k).endswith("_env") and isinstance(v, str)]
            return named + [name for v in value.values() for name in walk(v)]
        return [name for v in value for name in walk(v)] if isinstance(value, list) else []

    import tomllib

    return sorted(set(walk(tomllib.loads(config.to_toml()))))


class StandIns:
    """Shared by the settings' reloads: one for the process."""

    def __init__(
        self,
        state_dir: Path,
        deposits: Deposits,
        *,
        host: str | None = None,
        port: int | None = None,
        json_logs: bool = False,
    ) -> None:
        #: Set by the application while the standby is off: none runs, and each is as it was once it is on again.
        self.off = False
        self.folder, self.path = state_dir / FOLDER, state_dir / FOLDER / FILE
        self.deposits, self.host, self.port, self.json_logs = deposits, host, port, json_logs
        #: The settings of this bridge; the application gives them.
        self.config: Config | None = None
        self.locked: str | None = None
        self._lock = threading.RLock()
        self._document: dict[str, Any] = {}
        self._found: dict[str, StandIn] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._load()

    # -- the file ------------------------------------------------------------------------------------------------

    def _load(self) -> None:
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as error:
            self.locked = f"it cannot be read ({type(error).__name__})"
        else:
            schema = document.get("schema") if isinstance(document, dict) else None
            if not isinstance(schema, int) or isinstance(schema, bool) or not 1 <= schema <= SCHEMA:
                self.locked = f"it has schema {schema!r}, this version reads up to {SCHEMA}"
        if self.locked is not None:
            log.error("%s is left as it is: %s; no bridge is started in the place of another", self.path, self.locked)
            return
        rows = document.get("stand_ins")
        self._document = {k: v for k, v in document.items() if k not in ("schema", "stand_ins")}
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict) or not isinstance(row.get("device"), str):
                continue
            with contextlib.suppress(TypeError):
                known = {k: row[k] for k in _KEPT if k in row}
                one = StandIn(**known, extra={k: v for k, v in row.items() if k not in _KEPT})
                self._found[one.device] = one

    def _save(self) -> None:
        """`_lock` is held. Raises `OSError`."""
        if self.locked is not None:
            raise OSError(f"{self.path} is left as it is: {self.locked}")
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_name(f".{FILE}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        rows = [one.row() for one in self._found.values()]
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({**self._document, "schema": SCHEMA, "stand_ins": rows}, handle, indent=2, ensure_ascii=False)
        os.replace(tmp, self.path)

    # -- which there are -----------------------------------------------------------------------------------------

    def get(self, device: str) -> StandIn | None:
        with self._lock:
            return self._found.get(device)

    def all(self) -> list[StandIn]:
        with self._lock:
            return sorted(self._found.values(), key=lambda one: (one.since, one.name))

    def state_of(self, one: StandIn) -> Path:
        return self.folder / one.device / "state"

    def proposed(self) -> int:
        taken = {one.port for one in self.all()} | {self.port}
        return next((p for p in range(PORT, PORT + 40) if p not in taken and free(self.host, p)), PORT)

    # -- taking the place ----------------------------------------------------------------------------------------

    def take(self, device: str, typed: str, port: int, *, insist: bool = False) -> StandIn:
        """Starts the bridge of a device again from its last copy. Raises `Refused`, `BackupError` or `OSError`."""
        deposit = self.deposits.get(device)
        left = self.deposits.left(deposit) if deposit is not None else []
        copy = next((c for c in left if c.kind != ACCESS), None)
        if deposit is None or copy is None:
            raise Refused(NOTHING)
        with self._lock:
            known = self._found.get(device)
            if known is not None and known.state != "back":
                raise Refused(ALREADY)
        if not 1 <= port <= 65535 or port == self.port or not free(self.host, port):
            raise Refused(NO_PORT)
        try:
            private = age.private_in(typed)
            described, settings = complete.settings_in(copy.path, private)
        except (age.AgeError, complete.OtherKey) as error:
            raise Refused(WRONG_KEY) from error
        if described.uid != deposit.uid:
            raise BackupError("this copy is the one of another bridge")
        if not insist and (not deposit.quiet or twins.look(settings) is not None):
            raise Refused(STILL_THERE)
        home = self.folder / device
        state = home / "state"
        before = home.with_name(f"{device}.before")
        shutil.rmtree(before, ignore_errors=True)
        if home.exists():
            os.replace(home, before)
        state.mkdir(parents=True, mode=0o700)
        access = next((c.path for c in left if c.kind == ACCESS), None)
        number = max(deposit.number, described.restored) + 1
        try:
            complete.restore(
                copy.path, state, state / "config.toml", private, number=number, access=access, own_key=True
            )
            holder = standby.write_self(state)
            history = History(state / "activity.sqlite3")
            history.event("stands_in", detail=self.config.name if self.config is not None else "")
            history.close()
            missing = [name for name in secrets_named(load(state / "config.toml")) if not os.environ.get(name)]
            self.deposits.claim(device, number, holder)
        except BaseException:
            shutil.rmtree(home, ignore_errors=True)
            raise
        now = time.time()
        one = StandIn(device, deposit.name, deposit.uid, port, number, "on", now, described.created, missing)
        with self._lock:
            self._found[device] = one
            self._save()
        log.info("this machine stands in for %s, on port %d", one.name, port)
        self.look()
        return one

    def raised(self, deposit: Deposit) -> None:
        """A higher number was heard: the bridge is back elsewhere."""
        one = self.get(deposit.device)
        if one is not None and one.state != "back" and deposit.number > one.number:
            log.info("%s is back: its stand-in stops", one.name)
            self.set(one.device, "back")

    def set(self, device: str, state: str) -> StandIn | None:
        """Starts it (`on`), stops it (`stopped`), or ends it (`back`). Raises `OSError`."""
        with self._lock:
            one = self._found.get(device)
            if one is None or one.state == "back":
                return None
            before, one.state = one.state, state
            try:
                self._save()
            except OSError:
                one.state = before
                raise
            one.failures, one.due = 0, -inf
        threading.Thread(target=self.look, name="lantern-bridge-stand-in", daemon=True).start()
        return one

    def remove(self, device: str) -> StandIn | None:
        """Erases one that is over, or that somebody stopped, with all it holds. Raises `OSError`."""
        with self._lock:
            one = self._found.get(device)
            if one is None or one.state == "on":
                return None
            self._end(one)
            del self._found[device]
            self._save()
        for left in (self.folder / device, self.folder / f"{device}.before"):
            shutil.rmtree(left, ignore_errors=True)
        return one

    # -- their processes -----------------------------------------------------------------------------------------

    def _host_of(self, one: StandIn) -> nearby.Host:
        """What the stand-in is told of this bridge: the addresses its settings read it at."""
        config = self.config
        state = self.state_of(one)
        origins: list[str] = []
        try:
            rows = json.loads((state / "links.json").read_text(encoding="utf-8")).get("links") or {}
            mine = {sid for sid, row in rows.items() if config is not None and row.get("uid") == config.uid}
            sources = load(state / "config.toml").sources
            origins = [nearby.origin(s.url) for s in sources if isinstance(s, LanternSource) and s.id in mine]
        except (OSError, ValueError, AttributeError, ConfigError) as error:
            log.warning("the stand-in of %s reaches this bridge as from outside: %s", one.name, type(error).__name__)
        door = f"http://{loopback(self.host)}:{self.port}" if self.port else ""
        proxies = tuple(config.trusted_proxies) if config is not None else ()
        return nearby.Host(config.name if config is not None else "", door, nearby.WORD, tuple(origins), proxies)

    def _begin(self, one: StandIn) -> None:
        state = self.state_of(one)
        away = (sealing.VARIABLE, "LANTERN_BRIDGE_CONFIG", nearby.VARIABLE)
        environment = {k: v for k, v in os.environ.items() if k not in away}
        environment[nearby.VARIABLE] = self._host_of(one).dump()
        command = [sys.executable, "-m", "lantern_bridge", "serve", "--config", str(state / "config.toml")]
        command += ["--host", self.host or "127.0.0.1", "--port", str(one.port)]
        command += ["--json-logs"] if self.json_logs else []
        one.process, one.ready = (
            subprocess.Popen(command, stdin=subprocess.PIPE, env=environment, cwd=state),  # noqa: S603
            False,
        )

    @staticmethod
    def _end(one: StandIn, wait: float = ENDING) -> None:
        process, one.process, one.ready = one.process, None, False
        if process is None:
            return
        if process.stdin is not None:
            with contextlib.suppress(OSError):
                process.stdin.close()
        try:
            process.wait(wait)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(5)

    def look(self) -> None:
        """Starts those that should run, stops the others, and sees which ones answer."""
        over = []
        with self._lock:
            for one in self._found.values():
                if one.process is not None and (code := one.process.poll()) is not None:
                    log.error("the bridge that stands in for %s stopped (%s)", one.name, code)
                    one.process, one.ready, one.failures = None, False, one.failures + 1
                    one.due = time.monotonic() + min(AGAIN[0] * 2 ** (one.failures - 1), AGAIN[1])
                if self.off or one.state != "on":
                    over.append(one)
                elif one.process is None and time.monotonic() >= one.due and not self._stop.is_set():
                    try:
                        self._begin(one)
                    except OSError as error:
                        log.error("the bridge that stands in for %s cannot start: %s", one.name, error)
                        one.failures, one.due = one.failures + 1, time.monotonic() + AGAIN[1]
            running = [one for one in self._found.values() if one.process is not None and one.state == "on"]
        for one in over:  # what waits for them to end holds nobody else
            self._end(one)
        for one in running:
            one.ready = self._answers(one)
            one.failures = 0 if one.ready else one.failures

    def _answers(self, one: StandIn) -> bool:
        try:
            said = httpx.get(
                f"http://{loopback(self.host)}:{one.port}{twins.PATH}", timeout=3.0, trust_env=False
            ).json()
        except (httpx.HTTPError, ValueError):
            return False
        return isinstance(said, dict) and said.get("uid") == one.uid

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="lantern-bridge-stand-ins", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.look()
            except Exception:
                log.exception("the bridges that stand in for others could not be looked after")
            self._stop.wait(3.0)

    def close(self) -> None:
        self._stop.set()
        with self._lock:
            running = [one for one in self._found.values() if one.process is not None]
            for one in running:  # all of them hear it at once
                if one.process is not None and one.process.stdin is not None:
                    with contextlib.suppress(OSError):
                        one.process.stdin.close()
            for one in running:
                self._end(one)
        if self._thread is not None:
            self._thread.join(timeout=5)
