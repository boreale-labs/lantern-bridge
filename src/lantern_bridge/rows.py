# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What a file of the library is, wherever it is: the one question the scan, the catalogue and the pages all ask."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from lantern_bridge import associations
from lantern_bridge.identify import Identity, identify, name_parts
from lantern_bridge.nup import FIRST_PART, NupError, identity_of, read_nup
from lantern_bridge.package_facts import Facts, enriched, facts_of, reconcile
from lantern_bridge.shop_headers import facts_of as shop_facts
from lantern_bridge.shop_headers import identity_of as shop_identity

_IDENTITIES: dict[tuple[str, int, int], Identity | None] = {}
_CACHE_MAX = 20000


def identify_row(root: Path | None, path: str, size: int, mtime_ns: int, *, shop: str | None = None) -> Identity | None:
    """What a file is: what it says of itself (`own_identity`), else what a person said of it (`associations`), unless
    the file contradicts that. `shop` is its source, a folder or not."""
    own = own_identity(root, path, size, mtime_ns, shop=shop)
    chosen = associations.STORE.get(shop, path) if associations.STORE is not None and shop is not None else None
    if own is not None or chosen is None or not chosen.fits(size, mtime_ns):
        return own
    facts = known_facts(root, path, size, mtime_ns, shop=chosen.source)
    if associations.against(chosen, None, facts):
        return None
    return enriched(chosen.identity, facts, None) if facts is not None else chosen.identity


def known_facts(root: Path | None, path: str, size: int, mtime_ns: int, *, shop: str) -> Facts | None:
    """What was already read of the header of a file; nothing is read here."""
    if root is None:
        return shop_facts(shop, path, size, mtime_ns)
    return facts_of(root, path, size, mtime_ns, read_now=False)


def own_identity(root: Path | None, path: str, size: int, mtime_ns: int, *, shop: str | None = None) -> Identity | None:
    """What a file of a folder is: the name's answer, or for a ``.nup`` what the file says of itself. Without a
    `root`, the file is one of the source `shop`, which is asked nothing here (`shop_headers.identity_of`).

    A ``.nup`` that is not complete or valid (a copy in progress, a broken file) is nothing yet: it is not hashed
    nor offered, and the pages say why. The answer is kept for as long as the size and the date stay the same.
    """
    if root is None and shop is not None:
        return shop_identity(shop, path, size, mtime_ns)
    found = identify(path)
    if root is not None and (parts := name_parts(path)) is not None:
        # a package says more of itself than its name: its ticket and its cnmt.xml come first. Only a file whose name
        # says no id is read here (it is nothing without); the others are read when they are hashed.
        facts = facts_of(root, path, size, mtime_ns, read_now=not parts[0])
        if facts is not None or not parts[0]:
            return reconcile(path, facts)
    if found is not None or root is None or not path.lower().endswith((".nup", FIRST_PART)):
        return found
    key = (str(root / path), size, mtime_ns)
    if key in _IDENTITIES:
        return _IDENTITIES[key]
    try:
        value: Identity | None = identity_of(read_nup(root / path), PurePosixPath(path).stem)
    except (NupError, OSError):
        value = None
    if len(_IDENTITIES) >= _CACHE_MAX:
        _IDENTITIES.clear()
    _IDENTITIES[key] = value
    return value
