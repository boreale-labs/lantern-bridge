# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the page of one game says to a person, beside its sheet: where the game stands on each of their consoles, what
those lack, and what a console would take of this server and of its own room.

A console is known from what it says itself: the telemetry its person agreed to, else the list of installed games it
keeps with the account (spec § 20.2). One that says neither is only counted, and what it downloaded here is told from
the person's own activity. Everything is read among the consoles of the account that signed in.

A person may have a thousand consoles: those with something to do come first, a few are shown, and the others are
folded or counted.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from lantern.models import App
from lantern.server.accounts import Device
from lantern.server.line import QueuePlace
from lantern.sync import Item as Synced

from lantern_bridge.account.diary import Line
from lantern_bridge.arrivals import game_of
from lantern_bridge.catalog import FileInfo, TitleInfo
from lantern_bridge.history import History
from lantern_bridge.identify import edition_title
from lantern_bridge.telemetry import MODELS, Item, Sheet

#: Consoles shown at once, and those that unfold after them; beyond, they are only counted.
SHOWN, UNFOLDED = 5, 60
KINDS = ("base", "update", "dlc")


@dataclass(frozen=True, slots=True)
class Part:
    """The game, its newest update, or its add-ons, as this server gives them."""

    kind: str
    count: int  # add-ons; 1 for the others
    version: str  # as a page reads it (`words.version`); empty for add-ons
    size: int  # to download
    room: int  # on the console, `exact` or at least
    exact: bool
    day: str  # when it came here; empty when nobody noted it
    system: str | None = None  # the oldest system its package asks for, when it says one


