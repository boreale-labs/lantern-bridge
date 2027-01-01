# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What a web site may link to (Lantern spec § 24): the page of a game chosen on that site, and the page where a person
sends that site the list of the games they see here.

The addresses are written by somebody else, so nothing of them is trusted: only a platform, title ids, a site and a
random value of the right form come out of them, and every name, image and address the pages show is the bridge's own.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from lantern.links import (
    SHARE_PATH,
    SHARED_LIMIT,
    TITLE_PATH,
    ShareLink,
    read_share_link,
    read_title_link,
    shared_titles,
)
from lantern.profiles import title_id_ok
from lantern.vocabulary import PLATFORM

from lantern_bridge import services as registry

if TYPE_CHECKING:
    from lantern_bridge.config import Config

__all__ = [
    "LIST_PAGE",
    "NOT_KEPT",
    "NOT_SHARED",
    "PAGE",
    "SHARE",
    "SHARED_LIMIT",
    "SHARE_PAGE",
    "TITLE",
    "ShareLink",
    "list_query",
    "pages",
    "read_list_link",
    "read_share_link",
    "read_title",
    "share_query",
    "shared_titles",
    "shares",
    "title_query",
    "valid",
]

#: The addresses § 24 fixes, at the root of the server.
TITLE, SHARE = TITLE_PATH, SHARE_PATH
#: Where they lead: pages of the accounts, whose session has the path `/account`.
PAGE, SHARE_PAGE = "/account/game", "/account/share"
#: Where a site keeps the list a person made there (kept_lists.py): no address of the spec, the bridge's own.
LIST_PAGE = "/account/site-list"
#: Why a site gets no list.
NOT_SHARED = "This server does not share its lists of games with that site."

#: Why a site may keep nothing here.
NOT_KEPT = "This server keeps no list for that site."


def pages(config: Config) -> tuple[str, ...]:
    """What the handshake says of these pages (`pages`)."""
    return ("title", "share") if registry.on(config, "site-lists") else ("title",)


def shares(config: Config, origin: str) -> bool:
    """Whether the person who runs the server lets people send their list to that site (L-24.2-1)."""
    return registry.on(config, "site-lists") and origin in config.sites.origins


def read_title(query: str) -> tuple[str, tuple[str, ...]] | None:
    """The platform and the title ids an address asks for; None when either is missing, given twice or malformed.
    Any other parameter is passed over."""
    asked = read_title_link(query)
    return (asked.platform, asked.title_ids) if asked is not None else None


def valid(platform: str, title_id: str) -> bool:
    return PLATFORM.match(platform) is not None and title_id_ok(platform, title_id)


def title_query(platform: str, ids: Sequence[str]) -> str:
    """The query `read_title` reads back."""
    return urlencode({"platform": platform, "title_id": ",".join(ids)}, safe=",")


def share_query(asked: ShareLink) -> str:
    """The query `read_share_link` reads back."""
    return urlencode({"platform": asked.platform, "origin": asked.origin, "state": asked.state})


def read_list_link(query: str) -> ShareLink | None:
    """The site that asks to keep a list here and its random value, of the same forms as for `read_share_link`; there is
    no platform."""
    return None if "platform=" in query else read_share_link(f"platform=switch&{query}")


def list_query(asked: ShareLink) -> str:
    """The query `read_list_link` reads back."""
    return urlencode({"origin": asked.origin, "state": asked.state})
