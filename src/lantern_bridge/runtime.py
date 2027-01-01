# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What runs behind the server: scan the sources, hash, keep the library in step."""

from __future__ import annotations

import hashlib
import logging
import os
import random
import shutil
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import islice
from pathlib import Path
from typing import TYPE_CHECKING

from lantern.homebrew import packages_of
from lantern.server import MemoryLibrary
from lantern.server.file_index import Entry, Row, SyncResult

from lantern_bridge import (
    __version__,
    ages,
    asking,
    associations,
    cleanup,
    inbox,
    keeping,
    package_facts,
    plain_http,
    remote,
    sheet_edits,
    sheet_images,
    shop_headers,
)
from lantern_bridge import nlib as nlib_store
from lantern_bridge import services as registry
from lantern_bridge.account.diary import Diary
from lantern_bridge.ages import Ages
from lantern_bridge.announce import Announcer
from lantern_bridge.api.tokens import TokenStore
from lantern_bridge.atlas import Atlas
from lantern_bridge.atlas_images import AtlasImages
from lantern_bridge.backup import Scheduled
from lantern_bridge.catalog import Browser
from lantern_bridge.chunk_reader import ChunkReader
from lantern_bridge.compress import Compressor
from lantern_bridge.config import (
    AerofoilSource,
    Config,
    FolderSource,
    LanternSource,
    OwnfoilSource,
    RommSource,
    S3Source,
    SftpSource,
    ShopSource,
    StorageSource,
)
from lantern_bridge.connections import NTFY, Connections
from lantern_bridge.family import Family
from lantern_bridge.fleet import FILE as COUNTS
from lantern_bridge.fleet import Counts
from lantern_bridge.game_cache import GameCache, Pieces
from lantern_bridge.game_requests import GameRequests, open_requests
from lantern_bridge.game_saves import BridgeGameSaves, open_game_saves
from lantern_bridge.hashing import IGNORED_LIMIT, hash_many, scan_packages, workers
from lantern_bridge.history import History
from lantern_bridge.homebrew_sources import HomebrewSources, Known
from lantern_bridge.identify import identify, name_parts
from lantern_bridge.index_check import EVERY, open_sound, problems
from lantern_bridge.library import Projection
from lantern_bridge.line import Line
from lantern_bridge.mail import Mail
from lantern_bridge.messages import BridgeMessages
from lantern_bridge.mirroring import Mirroring, Role
from lantern_bridge.mirrors import Mirrors
from lantern_bridge.mqtt import Publisher
from lantern_bridge.neighbours import Links
from lantern_bridge.network import Network
from lantern_bridge.news import News
from lantern_bridge.notices import Notices
from lantern_bridge.notify import Notifier
from lantern_bridge.nup import NupError, NupInfo, is_nup, read_nup
from lantern_bridge.outbox import Postman
from lantern_bridge.pacing import Pacer
from lantern_bridge.problems import FILE as PROBLEMS
from lantern_bridge.problems import Watch
from lantern_bridge.pulse import Pulse
from lantern_bridge.releases import Releases
from lantern_bridge.rows import identify_row, known_facts, own_identity
from lantern_bridge.sealing import Sealer
from lantern_bridge.service_status import Board
from lantern_bridge.serving_key import ServingKey
from lantern_bridge.shares import Shares
from lantern_bridge.shop_images import ShopImages
from lantern_bridge.sources import shopkey
from lantern_bridge.sources.aerofoil import AeroFoil
from lantern_bridge.sources.certificates import Door, Guard, Standing, standing
from lantern_bridge.sources.lantern import SILENT, LanternShop
from lantern_bridge.sources.ownfoil import Ownfoil
from lantern_bridge.sources.romm import Romm
from lantern_bridge.sources.sheets import Live, SheetShop
from lantern_bridge.sources.storage import Storage
from lantern_bridge.sources.tinfoil import (
    CertificateBlocked,
    Changed,
    Later,
    LeftOut,
    Outdated,
    Shop,
    Undecided,
    Unlinked,
    UpstreamError,
    Withdrawn,
)
from lantern_bridge.split import classify, is_head, parts_of, stat_of
from lantern_bridge.tls import server_spki
from lantern_bridge.traffic import Traffic
from lantern_bridge.twins import Lookout
from lantern_bridge.updates import Updates
from lantern_bridge.upstream import AeroSaves, BridgeLibrary, Cheats, Ledger, Logins
from lantern_bridge.webhooks import Webhooks

if TYPE_CHECKING:  # it reads the accounts, which know the runtime
    from lantern_bridge.account.store import PeopleStore
    from lantern_bridge.companions import Companions
    from lantern_bridge.copied import Copied
    from lantern_bridge.deposits import Deposits
    from lantern_bridge.group_mail import GroupMail
    from lantern_bridge.maintenance import Keeper as Maintenances
    from lantern_bridge.standby import Standby
    from lantern_bridge.standin import StandIns

log = logging.getLogger("lantern_bridge.runtime")

#: Seconds between two scans once the queue is empty.
IDLE = 60.0
#: Seconds between two looks at the arrival folder.
INBOX_EVERY = 15.0
# While files wait to be hashed, the sources are read again at most this often (a big library takes seconds per pass).
RESCAN_WHILE_BUSY = 30.0
#: Seconds between two reads of a shop's index.
REMOTE_EVERY = 300.0
#: The shortest time between two reads of a shop that said something changed.
CHANGED_EVERY = 10.0
#: Seconds before a file that could not be hashed over the network is tried again.
REMOTE_RETRY = 900.0
#: The same for a file that is not the one its server says it is: it was read whole to know it.
DIFFERENT_RETRY = 86400.0
#: The longest the headers of a shop's unnamed files are read in one go, before a file is hashed.
HEADERS_FOR = 60.0
#: Requests failed in a row after which a shop's headers are left until its list is read again.
HEADERS_FAILURES = 3
#: Seconds a pass waits for the shops it started reading; one that is slower goes on in its own thread and the
#: next pass takes what it found, so a slow shop never holds back the folders or the pages.
SHOP_WAIT = 5.0
#: A read that takes longer than this (seconds) makes the source degraded, though it answered.
SLOW_READ = 15.0
#: Failed reads in a row after which a shop is down; fewer and it is only degraded.
#: The most pieces read at once from an SFTP server, all on one connection.
SFTP_READS = 4
DOWN_AFTER = 3
#: The wait before a failed shop is read again: the first one, doubled at each failure up to the longest, each
#: time stretched or shrunk by a fifth so that shops that failed together do not come back together.
RETRY_FIRST = 30.0
RETRY_MAX = 1800.0


class _Different(UpstreamError):
    """A file whose bytes are not those of the hash its server gives."""


@dataclass(slots=True)
class SourceState:
    """What the last pass saw of a source."""

    reachable: bool | None = None
    scanned: float | None = None  # unix time of the last read
    error: str | None = None
    free: int | None = None  # bytes free on the volume of a folder, as of the last read
    #: Slow or unstable, yet not down: its last read took longer than SLOW_READ, or the last reads failed (fewer
    #: than DOWN_AFTER in a row). Never set together with ``reachable is False``.
    degraded: bool = False
    failures: int = 0  # failed reads in a row (a shop)
    latency: float | None = None  # seconds the last read of a shop took, answered or not


@dataclass(slots=True)
class _Read:
    """What a read of a shop found, handed from its thread to the pass that applies it."""

    entries: list[Entry] | None
    error: UpstreamError | None
    seconds: float
    unnamed: Sequence[Entry] = ()  # the packages nothing identifies yet


@dataclass(frozen=True, slots=True)
class Ignored:
    """A file the library leaves out because nothing says which game it is: a person may (`Runtime.associate`)."""

    source: str
    path: str
    size: int
    mtime_ns: int
    why: str  # one of `associations.SETTLED`


@dataclass(slots=True)
class Stats:
    """Counters since the process started, for the administration pages."""

    started: float = field(default_factory=time.time)
    hashed_files: int = 0
    hashed_bytes: int = 0
    hashing_seconds: float = 0.0  # time spent hashing, so the rate ignores idle time
    sources: dict[str, SourceState] = field(default_factory=dict)
    #: (source, path) -> (seconds the last hashing took, unix time it finished); since the process started
    timings: dict[tuple[str, str], tuple[float, float]] = field(default_factory=dict)
    #: source -> the packages of a folder its names do not identify, as (path, size) (the last scan)
    ignored: dict[str, list[tuple[str, int]]] = field(default_factory=dict)
    #: source -> the files a shop holds and the library leaves out, and why, for a kind that tells (the last read)
    left_out: dict[str, Sequence[LeftOut]] = field(default_factory=dict)
    #: source -> its ``.nup`` files (served when valid): (path, size, what they say or the reason they are not
    #: valid), from the last scan; those of a shop once their header is read
    nups: dict[str, list[tuple[str, int, NupInfo | str]]] = field(default_factory=dict)
    #: The last changes the scans found, newest first: (unix time, source, "added|changed|removed", path)
    changes: deque[tuple[float, str, str, str]] = field(default_factory=lambda: deque(maxlen=100))


def _pass_on[T](before: dict[str, T], now: dict[str, T], source: str) -> None:
    if source in before:
        now[source] = before[source]


