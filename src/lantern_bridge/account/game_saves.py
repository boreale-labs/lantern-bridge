# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""*My account > Game saves*: what the consoles of an account keep here, game by game, to download or erase.

Every call of the store is made under the SDK's lock of saves, and off the event loop: an AeroFoil's store asks the
AeroFoil what it holds.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from lantern.models import Save

from lantern_bridge.game_saves import diverged

#: A save's kinds (spec § 9.1), as the page names them; an account's own, the usual one, is not said.
KINDS = {"device": "Of the console", "bcat": "BCAT", "cache": "Cache", "other": "Other"}


@dataclass(frozen=True, slots=True)
class Game:
    key: str  # "<platform>:<title_id>", for the forms
    name: str
    saves: list[Save]  # newest first
    apart: set[str]  # the save ids that went separate ways

    @property
    def size(self) -> int:
        return sum(s.size for s in self.saves)


def games(saves: list[Save], name_for: Callable[[str], str | None]) -> list[Game]:
    """The saves by game, those of the latest save first."""
    found: dict[tuple[str, str], list[Save]] = {}
    for save in sorted(saves, key=lambda s: s.created, reverse=True):
        found.setdefault((save.platform, save.title_id), []).append(save)
    return [
        Game(f"{platform}:{title_id}", name_for(title_id) or title_id, mine, diverged(mine))
        for (platform, title_id), mine in found.items()
    ]


def held(lantern: Any, store: Any, user: str) -> list[Save]:
    with lantern._saves_lock:
        return list(store.saves(user))


def erase(lantern: Any, store: Any, user: str, save_id: str | None, game: str | None) -> int:
    """One save, every save of one game, or all of them; how many went."""
    with lantern._saves_lock:
        chosen = [
            s.save_id
            for s in store.saves(user)
            if (save_id is None or s.save_id == save_id) and (game is None or f"{s.platform}:{s.title_id}" == game)
        ]
        return sum(bool(store.drop(user, one)) for one in chosen)
