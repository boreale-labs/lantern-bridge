# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Which game a file of a shop is, when its name does not say.

A folder's file with no ``[title id]`` in its name is known by its package (`lantern_bridge.package_facts`). For a
shop, the same few places are read with range requests: the table of files, then the ``*.cnmt.xml`` or the ticket. No
console key is used, so what has neither stays unknown: a cartridge dump (XCI, XCZ) as it was made, and a NSP whose
ticket was removed. As on a disk, the content of a NCA and the key block of a ticket are never asked for.

A ``.nup`` says everything of itself, so it is read as in a folder (`lantern_bridge.nup`), its name never counting:
its table of contents and the description of its game, a few MiB at most for a big game.

A wrong name on a game is worse than a missing one, and nobody sees the file here, so more is asked of it than of a
folder's: one content only (one ``.cnmt.nca``), every proof saying the same id, an id a Switch game can have, and the
version of an update. `why` says what was missing.

What was read is kept in ``packages.sqlite3`` beside the folders' files, until the shop gives another size or date. A
failed request is not an answer: nothing is kept, and the caller tries again later.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Collection
from dataclasses import asdict, dataclass, replace
from pathlib import PurePosixPath

from lantern_bridge import nup, package_facts
from lantern_bridge import package as pkg
from lantern_bridge.identify import VERSION_NAME_MAX, Identity, build, console_of, identify, name_parts
from lantern_bridge.package_facts import Facts, reconcile
from lantern_bridge.sources.tinfoil import Shop

log = logging.getLogger("lantern_bridge.shop_headers")

#: The most requests made, and bytes asked for, to know one file. A NSP takes three or four, a cartridge about twelve.
MAX_READS = 24
MAX_BYTES = 512 << 10
#: The size of the header of a PFS0 or HFS0, before its table.
HEAD = 16

#: Why a file is not known: `unread` (not read yet), `silent` (nothing in it says), `several` (more than one content),
#: `odd` (damaged, or it contradicts itself), `version` (an update that does not say its version), `nup` (a ``.nup``
#: that is not a complete, valid one: `nup_of` says what is wrong).
UNREAD, SILENT, SEVERAL, ODD, VERSION, NUP = "unread", "silent", "several", "odd", "version", "nup"


#: The path of a file of another Lantern server (`sources.lantern`): its hash, then its name.
_LANTERN = re.compile(r"[0-9a-f]{64}#")


class ShopFile:
    """A file of a shop as `package.inspect` reads it, within `MAX_READS` and `max_bytes`."""

    def __init__(self, shop: Shop, path: str, size: int, max_bytes: int = MAX_BYTES) -> None:
        self.shop, self.path, self.size, self.max_bytes = shop, path, size, max_bytes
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
        if self.reads >= MAX_READS or self.bytes + length > self.max_bytes:
            raise pkg.PackageError("the header takes more reads than the bridge makes over the network")
        self.reads += 1
        self.bytes += length
        return b"".join(self.shop.stream(self.path, offset, length))


@dataclass(frozen=True, slots=True)
class Said:
    """What another Lantern server says of a game, that the name of a file does not hold. It read the package."""

    version_name: str | None = None
    installed_size: int | None = None
    system: str | None = None
    system_exact: bool = False


def remember(source: str, files: Collection[tuple[str, int, Said]]) -> None:
    """Keep what a Lantern server says of its files: (path, size, what it says)."""
    store = package_facts.STORE
    if store is None:
        return
    rows = [(_key(source, path), size, 0, Facts(said=asdict(said))) for path, size, said in files]
    store.put_all([row for row in rows if store.get(*row[:3]) != (True, row[3])])


def _as_said(named: Identity, source: str, path: str, size: int, mtime_ns: int) -> Identity:
    facts = _kept(source, path, size, mtime_ns)[1]
    said = facts.said if facts is not None else {}
    version, installed, system = said.get("version_name"), said.get("installed_size"), said.get("system")
    return replace(
        named,
        version_name=version[:VERSION_NAME_MAX] if isinstance(version, str) and version else None,
        installed_size=installed if isinstance(installed, int) and installed > 0 else None,
        installed_exact=isinstance(installed, int) and installed > 0,
        system=system if isinstance(system, str) else None,
        system_exact=said.get("system_exact") is True,
    )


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


def _nup(facts: Facts | None) -> nup.NupInfo | str:
    """What the kept facts of a ``.nup`` say, or why it is not a valid one."""
    record = facts.nup if facts is not None else {}
    return nup.NupInfo.from_record(record) or str(record.get("problem", "cannot be read"))


def _judge(path: str, facts: Facts | None) -> tuple[Identity | None, str]:
    """The identity these facts give the file, or why they give none."""
    if nup.is_nup(path):
        info = _nup(facts)
        if isinstance(info, str):
            return None, NUP
        return nup.identity_of(info, PurePosixPath(path.rsplit("#", 1)[-1]).stem), ""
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
        return _as_said(named, source, path, size, mtime_ns) if _LANTERN.match(path) else named
    known, facts = _kept(source, path, size, mtime_ns)
    return _judge(path, facts)[0] if known else None


def facts_of(source: str, path: str, size: int, mtime_ns: int) -> Facts | None:
    """What was read of the header of a file, whether or not it says which game it is."""
    return _kept(source, path, size, mtime_ns)[1]


def why(source: str, path: str, size: int, mtime_ns: int) -> str:
    """Why `identity_of` says nothing of this file."""
    known, facts = _kept(source, path, size, mtime_ns)
    return _judge(path, facts)[1] if known else UNREAD


def nup_of(source: str, path: str, size: int, mtime_ns: int) -> nup.NupInfo | str | None:
    """What a ``.nup`` of a shop says, or why it is not a valid one; None while it is not read, and for another file."""
    if not nup.is_nup(path):
        return None
    known, facts = _kept(source, path, size, mtime_ns)
    return _nup(facts) if known else None


def _read_facts(file: ShopFile) -> Facts:
    if nup.is_nup(file.path):
        try:
            return Facts(nup=nup.read_source(file).record())
        except nup.NupError as error:
            return Facts(nup={"problem": str(error)})
    package, facts = package_facts.read_source(file, unpacked=False)
    return replace(facts, doubt=_doubt(package, facts))


def read(source: str, shop: Shop, path: str, size: int, mtime_ns: int) -> Identity | None:
    """Read the header of a file and keep what it says. Raises `UpstreamError` when the shop does not give it."""
    file = ShopFile(shop, path, size, nup.MAX_READ if nup.is_nup(path) else MAX_BYTES)
    facts: Facts | None = None
    try:
        facts = _read_facts(file)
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
