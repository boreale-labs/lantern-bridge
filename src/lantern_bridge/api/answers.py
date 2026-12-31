# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The documents of what the API reads (reading.py) and of what it does (writing.py). A field without a value is left
out; one that is "not for a member" is absent from the answer to a member's token."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from lantern_bridge.api.routes import Asked, Document
from lantern_bridge.compress import LEVEL


class Listed(Document):
    """A page of a list."""

    total: int = Field(description="How many there are on all the pages.")
    next: str | None = Field(
        default=None, description="Give it back as `cursor` for the next page; absent on the last one."
    )


class Newer(BaseModel):
    version: int
    released: str | None = None


class Title(BaseModel):
    id: str = Field(description="The id of the title.")
    name: str
    console: str | None = None
    genres: list[str]
    types: list[Literal["base", "update", "dlc"]] = Field(description="What is here of it.")
    version: int = Field(description="The newest version here, by its code.")
    version_name: str | None = Field(default=None, description="The same, as the game writes it.")
    newer: Newer | None = Field(default=None, description="A version known to exist and not here.")
    size: int
    arrived: str | None = Field(default=None, description="When the last of its versions could first be taken here.")
    sources: list[str] | None = Field(default=None, description="Where its files are. Not for a member.")
    pending: int | None = Field(default=None, description="Files still to be hashed. Not for a member.")


class TitleLine(Title):
    files: int | None = Field(default=None, description="How many files it has. Not for a member.")


class Titles(Listed):
    items: list[TitleLine]


class FileLine(BaseModel):
    type: Literal["base", "update", "dlc"]
    app_id: str
    version: int
    version_name: str | None = None
    format: str
    size: int
    sha256: str | None = Field(default=None, description="Absent until the file is hashed.")
    system: str | None = Field(default=None, description="The oldest system it asks for, when that is known.")
    arrived: str | None = None
    id: str | None = Field(default=None, description="The file's own, as long as it is not moved. Not for a member.")
    source: str | None = Field(default=None, description="Not for a member.")
    name: str | None = Field(default=None, description="The name of the file, without its folder. Not for a member.")
    served: bool | None = Field(default=None, description="Whether it is the one given out: of two copies, one is.")
    by_hand: bool | None = Field(default=None, description="Somebody said which game it is.")
    conflict: bool | None = Field(default=None, description="Its name says something else than its content.")


class TitleSheet(Document, Title):
    """A title and its files."""

    publisher: str | None = None
    developer: str | None = None
    release: str | None = None
    languages: list[str] | None = None
    summary: str | None = None
    files: list[FileLine]


class ArrivalLine(BaseModel):
    title_id: str
    name: str = Field(description="The name of the title.")
    type: Literal["base", "update", "dlc"]
    app_id: str
    version: int
    version_name: str | None = None
    size: int
    arrived: str


class ArrivalList(Listed):
    items: list[ArrivalLine]


class HomebrewLine(BaseModel):
    id: str
    name: str
    kind: str
    author: str | None = None
    version: str
    build: int
    summary: str | None = None
    updated: str | None = None


class HomebrewList(Listed):
    items: list[HomebrewLine]


class IssueLine(BaseModel):
    kind: str = Field(description="`name_conflict`, `same_content`, `same_version` or `no_base`.")
    title_id: str
    name: str


class Issues(Listed):
    items: list[IssueLine]


class IgnoredLine(BaseModel):
    id: str = Field(description="The file's own, as long as it is not moved.")
    source: str
    name: str
    size: int
    reason: str = Field(description="Why it is left out, in a word: `id` when nothing says which game it is.")
    assignable: bool = Field(description="Whether a person may say which game it is.")


class IgnoredList(Listed):
    items: list[IgnoredLine]


class SourceLine(BaseModel):
    id: str
    kind: str = Field(description="`folder`, `tinfoil`, `ownfoil`, `aerofoil`, `romm` or `lantern`.")
    status: Literal["ok", "warn", "fail"]
    problem: str | None = Field(default=None, description="Why it is not ok, as in the checks of the status.")
    read: str | None = Field(default=None, description="When it was last read whole.")
    seconds: float | None = Field(default=None, description="How long the last read of a shop took.")
    free: int | None = Field(default=None, description="Bytes free where a folder is.")
    slow: bool = Field(
        default=False,
        description="A folder said to be slow: its games are kept on the bridge's own disk, like a shop's.",
    )
    hashed: int
    pending: int
    ignored: int = Field(description="Files left out; 500 at most are kept for each source.")


