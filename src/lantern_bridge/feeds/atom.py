# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A feed as a document: Atom 1.0 (RFC 4287).

The document does not carry its own address (`rel="self"`, which the RFC only recommends): that address is a secret,
and a reader that shares an entry often shares the feed it comes from with it.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from xml.sax.saxutils import escape, quoteattr

TYPE = "application/atom+xml; charset=utf-8"
#: What XML 1.0 cannot hold at all, even escaped.
_NOT_XML = re.compile("[^\t\n\r\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


@dataclass(frozen=True, slots=True)
class Entry:
    key: str  # what it is about, for good: its id is made from it
    title: str
    text: str
    published: float
    updated: float
    page: str  # where it leads, on this server


def identifier(server: str, *what: str) -> str:
    """An id that stays the same whatever the address of the server, and that says nothing of what it names."""
    return uuid.uuid5(uuid.uuid5(uuid.NAMESPACE_URL, f"lantern:{server}"), "\n".join(what)).urn


def _text(value: str) -> str:
    return escape(_NOT_XML.sub("\ufffd", value))


def _time(seconds: float) -> str:
    return datetime.fromtimestamp(int(seconds), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def document(
    entries: Iterable[Entry],
    *,
    server: str,
    ident: str,
    title: str,
    author: str,
    lang: str,
    base: str,
    page: str,
    since: float,
) -> str:
    """The feed `ident` of the server `server` (its uid), whose pages are at `base`. `since`: the date of an empty
    one."""
    listed = list(entries)
    out = [
        '<?xml version="1.0" encoding="utf-8"?>',
        f'<feed xmlns="http://www.w3.org/2005/Atom" xml:lang={quoteattr(lang)}>',
        f"<id>{identifier(server, 'feed', ident)}</id>",
        f"<title>{_text(title)}</title>",
        f"<updated>{_time(max((e.updated for e in listed), default=since))}</updated>",
        f"<author><name>{_text(author)}</name></author>",
        f'<link rel="alternate" type="text/html" href={quoteattr(base + page)}/>',
        "<generator>lantern-bridge</generator>",
    ]
    for e in listed:
        out += [
            "<entry>",
            f"<id>{identifier(server, 'entry', e.key)}</id>",
            f"<title>{_text(e.title)}</title>",
            f"<published>{_time(e.published)}</published>",
            f"<updated>{_time(e.updated)}</updated>",
            f'<link rel="alternate" type="text/html" href={quoteattr(base + e.page)}/>',
            f"<summary>{_text(e.text)}</summary>",
            "</entry>",
        ]
    out.append("</feed>")
    return "\n".join(out) + "\n"
