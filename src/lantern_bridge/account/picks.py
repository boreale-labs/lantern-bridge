# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""*For you*, on a person's own home page: the games of this server that suit them, each with the reason that weighed
most. It is the reckoning the apps do on a console (Pulka's Home), so both say the same of the same games:

- like a game of theirs (Atlas's ``similar.json``), the more it was played, the more it counts;
- in a series, or by a developer, of their games;
- in the genres of their games, weighed by play time;
- well known, liked by critics and players; out in the last year;
- less like the games they put aside (and never those).

The row is then varied: each game picked counts against the next ones of its series, by its developer or much like it.

Their games are the person's own: those their consoles say they play or have (telemetry, while the server takes it
and they share it), what their activity says they downloaded, and those they follow. It is worked out here, when the
person opens their page, and shown to them alone. A game an age limit or a friend's share hides from them is neither
proposed, nor gone by, nor named: the caller says nothing of it. With nothing of theirs, there is nothing to show.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from lantern_bridge.catalog import TitleInfo

SHOWN = 8
#: How much each signal counts in a score (Pulka, library/recommend).
LIKE, SERIES, DEVELOPER, GENRE, QUALITY, FRESH, UNWANTED = 1.6, 1.0, 0.5, 0.6, 0.5, 0.15, 1.6
#: What a game already in the row leaves of the next ones': of its series, by its developer, much like it.
SAME_SERIES, SAME_DEVELOPER, MUCH_LIKE = 0.45, 0.75, 0.7
MUCH = 60  # the likeness, of 100, from which two games are much alike
UNPLAYED = 0.3  # what a game says when it was never played
PLAYED_HOURS = 10  # from which a likeness says the hours played rather than the likeness
#: The reason a game is proposed for.
ALIKE, PLAYED, IN_SERIES, BY, IN_GENRE, POPULAR = "like", "played", "series", "developer", "genre", "popular"


@dataclass(frozen=True, slots=True)
class Facts:
    """What is known of a game."""

    name: str
    genres: Sequence[str] = ()
    series: Sequence[tuple[str, str]] = ()  # (id, name)
    developers: Sequence[str] = ()
    renown: int = 0  # 0 to 100; 0: unknown
    critics: int = 0  # 0 to 100; 0: unknown
    players: float | None = None  # what its players think of it, 0 to 1
    release: date | None = None


@dataclass(frozen=True, slots=True)
class Pick:
    title: TitleInfo
    why: str  # ALIKE, PLAYED, IN_SERIES, BY, IN_GENRE or POPULAR
    label: str = ""  # the game of theirs, the series, the studio or the genre
    hours: int = 0  # PLAYED: how long they played that game


@dataclass(slots=True)
class _Scored:
    pick: Pick
    game: str
    score: float
    facts: Facts
    close: Mapping[str, int]


def _weight(minutes: int) -> float:
    """What a game of theirs says of their taste. Minutes are those of the last weeks, so a play is a recent one."""
    return (1 + math.log2(1 + minutes / 60)) * 1.5 if minutes else UNPLAYED


def _quality(facts: Facts) -> float:
    return 0.5 * facts.renown / 100 + 0.3 * facts.critics / 100 + 0.2 * (facts.players or 0)


def choose(
    shelf: Mapping[str, TitleInfo],
    facts: Callable[[str], Facts | None],
    alike: Callable[[str], Sequence[tuple[str, int]]],
    same: Callable[[str], str],
    *,
    played: Mapping[str, int] | None = None,
    owned: Iterable[str] = (),
    has: Collection[str] = (),
    unwanted: Collection[str] = (),
    today: date,
) -> list[Pick]:
    """`facts`: None for a game this reader is not to be told of; `alike`: the games most like one, each with its
    likeness out of 100; `same`: the id a game's regional editions share; `played`: minutes of the last weeks by
    game; `owned`: the other games that say their taste; `has`: what else is not proposed; `unwanted`: put aside."""
    minutes: dict[str, int] = {}
    mine: dict[str, str] = {}  # game -> the id of theirs it is known by
    for title_id, spent in [*(played or {}).items(), *((i, 0) for i in owned)]:
        game = same(title_id)
        mine.setdefault(game, title_id)
        minutes[game] = minutes.get(game, 0) + spent
    theirs: list[tuple[str, Facts, float, dict[str, int]]] = []  # (game, facts, weight, what is like it)
    for game, title_id in mine.items():
        if (known := facts(title_id)) is not None:
            theirs.append((game, known, _weight(minutes[game]), _close(alike(title_id), same)))
    if not theirs:
        return []
    top = max(weight for _, _, weight, _ in theirs)
    genres: dict[str, float] = {}
    for _, known, weight, _ in theirs:
        for word in known.genres:
            genres[word] = genres.get(word, 0.0) + weight
    genre_top = max(genres.values(), default=0.0)

    out_of = {*mine, *map(same, has), *map(same, unwanted)}
    offered: dict[str, str] = {}
    for title_id, title in shelf.items():
        game = same(title_id)
        if game in out_of or not any(f.type == "base" and f.served for f in title.files):
            continue
        if game not in offered or title_id == game:  # the game rather than one of its editions
            offered[game] = title_id
    aside = [(same(i), _close(alike(i), same)) for i in unwanted]

    scored: list[_Scored] = []
    for game, title_id in offered.items():
        known = facts(title_id)
        if known is None:
            continue
        close = _close(alike(title_id), same)
        unlike = max((max(other.get(game, 0), close.get(one, 0)) / 100 for one, other in aside), default=0.0)
        like, like_best, because = 0.0, 0.0, None
        series, series_name, developer, studio = 0.0, "", 0.0, ""
        for other_game, other, weight, other_close in theirs:
            share = weight / top
            part = share * max(other_close.get(game, 0), close.get(other_game, 0)) / 100
            like += part
            if part > like_best:
                like_best, because = part, (other_game, other)
            ids = {one for one, _ in other.series}
            if share > series and (found := next((name for one, name in known.series if one in ids), None)):
                series, series_name = share, found
            if share > developer and (found := next((d for d in known.developers if d in other.developers), None)):
                developer, studio = share, found
        genre, genre_name = 0.0, ""
        for one in known.genres:
            if genre_top and genres.get(one, 0.0) / genre_top > genre:
                genre, genre_name = genres[one] / genre_top, one
        quality = _quality(known)
        days = (today - known.release).days if known.release is not None else -1
        fresh = 1 - days / 365 if 0 <= days < 365 else 0.0
        parts = [LIKE * min(like, 1.0), SERIES * series, DEVELOPER * developer, GENRE * genre, QUALITY * quality]
        score = sum(parts) + FRESH * fresh - UNWANTED * unlike
        # nothing of their taste and little renown, or more like what they put aside than anything: not worth saying
        if (sum(parts[:4]) <= 0 and quality < 0.3) or score <= 0:
            continue
        title = shelf[title_id]
        why = parts.index(max(parts))
        if why == 0 and because is not None:
            hours = minutes[because[0]] // 60
            said = Pick(title, PLAYED if hours >= PLAYED_HOURS else ALIKE, because[1].name, hours)
        elif why == 1:
            said = Pick(title, IN_SERIES, series_name)
        elif why == 2:
            said = Pick(title, BY, studio)
        elif why == 3:
            said = Pick(title, IN_GENRE, genre_name)
        else:
            said = Pick(title, POPULAR)
        scored.append(_Scored(said, game, score, known, close))
    return _varied(scored)


def _close(found: Sequence[tuple[str, int]], same: Callable[[str], str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for title_id, score in found:
        game = same(title_id)
        out[game] = max(score, out.get(game, 0))
    return out


def _varied(scored: list[_Scored]) -> list[Pick]:
    """The best one at a time, each counting against the next ones like it."""
    left = sorted(scored, key=lambda s: (-s.score, s.pick.title.name.casefold(), s.game))
    kept = {s.game: 1.0 for s in left}
    row: list[Pick] = []
    while left and len(row) < SHOWN:
        best = max(left, key=lambda s: s.score * kept[s.game])  # the first of equals
        left.remove(best)
        row.append(best.pick)
        series = {one for one, _ in best.facts.series}
        for other in left:
            if any(one in series for one, _ in other.facts.series):
                kept[other.game] *= SAME_SERIES
            elif set(other.facts.developers) & set(best.facts.developers):
                kept[other.game] *= SAME_DEVELOPER
            if max(best.close.get(other.game, 0), other.close.get(best.game, 0)) >= MUCH:
                kept[other.game] *= MUCH_LIKE
    return row
