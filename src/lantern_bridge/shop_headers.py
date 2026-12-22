# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Which game a file of a shop is, when its name does not say.

A folder's file with no ``[title id]`` in its name is known by its package (`lantern_bridge.package_facts`). For a
shop, the same few places are read with range requests: the table of files, then the ``*.cnmt.xml`` or the ticket. No
console key is used, so what has neither stays unknown: a cartridge dump (XCI, XCZ) as it was made, and a NSP whose
ticket was removed. As on a disk, the content of a NCA and the key block of a ticket are never asked for.

A wrong name on a game is worse than a missing one, and nobody sees the file here, so more is asked of it than of a
folder's: one content only (one ``.cnmt.nca``), every proof saying the same id, an id a Switch game can have, and the
version of an update. `why` says what was missing.

What was read is kept in ``packages.sqlite3`` beside the folders' files, until the shop gives another size or date. A
failed request is not an answer: nothing is kept, and the caller tries again later.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import replace

from lantern_bridge import package as pkg
from lantern_bridge import package_facts
from lantern_bridge.identify import Identity, build, console_of, identify, name_parts
from lantern_bridge.package_facts import Facts, reconcile
from lantern_bridge.sources.tinfoil import Shop

log = logging.getLogger("lantern_bridge.shop_headers")

#: The most requests made, and bytes asked for, to know one file. A NSP takes three or four, a cartridge about twelve.
MAX_READS = 24
MAX_BYTES = 512 << 10
#: The size of the header of a PFS0 or HFS0, before its table.
HEAD = 16

#: Why a file is not known: `unread` (not read yet), `silent` (nothing in it says), `several` (more than one content),
#: `odd` (damaged, or it contradicts itself), `version` (an update that does not say its version).
UNREAD, SILENT, SEVERAL, ODD, VERSION = "unread", "silent", "several", "odd", "version"


class ShopFile:
    """A file of a shop as `package.inspect` reads it, within `MAX_READS` and `MAX_BYTES`."""

    def __init__(self, shop: Shop, path: str, size: int) -> None:
        self.shop, self.path, self.size = shop, path, size
        self.reads = self.bytes = 0
        self._head = b""  # the first bytes, looked at twice: what the file is, then the size of its table

    def read_at(self, offset: int, length: int) -> bytes:
        length = max(0, min(length, self.size - offset))
        if not length:
            return b""
        if offset + length <= HEAD:
            self._head = self._head or self._ask(0, min(HEAD, self.size))
            return self._head[offset : offset + length]
        return self._ask(offset, length)

    def _ask(self, offset: int, length: int) -> bytes:
        if self.reads >= MAX_READS or self.bytes + length > MAX_BYTES:
            raise pkg.PackageError("the header takes more reads than the bridge makes over the network")
        self.reads += 1
        self.bytes += length
        return b"".join(self.shop.stream(self.path, offset, length))


def _key(source: str, path: str) -> str:
    """The name of a shop's file in the store; a folder's is an absolute path, so the two never meet."""
    return f"shop:{source}/{path}"


def _doubt(package: pkg.Package, facts: Facts) -> str:
    """Why these facts do not say, beyond doubt, which single content the file is; empty when they do."""
    contents = [e for e in package.of_kind("cnmt.nca") if e.partition in {"", "secure"}]
    ids = {*facts.tickets, *(x["id"] for x in facts.xml)}
    if max(len(contents), len(ids), len(package.of_kind("cnmt.xml"))) > 1:
        return SEVERAL
    if package.problems:
        return ODD
    if not ids:
        return SILENT
    app_id = ids.pop()
    if not contents or console_of(app_id) is None:
        return ODD
    for ticket in package.tickets:  # <rights id>.tik, the rights id being the id, seven zeros and the key generation
        stem = ticket.entry.rsplit("/", 1)[-1][:-4].upper()
        if ticket.rights_id[16:30] != "0" * 14 or (len(stem) == 32 and stem != ticket.rights_id):
            return ODD
    kinds = {package_facts.TYPES.get(x.get("type", "").lower()) for x in facts.xml}
    return "" if kinds <= {build(app_id, 0, "", "nsp").type} else ODD


def _kept(source: str, path: str, size: int, mtime_ns: int) -> tuple[bool, Facts | None]:
    store = package_facts.STORE
    return store.get(_key(source, path), size, mtime_ns) if store is not None else (False, None)


def _judge(path: str, facts: Facts | None) -> tuple[Identity | None, str]:
    """The identity these facts give the file, or why they give none."""
    if facts is None or facts.doubt:
        return None, facts.doubt if facts is not None else ODD
    found = reconcile(path, facts)
    if found is None:
        return None, SILENT
    parts = name_parts(path)
    if found.type == "update" and not any("version" in x for x in facts.xml) and (parts is None or parts[2] is None):
        return None, VERSION  # a ticket does not say it, and version 0 of an update does not exist
    return found, ""


def identity_of(source: str, path: str, size: int, mtime_ns: int) -> Identity | None:
    """What a file of a shop is: what its name says, else what was read of it. Asks the shop nothing."""
    named = identify(path)
    if named is not None:
        return named
    known, facts = _kept(source, path, size, mtime_ns)
    return _judge(path, facts)[0] if known else None


def why(source: str, path: str, size: int, mtime_ns: int) -> str:
    """Why `identity_of` says nothing of this file."""
    known, facts = _kept(source, path, size, mtime_ns)
    return _judge(path, facts)[1] if known else UNREAD


def read(source: str, shop: Shop, path: str, size: int, mtime_ns: int) -> Identity | None:
    """Read the header of a file and keep what it says. Raises `UpstreamError` when the shop does not give it."""
    file = ShopFile(shop, path, size)
    facts: Facts | None = None
    try:
        package, facts = package_facts.read_source(file, unpacked=False)
        facts = replace(facts, doubt=_doubt(package, facts))
    except pkg.PackageError as error:
        log.debug("source %s: %s cannot be followed: %s", source, path, error)
    if package_facts.STORE is not None:
        package_facts.STORE.put(_key(source, path), size, mtime_ns, facts)
    found, doubt = _judge(path, facts)
    log.debug(
        "source %s: read %d bytes of %s in %d requests: %s",
        source,
        file.bytes,
        path,
        file.reads,
        found.app_id if found is not None else doubt,
    )
    return found


def forget(source: str, paths: Collection[str]) -> None:
    """Drop what was read of these files: they are read again."""
    if package_facts.STORE is not None:
        package_facts.STORE.forget([_key(source, path) for path in paths])


def keep_only(source: str, paths: Collection[str]) -> None:
    """Drop what was read of the files the shop no longer lists."""
    if package_facts.STORE is not None:
        wanted = {_key(source, path) for path in paths}
        package_facts.STORE.forget([k for k in package_facts.STORE.names(_key(source, "")) if k not in wanted])
