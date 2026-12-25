# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The age ratings each source gave, kept for the next start.

A source that rates its games (RomM, another Lantern server) says so in their sheets, read after the bridge starts.
Until then the bridge would not know the age of a game: an account with an age limit is not shown it. What was last
heard spares it the wait: ``ages.json`` (`schema` 1) holds, for each source, the games it was asked about and their
ratings, an empty list for one it has no rating for.

It is only a copy of what the sources say, read again from them: it is in no backup. A file of a newer `schema`, or one
that cannot be read, counts as absent; a newer one is never written over.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping
from pathlib import Path

log = logging.getLogger("lantern_bridge.ages")

FILE = "ages.json"
SCHEMA = 1

#: What a source says of a game: its ratings, (organisation, rating).
type Ratings = tuple[tuple[str, str], ...]
#: Source -> title id -> its ratings.
type Known = dict[str, dict[str, Ratings]]


def _ratings(value: object) -> Ratings | None:
    """The ratings of one game; None for what is not a list of them: its age is then not known."""
    if not isinstance(value, list):
        return None
    found = []
    for pair in value:
        if not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(word, str) for word in pair):
            return None
        found.append((pair[0], pair[1]))
    return tuple(found)


class Ages:
    """``ages.json``. Only the thread that fills the library writes it."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._newer = False
        self._extra: dict[str, object] = {}
        self._held: Known = self._load()

    def _load(self) -> Known:
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as error:
            log.warning("%s cannot be read (%s): the sources are asked again", self.path.name, type(error).__name__)
            return {}
        if not isinstance(document, dict):
            return {}
        schema, sources = document.get("schema"), document.get("sources")
        if isinstance(schema, int) and schema > SCHEMA:
            self._newer = True
            log.warning("%s has schema %d, newer than this version reads: it is left as it is", self.path.name, schema)
            return {}
        if schema != SCHEMA or not isinstance(sources, dict):
            return {}
        self._extra = {k: v for k, v in document.items() if k not in ("schema", "sources")}
        return {
            source: {title_id: read for title_id, said in games.items() if (read := _ratings(said)) is not None}
            for source, games in sources.items()
            if isinstance(games, dict)
        }

    def of(self, source: str) -> dict[str, Ratings]:
        """What this source said, the last time."""
        return dict(self._held.get(source, {}))

    def keep(self, known: Mapping[str, Mapping[str, Ratings]]) -> None:
        """Keep what the sources say now, when it changed. A disk that refuses it only costs the next start a wait."""
        now: Known = {source: dict(games) for source, games in known.items()}
        if self._newer or now == self._held:
            return
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump({**self._extra, "schema": SCHEMA, "sources": now}, handle, separators=(",", ":"))
                tmp.replace(self.path)
            finally:
                tmp.unlink(missing_ok=True)
        except OSError as error:
            log.warning("%s cannot be written (%s)", self.path.name, error.strerror or type(error).__name__)
            return
        self._held = now
