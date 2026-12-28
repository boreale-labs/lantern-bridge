# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Gives the memory of the pieces sent back to the system, where glibc would keep it.

glibc raises the size from which a block gets its own mapping (returned to the system when freed) each time a larger one
is freed. The pieces of the files are then cut from the heap of each sending thread, which keeps them: with 2 000
consoles the bridge held up to 1.8 GB. Setting the size stops it from rising. musl (the container image), macOS and
Windows have nothing of the kind.
"""

from __future__ import annotations

import ctypes
import os

#: Blocks from this size on are mapped on their own: where glibc starts, before it raises it.
THRESHOLD = 128 * 1024
_M_MMAP_THRESHOLD = -3  # malloc.h


def keep_heap_small() -> bool:
    """Fix glibc's mmap threshold; False when there is nothing to do, or when the environment already says."""
    if "MALLOC_MMAP_THRESHOLD_" in os.environ or "glibc.malloc.mmap_threshold" in os.environ.get("GLIBC_TUNABLES", ""):
        return False
    try:
        libc = ctypes.CDLL(None)
        libc.gnu_get_libc_version  # noqa: B018 - only glibc has it: another mallopt may mean something else
        return bool(libc.mallopt(_M_MMAP_THRESHOLD, THRESHOLD) == 1)
    except (OSError, AttributeError, TypeError):  # no libc to open (Windows), or not glibc
        return False
