# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""*For you*, on a person's own home page: games of this server like the ones they took here or follow.

The likeness is Atlas's (``similar.json``), the rest is the person's own: what their activity says they downloaded,
and the games they follow. What their consoles say they play is not read: no agreement of the telemetry is about this
(spec § 5.10). It is worked out here, when the person opens their page, and shown to them alone.

Every game, the proposed one and the one given as the reason, is taken from the person's own shelf (shelf.py), so none
is named that an age limit or a friend's share hides. What they have, follow, wish for or put aside is never proposed,
whatever its regional edition. With nothing to go by, there is nothing to show.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass

from lantern_bridge.catalog import TitleInfo

SHOWN = 8
SEEDS = 40  # the latest games taken, then those followed, that the likeness is looked up for


@dataclass(frozen=True, slots=True)
class Pick:
    title: TitleInfo
    because: TitleInfo  # the game of theirs it is the most like
    followed: bool  # `because` is one they follow, not one they downloaded


def choose(
    shelf: Mapping[str, TitleInfo],
    similar: Callable[[str], Sequence[str]],
    same: Callable[[str], str],
    *,
    taken: Iterable[str],
    followed: Iterable[str],
    has: Collection[str] = (),
) -> list[Pick]:
    """`taken`: the games they downloaded, the latest first; `followed`: those they follow; `has`: what else is not to
    be proposed (installed, wished for, put aside). `same`: the id a game's regional editions share."""
    taken, followed = list(dict.fromkeys(taken)), list(dict.fromkeys(followed))
    out_of = {same(i) for i in (*taken, *followed, *has)}
    offered: dict[str, TitleInfo] = {}
    for title_id, title in shelf.items():
        if any(f.type == "base" and f.served for f in title.files):
            offered.setdefault(same(title_id), title)
    seeds = [(i, False) for i in taken] + [(i, True) for i in followed if i not in set(taken)]
    scores: dict[str, float] = {}
    why: dict[str, tuple[float, TitleInfo, bool]] = {}
    for seed, follows in [one for one in seeds if one[0] in shelf][:SEEDS]:
        for place, close in enumerate(dict.fromkeys(map(same, similar(seed)))):
            if close in out_of or close not in offered:
                continue
            weight = 1.0 / (1 + place)
            scores[close] = scores.get(close, 0.0) + weight
            if close not in why or weight > why[close][0]:
                why[close] = weight, shelf[seed], follows
    best = sorted(scores, key=lambda i: (-scores[i], offered[i].name.casefold(), i))[:SHOWN]
    return [Pick(offered[i], why[i][1], why[i][2]) for i in best]
