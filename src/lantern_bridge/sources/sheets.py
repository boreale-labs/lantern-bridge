# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What a source that describes its games gives beside its files: their sheets and their images.

A kind of shop that has them is a `SheetShop`; the library asks for nothing more, so that it does not know which
kind it is. One that also says when something changed is `Live`.
"""

from __future__ import annotations

import threading
from abc import abstractmethod
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from lantern_bridge.sources.tinfoil import Shop, UpstreamError

#: The most bytes of one image of a shop.
MAX_IMAGE = 8 << 20
#: The most screenshots kept for a title.
MAX_SCREENSHOTS = 4

#: The first bytes of the images a Lantern server may show, and their extension.
_IMAGES = ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg"), (b"GIF87a", "gif"), (b"GIF89a", "gif"))


@dataclass(frozen=True, slots=True)
class Picture:
    """An image a shop keeps: its address (inside the shop) and its size, when the shop measured it. `version`
    changes when the image at the same address may have: it is then read again."""

    address: str
    width: int | None = None
    height: int | None = None
    version: str = ""


@dataclass(frozen=True, slots=True)
class Sheet:
    """What a shop says of a game."""

    title_id: str
    name: str | None = None
    summary: str | None = None
    description: str | None = None
    developer: str | None = None
    publisher: str | None = None
    release: str | None = None
    genres: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    languages: tuple[str, ...] = ()
    players: tuple[int, int] | None = None  # the fewest and the most
    ratings: tuple[tuple[str, str], ...] = ()  # (organisation, rating), as Lantern writes them
    icon: Picture | None = None
    banner: Picture | None = None
    screenshots: tuple[Picture, ...] = ()
    #: Whom a part of the sheet comes from, as the shop says it: (the field, the name to show, its page, its licence).
    credits: tuple[tuple[str, str, str | None, str | None], ...] = ()

    def pictures(self) -> Iterator[Picture]:
        for picture in (self.icon, self.banner, *self.screenshots):
            if picture is not None:
                yield picture


def image_kind(data: bytes) -> str | None:
    """The extension of an image the library may serve (judged by its first bytes, never by what the shop
    says), or None."""
    for magic, extension in _IMAGES:
        if data.startswith(magic):
            return extension
    return "webp" if data[:4] == b"RIFF" and data[8:12] == b"WEBP" else None


class SheetShop(Shop):
    """A shop that has sheets for its games, and their images."""

    #: Whether its sheets may give an age rating: a game nothing rates is then kept from the accounts with an age limit
    #: until the shop was asked.
    rates = False

    def unrated(self) -> frozenset[str]:
        """The games whose age the last sheets do not give because it could not be asked for."""
        return frozenset()

    @abstractmethod
    def sheets(self) -> dict[str, Sheet]:
        """The sheet of every game of the library, by title id."""

    def image(self, picture: Picture) -> tuple[bytes, str]:
        """The bytes of an image and its extension; UpstreamError when it is not an image the library serves."""
        data = self.get(picture.address, limit=MAX_IMAGE, accept="image/*")
        extension = image_kind(data)
        if extension is None:
            raise UpstreamError("the shop's image is not a png, jpg, webp or gif")
        return data, extension


@runtime_checkable
class Live(Protocol):
    """A shop that says when something changed."""

    def watch(self, changed: Callable[[], None], stop: threading.Event) -> None:
        """Tell `changed` each time something did, until `stop` is set."""
