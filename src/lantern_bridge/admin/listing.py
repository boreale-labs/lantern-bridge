# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""One list for every page: a search, a few kinds, columns to sort by and pages, all of it in the address.

`arrange` keeps, sorts and cuts the rows; `_list.html` draws the bar above them, the headers and the pages below. The
address holds ``q``, ``kind``, ``sort`` (the column, with ``-`` in front from the highest down) and ``page``, so a list
can be sent to somebody, works without script, and a live block asks for the very same rows.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

PER_PAGE = 25
#: Under this many rows a search box is one thing more to read, and nothing to find.
SEARCH_FROM = 8


@dataclass(frozen=True, slots=True)
class Column[T]:
    """Something to sort by: `value` gives None for a row that has none, which stays at the end either way."""

    label: str
    value: Callable[[T], Any]
    down: bool = False  # the first press goes from the highest down, as one wants for a date or a size


@dataclass(frozen=True, slots=True)
class Listing[T]:
    path: str
    rows: list[T]  # those of the page shown
    found: list[T]  # every one that matches the search and the kind, in order: what a gesture on all of them takes
    total: int  # that match the search and the kind
    every: int  # before either
    page: int
    pages: int
    per_page: int
    q: str
    kind: str
    kinds: list[tuple[str, str, int]]  # key, name, how many: only those that have rows, once there are two of them
    sort: str
    down: bool
    default: str  # the order of an address that says nothing, as `sort` writes it
    columns: Mapping[str, Column[T]]
    anchor: str
    usual: str  # the kind of an address that says none; empty: every one of them
    kept: Mapping[str, str]  # what else the address says, which a link of the list must not lose

    @property
    def first(self) -> int:
        return (self.page - 1) * self.per_page + 1 if self.total else 0

    @property
    def last(self) -> int:
        return min(self.page * self.per_page, self.total)

    @property
    def searches(self) -> bool:
        return self.every >= SEARCH_FROM or bool(self.q)

    @property
    def narrowed(self) -> bool:
        return bool(self.q or self.kind != self.usual)

    @property
    def order(self) -> str:
        return ("-" if self.down else "") + self.sort

    def query(self, **change: Any) -> str:
        """The address of the same list with this changed, without its anchor; a change of rows starts at page 1."""
        here = {"q": self.q, "kind": self.kind, "sort": self.order, "page": self.page}
        if set(change) - {"page"}:
            here["page"] = 1
        here |= change
        if here["sort"] == self.default:
            here["sort"] = ""
        if here["kind"] == self.usual:
            here["kind"] = ""
        if here["page"] == 1:
            here["page"] = ""
        said = {k: v for k, v in {**self.kept, **here}.items() if v}
        return self.path + ("?" + urlencode(said) if said else "")

    def href(self, **change: Any) -> str:
        return self.query(**change) + (f"#{self.anchor}" if self.anchor else "")

    def by(self, key: str) -> str:
        """Where the header of a column leads: its own order first, then the other way round."""
        down = not self.down if key == self.sort else self.columns[key].down
        return self.href(sort=("-" if down else "") + key)

    @property
    def orders(self) -> list[tuple[str, str]]:
        """The orders a phone offers, which has no headers: each column its own way, and the one in use."""
        found = [(("-" if c.down else "") + key, c.label) for key, c in self.columns.items()]
        return [(self.order if key.lstrip("-") == self.sort else key, label) for key, label in found]


def arrange[T](
    rows: Sequence[T],
    asked: Mapping[str, str],
    path: str,
    columns: Mapping[str, Column[T]],
    *,
    default: str = "",
    text: Callable[[T], str] | None = None,
    kinds: Sequence[tuple[str, str, Callable[[T], bool]]] = (),
    per_page: int = PER_PAGE,
    anchor: str = "",
    kept: Mapping[str, str] | None = None,
    steady: bool = False,
    usual: str = "",
) -> Listing[T]:
    """The rows an address asks for. `default`: the order when it says none, as ``sort`` writes it; empty, for a list
    without columns, leaves the rows as they come. `text`: what the search looks in, for every word. An order, a
    kind or a page that does not exist is as none. `steady`: every kind keeps its place, also with nothing in it.
    `usual`: the kind shown when the address says none, for a list that never shows them all together."""
    q = " ".join(asked.get("q", "")[:100].split()) if text is not None else ""
    words = q.casefold().split()
    found = [r for r in rows if all(w in text(r).casefold() for w in words)] if text is not None and words else [*rows]
    counted = [(key, label, sum(1 for r in found if keep(r))) for key, label, keep in kinds]
    kind = asked.get("kind", "")
    test = next((keep for key, _, keep in kinds if key == kind), None)
    if test is None:
        kind = usual
        test = next((keep for key, _, keep in kinds if key == kind), None)
    offered = counted if steady else [c for c in counted if c[2] or c[0] == kind]
    kept_rows = [r for r in found if test(r)] if test is not None else found

    order = asked.get("sort", "")
    if order.removeprefix("-") not in columns:
        order = default
    key, down = order.removeprefix("-"), order.startswith("-")
    if key:
        value = columns[key].value
        known = [(v, r) for r in kept_rows if (v := value(r)) is not None]
        known.sort(key=lambda pair: pair[0].casefold() if isinstance(pair[0], str) else pair[0], reverse=down)
        kept_rows = [r for _, r in known] + [r for r in kept_rows if value(r) is None]

    pages = max(1, -(-len(kept_rows) // per_page))
    said = asked.get("page", "")
    page = min(int(said), pages) if said.isascii() and said.isdigit() and len(said) < 6 and int(said) else 1
    return Listing(
        path=path,
        found=kept_rows,
        rows=kept_rows[(page - 1) * per_page : page * per_page],
        total=len(kept_rows),
        every=len(rows),
        page=page,
        pages=pages,
        per_page=per_page,
        q=q,
        kind=kind,
        kinds=offered if rows and (len(offered) > 1 or kind) else [],
        sort=key,
        down=down,
        default=default,
        columns=columns,
        anchor=anchor,
        usual=usual,
        kept=kept or {},
    )
