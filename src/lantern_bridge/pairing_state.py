# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Where a pairing stands, for the pages that follow one: waiting, its code typed here, approved, taken by the
console, refused, expired (SPEC.md § 5.2, "While it waits").

The SDK's desk keeps a pairing until its console collects the token, and says nothing of one that is over but to the
console itself. A page that just approved a pairing wants to see it through: `Followed` remembers, for a code's life
and in memory only, the pairings a signed-in person looked at, and reads each one's state from the desk. Nothing
here decides anything: approving and refusing stay the desk's.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

from lantern.server.pairing import PairingDesk, Pending

from lantern_bridge.telemetry import SECTION_NAMES, USE_NAMES

#: Every state a page shows, in the order a pairing goes through them; the last three end it.
STATES = ("waiting", "seen", "approved", "taken", "refused", "expired", "ended")
OVER = ("taken", "refused", "expired", "ended")
_MOST = 512  # pairings followed at once: the desk itself holds no more


@dataclass(frozen=True, slots=True)
class Standing:
    """What a page shows of a pairing: `left`, the seconds left to its code, 0 once it is over; `total`, a code's
    whole life, for the dial."""

    id: str
    device: str
    state: str
    left: int
    total: int
    agreed: tuple[str, ...] = ()
    agreed_services: tuple[str, ...] = ()

    @property
    def over(self) -> bool:
        return self.state in OVER

    def document(self) -> dict[str, object]:
        return {"state": self.state, "left": self.left}


@dataclass(slots=True)
class _Kept:
    poll: str
    device: str
    agreed: tuple[str, ...]
    agreed_services: tuple[str, ...]
    until: float  # by the desk's clock: when its code ends
    viewers: set[str]
    decided: str | None = None  # approved, refused
    end: str | None = None


#: Seconds without a poll after which the pages no longer list a request: its console asks every `interval` seconds
#: (5) while it shows the code, so it left that screen or asked for a new code.
QUIET = 45


def listed(desk: PairingDesk | None) -> list[Pending]:
    """The pairings to show as waiting: those whose console still asks. The others are only left out of the lists,
    never cancelled: their code still works when typed, and one that polls again is back. A new request cannot be
    told from another device's by what it says (a console makes a new key at each pairing), and only the holder of
    its secret poll address can keep one listed, so nobody hides another's."""
    if desk is None:
        return []
    now = desk.clock()

    def last(entry: Pending) -> float:
        return entry.polled if entry.polled is not None else entry.until - desk.expires

    return [e for e in desk.waiting() if now - last(e) <= max(QUIET, 3 * e.interval)]


class Followed:
    """The pairings the pages follow. `viewer` names who looked: an account's name, or "" for the operators, who
    see them all."""

    def __init__(self) -> None:
        self._kept: dict[str, _Kept] = {}
        self._lock = threading.Lock()

    def look(self, desk: PairingDesk, entry: Pending, viewer: str = "") -> Standing:
        """Remembers that `viewer` saw this pairing, and says where it stands."""
        now = desk.clock()
        with self._lock:
            for gone in [i for i, k in self._kept.items() if k.until + desk.expires <= now]:
                del self._kept[gone]
            kept = self._kept.get(entry.id)
            if kept is None and len(self._kept) < _MOST:
                kept = self._kept[entry.id] = _Kept(
                    entry.poll, entry.device, entry.agreed, entry.agreed_services, entry.until, set()
                )
            if kept is not None:
                kept.viewers.add(viewer)
        return self._read(desk, entry.id, kept) if kept is not None else _standing(desk, entry)

    def decided(self, pairing_id: str, how: str) -> None:
        """A page approved or refused it: what its end will be said to have been."""
        with self._lock:
            if (kept := self._kept.get(pairing_id)) is not None:
                kept.decided = how

    def stand(self, desk: PairingDesk, pairing_id: str, viewer: str = "") -> Standing | None:
        """Where a pairing that `viewer` looked at stands; None for another, or one long over."""
        with self._lock:
            kept = self._kept.get(pairing_id)
        if kept is None or not ({viewer, ""} & kept.viewers if viewer == "" else viewer in kept.viewers):
            return None
        return self._read(desk, pairing_id, kept)

    def _read(self, desk: PairingDesk, pairing_id: str, kept: _Kept) -> Standing:
        entry = desk.peek(kept.poll)
        with self._lock:
            if entry is None:
                if kept.end is None:  # gone from the desk: collected, told of its refusal, or its code ended
                    late = desk.clock() >= kept.until
                    kept.end = {"approved": "taken", "refused": "refused"}.get(
                        kept.decided or "", "expired" if late else "ended"
                    )
                    if kept.decided == "approved" and late:
                        kept.end = "ended"  # nobody saw the console take it before the code's end
                return Standing(
                    pairing_id, kept.device, kept.end, 0, int(desk.expires), kept.agreed, kept.agreed_services
                )
            if entry.state in ("approved", "refused"):
                kept.decided = entry.state
        return _standing(desk, entry)


def _standing(desk: PairingDesk, entry: Pending) -> Standing:
    state = entry.state if entry.state in ("approved", "refused") else "seen" if entry.seen else "waiting"
    left = 0 if state == "refused" else desk.left(entry)
    return Standing(entry.id, entry.device, state, left, int(desk.expires), entry.agreed, entry.agreed_services)


def names(choices: tuple[str, ...]) -> list[str]:
    """The choices a console's user agreed to, in the words of the pages (translated there)."""
    return [SECTION_NAMES.get(c) or USE_NAMES.get(c, c) for c in choices]


#: The services of spec § 5.12 that may be required, in the words of the pages.
SERVICE_NAMES = {"app_backups": "App backups", "saves": "Game saves"}


def service_names(services: tuple[str, ...]) -> list[str]:
    """The required services a console's user agreed to, in the words of the pages (translated there)."""
    return [SERVICE_NAMES.get(s, s) for s in services]