class Runtime:
    def __init__(
        self,
        config: Config,
        state_dir: Path,
        library: MemoryLibrary,
        config_path: Path | None = None,
        certificates: Guard | None = None,
        *,
        links: Links | None = None,
        shares: Shares | None = None,
        family: Family | None = None,
        connections: Connections | None = None,
    ) -> None:
        self.config = config
        #: What was seen of the shops' certificates; the application's own, so that it outlives a reload.
        self.certificates = certificates or Guard()
        #: The other Lantern servers the bridge was let in; the application's own, likewise.
        self.links = links or Links(state_dir, Sealer(state_dir))
        self.connections = connections or Connections()
        self.state_dir = state_dir
        self.news = News(state_dir, first=not (state_dir / "index.sqlite3").exists())
        self.index, self.index_aside = open_sound(state_dir / "index.sqlite3")
        package_facts.STORE = package_facts.Store(state_dir / "packages.sqlite3")
        self.associations = associations.STORE = associations.Store(state_dir / "associations.json")
        self.cleanup_kept = cleanup.Kept(state_dir / "cleanup.json")
        self._unnamed_files: dict[str, dict[str, Entry]] = {}  # shop -> the files of its last list nothing identifies
        #: The files with a game chosen by hand that their source no longer lists: (source, path), as of its last read.
        self.away: set[tuple[str, str]] = set()
        self.index_problems: list[str] = []  # what the daily check found wrong in the file being served
        self._index_checked: float | None = None
        self._nup_cache: dict[tuple[str, str], tuple[tuple[int, int], NupInfo | str]] = {}
        self.roots = {s.id: s.path for s in config.sources if isinstance(s, FolderSource)}
        self.shops = {s.id: self._shop(s) for s in config.sources if isinstance(s, ShopSource)}
        #: The storages whose files nobody asked to read yet: they are listed, and nothing of them is downloaded.
        self.held = {s.id for s in config.sources if isinstance(s, StorageSource) and not s.read}
        for sid in sorted(self.held):
            log.info("source %s: its files are listed and none is read until asked on the Sources page", sid)
        self.publisher: Publisher | None = None
        self.updates = (
            Updates(notify=lambda latest: self.history.event("update", detail=latest)) if config.update_check else None
        )
        self._updates_thread: threading.Thread | None = None
        self._backup_thread: threading.Thread | None = None
        self.announcer: Announcer | None = None  # set by the server builder, which owns the Lantern app
        self._shop_scanned: dict[str, float] = {}
        self._shop_delay: dict[
            str, float
        ] = {}  # source -> seconds to wait after its last read (a failed one waits more)
        self._reading: dict[str, threading.Thread] = {}  # shops being read now, one thread each
        self._read_done: dict[str, _Read] = {}  # reads that ended, not yet applied
        self._read_lock = threading.Lock()
        self._jitter = random.SystemRandom()
        self._scanned_at: float | None = None  # None: read the sources on the next pass
        self.asked: dict[str, float] = {}  # what was asked for by hand, and when (actions.py)
        self._changed: set[str] = set()  # shops that said something changed
        self._watchers: list[threading.Thread] = []
        self._remote_failed: dict[tuple[str, str], float] = {}
        self._remote_lock = threading.Lock()
        self._unread: dict[str, deque[Entry]] = {}  # shop -> its files whose header is to be read
        self._remote_wake = {source: threading.Event() for source in self.shops}  # its list was just read
        self._remote_active = 0  # shops a file is being read from for its hash, which share `remote_rate`
        #: The bridges of other people, whose games are for those chosen (`shares`).
        self.friends = frozenset(s.id for s in config.sources if isinstance(s, LanternSource) and s.friend)
        #: What is shared with other bridges, and who sees what they share; the application's own, likewise.
        self.shares = shares or Shares(state_dir)
        #: Whether this server has a library. Off, no source is read and no game is listed; what the index holds
        #: stays, for when it is turned back on.
        self.games_on = registry.on(config, "games")
        #: Whether linked bridges are a service of this server: off, no game goes to them or comes from them. The
        #: access they gave stays, for the mirrors, the standby and the companions that go by it.
        self.bridges_on = registry.on(config, "bridges")
        self.muted = frozenset(s.id for s in config.sources if isinstance(s, LanternSource) and not self.bridges_on)
        #: Who looks after whose account; the application's own, likewise.
        self.family = family or Family(state_dir)
        self.projection = Projection(
            library,
            self.index,
            self.roots,
            self.shops,
            [s.id for s in config.sources],
            friends=self.friends,
            ages=Ages(state_dir / ages.FILE),
        )
        self._editing = threading.Lock()  # one change of a sheet at a time: its files and its list go together
        self.sheet_edits = sheet_edits.Store(state_dir / sheet_edits.FILE)
        self.projection.edits = self.sheet_edits
        self.sheet_images = sheet_images.Folder(state_dir / sheet_images.FOLDER)
        self.projection.own_images = self.sheet_images
        self.projection.shop_images = ShopImages(state_dir / "shop-images")
        # their games leave the library at once; they come back with the next reading. With no library there is
        # nothing to take out, and the index and the copies kept stay whole
        for source in self.muted if self.games_on else ():
            if self.index.rows(source):
                self.index.sync(source, ())
        self.projection.off = not self.games_on
        self.browser = Browser(self.index, self.projection)
        self.atlas = Atlas(state_dir / "atlas.json") if config.atlas and self.games_on else None
        self.projection.atlas = self.atlas
        self.atlas_images = (
            AtlasImages(state_dir / "atlas-images", cap_mib=config.atlas_images_mib)
            if self.atlas is not None and config.atlas_images
            else None
        )
        self.projection.atlas_images = self.atlas_images
        self.nlib = (
            nlib_store.Nlib(state_dir / "nlib", cap_mib=config.nlib_mib) if config.nlib and self.games_on else None
        )
        if not config.nlib:  # turned off itself: Games off keeps what was taken
            nlib_store.discard(state_dir / "nlib")
        self.projection.nlib = self.nlib
        self.history = History(state_dir / "activity.sqlite3")
        self.counts = Counts(state_dir / COUNTS)  # the consoles, counted day by day
        #: The applications that came, or came in a newer version, until the notices take them (notice_events.py), and
        #: whether it was the first time.
        self.came: dict[str, bool] = {}
        self.projection.arrived = self._arrived
        self._dating = False  # the first pass starts the versions' dates, before it reads any source
        self.diary = Diary(
            state_dir / "diary.sqlite3", config.account_pages.activity_days if config.account_pages.enabled else 0
        )
        #: Makes the backups, those the API asks for included; `backups` is the same one, when there is a schedule.
        self.archiver = Scheduled(
            config.backup,
            state_dir,
            config_path or state_dir / "config.toml",
            self.history.event,
            uid=config.uid,
            own_names=config.admin_hosts,
        )
        self.backups = self.archiver if config.backup.enabled else None
        #: The sources not read yet since a restoration: what they bring then is no news, it was told of before.
        restored = self.archiver.record.get("restored") or {}
        self._no_news = {source.id for source in config.sources} if restored.get("quiet") is True else set[str]()
        self.twins: Lookout | None = None  # set by the server builder, which knows what this process answers
        self.serving_key = ServingKey(config)  # what the approval pages show when the settings name no certificate
        if self.index_aside is not None:
            log.error("the index was damaged: set aside as %s, rebuilding it", self.index_aside.name)
            self.history.event("index_rebuilt", detail=f"set aside as {self.index_aside.name}")
        self.notifier = Notifier(config.notify, config.name) if config.notify else None
        if self.notifier is not None:
            self.history.listeners.append(self.notifier.on_event)
            self.notifier.noted = partial(self.connections.note, NTFY)
        self.releases: Releases | None = None
        github = registry.on(config, "github")
        if config.homebrew and github:
            token = os.environ.get(config.github_token_env or "") if config.github_token_env else None
            self.releases = Releases(
                state_dir,
                library,
                list(config.homebrew),
                token=token or None,
                foreign=self._source_id,
                risks_of=self._source_risks,
                event=self.history.event,
            )
        self._releases_thread: threading.Thread | None = None
        self.homebrew_sources: HomebrewSources | None = None  # Bivouac, and those the administrators added
        if isinstance(library, BridgeLibrary):
            # Turned off with the service, each source is as one turned off: nothing offered or read, choices kept
            listed = registry.on(config, "homebrew-lists")
            self.homebrew_sources = HomebrewSources(
                state_dir,
                library,
                config.homebrew_sources if listed else [replace(s, enabled=False) for s in config.homebrew_sources],
                followed=lambda: (
                    [one.repo for one in config.homebrew if github] + (self.releases.renamed() if self.releases else [])
                ),
                event=self.history.event,
                settled=lambda: self.releases.wake() if self.releases is not None else None,
            )
        self._sources_thread: threading.Thread | None = None
        self.projection.slow = {s.id for s in config.sources if isinstance(s, FolderSource) and s.slow}
        self.projection.replaced = lambda source, path: self.rehash([(source, path)])
        self.cache: GameCache | None = None  # the shops' games kept here; set by the application, likewise
        self.mirrors: Mirrors | None = None  # the machines the consoles are sent to; set by the application, likewise
        self.mirroring: Mirroring | None = None  # the bridges this one is a mirror of; likewise
        self.standby: Standby | None = None  # where this one leaves its copies; likewise
        self.people: PeopleStore | None = None  # the ways in and the roles of the accounts (account/store.py)
        self.copied: Copied | None = None  # the accounts of the main bridge, here; likewise
        self.companions: Companions | None = None  # those of this one, elsewhere; likewise
        self.deposits: Deposits | None = None  # the bridges that leave theirs here; likewise
        self.standins: StandIns | None = None  # those that run here in the place of another; likewise
        self.hashing = False  # files of the folders are being hashed now
        self.chunk_reader = ChunkReader(self)  # reads again the files hashed before their pieces were
        self._chunk_thread: threading.Thread | None = None
        self.inbox = self._arrivals(config) if registry.on(config, "inbox") else None
        self._inbox_thread: threading.Thread | None = None
        #: Called after each pass of the arrival folder: the notices tell then what it did (notice_events.py).
        self.inbox_said: Callable[[], None] | None = None
        #: What the arrival folder read of the files it filed, by (source, path): (size, date, SHA-256, pieces).
        self._arrival_reads: dict[tuple[str, str], tuple[int, int, str, bytes]] = {}
        self.keeper = keeping.Keeper(self, state_dir)  # which of them are read before anybody asks
        self.network: Network | None = None  # where the time of the downloads goes; likewise
        self.pacer: Pacer | None = None  # how fast each console may take its games; likewise
        self.line: Line | None = None  # who has its turn, and who waits; likewise
        self.compressor: Compressor | None = None  # set by the application: it outlives a reload
        self.webhooks: Webhooks | None = None  # likewise
        self.mail: Mail | None = None  # likewise
        self.maintenance: Maintenances | None = None  # likewise
        self.notices: Notices | None = None  # likewise: what people chose to be told of
        self.desk_left: Callable[[], None] | None = None  # likewise: forgets what who lost every role chose there
        self.group_mail: GroupMail | None = None  # likewise: the messages to many that go by e-mail too
        self.tokens: TokenStore | None = None  # those of the API, while the settings have it on; likewise
        self.pulse = Pulse()  # what the pages' live blocks wait on
        self.history.listeners.append(lambda _event: self.pulse.bump())
        self.traffic = Traffic(history=self.history, pulse=self.pulse)
        #: Set by the application: the conversations with the accounts (None: off), and what erases the old ones.
        self.messages: BridgeMessages | None = None
        self.postman: Postman | None = None  # sends what the administrators wrote once its time comes
        self.tidy: list[Callable[[], None]] = []
        self.listed = False  # whether the library was filled once: until then, it says nothing of what is here
        self.unread = False  # served before its library is filled: its lists would be empty, and are to be asked again
        self.plain = plain_http.Watch()  # who came in plain HTTP, and who was refused
        self.stats = Stats(sources={source.id: SourceState() for source in config.sources})
        #: Whether the families are a service of this server; off, `family` still says what was set.
        self.family_on = registry.on(config, "family")
        #: Whether wishes and follows are one.
        self.wishes_on = registry.on(config, "wishes")
        #: Set by the application: a service that is on and whose file cannot be used -> that file.
        self.unusable: dict[str, str] = {}
        self.services = Board(self)  # what the status page says
        self._services_thread: threading.Thread | None = None
        self.problems = Watch(state_dir / PROBLEMS)  # what needs attention, over time; looked at with each pass
        # The first AeroFoil of the configuration mirrors the saves, keeps the cheats, and is told of the requests.
        self.ledger: Ledger | None = None
        own = self.own_saves = open_game_saves(state_dir)
        self.saves: BridgeGameSaves | AeroSaves | None = own
        self.cheats: Cheats | None = None
        self.aero: AerofoilSource | None = next((s for s in config.sources if isinstance(s, AerofoilSource)), None)
        #: Set by the application: decides an open request (``LanternApp.answer_request``).
        self.answer_request: Callable[[str, str, str | None], object] | None = None
        logins: Logins | None = None
        if self.aero is not None:
            shop = self.shops[self.aero.id]
            if not isinstance(shop, AeroFoil):  # the shop of an AerofoilSource always is
                raise TypeError("an AeroFoil source needs an AeroFoil shop")
            logins = Logins(self.aero, shop)
            self.ledger = Ledger(state_dir / "upstream.sqlite3")
            if own is not None:
                self.saves = AeroSaves(own, logins, self.ledger)
            if isinstance(library, BridgeLibrary):
                library.shop = shop if self.aero.user is not None else None
                if registry.on(config, "cheats"):
                    self.cheats = Cheats(library, self.aero.id)
        #: There even when requests are off: a deleted account's go all the same (`asks`: None when they are).
        self.requests = open_requests(state_dir, self.game_name, logins, self.ledger)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._remote_threads: list[threading.Thread] = []  # one per shop
        self._atlas_thread: threading.Thread | None = None

    @property
    def in_maintenance(self) -> bool:
        return self.maintenance is not None and self.maintenance.active

    @property
    def asks(self) -> GameRequests | None:
        """The requests for games, when they are on."""
        return self.requests if registry.on(self.config, "requests") else None

    def _arrived(self, versions: list[tuple[str, int]], quiet: set[tuple[str, int]]) -> None:
        new = self.history.arrived(versions, quiet)
        if self.listed:  # before, it is the library as it was found
            for app_id, first in new.items():
                self.came[app_id] = first or self.came.get(app_id, False)

    def game_name(self, title_id: str) -> str | None:
        """The name the bridge has for a game: its sheet's, else Atlas's."""
        sheet = self.projection.title(title_id)
        return sheet.name if sheet is not None and sheet.name else self.atlas_name(title_id)

    def atlas_name(self, title_id: str) -> str | None:
        """The name anybody can know a game by, said whether the library has it or not: what an account is told of a
        game its age limit hides."""
        atlas, asked = self.atlas, self.projection.sheet_id(title_id)
        known = atlas.get(asked) if atlas is not None else None
        if atlas is None:
            return None
        if known is not None:
            return known.name
        # a game still to come may be known by its date alone
        return atlas.title_name(asked) or (atlas.dates(asked) or {}).get("name")

    def _arrivals(self, config: Config) -> inbox.Inbox:
        assert config.inbox is not None  # noqa: S101
        return inbox.Inbox(
            config.inbox,
            inbox.library_of(config),
            self.state_dir,
            known=lambda: inbox.known_in(self.index, self.roots),
            others=tuple(self.roots.values()),
            name_of=self.game_name,
            paused=lambda: self.in_maintenance,
            stopped=lambda: self._stop.is_set(),  # noqa: PLW0108 (the event is made after this)
            tell=lambda kind, title_id, detail, actor: self.history.event(kind, title_id, detail, actor=actor),
            changed=self._filed,
            learn=self._learn_arrival,
        )

    def _learn_arrival(self, file: Path, size: int, mtime_ns: int, sha256: str, pieces: bytes) -> None:
        assert self.config.inbox is not None  # noqa: S101
        source = self.config.inbox.to
        if (root := self.roots.get(source)) is not None and file.is_relative_to(root):
            self._arrival_reads[(source, file.relative_to(root).as_posix())] = (size, mtime_ns, sha256, pieces)

    def _record_arrivals(self) -> int:
        """Gives the index the hashes of the files just filed: they were read once, on their way in."""
        done = 0
        if not self._arrival_reads:
            return done
        for row in self.index.rows(self.config.inbox.to if self.config.inbox is not None else None):
            found = self._arrival_reads.pop((row.source, row.path), None)
            if found is None or row.sha256 is not None or (row.size, row.mtime_ns) != found[:2]:
                continue
            size, mtime_ns, sha256, pieces = found
            if self.cache is not None:
                self.cache.learn(sha256, size, pieces)  # before the hash: a file is never listed without them
            if self.index.set_hash(row, sha256):
                package_facts.facts_of(self.roots[row.source], row.path, size, mtime_ns, read_now=True)
                done += 1
        return done

    def arrivals_waiting(self) -> tuple[int, int]:
        """(files set aside that somebody is to look at, files that wait for a click)."""
        engine = self.inbox
        if engine is None:
            return 0, 0
        asked = 0
        if engine.plan.mode == "ask":
            asked = sum(1 for d in engine.looked.values() if d.action != "wait" and not engine.approved(d.unit))
        journal = inbox.Journal(engine.state / inbox.JOURNAL, write=False)
        try:
            return len(inbox.held(journal.lines(300))), asked
        except sqlite3.Error:
            return 0, asked
        finally:
            journal.close()

    def _filed(self) -> None:
        """A file came into a folder or left it: the folders are read again now."""
        self._scanned_at = None
        self.browser.forget()
        self.wake()

    def _inbox_loop(self, engine: inbox.Inbox) -> None:
        """The arrival folder, on its own thread: a big file takes a while to read, and holds nothing else back."""
        said = ""
        while not self._stop.wait(INBOX_EVERY):
            if not self.listed:
                continue  # the folders were not read yet: what the library has is not known
            try:
                engine.step()
            except Exception:
                log.exception("the arrival folder could not be handled; trying again")
            if self.inbox_said is not None:
                try:
                    self.inbox_said()
                except Exception:
                    log.exception("what the arrival folder did could not be told")
            if engine.problem != said:
                said = engine.problem
                if said:
                    log.warning("the arrival folder is left alone: %s", said)

    def _shop(self, source: ShopSource, guard: Guard | None = None) -> Shop:
        shop = self._client(source, guard)
        shop.known = partial(identify_row, None, shop=source.id)
        return shop

    def _client(self, source: ShopSource, guard: Guard | None) -> Shop:
        password = os.environ.get(source.password_env) if source.password_env else None
        if source.password_env and password is None:
            log.warning(
                "source %s: the variable that holds its secret is not set; the shop is read without one",
                source.id,
            )
        user = source.user if password is not None else None
        if isinstance(source, StorageSource):
            return self._storage(source, guard)
        hauth = os.environ.get(source.hauth_env) if source.hauth_env else None
        if source.hauth_env and hauth is None:
            log.warning(
                "source %s: the variable %s is not set; no host verification is sent", source.id, source.hauth_env
            )
        door = None
        if source.url.lower().startswith("https:"):
            door = Door(guard or self.certificates, source.server, source.pin_spki, source.refuse_spki)
        if isinstance(source, AerofoilSource):
            key = None
            if source.index_key_file:
                try:
                    key = shopkey.load(source.index_key_file)
                except (OSError, ValueError) as error:
                    log.warning("source %s: the index key cannot be read (%s)", source.id, type(error).__name__)
            return AeroFoil(source.url, user=user, password=password, hauth=hauth, index_key=key, door=door)
        if isinstance(source, RommSource):
            token = os.environ.get(source.token_env) if source.token_env else None
            if source.token_env and not token:
                log.warning("source %s: the variable that holds its token is not set", source.id)
            return Romm(source.url, token=token or None, files=source.files, door=door)
        if isinstance(source, LanternSource):
            return LanternShop(
                source.url,
                source=source.id,
                link=partial(self.links.get, source.id),
                uid=self.config.uid,
                public=self.config.public,
                door=door,
            )
        if isinstance(source, OwnfoilSource):
            return Ownfoil(source.url, user=user, password=password, door=door)
        return Shop(source.url, user=user, password=password, hauth=hauth, door=door)

    def _storage(self, source: StorageSource, guard: Guard | None) -> Storage:
        door = None
        if source.url.lower().startswith("https:"):
            door = Door(guard or self.certificates, source.server, source.pin_spki, source.refuse_spki)
        own = tuple(self.config.admin_hosts)

        def target() -> remote.Target:
            secret = os.environ.get(source.password_env, "") if source.password_env else ""
            private = ""
            if isinstance(source, SftpSource) and source.key_file:
                try:
                    private = Path(source.key_file).read_text(encoding="utf-8")
                except (OSError, UnicodeError):
                    raise remote.StoreError("private_key") from None
            return remote.Target(
                remote.S3
                if isinstance(source, S3Source)
                else remote.SFTP
                if isinstance(source, SftpSource)
                else remote.WEBDAV,
                source.url,
                user=source.user or "",
                secret=secret,
                private_key=private,
                region=source.region if isinstance(source, S3Source) else "us-east-1",
                host_key=source.host_key if isinstance(source, SftpSource) else None,
                agreed=source.agreed,
                own_names=own,
                door=door,
            )

        storage = Storage(target, most=SFTP_READS if isinstance(source, SftpSource) else None)
        storage.door = door
        return storage

    def open_shop(self, source: ShopSource, guard: Guard | None = None) -> Shop:
        """A client for a shop (the caller closes it). `guard`: one of its own, for a shop that is only being tried."""
        return self._shop(source, guard)

    def certificate(self, source: ShopSource) -> Standing | None:
        """What was decided, or is to decide, on the certificate of a shop."""
        return standing(self.certificates, source.server, source.pin_spki, source.refuse_spki)

    def read_now(self, source: str) -> None:
        """Read a source again at once, a shop's failed reads and files put off included."""
        if source in self.roots:
            self._scanned_at = None
        self._shop_scanned.pop(source, None)
        self._shop_delay.pop(source, None)
        for key in [k for k in self._remote_failed if k[0] == source]:
            self._remote_failed.pop(key, None)
        self.wake()

    def _reach(self, source: str, state: SourceState, error: BaseException | None) -> None:
        """A source answered, or did not; the journal gets the turn from one to the other, not every pass."""
        was = state.reachable
        if error is not None:
            state.reachable, state.error = False, str(error)
            if was is not False:
                # an OS error names the file: only its reason goes to the journal
                why = (error.strerror or type(error).__name__) if isinstance(error, OSError) else str(error)
                self.history.event("source_down", source, why)
            return
        state.reachable, state.scanned, state.error = True, time.time(), None
        if was is False:
            self.history.event("source_up", source)

    def _note(self, source: str, result: SyncResult) -> None:
        """What a scan found goes to the list the pages show (and to the log, as before)."""
        now = time.time()
        for kind, paths in (
            ("added", result.added_paths),
            ("changed", result.changed_paths),
            ("removed", result.removed_paths),
        ):
            for path in paths:
                self.stats.changes.appendleft((now, source, kind, path.rsplit("#", 1)[-1]))
        if source in self._no_news:
            self._no_news.discard(source)
            if not self._no_news:
                self.archiver.record.amend("restored", quiet=False)
        elif self.webhooks is not None:
            self.webhooks.scanned(self, source, result)
        if result.added or result.changed or result.removed:
            log.info("source %s: +%d ~%d -%d", source, result.added, result.changed, result.removed)
            found = f"+{result.added} ~{result.changed} -{result.removed}"
            self.history.event(
                "scan", source, found, now=now
            )  # the moment of its files above: the journal opens on them

    def waiting_files(self, source: str) -> tuple[int, int]:
        """The files of a source still to be read for their hash, and their bytes."""
        rows = self.index.pending(-1, (source,))
        return len(rows), sum(row.size for row in rows)

    def shop_delay(self, source: str) -> float:
        """Seconds the pass waits after the last read of this shop before reading it again."""
        return self._shop_delay.get(source, REMOTE_EVERY)

    def next_try(self, source: str) -> float | None:
        """When a shop that fails is read again; None for a folder, and when nothing failed."""
        state, last = self.stats.sources.get(source), self._shop_scanned.get(source)
        if source not in self.shops or state is None or not state.failures or last is None:
            return None
        return round(time.time() + max(0.0, last + self.shop_delay(source) - time.monotonic()))

    def _backoff(self, failures: int) -> float:
        return float(min(RETRY_FIRST * 2 ** (failures - 1), RETRY_MAX) * self._jitter.uniform(0.8, 1.2))

    def _degrade(self, source: str, state: SourceState, why: str | None) -> None:
        """A source is slow or unstable (`why`), or no longer so (None); the journal gets the turns only."""
        was, state.degraded = state.degraded, why is not None
        if why is not None and not was:
            self.history.event("source_degraded", source, why)
        elif was and why is None:
            self.history.event("source_recovered", source)

    def _read_shop(self, source: str, shop: Shop) -> None:
        """Reads a shop, in a thread of its own; the pass applies the outcome (the index is only written there)."""
        began = time.monotonic()
        entries: list[Entry] | None = None
        error: UpstreamError | None = None
        try:
            entries = list(shop.scan())
        except UpstreamError as caught:
            error = caught
        except Exception as caught:
            log.exception("source %s: reading the shop failed", source)
            error = UpstreamError(f"the shop could not be read ({type(caught).__name__})")
        seconds = time.monotonic() - began
        if entries is not None:
            self._read_extras(source, shop)
        with self._read_lock:
            self._read_done[source] = _Read(entries, error, seconds, shop.unnamed if entries is not None else ())
            self._reading.pop(source, None)
        self.wake()

    def _read_extras(self, source: str, shop: Shop) -> None:
        """What a shop gives beside its files (AeroFoil's cheats and requests, the sheets of one that has them)."""
        if source == (self.aero.id if self.aero else None):
            self._mirror(shop)
        if isinstance(shop, LanternShop) and source in self.friends:
            asking.talk(self, source, shop)
        if isinstance(shop, SheetShop):
            try:
                sheets = shop.sheets()
                self.projection.told(source, sheets, shop.unrated())
            except UpstreamError as error:
                self.projection.told(source, None)
                log.warning("source %s: the sheets cannot be read: %s", source, error)

    def _apply_read(self, source: str, outcome: _Read) -> None:
        state = self.stats.sources.setdefault(source, SourceState())
        state.latency = outcome.seconds
        if outcome.error is not None or outcome.entries is None:
            error = outcome.error or UpstreamError("the shop could not be read")
            state.failures += 1
            self._shop_delay[source] = self._backoff(state.failures)
            if isinstance(error, Later):  # it says itself when to come back
                self._shop_delay[source] = max(RETRY_FIRST, error.seconds)
            log.log(
                logging.INFO if isinstance(error, Unlinked) else logging.WARNING,
                "source %s cannot be read (%d in a row, next try in %.0f s): %s",
                source,
                state.failures,
                self._shop_delay[source],
                error,
            )
            if isinstance(error, Withdrawn):
                self._withdraw(source, state, error)
                return
            if source in self.friends and self.shares.silent(source):
                self._withdraw(source, state, Withdrawn(SILENT))
                return
            # A certificate to decide on, or a server to update, is no hiccup: the shop is down at once.
            if state.failures >= DOWN_AFTER or isinstance(error, CertificateBlocked | Outdated | Undecided):
                state.degraded = False  # down says more than degraded: the journal gets the one event
                self._reach(source, state, error)
            else:
                state.error = str(error)
                self._degrade(source, state, str(error))
            return
        if source in self.friends:
            if not self.index.rows(source):  # all it has the day it is linked is no news: only what comes after is
                self.projection.silent.add(source)
            self._hear(source)
        result = self.index.sync(source, outcome.entries)
        self._adopt(source)
        shop_headers.keep_only(source, [e.path for e in (*outcome.entries, *outcome.unnamed)])
        self._check_associations(source, {e.path: (e.size, e.mtime_ns) for e in (*outcome.entries, *outcome.unnamed)})
        self._unnamed(source, outcome.unnamed)
        nups = (
            (e.path.rsplit("#", 1)[-1], e.size, shop_headers.nup_of(source, e.path, e.size, e.mtime_ns))
            for e in (*outcome.entries, *outcome.unnamed)
        )
        self.stats.nups[source] = list(islice(((p, size, says) for p, size, says in nups if says), IGNORED_LIMIT))
        self._unread[source].extend(self._unproven(source, outcome.entries))
        state.failures = 0
        self._shop_delay[source] = REMOTE_EVERY
        self._reach(source, state, None)
        slow = outcome.seconds > SLOW_READ
        self._degrade(source, state, f"the shop took {outcome.seconds:.0f} s to answer" if slow else None)
        self._note(source, result)
        self._remote_wake[source].set()

    def _hear(self, source: str) -> None:
        try:
            self.shares.heard(source)
        except OSError as error:  # its games may then be set aside too early: they come back with its next answer
            log.error("source %s: when it was heard of cannot be written: %s", source, error)

    def _withdraw(self, source: str, state: SourceState, error: Withdrawn) -> None:
        """The server does not let the bridge in, or no longer: what came from it leaves the library now."""
        result = self.index.sync(source, ())
        self.projection.left(source)
        self._unnamed(source, ())
        state.degraded = False
        if isinstance(error, Unlinked):  # nobody was cut off: it waits for a person
            state.reachable, state.error = False, str(error)
        else:
            self._reach(source, state, error)
        self._note(source, result)

    def _adopt(self, source: str) -> None:
        """Take the hashes a Lantern server gives for its files: reading a whole library to list it would take days. A
        file somebody asked to check again (`rehash`) is read all the same."""
        shop = self.shops[source]
        found = [
            (sha256, source, path)
            for path, sha256 in ((r.path, shop.digest(r.path)) for r in self.index.pending(-1, (source,)))
            if sha256 is not None
        ]
        if not found:
            return
        with self.index._file.transaction() as db:  # the SDK takes them one by one, each written to the disk
            db.executemany(
                "UPDATE files SET sha256 = ? WHERE source = ? AND path = ? AND sha256 IS NULL AND priority >= 0", found
            )
        log.debug("source %s: took the hashes of %d files", source, len(found))

    def _unnamed(self, source: str, unnamed: Sequence[Entry]) -> None:
        """The files of a shop nothing identifies: those to read are queued, all are shown with the reason."""
        unnamed = [  # a game may have been chosen for one while the list was read
            e
            for e in unnamed
            if self.associations.get(source, e.path) is None
            or identify_row(None, e.path, e.size, e.mtime_ns, shop=source) is None
        ]
        reasons = [(e, shop_headers.why(source, e.path, e.size, e.mtime_ns)) for e in unnamed]
        now = time.monotonic()
        self._unread[source] = deque(
            e
            for e, reason in reasons
            if reason == shop_headers.UNREAD and self._remote_failed.get((source, e.path), 0) <= now
        )
        self._unnamed_files[source] = {e.path: e for e in unnamed}
        self.stats.left_out[source] = [
            *self.shops[source].left_out,
            *(
                LeftOut(
                    e.path.rsplit("#", 1)[-1],
                    e.size,
                    reason,
                    says if isinstance(says, str) else "",
                    "" if is_nup(e.path) else e.path,  # a .nup says itself what it is: nobody chooses for it
                )
                for e, reason in reasons[:IGNORED_LIMIT]
                for says in (shop_headers.nup_of(source, e.path, e.size, e.mtime_ns),)
            ),
        ]

    def _unproven(self, source: str, entries: Sequence[Entry]) -> list[Entry]:
        """The files of a shop known by a person's choice alone, whose header is still to be read: it may say more."""
        chosen = {one.path for one in self.associations.all(source)}
        now = time.monotonic()
        return [
            e
            for e in entries
            if e.path in chosen
            and own_identity(None, e.path, e.size, e.mtime_ns, shop=source) is None
            and shop_headers.why(source, e.path, e.size, e.mtime_ns) == shop_headers.UNREAD
            and self._remote_failed.get((source, e.path), 0) <= now
        ]

    # The games chosen by hand.

    def ignored_file(self, source: str, path: str) -> Ignored | None:
        """An ignored file a person may say the game of, or one they already did, as it is now; None for any other."""
        chosen = self.associations.get(source, path)
        if name_parts(path) is None or (classify(path) is not None and not is_head(path)):
            return None
        if (root := self.roots.get(source)) is not None:
            # only a path the scan gave is looked at on the disk
            if chosen is None and path not in {p for p, _ in self.stats.ignored.get(source, ())}:
                return None
            try:
                size, mtime_ns = stat_of(root, path)
            except OSError:
                return None  # gone, or a part of it is missing
            own = own_identity(root, path, size, mtime_ns, shop=source)
            return Ignored(source, path, size, mtime_ns, "id") if chosen is not None or own is None else None
        entry = self._unnamed_files.get(source, {}).get(path)
        if entry is not None:
            why = shop_headers.why(source, path, entry.size, entry.mtime_ns)
            return Ignored(source, path, entry.size, entry.mtime_ns, why or "id")
        if chosen is not None and source in self.shops and (source, path) not in self.away:
            return Ignored(source, path, chosen.size, chosen.mtime_ns, "id")
        return None

    def left_out(self) -> list[tuple[str, str, int, str, str, str]]:
        """Every package the library leaves out: its source, its name there, its size, why (a word), what is wrong when
        more is known, and its key when a person may say which game it is (else empty). It looks at the disk for the
        parts of a cut package."""

        def gap(source: str, path: str) -> bool:
            root = self.roots.get(source)
            return classify(path) is not None and (not is_head(path) or root is None or parts_of(root, path) is None)

        files = [
            (source, path, size, "gap", "", "") if gap(source, path) else (source, path, size, "id", "", path)
            for source, found in list(self.stats.ignored.items())
            for path, size in found
        ]
        files += [
            (source, x.path, x.size, x.why, x.detail, x.key if x.why in associations.SETTLED else "")
            for source, some in list(self.stats.left_out.items())
            for x in some
        ]
        return sorted(files)

    def chosen_files(self) -> list[tuple[associations.Association, str]]:
        """The games chosen by hand, each with where it stands: `against` (the file says another), `away` (its source
        does not list it now), `waiting` (to be read or hashed) or `served`."""
        hashed = {(r.source, r.path) for r in self.index.hashed()}
        found = []
        for one in self.associations.all():
            key = (one.source, one.path)
            known = one.source in self.roots or one.source in self.shops
            state = "served" if key in hashed else "waiting"
            if one.against:
                state = "against"
            elif not known or key in self.away:
                state = "away"
            found.append((one, state))
        return found

    def says(self, file: Ignored, app_id: str, version: int) -> str:
        """What the header of a file says against being this version of this application; empty when nothing does."""
        root = self.roots.get(file.source)
        one = associations.Association(file.source, file.path, file.size, file.mtime_ns, app_id, version)
        own = own_identity(root, file.path, file.size, file.mtime_ns, shop=file.source)
        facts = known_facts(root, file.path, file.size, file.mtime_ns, shop=file.source)
        return associations.against(one, own, facts)

    def associate(self, file: Ignored, app_id: str, version: int, name: str, actor: str = "") -> None:
        """Serve this file as the application a person says it is. Raises `OSError` when that cannot be kept."""
        before = self.associations.get(file.source, file.path)
        row = self._row(file.source, file.path)
        same = row is not None and (row.size, row.mtime_ns) == (file.size, file.mtime_ns)
        one = associations.Association(
            file.source,
            file.path,
            file.size,
            file.mtime_ns,
            app_id,
            version,
            name[: associations.MAX_NAME],
            sha256=row.sha256 if row is not None and same else None,
        )
        self.associations.put(one)
        what = "changed to " if before is not None else ""
        log.info("source %s: a file was associated by hand with %s v%d", file.source, app_id, version)
        log.debug("source %s: the file associated with %s is %s", file.source, app_id, file.path)
        self.history.event(
            "associated", one.identity.title_id, f"{file.source}: {what}{app_id} v{version}", actor=actor
        )
        self.stats.ignored[file.source] = [f for f in self.stats.ignored.get(file.source, ()) if f[0] != file.path]
        self.stats.left_out[file.source] = [f for f in self.stats.left_out.get(file.source, ()) if f.key != file.path]
        self._unnamed_files.get(file.source, {}).pop(file.path, None)
        self._read_again(file.source)

    def dissociate(self, source: str, path: str, actor: str = "") -> bool:
        """Forget which game a person said a file is; False when nobody said it. Raises `OSError` as `associate`."""
        one = self.associations.remove(source, path)
        if one is None:
            return False
        self.away.discard((source, path))
        log.info("source %s: the association of a file with %s was removed", source, one.app_id)
        self.history.event("association_removed", one.identity.title_id, f"{source}: {one.app_id}", actor=actor)
        self._read_again(source)
        return True

    def edit_sheet(
        self,
        title_id: str,
        values: Mapping[str, sheet_edits.Value],
        actor: str = "",
        *,
        uploads: Mapping[str, list[sheet_images.Cleaned]] | None = None,
        drop: Collection[str] = (),
        change: Mapping[str, sheet_edits.Value | None] | None = None,
    ) -> list[str]:
        """Keeps what an administrator writes for a game, in place of all that was written for it before, and serves
        it at once; returns the fields that changed. With `change`, `values` is not read: those written stay, but the
        fields of `change`, which take its value or, at None, go back to the sources.

        `uploads` holds new images by field: an icon or a banner takes the place of the one put before, screenshots
        are added to those put before. `drop` names what goes: a field of images, or the file of one screenshot.

        Raises `ImageProblem("full")`, `EditError("screenshots")` for too many of them, and `OSError` when that cannot
        be kept; nothing changes then."""
        with self._editing:
            if change is not None:  # merged here: two who write at once keep both their changes
                merged = {**self.sheet_edits.get(title_id), **change}
                values = {field: value for field, value in merged.items() if value is not None}
            before = self.sheet_edits.images(title_id)
            images = {f: k for f, k in before.items() if f not in drop}
            images["screenshots"] = tuple(k for k in images.get("screenshots", ()) if k.file not in drop)
            new = uploads or {}
            if len(images["screenshots"]) + len(new.get("screenshots", ())) > sheet_edits.MAX_SHOTS:
                raise sheet_edits.EditError("screenshots")
            held = self.sheet_edits.image_names()
            written: list[str] = []
            try:
                for slot, sent in new.items():
                    kept = []
                    for image in sent:
                        name = self.sheet_images.keep(image)
                        written.append(name)
                        kept.append(sheet_edits.Kept(name, image.width, image.height))
                    if slot == "screenshots":
                        both = (*images[slot], *kept)
                        images[slot] = tuple({k.file: k for k in both}.values())
                    elif kept:
                        images[slot] = (kept[-1],)
                changed = self.sheet_edits.put(title_id, values, images)
            except (OSError, ValueError):
                for name in set(written) - held:
                    self.sheet_images.drop(name)
                raise
            unused = (held | set(written)) - self.sheet_edits.image_names()
            if changed:
                log.info("the sheet of %s was changed by hand: %s", title_id, ", ".join(changed))
                self.history.event("sheet_edited", title_id, ", ".join(changed), actor=actor)
                self.projection.retitle(title_id)
                self.browser.forget()
                self.pulse.bump()
            self.projection.forget_own(unused)
            for name in unused:
                self.sheet_images.drop(name)
            return changed

    def _read_again(self, source: str) -> None:
        self.browser.forget()
        if source in self.shops:
            self.source_changed(source)
        else:
            self._scanned_at = None
            self.wake()

    def _row(self, source: str, path: str) -> Row | None:
        return next((r for r in self.index.rows(source) if r.path == path), None)

    def _check_associations(self, source: str, seen: dict[str, tuple[int, int]]) -> None:
        """Hold the choices of a source against its files as they are now, (size, date) by path. One whose file was
        replaced is dropped; one its file contradicts is told to the journal, once; one whose file is not there is
        kept, in case it comes back."""
        chosen = self.associations.all(source)
        if not chosen:
            return
        hashes = {r.path: r for r in self.index.rows(source)}
        root = self.roots.get(source)
        for one in chosen:
            key = (source, one.path)
            if one.path not in seen:
                self.away.add(key)
                continue
            self.away.discard(key)
            size, mtime_ns = seen[one.path]
            row = hashes.get(one.path)
            sha256 = row.sha256 if row is not None and one.fits(row.size, row.mtime_ns) else None
            try:
                if not one.fits(size, mtime_ns) or (one.sha256 and sha256 and one.sha256 != sha256):
                    if not self.associations.swap(one, None):
                        continue
                    log.info("source %s: a file chosen as %s was replaced: the choice is dropped", source, one.app_id)
                    self.history.event("association_lost", one.identity.title_id, f"{source}: {one.app_id}")
                    self._read_again(source)
                    continue
                own = own_identity(root, one.path, size, mtime_ns, shop=source)
                said = associations.against(one, own, known_facts(root, one.path, size, mtime_ns, shop=source))
                if said and said != one.against:
                    log.warning("source %s: a file chosen as %s says it is %s", source, one.app_id, said)
                    self.history.event(
                        "association_conflict", one.identity.title_id, f"{source}: {one.app_id}, the file says {said}"
                    )
                if (said, sha256 or one.sha256) != (one.against, one.sha256):
                    self.associations.swap(one, replace(one, against=said, sha256=sha256 or one.sha256))
            except OSError as error:
                log.warning("%s cannot be written: %s", self.associations.path.name, error.strerror or error)

    def _check_folder(self, source: str, root: Path) -> None:
        seen: dict[str, tuple[int, int]] = {}
        for one in self.associations.all(source):
            try:
                seen[one.path] = stat_of(root, one.path)
            except OSError:
                continue
        self._check_associations(source, seen)

    def read_headers(self, source: str) -> int:
        """Read the headers of a shop's files that nothing identifies, one at a time and for `HEADERS_FOR` seconds at
        most; returns how many were identified. Its list is then read again, and they join the library. A shop that
        fails is left alone until its next list."""
        if source in self.held:
            return 0
        queue, shop = self._unread.get(source), self.shops[source]
        until, found, failures, done = time.monotonic() + HEADERS_FOR, 0, 0, 0
        while queue and time.monotonic() < until and not self._stop.is_set():
            entry = queue.popleft()
            try:
                identity = shop_headers.read(source, shop, entry.path, entry.size, entry.mtime_ns)
            except UpstreamError as error:
                name = entry.path.rsplit("#", 1)[-1]
                log.warning("source %s: the header of %s cannot be read: %s", source, name, error)
                self._remote_failed[(source, entry.path)] = time.monotonic() + REMOTE_RETRY
                failures += 1
                if failures >= HEADERS_FAILURES:
                    queue.clear()
                continue
            failures = 0
            done += 1
            found += identity is not None
        if done:
            log.info("source %s: read the header of %d files, %d identified", source, done, found)
            self.source_changed(source)
        return found

    def _scan_shops(self) -> None:
        """Start reading the shops that are due, wait a little for them, and apply the reads that have ended."""
        started: list[threading.Thread] = []
        for source, shop in self.shops.items():
            if source in self.muted:
                continue
            if source in self._reading:  # still waiting on this shop: it is not asked again
                continue
            failing = self.stats.sources.get(source, SourceState()).failures > 0
            wait = CHANGED_EVERY if source in self._changed and not failing else self.shop_delay(source)
            if time.monotonic() - self._shop_scanned.get(source, -REMOTE_EVERY) < wait:
                continue
            self._changed.discard(source)
            self.stats.sources.setdefault(source, SourceState())
            self._shop_scanned[source] = time.monotonic()
            thread = threading.Thread(
                target=self._read_shop, args=(source, shop), name=f"lantern-bridge-read-{source}", daemon=True
            )
            with self._read_lock:
                self._reading[source] = thread
            thread.start()
            started.append(thread)
        deadline = time.monotonic() + SHOP_WAIT
        for thread in started:
            thread.join(max(0.0, deadline - time.monotonic()))
        with self._read_lock:
            done, self._read_done = self._read_done, {}
        for source, outcome in done.items():
            if source in self.shops:
                self._apply_read(source, outcome)

    def _mirror(self, shop: Shop) -> None:
        """The AeroFoil's cheats come in, and the fate of the requests made through it."""
        if not isinstance(shop, AeroFoil):
            return
        try:
            if self.cheats is not None:
                self.cheats.refresh(shop)
            if self.asks is not None and self.answer_request is not None:
                self.asks.pull(self.answer_request)
        except UpstreamError as error:
            log.warning("source %s: the cheats cannot be read: %s", shop.url, error)

    def source_changed(self, source: str) -> None:
        """A shop said something changed: read it again soon, not after the regular wait."""
        self._changed.add(source)
        self.wake()

    def hash_remote(self, source: str | None = None) -> bool:
        """Hash one file of a shop (of this one when given) by reading it, at the configured rate; True when it
        hashed one."""
        now = time.monotonic()
        asked = tuple(s for s in (self.shops if source is None else (source,)) if s not in self.held)
        if not asked:
            return False
        for row in self.index.pending(20, asked):
            if self._remote_failed.get((row.source, row.path), 0) > now:
                continue
            began = time.monotonic()
            digest, pieces, total = hashlib.sha256(), Pieces(), 0
            limit = self.config.remote_rate * (1 << 20)
            due = 0.0  # seconds the bytes read so far take at the configured rate
            with self._remote_lock:
                self._remote_active += 1
            try:
                for chunk in self.shops[row.source].reader(row.path, row.size, row.mtime_ns)(0, None):
                    if self._stop.is_set():
                        return False
                    digest.update(chunk)
                    pieces.update(chunk)
                    total += len(chunk)
                    if total > row.size:
                        raise UpstreamError("the file is larger than the shop said")
                    if limit:  # the pace is kept on the whole file, so a slow link is never slowed further
                        due += len(chunk) * self._remote_active / limit  # the shops being read share the rate
                        ahead = due - (time.monotonic() - began)
                        if ahead > 0:
                            self._stop.wait(ahead)
                if total != row.size:
                    raise UpstreamError("the file is smaller than the shop said")
                if self.shops[row.source].digest(row.path) not in (None, digest.hexdigest()):
                    raise _Different("the file is not the one the server says it is")
            except UpstreamError as error:
                log.warning("source %s: %s cannot be hashed: %s", row.source, row.path.rsplit("#", 1)[-1], error)
                if isinstance(error, Changed):
                    self.source_changed(row.source)  # its list says what the file is now
                retry = DIFFERENT_RETRY if isinstance(error, _Different) else REMOTE_RETRY
                self._remote_failed[(row.source, row.path)] = time.monotonic() + retry
                continue
            finally:
                with self._remote_lock:
                    self._remote_active -= 1
            if self.cache is not None:
                self.cache.learn(digest.hexdigest(), total, pieces.digests())
            if self.index.set_hash(row, digest.hexdigest()):
                with self._remote_lock:
                    self.stats.timings[(row.source, row.path)] = (time.monotonic() - began, time.time())
                    self.stats.hashed_files += 1
                    self.stats.hashed_bytes += total
                    self.stats.hashing_seconds += time.monotonic() - began
                log.info("source %s: hashed %s", row.source, row.path.rsplit("#", 1)[-1])
                self.pulse.bump()
                return True
        return False

    def _nup(self, source: str, root: Path, path: str, size: int, mtime_ns: int) -> NupInfo | str:
        """What a ``.nup`` file says, read once per version of the file (its header only, never the blobs)."""
        key = (source, path)
        cached = self._nup_cache.get(key)
        if cached is not None and cached[0] == (size, mtime_ns):
            return cached[1]
        try:
            value: NupInfo | str = read_nup(root / path)
        except NupError as error:
            log.debug("source %s: %s is not a valid NUP: %s", source, path, error)
            value = str(error)
        except OSError as error:
            log.debug("source %s: %s cannot be read: %s", source, path, error)
            return "cannot be read"
        log.debug("source %s: read the header of %s", source, path)
        self._nup_cache[key] = ((size, mtime_ns), value)
        return value

    def cycle(self, batch: int = 20, *, scan: bool = True) -> int:
        """One pass: scan the sources (unless `scan` is off), hash a batch, refresh the library."""
        for tidy in self.tidy:
            try:
                tidy()
            except sqlite3.Error as error:
                log.warning("old messages or telemetry could not be erased: %s", type(error).__name__)
        self._start_dates()
        if not self.games_on:
            self.projection.refresh()  # lists nothing; the sources are not read and nothing kept is let go
            if not self.listed:
                self.listed = True
                self.services.wake()
            self.pulse.bump()
            return 0
        self._scan_shops()
        for source, root in self.roots.items() if scan else ():
            state = self.stats.sources.setdefault(source, SourceState())
            skipped: list[tuple[str, int]] = []
            nups: list[tuple[str, int, int]] = []
            try:
                result = self.index.sync(source, scan_packages(root, skipped, nups, source))
                self.stats.ignored[source] = skipped
                self.stats.nups[source] = [
                    (path, size, self._nup(source, root, path, size, ns)) for path, size, ns in nups
                ]
            except OSError as error:
                log.warning("source %s cannot be read: %s", source, error)
                self._reach(source, state, error)
                continue
            self._reach(source, state, None)
            try:  # read here, in the scanning thread: a stalled network volume must not stall the pages
                state.free = shutil.disk_usage(root).free
            except OSError:
                state.free = None
            self._note(source, result)
            self._check_folder(source, root)
        arrived = self._record_arrivals()
        waiting = {(row.source, row.path): row for row in self.index.pending(batch)}
        began = time.monotonic()

        mark = time.monotonic()

        def hashed(source: str, path: str) -> None:
            nonlocal mark
            now = time.monotonic()
            self.stats.timings[(source, path)] = (now - mark, time.time())
            mark = now
            self.stats.hashed_files += 1
            row = waiting.get((source, path))
            self.stats.hashed_bytes += row.size if row is not None else 0
            if row is not None and (root := self.roots.get(source)) is not None:
                # the file was just read for its hash: its header says who it is (ticket, cnmt.xml, installed size)
                package_facts.facts_of(root, path, row.size, row.mtime_ns, read_now=True)
            self.pulse.bump()

        self.hashing = any(source in self.roots for source, _ in waiting)
        try:
            done = hash_many(
                self.index,
                self.roots,
                threads=workers(self.config.hash_threads),
                limit=batch,
                on_hashed=hashed,
                learn=self.cache.learn if self.cache is not None else None,
            )
        finally:
            self.hashing = False
        self.stats.hashing_seconds += time.monotonic() - began
        self._read_known(batch * 5)
        taken = self.projection.fetch_pictures() + self.projection.fetch_atlas_images()
        taken += self.projection.fetch_nlib()
        self.projection.refresh()
        self.projection.silent.clear()
        if not self.listed:
            self.listed = True
            self.services.wake()  # nothing is "being read" any more
        if self.cache is not None:
            known = {row.sha256 for row in self.index.hashed() if row.sha256}
            known |= {p.sha256 for entry in self.projection.library.homebrew(()) for p in packages_of(entry)}
            copies = self.mirroring.copies() if self.mirroring is not None else set[str]()
            self.cache.listed(self.projection.relayed() | copies, known | copies)
            self.keeper.plan()
        self.pulse.bump()
        return done + arrived + taken

    def _start_dates(self) -> None:
        if not self._dating:
            self._dating = True
            self.history.start_arrivals(self._there)

    def fill(self, before: Runtime | None = None) -> None:
        """Fill the library from the index, before anything is served and any source is read: a slow source would leave
        the consoles with no game until it answers. `before`: the runtime this one replaces, on a change of settings."""
        if not self.games_on:
            self.listed = True  # there is nothing to read: a file that is not known is not one to ask again for
        try:
            if before is not None and before.listed and before.games_on:
                self._take_over(before)
            elif self.games_on and any(isinstance(shop, SheetShop) for shop in self.shops.values()):
                self.unread = True
                return  # the age ratings are in the sheets of these sources: no game is shown before they are asked
            began = time.monotonic()
            self._start_dates()
            self.projection.refresh()
            apps, titles = self.projection.served()
            log.info("the library has %d files of %d games, from the index", apps, titles)
            log.debug("the library was filled from the index in %.2f s", time.monotonic() - began)
        except Exception:  # the first pass fills it, as it would have
            self.unread = True
            log.exception("the library could not be filled from the index; waiting for the first pass")

    def _take_over(self, before: Runtime) -> None:
        """What was seen of the sources that stay as they were, and what was not told yet."""
        old = {source.id: source for source in before.config.sources}
        same = {source.id for source in self.config.sources if old.get(source.id) == source}
        self.projection.take_over(before.projection, same)
        for source in same:
            if (state := before.stats.sources.get(source)) is not None:
                self.stats.sources[source] = replace(state)
            _pass_on(before.stats.ignored, self.stats.ignored, source)
            _pass_on(before.stats.left_out, self.stats.left_out, source)
            _pass_on(before.stats.nups, self.stats.nups, source)
            _pass_on(before._unnamed_files, self._unnamed_files, source)
        self.came = before.came
        self.listed = True

    def _there(self) -> Iterator[tuple[str, int]]:
        """The versions the index knows, hashed or waiting."""
        for row in self.index.rows():
            identity = identify_row(self.roots.get(row.source), row.path, row.size, row.mtime_ns, shop=row.source)
            if identity is not None:
                yield from identity.versions

    def _read_known(self, limit: int) -> None:
        """Read the packages already hashed (by an older bridge, or whose facts were forgotten): at most `limit`
        a pass, so that a big library is read over several passes without stalling the hashing."""
        store = package_facts.STORE
        if store is None:
            return
        taken = 0
        for row in self.index.hashed():
            root = self.roots.get(row.source)
            if root is None or store.get(str(root / row.path), row.size, row.mtime_ns)[0]:
                continue
            if taken >= limit:
                break
            package_facts.facts_of(root, row.path, row.size, row.mtime_ns, read_now=True)
            taken += 1

    def check_index(self, now: float | None = None) -> list[str]:
        """Check the index file once a day; returns what is wrong (the last answer between two runs)."""
        now = time.time() if now is None else now
        if self._index_checked is not None and now - self._index_checked < EVERY:
            return self.index_problems
        self._index_checked = now
        found = problems(self.state_dir / "index.sqlite3")
        if found and found != self.index_problems:
            log.error("the index is damaged: %s", "; ".join(found))
            self.history.event("index_corrupt", detail="; ".join(found))
        self.index_problems = found
        return found

    def _idle(self) -> float:
        """How long an idle bridge waits: less when a shop that changed was read too recently to be read again."""
        soon = any(self.stats.sources.get(source, SourceState()).failures == 0 for source in list(self._changed))
        return CHANGED_EVERY if soon else IDLE

    def _loop(self) -> None:
        busy = False
        while not self._stop.is_set():
            try:
                now = time.monotonic()
                scan = self._scanned_at is None or not busy or now - self._scanned_at >= RESCAN_WHILE_BUSY
                if scan:
                    self._scanned_at = now
                busy = self.cycle(scan=scan) > 0
                self.check_index()
            except Exception:
                log.exception("a pass failed; trying again")
                busy = False
            if not busy:
                self._wake.wait(self._idle())
            self._wake.clear()

    def _remote_loop(self, source: str) -> None:
        """Files of a shop are hashed apart from the local ones and from the other shops', one at a time: a big file
        takes hours, and a slow shop holds back only its own."""
        busy = False
        while not self._stop.is_set():
            was = busy
            try:
                self.read_headers(source)
                busy = self.hash_remote(source) or bool(self._unread.get(source))
            except Exception:
                log.exception("hashing over the network failed; trying again")
                busy = False
            if was and not busy:
                self.wake()  # the last file is hashed: the library shows it now, not at the next regular pass
            if not busy:
                self._remote_wake[source].wait(30)
            self._remote_wake[source].clear()

    def rehash(self, files: list[tuple[str, str]]) -> int:
        """Hash these files again, first in line; returns how many were queued."""
        done = self.index.rehash_files(files)
        for source, path in files:
            self._remote_failed.pop((source, path), None)
            if source in self.shops and identify(path) is None:  # known by its header only: that is read again too
                shop_headers.forget(source, [path])
                self._changed.add(source)
        self.browser.forget()
        self.wake()
        return done

    def forget_file(self, source: str, path: str) -> None:
        """A file of a folder was deleted from the pages: the index drops that row now, not at the next pass."""
        # the priority only counts for a new row, and none of these is
        self.index.sync(
            source, [Entry(r.path, r.size, r.mtime_ns, 0) for r in self.index.rows(source) if r.path != path]
        )
        self.browser.forget()
        self.wake()

    @property
    def far(self) -> bool:
        """Whether some source is far: its games are then kept here."""
        return bool(self.shops or self.projection.slow)

    def source_of(self, path: str) -> str:
        """The source of a file of this machine; `homebrew` for those the bridge fetches itself."""
        inside = [(len(str(root)), source) for source, root in self.roots.items() if Path(path).is_relative_to(root)]
        return max(inside)[1] if inside else "homebrew"

    def rescan(self) -> None:
        """Read every source again now: the shops too, which are otherwise read every few minutes."""
        self._shop_scanned.clear()
        self._shop_delay.clear()
        self._scanned_at = None
        self.browser.forget()
        self.wake()

    def wake(self) -> None:
        """Run the next pass now rather than after the idle wait."""
        self._wake.set()

    def _source_risks(self, names: set[str], number: int) -> tuple[dict[str, Known], set[str]]:
        """What the homebrew sources know of a project followed on its own."""
        sources = getattr(self, "homebrew_sources", None)  # not yet made when the repositories are first loaded
        return sources.risks_of(names, number) if sources is not None else ({}, set())

    def _source_id(self, ident: str) -> bool:
        """Whether an id is in the names of a homebrew source: a repository followed on its own may not take it."""
        shelves = self.homebrew_sources.shelves.values() if self.homebrew_sources is not None else ()
        return any(s.source is not None and ident.startswith(f"{s.source.id}.") for s in list(shelves))

    def start(self) -> None:
        self.history.event("started", detail=__version__)
        if self.webhooks is not None:
            self.webhooks.start()
        if self.mail is not None:
            self.mail.start()
        if self.notices is not None:
            self.notices.start()
        if self.cache is not None:
            self.cache.start()
        if self.mirrors is not None:
            self.mirrors.start()
        if self.mirroring is not None:
            self.mirroring.configure(self.roles(), run=True)
        if self.network is not None:
            self.network.start()
        if self.line is not None:
            self.line.start()
        if self.maintenance is not None:
            self.maintenance.start()
        if self.announcer is not None:
            self.announcer.start()
        self._services_thread = threading.Thread(
            target=self.services.run, args=(self._stop,), name="lantern-bridge-status", daemon=True
        )
        self._services_thread.start()
        if self.twins is not None:
            # it only waits and asks: it ends with the process, and is not waited for
            threading.Thread(
                target=self.twins.run, args=(self._stop,), name="lantern-bridge-twins", daemon=True
            ).start()
        # it only waits and asks: it ends with the process
        threading.Thread(
            target=self.serving_key.run, args=(self._stop,), name="lantern-bridge-serving-key", daemon=True
        ).start()
        if self.companions is not None:
            threading.Thread(
                target=self.companions.run, args=(self._stop,), name="lantern-bridge-companions", daemon=True
            ).start()
        if self.updates is not None:
            self._updates_thread = threading.Thread(
                target=self.updates.run, args=(self._stop,), name="lantern-bridge-updates", daemon=True
            )
            self._updates_thread.start()
        if self.config.mqtt is not None:
            self.publisher = Publisher(self, self.config.mqtt)
            self.publisher.start()
        if self.postman is not None:
            self.postman.start()
        self._thread = threading.Thread(target=self._loop, name="lantern-bridge-index", daemon=True)
        self._thread.start()
        if self.games_on:
            self._chunk_thread = threading.Thread(
                target=self.chunk_reader.run, args=(self._stop,), name="lantern-bridge-chunks", daemon=True
            )
            self._chunk_thread.start()
        if self.inbox is not None:
            self._inbox_thread = threading.Thread(
                target=self._inbox_loop, args=(self.inbox,), name="lantern-bridge-inbox", daemon=True
            )
            self._inbox_thread.start()
        for source in self.shops if self.games_on else ():
            hasher = threading.Thread(
                target=self._remote_loop, args=(source,), name=f"lantern-bridge-remote-{source}", daemon=True
            )
            hasher.start()
            self._remote_threads.append(hasher)
        if self.releases is not None:
            self._releases_thread = threading.Thread(
                target=self.releases.run, args=(self._stop,), name="lantern-bridge-homebrew", daemon=True
            )
            self._releases_thread.start()
        if (
            self.homebrew_sources is not None
            and registry.on(self.config, "homebrew-lists")
            and any(one.enabled for one in self.config.homebrew_sources)
        ):
            self._sources_thread = threading.Thread(
                target=self.homebrew_sources.run,
                args=(self._stop,),
                name="lantern-bridge-homebrew-sources",
                daemon=True,
            )
            self._sources_thread.start()
        if self.atlas is not None:
            self._atlas_thread = threading.Thread(
                target=self.atlas.run, args=(self._stop, self.wake), name="lantern-bridge-atlas", daemon=True
            )
            self._atlas_thread.start()
        if self.archiver.plan.enabled or self.archiver.plan.key:
            self._backup_thread = threading.Thread(
                target=self.archiver.run, args=(self._stop,), name="lantern-bridge-backup", daemon=True
            )
            self._backup_thread.start()
        for source, shop in self.shops.items():
            if isinstance(shop, Live):
                watcher = threading.Thread(
                    target=shop.watch,
                    args=(lambda source=source: self.source_changed(source), self._stop),
                    name=f"lantern-bridge-watch-{source}",
                    daemon=True,
                )
                watcher.start()
                self._watchers.append(watcher)

    def roles(self) -> list[Role]:
        """The servers this bridge serves as a mirror of, as the settings say."""
        found = []
        for source in self.config.sources:
            shop = self.shops.get(source.id)
            if isinstance(source, LanternSource) and source.mirror is not None and isinstance(shop, LanternShop):
                spki = server_spki(self.config) if source.mirror.startswith("https:") else None
                found.append(Role(source.id, shop, source.mirror, spki))
        return found

    def stop(self) -> None:
        self.halt()
        self.close()

    def halt(self) -> None:
        """Stops what runs by itself (the passes, the broker, the notifications) and keeps the stores open, so a
        request still being answered can read them: a settings reload halts the old runtime, lets its last requests
        finish, then closes it."""
        if self.announcer is not None:
            self.announcer.stop()
        if self.publisher is not None:
            self.publisher.stop()
        if self.postman is not None:
            self.postman.stop()
        if self.notifier is not None:
            self.notifier.close()
        if self.updates is not None:
            self.updates.close()
        self._stop.set()
        self._wake.set()
        if self.atlas is not None:
            self.atlas.wake()
        self.services.wake()
        for wake in self._remote_wake.values():
            wake.set()
        if self.homebrew_sources is not None:
            self.homebrew_sources.wake()
        for thread in (
            self._thread,
            *self._remote_threads,
            self._chunk_thread,
            self._inbox_thread,
            self._atlas_thread,
            self._backup_thread,
            self._updates_thread,
            self._releases_thread,
            self._sources_thread,
            self._services_thread,
            *self._watchers,
        ):
            if thread is not None:
                thread.join(timeout=10)

    def close(self) -> None:
        if self.inbox is not None:
            self.inbox.close()
        for shop in self.shops.values():
            shop.close()
        if self.atlas_images is not None:
            self.atlas_images.close()
        if self.nlib is not None:
            self.nlib.close()
        if self.atlas is not None:
            self.atlas.close()
        if self.releases is not None:
            self.releases.close()
        if self.homebrew_sources is not None:
            self.homebrew_sources.close()
        self.services.close()
        self.problems.close()
        self.traffic.close()
        self.history.close()
        self.counts.close()
        self.diary.close()
        self.index.close()
        if self.requests is not None:
            self.requests.close()
        if self.ledger is not None:
            self.ledger.close()
