# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The pages of a list of the API, in the form of Lantern's own: ``items``, ``total`` and ``next``, a cursor to give
back. A cursor holds the key of the last line given, never a page number: reading while the list changes neither skips
nor repeats a line.

A route asks its store for one line more than the page holds, after that key, so a list of any length costs one short
query a page.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, TypeVar

from lantern.server.paging import Cursors, Sealer, SortKey, page_size

T = TypeVar("T")

PAGE = 100
MOST = 500


class Pages:
    def __init__(self, key: bytes) -> None:
        self._cursors = Cursors(Sealer(key))

    def cut(
        self,
        read: Callable[[SortKey | None, int], Sequence[T]],
        key: Callable[[T], SortKey],
        *,
        cursor: str | None,
        size: str | None,
        listing: Sequence[Any],
    ) -> tuple[list[T], str | None]:
        """One page and the cursor of the next (None at the end). `read(after, count)` gives the lines in the order of
        `key`. `listing` names the list with its filters and its reader: a cursor serves no other."""
        count, scope = page_size(size, PAGE, MOST), self._cursors.scope(*listing)
        after = self._cursors.after(cursor, scope) if cursor is not None else None
        page = self._cursors.page(read(after, count + 1), key, size=count, cursor=None, scope=scope)
        return page.items, page.next
