# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Is the content of a package the one its names announce? Used by the arrival folder (`inbox.py`).

* A NCA is named after what it holds: the first half of the SHA-256 of its bytes, as they are, encrypted. So the NCA of
  a NSP or a XCI are checked **without any key**, in the one read that also gives the SHA-256 of the whole file.
* The NCZ of a NSZ or a XCZ are compressed: only the ``nsz`` tool can check them (``nsz --verify``), with the keys the
  person put in the folder of the settings. Without the tool or the keys, the structure alone was checked, and that is
  said. The bridge never reads the keys itself.

Signatures are not checked. A content that does not match is "damaged or modified": a dump rebuilt by some tool has NCA
whose names are not their hashes any more.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from lantern_bridge import compress
from lantern_bridge.package import Entry, Package

log = logging.getLogger("lantern_bridge.content")

#: Every NCA matches its name (or ``nsz`` verified the compressed ones).
CHECKED = "content"
#: Only the structure of the package was looked at.
STRUCTURE = "structure"
#: A content does not match.
DAMAGED = "damaged"

_NCA_NAME = re.compile(r"(?:^|/)([0-9a-f]{32})(?:\.cnmt)?\.nca$", re.IGNORECASE)
#: What ``nsz`` says of a content that does not match; any other failure says nothing of the file.
_MISMATCH = "VerificationException"


class Stopped(Exception):
    """The caller asked to stop."""


@dataclass(slots=True)
class _One:
    start: int
    end: int
    expected: str
    name: str
    digest: hashlib._Hash = field(default_factory=hashlib.sha256)


class NcaCheck:
    """Fed the bytes of a whole package in order, hashes each of its NCA on the way."""

    def __init__(self, package: Package | None) -> None:
        entries: list[Entry] = package.entries if package is not None else []
        #: There is compressed content, which this cannot check.
        self.compressed = any(e.kind == "ncz" for e in entries)
        nca = sorted((e for e in entries if e.kind in {"nca", "cnmt.nca"}), key=lambda e: e.offset)
        self._todo: list[_One] = []
        #: A NCA whose name is not a hash: nothing to compare it with.
        self.unnamed = False
        #: Two NCA over the same bytes: the header lies.
        self.overlap = False
        end = 0
        for entry in nca:
            self.overlap |= entry.offset < end
            end = max(end, entry.offset + entry.size)
            if match := _NCA_NAME.search(entry.name):
                self._todo.append(_One(entry.offset, entry.offset + entry.size, match[1].lower(), entry.name))
            else:
                self.unnamed = True
        if self.overlap:
            self._todo = []
        self.count = len(nca)
        self._next = 0
        self._at = 0

    def update(self, data: bytes) -> None:
        start, end = self._at, self._at + len(data)
        self._at = end
        view = memoryview(data)
        while self._next < len(self._todo):
            one = self._todo[self._next]
            if one.start >= end:
                return
            one.digest.update(view[max(one.start - start, 0) : max(one.end - start, 0)])
            if one.end > end:
                return
            self._next += 1

    def wrong(self) -> str:
        """The name of a NCA that is not what its name says (or that the file does not hold whole), else empty."""
        if self.overlap:
            return "two contents over the same bytes"
        for one in self._todo:
            if one.end > self._at or one.digest.hexdigest()[:32] != one.expected:
                return one.name
        return ""

    def verdict(self) -> tuple[str, str]:
        """(`CHECKED`, `STRUCTURE` or `DAMAGED`, what does not match)."""
        if name := self.wrong():
            return DAMAGED, name
        if self.compressed or self.unnamed or not self.count:
            return STRUCTURE, ""
        return CHECKED, ""


def nsz_tool(keys: Path) -> str | None:
    """The ``nsz`` command, when it is installed and the person's keys are in the folder `keys`."""
    tool = compress.find_tool()
    if tool is None or not any((keys / name).is_file() for name in ("prod.keys", "keys.txt")):
        return None
    return tool


def verify_compressed(tool: str, keys: Path, file: Path, stopped: Callable[[], bool]) -> tuple[str, str]:
    """``nsz --verify`` on one NSZ or XCZ: (verdict, detail). A tool that fails for another reason than a mismatch (a
    key that is not there, a format it does not know) leaves the verdict at `STRUCTURE`: the file is not condemned."""
    command = [*compress.argv(tool), "-V", "--machine-readable", "--keys", str(keys), str(file)]
    with tempfile.TemporaryDirectory(prefix="lantern-verify-") as work, tempfile.TemporaryFile("w+") as out:
        process = subprocess.Popen(  # noqa: S603  (the command is built here; the file is an argument, never a shell word)
            command, stdout=out, stderr=subprocess.STDOUT, text=True, cwd=work
        )
        try:
            while process.poll() is None:
                if stopped():
                    raise Stopped
                time.sleep(0.2)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        out.seek(0)
        summary: dict[str, object] = {}
        for line in out:
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("type") == "summary":
                summary = data
    if process.returncode == 0 and summary.get("success") is True:
        return CHECKED, ""
    if _MISMATCH in json.dumps(summary.get("errors", "")):
        return DAMAGED, "nsz --verify"
    log.warning("nsz could not verify a file of the arrival folder (exit %s)", process.returncode)
    return STRUCTURE, ""
