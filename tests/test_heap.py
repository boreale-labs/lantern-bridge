# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
from __future__ import annotations

import ctypes
import sys

import pytest

from lantern_bridge import heap


class _Glibc:
    def __init__(self) -> None:
        self.asked: list[tuple[int, int]] = []

    def gnu_get_libc_version(self) -> bytes:
        return b"2.43"

    def mallopt(self, option: int, value: int) -> int:
        self.asked.append((option, value))
        return 1


@pytest.fixture(autouse=True)
def _no_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MALLOC_MMAP_THRESHOLD_", raising=False)
    monkeypatch.delenv("GLIBC_TUNABLES", raising=False)


def test_glibc_is_told(monkeypatch: pytest.MonkeyPatch) -> None:
    libc = _Glibc()
    monkeypatch.setattr(ctypes, "CDLL", lambda name: libc)
    assert heap.keep_heap_small()
    assert libc.asked == [(-3, heap.THRESHOLD)]


def test_another_libc_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ctypes, "CDLL", lambda name: object())
    assert not heap.keep_heap_small()


@pytest.mark.parametrize(
    ("name", "value"),
    [("MALLOC_MMAP_THRESHOLD_", "131072"), ("GLIBC_TUNABLES", "glibc.malloc.mmap_threshold=131072")],
)
def test_the_environment_wins(monkeypatch: pytest.MonkeyPatch, name: str, value: str) -> None:
    libc = _Glibc()
    monkeypatch.setattr(ctypes, "CDLL", lambda _: libc)
    monkeypatch.setenv(name, value)
    assert not heap.keep_heap_small()
    assert not libc.asked


def test_on_this_system() -> None:
    """It never fails, whatever the libc; glibc accepts it."""
    done = heap.keep_heap_small()
    if sys.platform == "linux" and hasattr(ctypes.CDLL(None), "gnu_get_libc_version"):
        assert done
