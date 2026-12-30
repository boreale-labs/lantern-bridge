# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A form that brings files (`multipart/form-data`, RFC 7578), as a browser sends it: read from the whole body, which
the caller has already held to a size."""

from __future__ import annotations

import re

_BOUNDARY = re.compile(r'boundary=(?:"([^"]{1,200})"|([^\s;,]{1,200}))')
_NAME = re.compile(r'[;\s]name="([^"]*)"')
_FILE = re.compile(r'[;\s]filename="([^"]*)"')


def read(body: bytes, content_type: str) -> tuple[dict[str, str], list[tuple[str, bytes]]]:
    """The fields of a form (the first value of each, the empty ones left out, as `parse_qs` reads them) and its files,
    each with the name of its field; a file input left empty is not one. Nothing for a body that is not such a form."""
    fields: dict[str, str] = {}
    files: list[tuple[str, bytes]] = []
    found = _BOUNDARY.search(content_type)
    if found is None:
        return fields, files
    delimiter = b"\r\n--" + (found[1] or found[2]).encode("ascii", "replace")
    for part in (b"\r\n" + body).split(delimiter)[1:]:
        if part.startswith(b"--"):
            break
        head, separator, data = part.partition(b"\r\n\r\n")
        said = head.decode("utf-8", "replace")
        name = _NAME.search(said)
        if not separator or name is None:
            continue
        sent = _FILE.search(said)
        if sent is not None:
            if data or sent[1]:
                files.append((name[1], data))
        elif data:
            fields.setdefault(name[1], data.decode("utf-8", "replace"))
    return fields, files
