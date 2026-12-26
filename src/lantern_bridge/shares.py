# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What this bridge shares with other bridges, and who sees here what a friend's bridge shares with it.

**What is given.** Another bridge is let in as a console is, with an account made for it, which only has the right to
see the library. What it sees of it is chosen here: everything, the games of some sources, or games one by one (their
updates and their DLC follow). Nothing until somebody chose. `sight` turns the choice into what each route shows.

**What is received.** The games of a friend's bridge (`LanternSource.friend`) are seen by nobody at first but the
operators, then by everybody here, or by the accounts chosen. Those of one's own bridges are everybody's.

**How much.** What each bridge takes is counted by month, by the clock of this machine, and may have a limit: past it
its downloads are refused until the next one begins, and the rest goes on.

**What is asked.** The games an operator asked of a friend's bridge, and what it answered (`asking`).

``shares.json`` (0600, `schema` 1) holds all of it, and when each friend's bridge was last heard of. A file that cannot
be read, or comes from a newer version, is left as it is, and nothing is then shown that it might have closed: no
friend's game to anybody, and nothing at all to an account that has the library as its only right, as every link does.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from lantern_bridge.config import CACHE_GIB

log = logging.getLogger("lantern_bridge.shares")

FILE = "shares.json"
SCHEMA = 1
#: Bridges this one gives to at most.
MOST = 8
#: Games chosen one by one for a bridge.
MOST_TITLES = 5000
#: Games asked of one bridge at once.
MOST_ASKED = 50
#: The largest limit of a month, in GiB.
MOST_GIB = CACHE_GIB
#: What is shared, as the file says it.
NOTHING, EVERYTHING, SOURCES, GAMES = "nothing", "everything", "sources", "games"
WHAT = (NOTHING, EVERYTHING, SOURCES, GAMES)
#: Seconds without a word of a friend's bridge after which its games are set aside, and between two notes of it.
SILENCE, _NOTED = 30 * 86400.0, 6 * 3600.0
#: Seconds between two writings of what the bridges take.
_WRITTEN = 60.0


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
    monthly_gib: int = 0  # what it may take in a month; 0: as much as it wants


@dataclass(frozen=True, slots=True)
class Readers:
    """Who sees the games of a friend's bridge."""

    everyone: bool = False
    accounts: frozenset[str] = frozenset()


NOBODY = Readers()


@dataclass(frozen=True, slots=True)
class Asked:
    """A game asked of a friend's bridge."""

    title_id: str
    name: str
    at: float  # when somebody asked it
    status: str = ""  # what it answered: `open`, `done` or `declined`; empty: it was not told yet
    reason: str = ""  # its word, when it declined


@dataclass(frozen=True, slots=True)
class Volume:
    """What a bridge took of this one, in bytes."""

    month: int = 0
    before: int = 0  # the month before
    limit: int = 0  # of a month; 0: none

    @property
    def spent(self) -> bool:
        return 0 < self.limit <= self.month


def month_of(now: float, back: int = 0) -> str:
    """`2026-12`, by the clock of this machine; `back`: so many months before."""
    there = datetime.fromtimestamp(now)
    year, month = divmod(there.year * 12 + there.month - 1 - back, 12)
    return f"{year:04}-{month + 1:02}"


def next_month(now: float) -> float:
    """When the month after this one begins."""
    there = datetime.fromtimestamp(now)
    year, month = divmod(there.year * 12 + there.month, 12)
    return datetime(year, month + 1, 1).timestamp()


def _strings(value: object) -> frozenset[str]:
    return frozenset(x for x in value if isinstance(x, str)) if isinstance(value, list) else frozenset()


def _number(value: object) -> float:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0.0


def _asked(value: object) -> dict[str, Asked]:
    rows = (
        [r for r in value if isinstance(r, dict) and isinstance(r.get("title_id"), str)]
        if isinstance(value, list)
        else []
    )
    return {
        r["title_id"]: Asked(
            r["title_id"],
            str(r.get("name") or ""),
            _number(r.get("at")),
            str(r.get("status") or ""),
            str(r.get("reason") or ""),
        )
        for r in rows
    }


