# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A message of the operators that also goes by e-mail to many (group_mail.py says to whom).

It may take days, since what people chose to get leaves within a share of the day. So its text is kept here once, sealed
as the letters are, with a row for each account it is for; a letter is only made when it can leave, one at a time
(`hand_over`). The row and the letter change together, so whatever stops the bridge in between, an account gets one.
What becomes of a letter is noted on its row by the file itself (the triggers of store.py), wherever it is decided.

What is kept is counted, never told by name: how many got it, wait, or will not get it. The text is erased as soon as
nobody waits for it; the rows go `KEEP_DAYS` days later, and with their account.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from lantern_bridge.mail.store import KEEP_DAYS, LEFT_OUT, MESSAGE, WAITING, Person, Store
from lantern_bridge.sealing import Sealer


@dataclass(frozen=True, slots=True)
class Mailing:
    """How far one is. `waiting`: not written to yet, or on their way. `out`: no longer to get it, since they stopped
    these messages, their address refuses them, or the message is gone. `stopped`: an operator ended it."""

    id: str
    made: float
    stopped: bool
    sent: int = 0
    waiting: int = 0
    failed: int = 0
    out: int = 0

    @property
    def total(self) -> int:
        return self.sent + self.waiting + self.failed + self.out

    @property
    def tried(self) -> int:
        """Those of whom it is known what became of it."""
        return self.total - self.waiting


