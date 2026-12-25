# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What a web site may link to (Lantern spec § 24): the page of a game, chosen on that site.

The address is written by somebody else, so nothing of it is trusted: only a platform and title ids of the right form
come out of it, and every name, image and address the page shows is the bridge's own.
"""

from __future__ import annotations

from collections.abc import Sequence
from urllib.parse import parse_qsl, urlencode

from lantern.profiles import title_id_ok
from lantern.vocabulary import PLATFORM

#: The address § 24.1 fixes, at the root of the server.
TITLE = "/.well-known/lantern-title"
#: Where it leads: a page of the accounts, whose session has the path `/account`.
PAGE = "/account/game"
#: What the handshake says of these pages (`pages`).
PAGES = ("title",)
#: A game may have an id for each region: this many at most.
IDS = 8


def read_title(query: str) -> tuple[str, tuple[str, ...]] | None:
    """The platform and the title ids an address asks for; None when either is missing, given twice or malformed.
    Any other parameter is passed over."""
    try:
        pairs = parse_qsl(query, keep_blank_values=True, errors="strict", max_num_fields=32)
    except ValueError:  # not UTF-8, or far too many
        return None
    platforms = [value for name, value in pairs if name == "platform"]
    lists = [value for name, value in pairs if name == "title_id"]
    if len(platforms) != 1 or len(lists) != 1:
        return None
    platform, ids = platforms[0], tuple(lists[0].split(","))
    if len(ids) > IDS or len(set(ids)) != len(ids) or not all(valid(platform, i) for i in ids):
        return None
    return platform, ids


def valid(platform: str, title_id: str) -> bool:
    return PLATFORM.match(platform) is not None and title_id_ok(platform, title_id)


def title_query(platform: str, ids: Sequence[str]) -> str:
    """The query `read_title` reads back."""
    return urlencode({"platform": platform, "title_id": ",".join(ids)}, safe=",")
