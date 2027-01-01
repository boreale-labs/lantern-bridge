# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
from __future__ import annotations

import contextlib
import os
import sqlite3
import zlib
from collections.abc import Iterator
from typing import Any

import jinja2
import pytest
from argon2 import PasswordHasher
from jinja2.bccache import Bucket, BytecodeCache

from forgetting import forget_endpoints
from lantern_bridge import open_source, outbox, plain_door
from lantern_bridge.account import store as people_store
from lantern_bridge.admin import auth

# Tests of what a page says or of what is counted, the same on every system. With SKIP_PORTABLE=1 (Windows on a pull
# request: python.yml) they are left to Linux; the nightly run has them on Windows too. A new file runs everywhere
# until it is named here: never one about files, paths, permissions, processes, clocks or the network.
PORTABLE = """
    a11y api_reading composer conditions console_history console_page consoles_page empty_states homebrew_page
    languages lists md_page opening play_time pwa qr rankings refusals reminders since targeting ux views
"""
collect_ignore = [f"test_{name}.py" for name in PORTABLE.split()] if os.environ.get("SKIP_PORTABLE") == "1" else []


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """PYTEST_SHARD="2/4" keeps one test in four, chosen by its name: the CI splits the suite between machines
    (python.yml). By the name and not by the place, so that no test is lost if two machines collect in another order."""
    shard = os.environ.get("PYTEST_SHARD")
    if not shard:
        return
    index, count = (int(part) for part in shard.split("/"))
    assert 1 <= index <= count, f"PYTEST_SHARD={shard} names no shard"
    mine = {item: zlib.crc32(item.nodeid.encode()) % count == index - 1 for item in items}
    config.hook.pytest_deselected(items=[item for item in items if not mine[item]])
    items[:] = [item for item in items if mine[item]]


# What costs time in every test and proves nothing there, most of all on Windows. Installed once per process, before
# the tests make their bridges; a bridge that a test starts as a program of its own keeps the real ones.

# A power cut is not among the tests: nothing waits for the disk.
_connect = sqlite3.connect


class _Unhurried(sqlite3.Connection):
    """A database that leaves its writes to the system, whatever the code asks for."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        with contextlib.suppress(sqlite3.Error):  # a damaged file: the test is about what the bridge says of it
            super().execute("PRAGMA synchronous = OFF")

    def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
        return super().execute("PRAGMA synchronous = OFF" if sql.startswith("PRAGMA synchronous =") else sql, *args)


def _connect_unhurried(*args: Any, **kwargs: Any) -> sqlite3.Connection:
    db: sqlite3.Connection = _connect(*args, **{"factory": _Unhurried, **kwargs})
    return db


sqlite3.connect = _connect_unhurried  # type: ignore[assignment]
os.fsync = lambda fd: None

# A test client that names no address speaks in plain HTTP from "testclient": the machine the test runs on, which is
# answered as any loopback address is (SPEC.md § 2.6; `test_plain_http.py` says who else is).
_loopback = plain_door.is_loopback
plain_door.is_loopback = lambda text: text == "testclient" or _loopback(text)

# Argon2id with the smallest settings, instead of 64 MiB and three passes for each password.
auth._ARGON2 = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
people_store._NO_ONE = auth._ARGON2.hash("nobody")


class _Compiled(BytecodeCache):
    """The templates, compiled once per process and not once per bridge (jinja2 checks their source each time)."""

    def __init__(self) -> None:
        self.held: dict[str, bytes] = {}

    def load_bytecode(self, bucket: Bucket) -> None:
        if bucket.key in self.held:
            bucket.bytecode_from_string(self.held[bucket.key])

    def dump_bytecode(self, bucket: Bucket) -> None:
        self.held[bucket.key] = bucket.bytecode_to_string()


_compiled = _Compiled()
_environment = jinja2.Environment.__init__


def _environment_with_cache(self: jinja2.Environment, *args: Any, **kwargs: Any) -> None:
    _environment(self, *args, **{"bytecode_cache": _compiled, **kwargs})


jinja2.Environment.__init__ = _environment_with_cache  # type: ignore[method-assign]


@pytest.fixture(autouse=True)
def _let_go() -> Iterator[None]:
    """The bridge a test made is freed after it: kept, they add up until the machine has no memory left."""
    yield
    forget_endpoints()


@pytest.fixture(autouse=True)
def _at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """A message leaves as it is sent, without the seconds to cancel it: test_outbox.py puts them back."""
    monkeypatch.setattr(outbox, "HOLD", 0.0)


@pytest.fixture(autouse=True)
def _no_homebrew_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every bridge reads Bivouac by itself: in the tests its host is not found, and nothing leaves this machine."""

    def lost(host: str, port: int) -> list[str]:
        raise OSError("no name is looked up in the tests")

    monkeypatch.setattr(open_source, "_resolve", lost)
    monkeypatch.setattr(open_source, "_goes_through_a_proxy", lambda: False)