class Sources(Listed):
    items: list[SourceLine]


class TrafficDay(BaseModel):
    day: str
    requests: int
    sent: int = Field(description="Bytes.")
    errors: int


class TrafficTotals(Document):
    """What the bridge gave out, all machines together."""

    transfers: int = Field(description="Files on their way now.")
    requests_per_second: float
    bytes_per_second: float
    days: list[TrafficDay] = Field(description="The last days, UTC, the oldest first.")


class TaskLine(BaseModel):
    id: str = Field(description="Good until the bridge restarts.")
    kind: Literal["compress", "decompress"]
    state: Literal["queued", "running", "done", "failed", "cancelled"]
    title_id: str
    source: str
    format: str = Field(description="What the file becomes.")
    progress: float = Field(description="From 0 to 1.")
    size: int
    result: int | None = Field(default=None, description="The size of what came out, once done.")
    created: str
    started: str | None = None
    finished: str | None = None


class Tasks(Listed):
    items: list[TaskLine]


class Task(Document, TaskLine):
    """A task."""


class JournalLine(BaseModel):
    time: str
    kind: str
    family: str | None = Field(default=None, description="Absent for a kind that has none yet.")
    subject: str | None = Field(default=None, description="A source, an account, a title: it depends on the kind.")
    detail: str | None = Field(
        default=None, description="Absent for the kinds where it may quote a path or an address."
    )
    actor: str | None = Field(default=None, description="Who did it; absent when the bridge did.")


class Journal(Listed):
    items: list[JournalLine]


class Share(BaseModel):
    name: str | None = None
    version: str | None = None
    consoles: int


class Shares(BaseModel):
    values: list[Share] = Field(description="The most common first. Without a name nor a version: not said.")
    others: int = Field(description="Those of the values too rare to be named, added up.")


class States(BaseModel):
    late: int = Field(description="Consoles with one behind at least.")
    current: int
    unknown: int


class Statistics(Document):
    """The consoles whose user agreed to be counted, added up, on one day. Only `minimum` when there are too few."""

    minimum: int = Field(description="The fewest consoles a figure may speak of.")
    day: str | None = None
    consoles: int | None = None
    stale: int | None = Field(default=None, description="Those without news for a month, counted all the same.")
    firmware: Shares | None = None
    custom: Shares | None = None
    models: Shares | None = None
    apps: Shares | None = None
    modules: Shares | None = None
    games: States | None = None
    homebrew: States | None = None


class StatisticsDay(BaseModel):
    day: str
    consoles: int
    stale: int
    games: States | None = None
    homebrew: States | None = None


class StatisticsDays(Listed):
    """Day by day, the oldest first. A day that was not counted, or with too few consoles, is absent."""

    minimum: int
    items: list[StatisticsDay]


# -- what is asked, and what comes of it -----------------------------------------------------------------


class Queued(Document):
    """What was asked for is noted: the bridge does it as soon as it can."""

    source: str | None = Field(default=None, description="The source it is about; absent for all of them.")
    files: int | None = Field(default=None, description="How many files it is about, when that is known.")


class RehashSource(Asked):
    confirm: str = Field(description="The id of the source again: its files leave the library until they are hashed.")


class Rehash(Asked):
    titles: list[str] = Field(default=[], description="Ids of titles: all their files.")
    files: list[str] = Field(default=[], description="Ids of files, as the sheet of a title gives them.")
    dry_run: bool = Field(default=False, description="Say what it would do, and do nothing.")


class RehashLine(BaseModel):
    id: str = Field(description="As it was given.")
    result: Literal["queued", "not_found"]
    files: int = Field(description="How many files it stands for.")


class Rehashed(Document):
    """What becomes of each line that was given, in the same order."""

    items: list[RehashLine]
    files: int = Field(description="How many files are to be hashed, each counted once.")
    dry_run: bool


class Trial(Document):
    """What came of trying a source."""

    source: str
    ok: bool
    problem: str | None = Field(
        default=None,
        description="`unreadable` (a folder), `unreachable`, `certificate`, `outdated` or `access` (the server "
        "does not let the bridge in).",
    )
    lists: bool | None = Field(default=None, description="For a shop that answers: whether it lists any file.")


