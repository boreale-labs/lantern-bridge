# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What this bridge shares with other bridges, and who sees here what a friend's bridge shares with it.

**What is given.** Another bridge is let in as a console is, with an account made for it, which only has the right to
see the library. What it sees of it is chosen here: everything, the games of some sources, or games one by one (their
updates and their DLC follow). Nothing until somebody chose. `sight` turns the choice into what each route shows.

**What is received.** The games of a friend's bridge (`LanternSource.friend`) are seen by nobody at first but the
operators, then by everybody here, or by the accounts chosen. Those of one's own bridges are everybody's.

``shares.json`` (0600, `schema` 1) holds both, and when each friend's bridge was last heard of. A file that cannot be
read, or comes from a newer version, is left as it is, and nothing is then shown that it might have closed: no friend's
game to anybody, and nothing at all to an account that has the library as its only right, as every link does.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

log = logging.getLogger("lantern_bridge.shares")

FILE = "shares.json"
SCHEMA = 1
#: Bridges this one gives to at most.
MOST = 8
#: Games chosen one by one for a bridge.
MOST_TITLES = 5000
#: What is shared, as the file says it.
NOTHING, EVERYTHING, SOURCES, GAMES = "nothing", "everything", "sources", "games"
WHAT = (NOTHING, EVERYTHING, SOURCES, GAMES)
#: Seconds without a word of a friend's bridge after which its games are set aside, and between two notes of it.
SILENCE, _NOTED = 30 * 86400.0, 6 * 3600.0


@dataclass(frozen=True, slots=True)
class Share:
    """What the bridge that has this account is given."""

    account: str
    name: str  # as a person called it
    what: str = NOTHING
    sources: frozenset[str] = frozenset()
    titles: frozenset[str] = frozenset()
    source: str = ""  # the source this same bridge is here, when each gives to the other
    made: float = 0.0
    friend: bool = True  # whether it is somebody else's; one's own is listed apart


@dataclass(frozen=True, slots=True)
class Readers:
    """Who sees the games of a friend's bridge."""

    everyone: bool = False
    accounts: frozenset[str] = frozenset()


NOBODY = Readers()


def _strings(value: object) -> frozenset[str]:
    return frozenset(x for x in value if isinstance(x, str)) if isinstance(value, list) else frozenset()


def _number(value: object) -> float:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0.0


