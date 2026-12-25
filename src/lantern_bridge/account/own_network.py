# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The network activity of an account, for its own page: how much its consoles took, how fast, and what of this server
held them back, by hour over a day or by day beyond (diary.py keeps it, for as long as the rest of the activity).

It says only what the bridge sees of it. What slows a console at home is not known here: the console says it, when its
user agreed to share it (speeds.py, the page *Telemetry*)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

from lantern.server.accounts import User

from lantern_bridge.account.diary import DAY, HOUR, Diary, Hour
from lantern_bridge.network import OWN, Network

#: The periods of the page: its name in the address -> days; `all` is as many as the activity is kept.
PERIODS = {"day": 1, "week": 7, "all": 0}
#: Minutes under which nothing is said of what held the downloads back.
ENOUGH = 5


@dataclass(frozen=True, slots=True)
class Bar:
    at: int
    sent: int
    held: bool  # something here held the downloads back for half of the time or more


@dataclass(slots=True)
class Total:
    """What one console took, or all of them."""

    name: str = ""
    sent: int = 0
    busy: float = 0.0
    minutes: Counter[str] = field(default_factory=Counter)
    usual: float | None = None  # its usual speed here, bytes a second

    def add(self, hour: Hour) -> None:
        self.sent += hour.sent
        self.busy += hour.busy
        self.minutes.update(hour.held)

    @property
    def rate(self) -> float:
        """Bytes a second while it downloads."""
        return self.sent / self.busy if self.busy >= 1 else 0.0

    @property
    def verdict(self) -> str:
        """What held it back the most, one of `OWN`; `free` when nothing did for long, empty when nobody can say."""
        judged = self.minutes.total()
        if judged < ENOUGH:
            return ""
        held = {cause: self.minutes[cause] for cause in OWN if self.minutes[cause]}
        return max(held, key=lambda cause: held[cause]) if sum(held.values()) * 2 >= judged else "free"

    @property
    def held(self) -> float:
        """The part of its time something here held it back."""
        judged = self.minutes.total()
        return sum(self.minutes[cause] for cause in OWN) / judged if judged else 0.0


@dataclass(frozen=True, slots=True)
class Activity:
    bars: Sequence[Bar]
    whole: Total
    consoles: Sequence[Total]  # the one that took the most first

    @property
    def peak(self) -> int:
        return max(bar.sent for bar in self.bars)


def offered(kept: int) -> list[tuple[str, int]]:
    """The periods there is something to say of, each with its days."""
    return [(name, days or kept) for name, days in PERIODS.items() if name == "day" or (days or 8) <= kept]


def asked(period: str, kept: int) -> str:
    return period if period in dict(offered(kept)) else "day"


def read(diary: Diary, network: Network | None, user: User, period: str, now: float) -> Activity:
    days = dict(offered(diary.kept_days)).get(period, 1)
    step, count = (HOUR, 24) if period == "day" else (DAY, days)
    first = (int(now) // step - count + 1) * step
    bars = [Total() for _ in range(count)]
    whole, consoles = Total(), dict[str, Total]()
    for hour in diary.hours(user.name, user.created, first):
        place = (hour.at - first) // step
        if place >= count:  # the clock was put back
            continue
        console = consoles.setdefault(hour.device_id, Total())
        console.name = hour.device
        for total in (bars[place], whole, console):
            total.add(hour)
    for device_id, console in consoles.items():
        usual = network.usual(f"device:{device_id}") if network is not None else None
        console.usual = usual.rate if usual is not None else None
    return Activity(
        [Bar(first + n * step, bar.sent, bar.held >= 0.5) for n, bar in enumerate(bars)],
        whole,
        sorted(consoles.values(), key=lambda one: -one.sent),
    )