class Conversion(Asked):
    level: int = Field(default=LEVEL, ge=3, le=22, description="How hard to compress; of no use the other way.")
    mode: Literal["solid", "block"] = Field(
        default="solid", description="`solid` is the smallest, `block` can be read without decompressing."
    )
    delete_original: bool = Field(
        default=False,
        description="Delete the file once the new one is there and was checked. Asks for the right `files.delete` too.",
    )


class Deleted(Document):
    """A file that is no longer on the disk."""

    id: str
    title_id: str


class Game(Asked):
    kind: Literal["base", "update", "dlc"] = Field(description="What the file is.")
    game: str = Field(max_length=32, description="The id of the game, or that of the file itself.")
    version: int = Field(default=0, ge=0, description="Its version, as 65536. Needed for an update.")
    dlc: str = Field(default="", max_length=32, description="Which add-on of the game: its number, or its id.")
    size: int = Field(description="The size of the file as the list gave it: another one was put in its place if not.")


class Chosen(Document):
    """The game a file is served as."""

    id: str = Field(description="The file's.")
    title_id: str
    type: Literal["base", "update", "dlc"]
    app_id: str
    version: int


class Forgotten(Document):
    """A file that nobody says the game of any more."""

    id: str


class RepositoryLine(BaseModel):
    repository: str = Field(description="`owner/name` on GitHub.")
    asset: str | None = Field(default=None, description="The file of the release to serve, or a pattern.")
    kind: str | None = None
    prerelease: bool
    release: str | None = Field(default=None, description="The release served.")
    served: bool
    renamed: str | None = Field(default=None, description="The name GitHub now gives it, when it was renamed.")
    archived: bool = Field(default=False, description="Whether GitHub says the repository is archived.")
    held: bool = Field(
        default=False,
        description="Whether it waits for a person, on the pages: an update to accept, or a grave risk nobody "
        "accepted, which takes it off the offer.",
    )
    risks: list[str] = Field(
        default_factory=list, description="The kinds of risk the homebrew sources know of it, the gravest first."
    )
    checked: str | None = Field(default=None, description="When GitHub was last asked.")
    problem: str | None = Field(default=None, description="Why it is not served or not read, in English.")


class Repositories(Listed):
    items: list[RepositoryLine]


class Repository(Document, RepositoryLine):
    """A repository of GitHub whose releases are served as homebrew."""


class Follow(Asked):
    asset: str | None = Field(default=None, max_length=200, description="Which file, when a release has several.")
    kind: Literal["app", "game", "port", "emulator", "tool", "overlay", "sysmodule", "theme"] | None = None
    prerelease: bool = Field(default=False, description="Whether a pre-release counts.")


class HomebrewSourceLine(BaseModel):
    id: str = Field(description="The name this server gives the source: it follows its address.")
    name: str
    host: str
    enabled: bool
    mode: Literal["chosen", "all"] = Field(description="Whether only what was chosen is offered, or everything.")
    homebrew: int = Field(description="How many homebrew it lists for the Switch and the Switch 2.")
    offered: int
    withdrawn: int = Field(description="Those with a grave risk that nobody accepted.")
    checked: str | None = Field(default=None, description="When the source was last asked.")
    problem: str | None = Field(default=None, description="Why it could not be read, in English.")


class HomebrewSources(Listed):
    items: list[HomebrewSourceLine]


class SourceHomebrew(BaseModel):
    id: str = Field(description="Its id in the source.")
    homebrew: str = Field(description="The id it has for the consoles.")
    name: str
    summary: str | None = None
    author: str | None = None
    version: str | None = None
    category: str | None = None
    level: str | None = Field(default=None, description="How well it does, from `valley` to `summit`.")
    risk: str | None = Field(default=None, description="The gravest risk known: `brick`, `security` or `crash`.")
    upkeep: str | None = None
    consoles: list[str]
    installs: bool = Field(description="Whether an app may install it: the others are installed by hand.")
    state: Literal["none", "offered", "coming", "failed", "held", "followed"] = Field(
        description="`held`: a grave risk nobody accepted; `followed`: served from a repository of the settings."
    )
    problem: str | None = Field(default=None, description="Why it is not served, in English.")


class SourceCatalog(Listed):
    items: list[SourceHomebrew]


class OfferedHomebrew(Document, SourceHomebrew):
    """A homebrew of a source, and whether the consoles see it."""


class Offer(Asked):
    accept: list[Literal["brick", "security"]] = Field(
        default_factory=list, max_length=2, description="The grave risks somebody read and accepts."
    )


class Unfollowed(Document):
    """A repository that is no longer followed."""

    repository: str
