# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What FastAPI keeps of the routes a test made."""

from __future__ import annotations

from fastapi.dependencies import models

# FastAPI (0.141 and later) remembers what each route's function is, up to 4096 of them in each of these caches, and so
# keeps the function: here a closure that holds its whole bridge.
_KEPT = (models._is_gen_callable_cached, models._is_async_gen_callable_cached, models._is_coroutine_callable_cached)


def forget_endpoints() -> None:
    for cache in _KEPT:
        cache.cache_clear()