class Shares:
    """``shares.json``. Shared by the settings' reloads; safe between threads."""

    def __init__(self, state_dir: Path) -> None:
        self.path = state_dir / FILE
        self._lock = threading.RLock()
        #: Why the file cannot be used (then nothing is shown that it might have closed), or None.
        self.locked: str | None = None
        self._document: dict[str, Any] = {}
        self._given: dict[str, dict[str, Any]] = {}  # account -> its entry as it is in the file, unknown keys included
        self._received: dict[str, dict[str, Any]] = {}  # source -> likewise
        self._shares: dict[str, Share] = {}
        self._readers: dict[str, Readers] = {}
        self._load()

    # -- the file --------------------------------------------------------------------------------------------

    def _load(self) -> None:
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as error:
            self._lock_out(f"it cannot be read ({type(error).__name__})")
            return
        document = document if isinstance(document, dict) else {}
        schema, given, received = document.get("schema"), document.get("given"), document.get("received")
        if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1:
            self._lock_out("it is not a file of shares")
            return
        if schema > SCHEMA:
            self._lock_out(f"it has schema {schema}, this version reads up to {SCHEMA}")
            return
        if not isinstance(given, list) or not isinstance(received, list):
            self._lock_out("it is not a file of shares")
            return
        self._document = {k: v for k, v in document.items() if k not in ("schema", "given", "received")}
        self._given = {r["account"]: r for r in given if isinstance(r, dict) and isinstance(r.get("account"), str)}
        self._received = {r["source"]: r for r in received if isinstance(r, dict) and isinstance(r.get("source"), str)}
        self._read()

    def _lock_out(self, why: str) -> None:
        self.locked = why
        log.error("%s is left as it is: %s; nothing is shared, and no friend's game is shown", self.path.name, why)

    def _read(self) -> None:
        self._shares = {
            account: Share(
                account,
                str(row.get("name") or account),
                row["what"] if row.get("what") in WHAT else NOTHING,
                _strings(row.get("sources")),
                _strings(row.get("titles")),
                str(row.get("source") or ""),
                _number(row.get("made")),
                row.get("friend") is not False,
            )
            for account, row in self._given.items()
        }
        self._readers = {
            source: Readers(row.get("everyone") is True, _strings(row.get("accounts")))
            for source, row in self._received.items()
        }

    def _write(self, given: dict[str, dict[str, Any]], received: dict[str, dict[str, Any]]) -> None:
        """Raises `OSError`: nothing is changed then."""
        if self.locked is not None:
            raise OSError(f"{self.path.name} is left as it is: {self.locked}")
        document = {
            **self._document,
            "schema": SCHEMA,
            "given": [given[k] for k in sorted(given)],
            "received": [received[k] for k in sorted(received)],
        }
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        try:
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as handle:
                json.dump(document, handle, indent=2, ensure_ascii=False)
            tmp.replace(self.path)
        finally:
            tmp.unlink(missing_ok=True)
        self._given, self._received = given, received
        self._read()

    # -- what is given ---------------------------------------------------------------------------------------

    def given(self) -> list[Share]:
        """The bridges this one gives to, by name."""
        with self._lock:
            return sorted(self._shares.values(), key=lambda s: (s.name.casefold(), s.account))

    def of(self, account: str | None) -> Share | None:
        """What this account is given when it is a bridge's; None for a person's."""
        return self._shares.get(account) if account else None

    def keep(self, share: Share) -> None:
        """Keeps a share, in the place of the one this account had."""
        with self._lock:
            row = {
                **self._given.get(share.account, {}),
                "account": share.account,
                "name": share.name,
                "what": share.what,
                "sources": sorted(share.sources),
                "titles": sorted(share.titles),
                "source": share.source or None,
                "made": round(share.made),
                "friend": share.friend,
            }
            self._write({**self._given, share.account: row}, self._received)

    def forget(self, account: str) -> None:
        """An account is gone: what it was given, and what it saw of others."""
        with self._lock:
            given = {k: v for k, v in self._given.items() if k != account}
            received = {
                source: {**row, "accounts": sorted(_strings(row.get("accounts")) - {account})}
                if account in _strings(row.get("accounts"))
                else row
                for source, row in self._received.items()
            }
            if given != self._given or received != self._received:
                self._write(given, received)

    def settle(self, accounts: Collection[str], sources: Collection[str]) -> None:
        """Forgets the accounts deleted and the sources removed while the bridge was off."""
        with self._lock:
            if self.locked is not None:
                return
            for account in {*self._given, *(a for r in self._readers.values() for a in r.accounts)} - set(accounts):
                self.forget(account)
            if gone := set(self._received) - set(sources):
                self._write(self._given, {k: v for k, v in self._received.items() if k not in gone})

    # -- what is received ------------------------------------------------------------------------------------

    def readers(self, source: str) -> Readers:
        """Who sees the games of this friend's bridge."""
        return self._readers.get(source, NOBODY)

    def show(self, source: str, readers: Readers) -> None:
        self._note(source, everyone=readers.everyone, accounts=sorted(readers.accounts))

    def heard(self, source: str, now: float | None = None) -> None:
        """A friend's bridge answered. Written a few times a day at most: thirty days are what counts."""
        now = time.time() if now is None else now
        with self._lock:
            if self.locked is None and not 0 <= now - self.last_heard(source) < _NOTED:
                self._note(source, heard=round(now))

    def last_heard(self, source: str) -> float:
        """When this friend's bridge last answered; 0 when it never did."""
        return _number(self._received.get(source, {}).get("heard"))

    def silent(self, source: str, now: float | None = None) -> bool:
        """Whether nothing was heard of this friend's bridge for so long that its games are set aside."""
        last = self.last_heard(source)
        return last > 0 and (time.time() if now is None else now) - last > SILENCE

    def forget_source(self, source: str) -> None:
        """A source left the settings, or is no friend's any more. What is given to that bridge stays."""
        with self._lock:
            if source in self._received:
                self._write(self._given, {k: v for k, v in self._received.items() if k != source})

    def _note(self, source: str, **what: Any) -> None:
        with self._lock:
            row = {**self._received.get(source, {}), "source": source, **what}
            self._write(self._given, {**self._received, source: row})


def named(name: str, taken: Iterable[str]) -> str:
    """The name of the account of a bridge a person called `name`: letters, digits and dashes, and nobody's yet."""
    import unicodedata

    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    made = "-".join("".join(c if c.isalnum() else " " for c in plain).split())[:48] or "bridge"
    used = {one.lower() for one in taken}
    return next(x for n in range(1, len(used) + 3) if (x := made if n == 1 else f"{made}-{n}") not in used)


def chosen(share: Share, what: str, sources: Iterable[str], offered: Mapping[str, object]) -> Share:
    """The share with another choice; the games picked one by one stay for the day they are the choice again."""
    return replace(share, what=what if what in WHAT else NOTHING, sources=frozenset(s for s in sources if s in offered))