@dataclass(frozen=True, slots=True)
class Offer:
    """What this server has of a game."""

    parts: tuple[Part, ...]
    code: int  # its newest version
    addons: frozenset[str]
    system: str | None  # the oldest system that runs all of it
    system_exact: bool
    newer: int | None  # a version that is out, and not here

    @property
    def size(self) -> int:
        return sum(p.size for p in self.parts)

    @property
    def shares(self) -> list[tuple[str, int, int]]:
        """The share of each in a drawing 1000 wide: its kind, where it starts and how wide it is."""
        out, at = [], 0
        for p in self.parts:
            end = at + p.size
            out.append((p.kind, 1000 * at // max(self.size, 1), max(1000 * p.size // max(self.size, 1), 6)))
            at = end
        return out

    @property
    def room(self) -> int:
        return sum(p.room for p in self.parts)

    @property
    def exact(self) -> bool:
        return all(p.exact for p in self.parts)

    @property
    def update(self) -> Part | None:
        """The update, when it is not all there is: what a console that has the game takes."""
        found = next((p for p in self.parts if p.kind == "update"), None)
        return found if len(self.parts) > 1 else None


@dataclass(slots=True)
class Console:
    """One of the person's consoles, for this game."""

    id: str
    name: str
    version: str | None = None  # as a page reads it; None: it does not say that it has the game
    late: bool = False  # this server has a version beyond it
    lacks: int = 0  # the add-ons that are here and not there, once it said which it has
    minutes: int = 0  # played in the last `weeks`
    weeks: int = 0
    coming: bool = False  # sent there from these pages
    place: QueuePlace | None = None  # in the waiting line, for this game
    there: bool = True  # whether the line hears it
    took: str | None = None  # when it last downloaded it here
    system: str | None = None  # the system it says it runs
    needs: tuple[str, str] | None = None  # the part it would take that asks for a newer one, and which
    removable: bool = False  # the update asks for a newer system and the game does not: without it, the game runs

    @property
    def rank(self) -> int:
        """What there is to do first, then what is under way, then what is as it should be."""
        if self.place is not None:
            return 0
        return 1 if self.late else 2 if self.coming else 3 if self.lacks or self.needs else 4 if self.version else 5


@dataclass(slots=True)
class Consoles:
    rows: list[Console] = field(default_factory=list)  # those this game has something to do with
    without: int = 0  # they say what they have, and it is not among it
    silent: int = 0  # they say nothing of what they have

    @property
    def forced(self) -> bool:
        """Whether one of them would take something its system is too old for."""
        return any(c.needs for c in self.rows)

    @property
    def removable(self) -> bool:
        """Whether one of them runs the game but not its update, installed or not."""
        return any(c.removable for c in self.rows)

    @property
    def have(self) -> int:
        return sum(c.version is not None for c in self.rows)

    @property
    def late(self) -> list[Console]:
        return [c for c in self.rows if c.late]

    @property
    def shown(self) -> list[Console]:
        return self.rows[:SHOWN]

    @property
    def folded(self) -> list[Console]:
        return self.rows[SHOWN : SHOWN + UNFOLDED]

    @property
    def more(self) -> int:
        """Those that are only counted."""
        return max(len(self.rows) - SHOWN - UNFOLDED, 0)


def title_of(app_id: str) -> str | None:
    """The game an application belongs to, an add-on included; None for what is not an application's id."""
    if (title := game_of(app_id)) is not None:
        return title
    try:
        number = int(app_id, 16)
    except ValueError:
        return None
    return f"{(number & ~0xFFF) - 0x1000:016X}" if len(app_id) == 16 and number >= 0x1000 else None


def dotted(version: str) -> tuple[int, ...]:
    """A dotted version as numbers, to compare; empty when it is not one."""
    parts = version.split(".")
    return tuple(int(n) for n in parts) if all(n.isdecimal() for n in parts) else ()


def _highest(files: Iterable[FileInfo]) -> FileInfo | None:
    """The file that asks for the newest system, among those that say one."""
    return max((f for f in files if f.system and dotted(f.system)), key=lambda f: dotted(f.system or ""), default=None)


def too_old(offered: Offer, have: str, kinds: Collection[str] = KINDS) -> tuple[str, str] | None:
    """Among the parts a console on system `have` would take, the one that asks for the newest system it does not
    run: (kind, version). None when it runs them all, or when one side says nothing."""
    if not (mine := dotted(have)):
        return None
    above = [
        (p.kind, p.system)
        for p in offered.parts
        if p.kind in kinds and p.system is not None and dotted(p.system) > mine
    ]
    return max(above, key=lambda one: dotted(one[1]), default=None)


def _without_update(offered: Offer, have: str) -> bool:
    """Whether a console on system `have` runs the game and not its update. False when the game does not say what
    it asks for."""
    base = next((p.system for p in offered.parts if p.kind == "base"), None)
    mine = dotted(have)
    return bool(mine and base and dotted(base) <= mine and too_old(offered, have, ("update",)))


def systems(
    sheets: Iterable[tuple[str, Sheet]], devices: Iterable[Device], platform: Collection[str]
) -> dict[str, str]:
    """By device, the system its apps said it runs: the newest, when several say one. Only Switch consoles: another
    machine numbers its systems otherwise."""
    known = {d.id for d in devices}
    out: dict[str, str] = {}
    for ident, sheet in sheets:
        switch = sheet.model in MODELS.values() or (sheet.model is None and ident in platform)
        if ident in known and switch and sheet.version and dotted(sheet.version) > dotted(out.get(ident, "0")):
            out[ident] = sheet.version
    return out


def installed(items: Iterable[Synced]) -> set[str]:
    """The games the consoles keep with the account as installed."""
    out: set[str] = set()
    for item in items:
        apps = item.value.get("apps") if isinstance(item.value, dict) else None
        for app in apps if isinstance(apps, list) else ():
            ident = app.get("app_id") if isinstance(app, dict) else None
            if isinstance(ident, str) and (title := game_of(ident)) is not None:
                out.add(title)
    return out


def _newest(files: Iterable[FileInfo]) -> dict[str, FileInfo]:
    """The newest file of each application, among those a console can take."""
    out: dict[str, FileInfo] = {}
    for f in files:
        if f.served and f.sha256 and ((held := out.get(f.app_id)) is None or f.version > held.version):
            out[f.app_id] = f
    return out


def offer(title: TitleInfo, apps: Iterable[App], history: History) -> Offer:
    """`title`: the game as the account may see it. `apps`: those of the library."""
    known = {a.id: a for a in apps if a.title_id == title.title_id}
    newest = {kind: _newest(f for f in title.files if f.type == kind) for kind in KINDS}
    # A game and its Switch 2 Edition are two bases of one title: a console takes one, counted as the game.
    games = {k: f for k, f in newest["base"].items() if edition_title(k) is None}
    newest["base"] = games or newest["base"]
    base = max((f.version for f in newest["base"].values()), default=-1)
    newest["update"] = {k: f for k, f in newest["update"].items() if f.version > base}
    parts, files = list[Part](), list[FileInfo]()
    for kind, found in newest.items():
        if not found:
            continue
        files += found.values()
        rooms = [
            app.installed_size if (app := known.get("a_" + (f.sha256 or "")[:12])) is not None else None
            for f in found.values()
        ]
        top = max(found.values(), key=lambda f: f.version)
        dates = [at for f in found.values() if (at := history.arrival(f.app_id, f.version)) is not None]
        parts.append(
            Part(
                kind,
                len(found) if kind == "dlc" else 1,
                "" if kind == "dlc" else top.version_name or f"v{top.version}",
                sum(f.size for f in found.values()),
                sum(f.size if room is None else room for f, room in zip(found.values(), rooms, strict=True)),
                None not in rooms,
                datetime.fromtimestamp(max(dates)).strftime("%Y-%m-%d") if dates else "",
                asks.system if (asks := _highest(found.values())) is not None else None,
            )
        )
    needs = _highest(files)
    return Offer(
        tuple(parts),
        title.latest,
        frozenset(newest["dlc"]),
        needs.system if needs is not None else None,
        needs is not None and needs.system_exact,
        title.known.version if title.known is not None and title.update_exists else None,
    )


def _synced(items: Iterable[Synced], title_id: str) -> dict[str, tuple[int | None, set[str]]]:
    """By device, what it keeps with the account of the games installed there: the version of this one, None when it
    is not there, and its add-ons."""
    out: dict[str, tuple[int | None, set[str]]] = {}
    for item in items:
        value = item.value
        apps = value.get("apps") if isinstance(value, dict) and value.get("platform") == "switch" else None
        if not isinstance(apps, list):
            continue
        code: int | None = None
        addons: set[str] = set()
        for app in apps:
            ident, version = (app.get("app_id"), app.get("version_code")) if isinstance(app, dict) else (None, None)
            if not isinstance(ident, str) or title_of(ident) != title_id:
                continue
            if game_of(ident) is None:
                addons.add(ident)
            else:
                code = max(code or 0, version if isinstance(version, int) else 0)
        out[item.key] = code, addons
    return out


def consoles(
    title_id: str,
    offered: Offer,
    devices: Sequence[Device],
    sheets: Iterable[tuple[str, Sheet]],
    installed: Iterable[Synced],
    *,
    names: Mapping[int, str],
    platform: Collection[str],
    coming: Collection[str] = (),
    places: Mapping[str, tuple[bool, QueuePlace]] | None = None,
    lines: Iterable[Line] = (),
) -> Consoles:
    """Where the game stands on the consoles of a person.

    A console that would have to take a part asking for a newer system than the one it says it runs is told so
    (`needs`), and listed even when it has nothing of the game.

    `sheets`: what their apps said, each with the id of its device; `installed`: what they keep with the account;
    `names`: how the game writes its versions; `platform`: the devices known to be consoles, for those that say
    nothing; `coming`: those the game was sent to; `places`: those that wait for it; `lines`: the person's own
    activity."""
    told: dict[str, tuple[Item | None, int]] = {}
    for ident, sheet in sheets:
        if sheet.listed:
            found = next((i for i in sheet.games or () if i.id == title_id and i.version is not None), None)
            if told.get(ident, (None, 0))[0] is None:
                told[ident] = found, sheet.weeks
    sheets = list(sheets)
    running = systems(sheets, devices, platform)
    synced, took = _synced(installed, title_id), dict[str, str]()
    for line in lines:  # the newest first
        if line.kind == "download" and line.title_id == title_id:
            took.setdefault(line.device, line.time)
    out = Consoles()
    for device in devices:
        one = Console(device.id, device.device, coming=device.id in coming)
        if places is not None and device.id in places:
            one.there, one.place = places[device.id]
        item, weeks = told.get(device.id, (None, 0))
        code, addons = synced.get(device.id, (None, set[str]()))
        says = device.id in told or device.id in synced
        if item is not None:
            one.version, one.minutes, one.weeks = item.version, item.minutes or 0, weeks
            one.late = item.newer is not None and not item.elsewhere
            one.lacks = max(len(offered.addons) - item.addons, 0)
        elif device.id not in told and code is not None:
            one.version, one.late = names.get(code) or f"v{code}", code < offered.code
            one.lacks = len(offered.addons - addons)
        if one.version is None and not says:
            one.took = took.get(device.device)
        one.system = running.get(device.id)
        if one.system is not None:
            # one that has the game takes what it lacks; the others, and one that does not say, take everything
            takes = set(KINDS)
            if one.version is not None:
                takes = {"update", "base"} if one.late else set[str]()
                if one.late and any(p.kind == "update" for p in offered.parts):
                    takes = {"update"}
                if one.lacks:
                    takes.add("dlc")
            one.needs = too_old(offered, one.system, takes)
            one.removable = _without_update(offered, one.system)
        if one.version is None and says:
            out.without += 1
        if one.version is not None or one.coming or one.place is not None or one.took is not None or one.needs:
            out.rows.append(one)
        if not says and (device.id in platform or one.took is not None):
            out.silent += 1
    out.rows.sort(key=lambda c: (c.rank, -c.minutes, c.name.casefold(), c.id))
    return out