class Mailings:
    """Beside the letters, in the same file. Raises as `Store` does."""

    def __init__(self, store: Store, sealer: Sealer) -> None:
        self.store, self.sealer = store, sealer
        self._last: tuple[str, dict[str, Any]] | None = None  # the last one read: the next letter is of the same one

    # -- writing -----------------------------------------------------------------------------------------------------

    def open(self, ident: str, content: dict[str, Any], *, goes_on: bool, now: float) -> None:
        """Before the message itself is written. The same one again stays as it was. `goes_on`: accounts may be added
        until `settle` hears that it ended."""
        sealed = self.sealer.seal(json.dumps(content, ensure_ascii=False), _about(ident))
        with self.store._write() as db:
            db.execute(
                "INSERT OR IGNORE INTO mailings (id, made, content, goes_on) VALUES (?, ?, ?, ?)",
                (ident, now, sealed, goes_on),
            )

    def drop(self, ident: str) -> None:
        """The message was not written after all: forgets it, unless it is for somebody already."""
        with self.store._write() as db:
            db.execute("DELETE FROM mailings WHERE id = ? AND ready = 0", (ident,))

    def address(self, ident: str, people: Iterable[Person], now: float) -> int:
        """These accounts get it; how many of them did not have it coming. Nobody is added to one that is complete, or
        that was stopped."""
        with self.store._write() as db:
            row = db.execute("SELECT ready, goes_on, content FROM mailings WHERE id = ?", (ident,)).fetchone()
            if row is None or row[2] is None or (row[0] and not row[1]):
                return 0
            added = db.executemany(
                "INSERT OR IGNORE INTO mailing_to (mailing, name, created, state, due) VALUES (?, ?, ?, ?, ?)",
                [(ident, who.name, who.created, WAITING, now) for who in people],
            ).rowcount
            db.execute("UPDATE mailings SET ready = 1 WHERE id = ?", (ident,))
            return max(added, 0)

    def stop(self, ident: str, now: float) -> bool:
        """Nobody else gets it. Whether there was anything to stop."""
        with self.store._write() as db:
            done = db.execute(
                "UPDATE mailings SET stopped = 1, goes_on = 0, content = NULL, over = ? "
                "WHERE id = ? AND content IS NOT NULL",
                (now, ident),
            ).rowcount
            if done:
                db.execute(
                    "DELETE FROM letters WHERE state = ? AND id IN (SELECT letter FROM mailing_to WHERE mailing = ?)",
                    (WAITING, ident),
                )
                db.execute(
                    "UPDATE mailing_to SET state = ? WHERE mailing = ? AND state = ?", (LEFT_OUT, ident, WAITING)
                )
            return bool(done)

    # -- one at a time -----------------------------------------------------------------------------------------------

    def next(self, now: float) -> tuple[str, Person] | None:
        """Whose turn it is, the oldest message first."""
        rows = self.store._read(
            "SELECT t.mailing, t.name, t.created FROM mailing_to t JOIN mailings m ON m.id = t.mailing "
            "WHERE t.state = ? AND t.due <= ? ORDER BY m.made, t.due, t.name LIMIT 1",
            (WAITING, now),
        )
        return (str(rows[0][0]), Person(str(rows[0][1]), str(rows[0][2]))) if rows else None

    def leave_out(self, ident: str, who: Person) -> None:
        self._note(ident, who, LEFT_OUT, None)

    def later(self, ident: str, who: Person, due: float) -> None:
        self._note(ident, who, WAITING, due)

    def _note(self, ident: str, who: Person, state: str, due: float | None) -> None:
        with self.store._write() as db:
            db.execute(
                "UPDATE mailing_to SET state = ?, due = coalesce(?, due) "
                "WHERE mailing = ? AND name = ? AND created = ? AND state = ?",
                (state, due, ident, who.name, who.created, WAITING),
            )

    def hand_over(self, ident: str, who: Person, letter: str, content: str, *, now: float, until: float) -> bool:
        """The letter of an account, in the queue and on its row at once. False when it is no longer to get one."""
        with self.store._write() as db:
            done = db.execute(
                "UPDATE mailing_to SET state = 'going', letter = ? WHERE mailing = ? AND name = ? AND created = ? "
                "AND state = ?",
                (letter, ident, who.name, who.created, WAITING),
            ).rowcount
            if done:
                db.execute(
                    "INSERT INTO letters (id, kind, name, created, state, made, next_at, until, content) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (letter, MESSAGE, who.name, who.created, WAITING, now, now, until, content),
                )
            return bool(done)

    def withdrawn(self, letter: str) -> bool:
        """Takes a letter back when its message was stopped while it was on its way, and could not leave then."""
        with self.store._write() as db:
            return bool(
                db.execute(
                    "DELETE FROM letters WHERE id = ? AND state = ? AND EXISTS (SELECT 1 FROM mailing_to t JOIN mailings m "
                    "ON m.id = t.mailing WHERE t.letter = letters.id AND m.content IS NULL)",
                    (letter, WAITING),
                ).rowcount
            )

    def content(self, ident: str) -> dict[str, Any] | None:
        """What it says; None once it is over, or when the bridge can no longer read it."""
        rows = self.store._read("SELECT content FROM mailings WHERE id = ?", (ident,))
        if not rows or rows[0][0] is None:
            return None
        if self._last is None or self._last[0] != ident:
            text = self.sealer.open(str(rows[0][0]), _about(ident))
            if text is None:
                return None
            self._last = ident, json.loads(text)
        return self._last[1]

    def live(self) -> list[str]:
        """Those that still have something to send, or may."""
        return [str(i) for (i,) in self.store._read("SELECT id FROM mailings WHERE content IS NOT NULL")]

    # -- what became of them -------------------------------------------------------------------------------------------

    def every(self, idents: Sequence[str] | None = None) -> dict[str, Mailing]:
        """The last one first; `idents`: only these."""
        some = "" if idents is None else f"WHERE m.id IN ({','.join('?' * len(idents))})"
        rows = self.store._read(
            "SELECT m.id, m.made, m.stopped, sum(t.state = 'sent'), sum(t.state IN ('waiting', 'going')), "  # noqa: S608
            "sum(t.state = 'failed'), sum(t.state = 'out') FROM mailings m LEFT JOIN mailing_to t ON t.mailing = m.id "
            f"{some} GROUP BY m.id ORDER BY m.made DESC",
            tuple(idents or ()),
        )
        found = {}
        for ident, made, stopped, *counts in rows:
            sums = [int(str(n or 0)) for n in counts]
            found[str(ident)] = Mailing(str(ident), float(str(made)), bool(stopped), *sums)
        return found

    def waiting(self, before: float | None = None) -> int:
        """How many accounts wait; `before`: for what was sent before that moment."""
        rows = self.store._read(
            "SELECT count(*) FROM mailing_to t JOIN mailings m ON m.id = t.mailing WHERE t.state = ? AND m.made < ?",
            (WAITING, float("inf") if before is None else before),
        )
        return int(str(rows[0][0])) if rows else 0

    def of(self, who: Person) -> list[float]:
        """When the messages this account still waits for were sent."""
        rows = self.store._read(
            "SELECT m.made FROM mailing_to t JOIN mailings m ON m.id = t.mailing "
            "WHERE t.name = ? AND t.created = ? AND t.state = ? ORDER BY m.made",
            (who.name, who.created, WAITING),
        )
        return [float(str(row[0])) for row in rows]

    def settle(self, going_on: Collection[str], now: float) -> None:
        """Erases the text of those that are complete, and what is old. `going_on`: the messages that may still reach
        other accounts."""
        with self.store._write() as db:
            for (ident,) in db.execute("SELECT id FROM mailings WHERE goes_on = 1").fetchall():
                if ident not in going_on:
                    db.execute("UPDATE mailings SET goes_on = 0 WHERE id = ?", (ident,))
            db.execute(
                "UPDATE mailings SET content = NULL, over = ? WHERE content IS NOT NULL AND goes_on = 0 "
                "AND (ready = 1 OR made < ?) AND NOT EXISTS (SELECT 1 FROM mailing_to t WHERE t.mailing = mailings.id "
                "AND t.state IN ('waiting', 'going'))",
                (now, now - 86400),  # one whose message was never written is no use after a day
            )
            old = now - KEEP_DAYS * 86400
            db.execute("DELETE FROM mailing_to WHERE mailing IN (SELECT id FROM mailings WHERE over < ?)", (old,))
            db.execute("DELETE FROM mailings WHERE over < ?", (old,))


def _about(ident: str) -> str:
    return f"mail:mailing:{ident}"