def _whole(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _months(value: object) -> dict[str, int]:
    return {k: _whole(v) for k, v in value.items()} if isinstance(value, dict) else {}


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
        self._wanted: dict[str, dict[str, Asked]] = {}
        self._meter = threading.Lock()  # held for nothing else than a sum: the loop that sends the files takes it
        self._taken: dict[tuple[str, str], int] = {}  # (account, month) -> bytes that are not in the file yet
        self._wrote = -_WRITTEN  # when they were written last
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
                _whole(row.get("monthly_gib")),
            )
            for account, row in self._given.items()
        }
        self._readers = {
            source: Readers(row.get("everyone") is True, _strings(row.get("accounts")))
            for source, row in self._received.items()
        }
        self._wanted = {source: _asked(row.get("asked")) for source, row in self._received.items()}

    def _write(
        self,
        given: dict[str, dict[str, Any]],
        received: dict[str, dict[str, Any]],
        counted: Mapping[tuple[str, str], int] | None = None,
    ) -> None:
        """Raises `OSError`: nothing is changed then. `counted`: the bytes that are in `given` from now on."""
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
        with self._meter:
            self._given, self._received = given, received
            for one, count in (counted or {}).items():
                if (left := self._taken.get(one, 0) - count) > 0:
                    self._taken[one] = left
                else:
                    self._taken.pop(one, None)
        self._read()

    # -- what is given ---------------------------------------------------------------------------------------

    def given(self) -> list[Share]:
        """The bridges this one gives to, by name."""
        with self._lock:
            return sorted(self._shares.values(), key=lambda s: (s.name.casefold(), s.account))

    def of(self, account: str | None) -> Share | None:
        """What this account is given when it is a bridge's; None for a person's."""
        return self._shares.get(account) if account else None

    def accounts(self) -> frozenset[str]:
        """The accounts that are bridges."""
        return frozenset(self._shares)

    def close(self) -> None:
        """The bridge stops."""
        self.note_volumes(now_too=True)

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
                "monthly_gib": share.monthly_gib,
            }
            self._write({**self._given, share.account: row}, self._received)

    def forget(self, account: str) -> None:
        """An account is gone: what it was given, and what it saw of others."""
        with self._meter:
            for one in [one for one in self._taken if one[0] == account]:
                del self._taken[one]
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

    # -- how much it takes -----------------------------------------------------------------------------------

    def took(self, account: str, count: int) -> None:
        """These bytes left for a bridge. Called for each piece, by the loop that sends them."""
        if account in self._shares:
            one = account, month_of(time.time())
            with self._meter:
                self._taken[one] = self._taken.get(one, 0) + count

    def meter(self, account: str) -> Callable[[int], bool] | None:
        """Counts what a file being sent to a bridge takes, and says after each piece whether it may go on: not once
        its link is cut, nor once it had its month. None for whoever is no linked bridge."""
        if account not in self._shares:
            return None

        def count(size: int) -> bool:
            self.took(account, size)
            return account in self._shares and self.spent(account) is None

        return count

    def volume(self, account: str) -> Volume:
        now, share = time.time(), self._shares.get(account)
        this, last = month_of(now), month_of(now, 1)
        with self._meter:  # `note_volumes` moves what is counted from one to the other under it
            kept = _months(self._given.get(account, {}).get("took"))
            month, before = (kept.get(m, 0) + self._taken.get((account, m), 0) for m in (this, last))
        return Volume(month, before, share.monthly_gib << 30 if share is not None else 0)

    def spent(self, account: str | None) -> float | None:
        """When this bridge may download again, once it had what it may take in a month; None while it may."""
        share = self.of(account)
        if share is None or not share.monthly_gib or not self.volume(share.account).spent:
            return None
        return next_month(time.time())

    def note_volumes(self, *, now_too: bool = False) -> None:
        """Writes down what was taken since the last time, a minute ago at least unless `now_too`; the months before the
        last one are forgotten."""
        with self._lock:
            if self.locked is not None or not self._taken:
                return
            if not now_too and time.monotonic() - self._wrote < _WRITTEN:
                return
            self._wrote = time.monotonic()
            now = time.time()
            months = month_of(now), month_of(now, 1)
            with self._meter:
                counted = dict(self._taken)
            given = dict(self._given)
            for account in {account for account, _ in counted} & given.keys():
                kept = _months(given[account].get("took"))
                took = {m: n for m in months if (n := kept.get(m, 0) + counted.get((account, m), 0))}
                given[account] = {**given[account], "took": took}
            try:
                self._write(given, self._received, counted)
            except OSError as error:  # what is counted stays so, and is written the next time
                log.warning("what the linked bridges took could not be written: %s", error)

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

    def asked(self, source: str) -> dict[str, Asked]:
        """What was asked of this friend's bridge, by title id."""
        return dict(self._wanted.get(source, {}))

    def owed(self, source: str) -> bool:
        """Whether this friend's bridge still has to be told that what was asked changed."""
        return self._received.get(source, {}).get("owed") is True

    def ask(self, source: str, title_id: str, name: str) -> bool:
        """Notes a game to ask of a friend's bridge; False when that many wait there already."""
        with self._lock:
            asked = self.asked(source)
            if title_id not in asked and len(asked) >= MOST_ASKED:
                return False
            if title_id not in asked:
                self._note_asked(source, {**asked, title_id: Asked(title_id, name, round(time.time()))}, owed=True)
            return True

    def keep_asked(self, source: str, titles: Collection[str]) -> None:
        """Asks for none but these any more."""
        with self._lock:
            asked = self.asked(source)
            left = {k: v for k, v in asked.items() if k in titles}
            if left != asked:
                self._note_asked(source, left, owed=True)

    def answered(self, source: str, told: Collection[str], said: Mapping[str, tuple[str, str]]) -> None:
        """What a friend's bridge answered, once it was told that these games are asked of it."""
        with self._lock:
            asked = self.asked(source)
            now = {k: replace(v, status=said[k][0], reason=said[k][1]) if k in said else v for k, v in asked.items()}
            owed = asked.keys() != set(told)  # somebody asked for another one, or took one back, meanwhile
            if now != asked or owed != self.owed(source):
                self._note_asked(source, now, owed=owed)

    def _note_asked(self, source: str, asked: Mapping[str, Asked], *, owed: bool) -> None:
        rows = self._received.get(source, {}).get("asked")
        before = {r.get("title_id"): r for r in rows if isinstance(r, dict)} if isinstance(rows, list) else {}
        self._note(source, asked=[{**before.get(k, {}), **asdict(asked[k])} for k in sorted(asked)], owed=owed)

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
