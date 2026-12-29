# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""Another Lantern server as a source: most often the bridge of a relative, or one's own in another place.

The bridge is let in there as a console is: a code somebody approves, or an invitation (`lantern_bridge.neighbours`). It
then reads what any app would, with the SDK's client: the list of the games and their hashes, the sheets, the images
and the files. Nothing is asked of the other server that it does not already give to a console.

**Its word is followed.** What its account may not see (an age limit, a hidden game) never arrives here. A server that
asks for time (429, 503 with ``Retry-After``, a maintenance) is left alone that long; one that gave all it gives in a
month is only asked for no file. A server that answers that the
access is over is `Withdrawn`: its games leave the library at once. One that does not answer is only down: its games
stay listed, and those kept here are still served.

**Its word is not trusted for more than that.** Its hashes are taken from the list, so that a library is not read whole
to be shown; the bytes are compared with them before they are kept (`game_cache`), and a file that differs is not
served. Every address must keep its origin, and every answer is limited in size and in number.

**A game goes through one bridge, never two.** Two bridges that read each other would else send a file back and forth
for ever, and three in a ring as well. A bridge says on `CHANNEL` which of its games come from another Lantern server,
and those are not taken from it. It also refuses to give such a file to a reader that says it is a bridge (`VIA`).
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from math import inf
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode, urlsplit

import httpx
from lantern import DocumentError, LanternError
from lantern._base import JSONObject
from lantern.chunks import FIXED, FIXED_SIZE
from lantern.client import LanternClient
from lantern.client.core import ERROR_BODY, retry_signature
from lantern.client.delta import check_range, range_headers
from lantern.client.httpx_transport import HttpxTransport
from lantern.client.transport import Response
from lantern.errors import (
    AccountFrozen,
    BadRequest,
    Forbidden,
    Gone,
    InMaintenance,
    NotFound,
    ProblemError,
    SignatureRefused,
    SlowDown,
    TransportError,
    Unauthorized,
    Unavailable,
    UnexpectedResponse,
)
from lantern.limits import load_json
from lantern.models import App, Handshake, Image, Title
from lantern.server.accounts import parse_time
from lantern.server.file_index import Entry
from lantern.signatures import DeviceKey

from lantern_bridge import __version__, nearby, shop_headers
from lantern_bridge.identify import build, identify, name_parts
from lantern_bridge.nup import is_nup
from lantern_bridge.sources.certificates import Door
from lantern_bridge.sources.sheets import MAX_IMAGE, MAX_SCREENSHOTS, Picture, Sheet, SheetShop, image_kind
from lantern_bridge.sources.tinfoil import (
    MAX_FILES,
    TIMEOUT,
    Later,
    Listed,
    Unlinked,
    UpstreamError,
    Withdrawn,
    origin,
    unreachable,
)

if TYPE_CHECKING:
    from lantern_bridge.neighbours import Link

log = logging.getLogger("lantern_bridge.lantern")

#: Where a bridge says to another what only a bridge needs (see `lantern_bridge.channel`).
CHANNEL = "/api/link/v1"
CHANNEL_SCHEMA = 1
#: Where a bridge that serves the files of another one speaks with it (see `lantern_bridge.mirroring`).
MIRROR = "/api/link/v1/mirror"
#: Where a bridge leaves its sealed copies with another one, and takes them back (see `lantern_bridge.standby`).
LEFT = "/api/link/v1/copy"
#: Where a bridge says which games it would like of another one (see `lantern_bridge.asking`).
ASK = "/api/link/v1/ask"
#: Where a bridge says who its accounts are, and asks for an invitation for one of its consoles (see
#: `lantern_bridge.companions`).
ACCOUNTS, INVITATION = "/api/link/v1/accounts", "/api/link/v1/invitation"
#: Bytes of a copy in one request: a line that breaks loses no more.
PIECE = 4 << 20
#: Sent with each request for a file: the uid of the bridge that reads.
VIA = "Lantern-Bridge-Via"
#: Sent besides with a request for a copy a mirror keeps: it is answered from the disk of the bridge, or not at all.
COPY = "Lantern-Bridge-Copy"
#: On the channel, and in the refusal of a file: until when this bridge had all it may take of the other in a month.
SPENT = "spent_until"
#: Such a time is not believed further than that, in seconds.
MONTH = 32 * 86400.0
AGENT = f"lantern-bridge/{__version__}"
PLATFORM = "switch"
SCOPE = "library"

#: Pieces of files read at once from one server: it is somebody's home, not a shop.
READS = 4
#: Seconds after which the whole list is read again, whatever the changes said.
WHOLE_EVERY = 3600.0
#: The most pages of a list, and title changes, read in one go.
MAX_PAGES = 4000
#: The largest file taken, and the longest time a server may ask to be left alone.
MAX_SIZE, MOST_PATIENCE = 1 << 40, 3600.0
#: Seconds a server that said "later" without a time is left alone.
PATIENCE = 30.0
#: Seconds one question "what changed?" may wait at the server, and those before the next after a failure.
WAIT, WAIT_AGAIN = 50, (5.0, 300.0)
MAX_CHANNEL = 8 << 20
MAX_NAME = 120

_SHA256 = re.compile(r"[0-9a-f]{64}")
_TITLE = re.compile(r"[0-9A-F]{16}")
_APP = re.compile(r"[A-Za-z0-9._-]{1,64}")
_VERSION = re.compile(r"[0-9A-Za-z.+-]{1,40}")
_BAD_IN_NAME = re.compile(r"[\x00-\x1f\x7f/\\#\[\]]+")

NOT_LINKED = "the bridge is not connected to this server yet"
OTHER_ADDRESS = "the address of this server changed: connect the bridge to it again"
OTHER_SERVER = "another server answers at this address: connect the bridge to it again"
ITSELF = "this address is the bridge itself"
OPEN_TO_ALL = "this bridge is open to everybody: the games of another server are not taken while it is"
NO_LONGER = "the server does not let the bridge in any more"
FROZEN = "the account of the bridge is suspended on this server"
NO_LIBRARY = "the server does not let the bridge see its library"
NO_FILE = "the server does not have this file any more"
SILENT = "nothing was heard of this bridge for 30 days: its games are set aside until it answers"
NO_MIRRORS = "the server is not a bridge that takes mirrors"
NO_COPIES = "the server is not a bridge that keeps copies"
NO_ASKING = "the server is not a bridge that can be asked for games"
NO_ACCOUNTS = "the server is not a bridge that takes the accounts of another one"
#: Nobody was cut off: the bridge waits for a person to connect it.
WAITS = (NOT_LINKED, OTHER_ADDRESS, OTHER_SERVER)
#: What only a person can settle, said as it is by the pages, which translate it.
SAID = (
    *WAITS,
    ITSELF,
    OPEN_TO_ALL,
    NO_LONGER,
    FROZEN,
    NO_LIBRARY,
    SILENT,
)


class NotThere(UpstreamError):
    """The server does not know what it is asked."""


@dataclass(frozen=True, slots=True)
class _File:
    """A game of the server: where its bytes are, and what it is here."""

    path: str
    url: str
    size: int
    sha256: str
    title_id: str
    said: shop_headers.Said
    cut: bool  # the server gives the digests of its pieces


@dataclass(frozen=True, slots=True)
class Neighbour:
    """What the other bridge says of itself on the channel; nothing of a server that has none."""

    bridge: bool = False
    version: str | None = None
    address: str | None = None
    linked: frozenset[str] = frozenset()  # its games that come from another Lantern server
    asks: bool = False  # it can be asked for games
    spent_until: float | None = None  # this bridge had what it may take in a month: when it may go on (unix time)


def clean_name(name: str) -> str:
    return " ".join(_BAD_IN_NAME.sub(" ", name).split())[:MAX_NAME].strip()


def _file(app: App, address: Callable[[str, str], str]) -> _File | None:
    """The game a listed app is; None for what the library would not take, whatever the server says of it."""
    app_id, sha256, form = app.app_id.upper(), app.sha256.lower(), app.format.lower()
    if (
        app.platform != PLATFORM
        or not _APP.fullmatch(app.id)
        or not _TITLE.fullmatch(app_id)
        or not _SHA256.fullmatch(sha256)
        or not 0 < app.size <= MAX_SIZE
        or not 0 <= app.version_code < 1 << 32
        or not (name_parts(f"x.{form}") or is_nup(f"x.{form}"))
    ):
        return None
    what = build(app_id, app.version_code, "", form)
    if what.type != app.type:
        return None
    try:
        url = address(app.file, "a file")
    except (LanternError, ValueError):
        return None
    system = app.min_system
    said = shop_headers.Said(
        version_name=app.version_name,
        installed_size=app.installed_size,
        system=system.version if system is not None else None,
        system_exact=system is not None and system.exact,
    )
    name = clean_name(app.name or "") or app_id
    path = f"{sha256}#{name} [{app_id}][v{app.version_code}].{form}"
    return _File(path, url, app.size, sha256, what.title_id, said, app.chunks is not None)


class LanternShop(SheetShop):
    """A Lantern server the bridge was let in."""

    most = READS
    rates = True

    def __init__(
        self,
        url: str,
        *,
        source: str = "",
        link: Callable[[], Link | None] = lambda: None,
        uid: str = "",
        public: bool = False,
        client: httpx.Client | None = None,
        door: Door | None = None,
    ) -> None:
        super().__init__(url, client=client or nearby.client(url, TIMEOUT), door=door)
        self._owns = client is None
        self.source, self._link, self.uid, self.public = source, link, uid, public
        self.neighbour = Neighbour()
        self.software: str | None = None  # what runs there, when it says so to anybody
        #: How many games of the last list were not taken because they come from another Lantern server.
        self.passed_on = 0
        self._transport = HttpxTransport(self._client)
        self._lock = threading.RLock()
        self._held: tuple[Link, LanternClient] | None = None
        self._until = 0.0  # when the server may be asked again (monotonic)
        self._files_until = 0.0  # likewise for a file, when the volume of the month is used up; the rest goes on
        self._apps: dict[str, App] | None = None  # as listed, by the server's id
        self._files: dict[str, _File] = {}  # those taken, by path
        self._since: str | None = None
        self._read_whole = -inf
        self._rights: tuple[object, ...] = ()
        self._sheets: dict[str, Title] | None = None
        self._sheets_since: str | None = None
        self._changed: Callable[[], None] = lambda: None
        self._closed = threading.Event()

    # -- asking ----------------------------------------------------------------------------------------------

    def stranger(self, token: str | None = None, key: str | None = None) -> LanternClient:
        """A client of this server; without a token, as anybody who comes to its door."""
        return LanternClient(
            self.url,
            user_agent=AGENT,
            platform=PLATFORM,
            token=token,
            key=DeviceKey.from_b64(key) if key is not None else None,
            transport=self._transport,
            mirror_transport=self._transport,
            peer_transport=self._transport,
            timeout=30.0,
        )

    def api(self) -> LanternClient:
        """The client that has the bridge's own token; `Unlinked` without one, or when it was given elsewhere."""
        link = self._link()
        if link is None:
            raise Unlinked(NOT_LINKED)
        if origin(link.url) != origin(self.url):
            raise Unlinked(OTHER_ADDRESS)  # the token goes to the server that gave it, and nowhere else
        with self._lock:
            if self._held is None or (self._held[0].token, self._held[0].key) != (link.token, link.key):
                self._held = link, self.stranger(link.token, link.key)
                self._forget()
            return self._held[1]

    def _forget(self) -> None:
        self._apps = self._sheets = self._since = self._sheets_since = None

    @contextmanager
    def asking(self) -> Iterator[None]:
        """What the server is asked goes on in here: its refusals and its silences come out as this package's."""
        if (left := self._until - time.monotonic()) > 0:
            raise Later("the server asked for time", left)
        try:
            yield
        except UpstreamError:
            raise
        except (LanternError, ValueError) as error:
            raise self._told(error) from error

    def _told(self, error: Exception) -> UpstreamError:
        if isinstance(error, TransportError):
            return unreachable(error.__cause__ or error, "the server cannot be reached")
        if isinstance(error, SlowDown) and error.problem is not None:
            until = _until(error.problem.extra.get(SPENT))
            if until is not None:  # asked again now and then: they may let it have more over there
                self.neighbour = replace(self.neighbour, spent_until=until)
                seconds = min(MOST_PATIENCE, until - time.time())
                self._files_until = time.monotonic() + seconds
                return Later("the server gave all it gives in a month", seconds)
        if isinstance(error, (SlowDown, Unavailable, InMaintenance)):
            seconds = min(MOST_PATIENCE, max(1.0, float(error.retry_after or PATIENCE)))
            self._until = time.monotonic() + seconds
            what = "too many requests" if isinstance(error, SlowDown) else "it is busy, or being looked after"
            return Later(f"the server asked for time ({what})", seconds)
        # A page of a proxy may answer 401 or 403 too: only Lantern's own words end an access.
        if isinstance(error, ProblemError) and error.problem is not None:
            if isinstance(error, AccountFrozen):
                return Withdrawn(FROZEN)
            if isinstance(error, Forbidden):
                return Withdrawn(NO_LIBRARY)
            if isinstance(error, SignatureRefused):
                return UpstreamError(f"the server does not take the bridge's signature ({error.code})")
            if isinstance(error, Unauthorized):
                return Withdrawn(NO_LONGER)
        if isinstance(error, ProblemError):
            return UpstreamError(f"the server answered {error.status}")
        return UpstreamError(f"the server's answer cannot be read ({type(error).__name__})")

    @contextmanager
    def _open(
        self,
        api: LanternClient,
        url: str,
        headers: dict[str, str],
        body: JSONObject | None = None,
        raw: bytes | None = None,
    ) -> Iterator[Response]:
        """The answer to a signed GET of an address of the server, whatever is there; to a POST with a `body`, to a PUT
        with bytes."""
        with self.asking():
            for attempt in (0, 1):
                method = "PUT" if raw is not None else "GET" if body is None else "POST"
                request = api.core.prepare(method, url, body, headers, raw=raw)
                with api.transport.send(request, timeout=float(TIMEOUT.read or 30)) as answer:
                    if answer.status < 300:
                        yield answer
                        return
                    refusal = answer.read(ERROR_BODY)
                    error = api.core.error("a file", answer.status, answer.headers, refusal)
                if not retry_signature(api.core, error, request, attempt):
                    raise error

    # -- the list --------------------------------------------------------------------------------------------

    def greet(self, api: LanternClient | None = None) -> Handshake:
        """What the server says of itself: to anybody, or to who has the token of `api`."""
        with self.asking():
            hello = (api or self.stranger()).handshake()
        made = hello.software
        self.software = f"{made.name or ''} {made.version or ''}".strip()[:60] or None if made is not None else None
        if hello.uid == self.uid:
            raise Withdrawn(ITSELF)
        return hello

    def hello(self) -> Handshake:
        """The same, checked: it is the server that was connected, and it still lets the bridge in."""
        api = self.api()
        hello, link = self.greet(api), self._link()
        if link is None or hello.uid != link.uid:
            raise Unlinked(OTHER_SERVER)
        if hello.account.state == "anonymous":
            raise Withdrawn(NO_LONGER)
        if hello.account.state == "frozen":
            raise Withdrawn(FROZEN)
        if SCOPE not in hello.account.scopes or not api.core.offers("library"):
            raise Withdrawn(NO_LIBRARY)
        return hello

    def _read_list(self) -> None:
        """Brings `_apps` up to date: what changed since the last time, or the whole list."""
        if self.public:
            raise Withdrawn(OPEN_TO_ALL)
        hello, api = self.hello(), self.api()
        cap = hello.account.rating_cap
        rights = (hello.uid, tuple(sorted(hello.account.scopes)), json.dumps(cap.to_json()) if cap else "")
        if rights != self._rights:  # what it may see is not the same any more
            self._forget()
            self._rights = rights
        whole = self._apps is None or self._since is None or time.monotonic() - self._read_whole >= WHOLE_EVERY
        moved = whole
        with self.asking():
            if not whole and self._apps is not None:
                try:
                    changes = api.changes(self._since, platform=PLATFORM)
                except (Gone, BadRequest):  # too old, or given before the server started again
                    whole = moved = True
                else:
                    moved = bool(changes.added or changes.removed)
                    for app_id in changes.removed:
                        self._apps.pop(app_id, None)
                    for app in changes.added:
                        self._apps[app.id] = app
                    # an age that hides a game now is told by nothing else than the mark that moved
                    whole = cap is not None and changes.since != self._since
                    self._since = changes.since
            if whole:
                # the mark first: what changes while the pages are read is then told again
                since = api.changes(platform=PLATFORM).since if api.core.offers("changes") else None
                self._apps = self._pages(api, hello)
                self._since, self._read_whole = since, time.monotonic()
        if moved or self.spent_until is not None:
            self.neighbour = self._ask_neighbour(api)
            if self.neighbour.spent_until is None:
                self._files_until = 0.0
        self.version = self.neighbour.version or self.software

    @property
    def spent_until(self) -> float | None:
        """When the server gives files again, once this bridge had all it may take in a month (unix time)."""
        until = self.neighbour.spent_until
        return until if until is not None and until > time.time() else None

    @staticmethod
    def _pages(api: LanternClient, hello: Handshake) -> dict[str, App]:
        found: dict[str, App] = {}
        size = hello.limits.page_size if hello.limits is not None else None
        cursor: str | None = None
        for _ in range(MAX_PAGES):
            page = api.apps(platform=PLATFORM, page_size=size, cursor=cursor)
            for app in page.items:
                found[app.id] = app
            if len(found) > MAX_FILES:
                log.warning("the server lists more than %d files: the rest is ignored", MAX_FILES)
                return dict(list(found.items())[:MAX_FILES])
            if page.next is None or page.next == cursor:
                return found
            cursor = page.next
        raise UpstreamError("the server's list has no end")

    def _ask_neighbour(self, api: LanternClient) -> Neighbour:
        try:
            with self._open(api, api.core.root + CHANNEL, {"Accept-Encoding": "identity"}) as answer:
                if "json" not in (answer.headers.get("Content-Type") or ""):
                    return Neighbour()
                return read_neighbour(load_json(answer.read(MAX_CHANNEL), limit=MAX_CHANNEL, where="the channel"))
        except UpstreamError as error:
            why = error.__cause__
            if isinstance(why, ProblemError) and why.status < 500 and not isinstance(error, (Later, Withdrawn)):
                return Neighbour()  # another kind of server, or a bridge from before the channel
            if isinstance(why, (DocumentError, UnexpectedResponse)):
                return Neighbour()
            raise

    def _take(self) -> list[_File]:
        api, taken, passed = self.api(), {}, 0
        for app in (self._apps or {}).values():
            if app.id in self.neighbour.linked:
                passed += 1
                continue
            if (file := _file(app, api.core.on_origin)) is not None:
                taken[file.path] = file
        self._files, self.passed_on = taken, passed
        return list(taken.values())

    def listing(self) -> Iterator[Listed]:
        self._read_list()
        for file in self._take():
            yield Listed(file.url, file.path.partition("#")[2], file.size)

    def scan(self) -> Iterator[Entry]:
        self._read_list()
        files = self._take()
        shop_headers.remember(self.source, [(f.path, f.size, f.said) for f in files if identify(f.path) is not None])
        unnamed: list[Entry] = []
        for file in files:
            identity = self.known(file.path, file.size, 0)
            if identity is not None:
                yield Entry(file.path, file.size, 0, identity.priority)
            else:
                unnamed.append(Entry(file.path, file.size, 0))
        self.unnamed = unnamed

    def digest(self, path: str) -> str | None:
        sha256 = path.partition("#")[0]
        return sha256 if _SHA256.fullmatch(sha256) else None

    def told(self, path: str) -> bytes | None:
        """What the server says of the pieces of a file (SPEC.md § 22), when it cuts it as the cache does. It proves
        nothing: whoever lies about a file lies about its pieces too."""
        file = self._files.get(path)
        return self.pieces_of(file.sha256, file.size) if file is not None and file.cut else None

    def pieces_of(self, sha256: str, size: int) -> bytes | None:
        """The digests the server gives of the pieces of a file, by its hash."""
        try:
            with self.asking():
                index = self.api().chunk_index_of(sha256, size, platform=PLATFORM)
        except UpstreamError as error:
            log.debug("source %s: the digests of the pieces of a game cannot be read: %s", self.source, error)
            return None
        if (index.alg, index.chunker_size) != (FIXED, FIXED_SIZE):
            return None
        return b"".join(bytes.fromhex(sha256) for _, sha256 in index.chunks)

    # -- the sheets and the images ---------------------------------------------------------------------------

    def sheets(self) -> dict[str, Sheet]:
        api, wanted = self.api(), {f.title_id for f in self._files.values()}
        if not api.core.offers("titles"):
            return {}
        with self.asking():
            known = self._sheets
            if known is not None and self._sheets_since is not None:
                try:
                    known = self._follow_sheets(api, known, self._sheets_since)
                except (Gone, BadRequest):
                    known = None
            if known is None:
                known = {}
                self._sheets_since = api.title_changes(platform=PLATFORM).since if api.core.offers("changes") else None
            if missing := sorted(wanted - known.keys()):
                found = api.titles(missing, platform=PLATFORM)
                known = {**known, **{t.title_id.upper(): t for t in found.titles}}
            self._sheets = {title_id: title for title_id, title in known.items() if title_id in wanted}
        return {title_id: _sheet(title_id, title, api) for title_id, title in self._sheets.items()}

    def _follow_sheets(self, api: LanternClient, known: dict[str, Title], since: str) -> dict[str, Title]:
        out = dict(known)
        for _ in range(MAX_PAGES):
            changes = api.title_changes(since, platform=PLATFORM)
            for title in changes.titles:
                out[title.title_id.upper()] = title
            for gone in changes.removed:
                out.pop(gone.title_id.upper(), None)
            stop = not changes.more or changes.since == since
            since = self._sheets_since = changes.since
            if stop:
                break
        return out

    def image(self, picture: Picture) -> tuple[bytes, str]:
        api = self.api()
        with self._open(api, picture.address, {"Accept": "image/*"}) as answer:
            data = answer.read(MAX_IMAGE)
        extension = image_kind(data)
        if extension is None:
            raise UpstreamError("the server's image is not a png, jpg, webp or gif")
        return data, extension

    # -- the files -------------------------------------------------------------------------------------------

    def stream(self, path: str, first: int = 0, length: int | None = None) -> Iterator[bytes]:
        file = self._files.get(path)
        if file is None:
            raise Later("the server's list is not read yet", 5.0) if self._apps is None else UpstreamError(NO_FILE)
        try:
            yield from self.bytes_of(file.url, file.sha256, file.size, first, length)
        except UpstreamError as error:
            if isinstance(error, Withdrawn) or isinstance(error.__cause__, (NotFound, Gone)):
                self._read_whole = -inf  # what was listed is not true any more
                self._changed()
            raise

    def bytes_of(
        self, url: str, sha256: str, size: int, first: int = 0, length: int | None = None, *, copy: bool = False
    ) -> Iterator[bytes]:
        """Bytes of a file of the server, by its address there. `copy`: they are for a copy a mirror keeps."""
        left = size - first if length is None else min(length, size - first)
        if left <= 0:
            return
        if not copy and (wait := self._files_until - time.monotonic()) > 0:
            raise Later("the server gave all it gives in a month", wait)
        last, api = first + left - 1, self.api()
        headers = {**range_headers(first, last), VIA: self.uid, **({COPY: "1"} if copy else {})}
        try:
            with self._open(api, url, headers) as answer:
                check_range(
                    answer.status,
                    answer.headers,
                    start=first,
                    end=last,
                    size=size,
                    sha256=sha256,
                    what="a file",
                )
                for data in answer.iter_bytes():
                    piece = data[:left]
                    left -= len(piece)
                    if piece:
                        yield piece
                    if not left:
                        return
        except UpstreamError as error:
            if isinstance(error.__cause__, (NotFound, Gone)):
                raise UpstreamError(NO_FILE) from error.__cause__
            raise
        raise UpstreamError("the server closed the file early")

    # -- as its mirror ---------------------------------------------------------------------------------------

    def tell(self, document: JSONObject) -> Any:
        """What this bridge says as a mirror of the server, and the document it answers. `NotThere`: it takes none."""
        return self._say(MIRROR, document, NO_MIRRORS)

    def _say(self, path: str, document: JSONObject, none: str) -> Any:
        api = self.api()
        try:
            with self._open(api, api.core.root + path, {"Accept-Encoding": "identity"}, document) as answer:
                return load_json(answer.read(MAX_CHANNEL), limit=MAX_CHANNEL, where="the channel of the bridges")
        except UpstreamError as error:
            why = error.__cause__
            if isinstance(why, ProblemError) and why.status in (404, 405):
                raise NotThere(none) from why
            raise

    # -- the games people here would like --------------------------------------------------------------------

    def ask(self, document: JSONObject) -> Any:
        """Says which games are asked of this server, and what became of each. `NotThere`: it cannot be asked."""
        return self._say(ASK, document, NO_ASKING)

    # -- the accounts of this bridge, copied there -----------------------------------------------------------

    def copy_accounts(self, document: JSONObject) -> Any:
        """Says who the accounts of this bridge are, and the answer. `NotThere`: it takes none."""
        return self._say(ACCOUNTS, document, NO_ACCOUNTS)

    def invite(self, document: JSONObject) -> Any:
        """An invitation there for one console of this bridge. `NotThere`: it gives none for this one."""
        return self._say(INVITATION, document, NO_ACCOUNTS)

    # -- the copies of this bridge that it keeps -------------------------------------------------------------

    def report(self, document: JSONObject) -> Any:
        """What this bridge says of itself where it leaves its copies, and the answer. `NotThere`: it takes none."""
        return self._say(LEFT, document, NO_COPIES)

    def leave(self, sha256: str, piece: bytes, **said: str | int) -> Any:
        """One piece of a sealed copy, and how much of it the server now holds."""
        api = self.api()
        url = f"{api.core.root}{LEFT}/{sha256}?{urlencode(said)}"
        headers = {"Accept-Encoding": "identity", "Content-Type": "application/octet-stream"}
        with self._open(api, url, headers, raw=piece) as answer:
            return load_json(answer.read(MAX_CHANNEL), limit=MAX_CHANNEL, where="the copies")

    def take_back(self, sha256: str, offset: int) -> bytes:
        """The next piece of a copy the server keeps for this bridge."""
        api = self.api()
        with self._open(
            api, f"{api.core.root}{LEFT}/{sha256}?offset={offset}", {"Accept-Encoding": "identity"}
        ) as answer:
            return answer.read(PIECE)

    def on_origin(self, address: str) -> str:
        """An address the server gives, whole; ValueError or LanternError when it is not one of its own."""
        return self.api().core.on_origin(address, "a file")

    # -- its changes -----------------------------------------------------------------------------------------

    def watch(self, changed: Callable[[], None], stop: threading.Event) -> None:
        """Asks the server to say when something changes. The question waits there for close to a minute, in a thread
        of its own, so that the bridge does not wait for it to stop."""
        self._changed = changed
        asking = threading.Thread(
            target=self._listen, args=(changed, stop), name=f"lantern-bridge-listen-{self.source}", daemon=True
        )
        asking.start()
        stop.wait()

    def _listen(self, changed: Callable[[], None], stop: threading.Event) -> None:
        wait, since = WAIT_AGAIN[0], None
        while not stop.is_set() and not self._closed.is_set():
            known = self._since
            try:
                api = self.api()
                if known is None or not api.core.offers("events"):
                    stop.wait(WAIT_AGAIN[0])  # not listed yet, or a server that says nothing: it is read now and then
                    since = None
                    continue
                with self.asking():
                    changes = api.wait_changes(since or known, WAIT, platform=PLATFORM)
                since = changes.since
                wait = WAIT_AGAIN[0]
                if changes.added or changes.removed or any(e.event == "library" for e in changes.events or ()):
                    log.debug("source %s: the server says its library changed", self.source)
                    changed()
                stop.wait(1.0)
            except Unlinked:
                stop.wait(WAIT_AGAIN[0])
            except Exception as error:  # noqa: BLE001  (whatever it is, it is asked again; closing ends here too)
                if stop.is_set() or self._closed.is_set():
                    return
                log.debug("source %s: its changes cannot be followed: %s", self.source, error)
                gone = isinstance(error, UpstreamError) and isinstance(error.__cause__, Gone)
                since = None
                if isinstance(error, Withdrawn) or gone:
                    changed()
                stop.wait(max(wait, error.seconds if isinstance(error, Later) else 0.0))
                wait = min(wait * 2, WAIT_AGAIN[1])

    def close(self) -> None:
        self._closed.set()
        super().close()


def read_neighbour(document: Any) -> Neighbour:
    """The document of the channel. One of a newer schema is as if it was not there: the files that come from another
    server are then refused one by one (`VIA`)."""
    schema = document.get("schema") if isinstance(document, dict) else None
    if not isinstance(schema, int) or isinstance(schema, bool) or not 1 <= schema <= CHANNEL_SCHEMA:
        return Neighbour()
    linked, address, version = document.get("linked"), document.get("address"), document.get("version")
    ids: Sequence[object] = linked if isinstance(linked, list) else ()
    return Neighbour(
        bridge=True,
        version=f"lantern-bridge {version}" if isinstance(version, str) and _VERSION.fullmatch(version) else None,
        address=_address(address),
        linked=frozenset(x for x in ids[:MAX_FILES] if isinstance(x, str) and _APP.fullmatch(x)),
        asks=document.get("asks") is True,
        spent_until=_until(document.get(SPENT)),
    )


def _until(told: object) -> float | None:
    """The end of a month another bridge tells; None for a time that is past, too far, or none."""
    when = parse_time(told) if isinstance(told, str) and len(told) < 40 else None
    return at if when is not None and 0 < (at := when.timestamp()) - time.time() < MONTH else None


def _address(told: object) -> str | None:
    """The https origin a server says is its own; None for anything else."""
    if not isinstance(told, str) or len(told) > 500:
        return None
    try:
        parts = urlsplit(told)
        port = parts.port
    except ValueError:
        return None
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or re.search(r"[\s\x00-\x1f]", parts.netloc)
    ):
        return None
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    return f"https://{host}{f':{port}' if port not in (None, 443) else ''}/"


def _picture(image: Image | None, api: LanternClient) -> Picture | None:
    if image is None or image.external:
        return None
    try:
        address = api.core.on_origin(image.url, "an image")
    except (LanternError, ValueError):
        return None
    return Picture(address, image.width, image.height, image.sha256 or "")


def _sheet(title_id: str, title: Title, api: LanternClient) -> Sheet:
    players = title.players
    count = (players.min or 1, players.max) if players is not None and players.max else None
    return Sheet(
        title_id=title_id,
        name=title.name,
        summary=title.summary,
        description=title.description,
        developer=title.developer,
        publisher=title.publisher,
        release=title.release,
        genres=tuple(title.genres or ()),
        tags=tuple(title.tags or ()),
        languages=tuple(title.languages or ()),
        players=count if count is not None and count[0] <= count[1] else None,
        ratings=tuple((r.system, r.rating) for r in title.ratings or ()),
        icon=_picture(title.icon, api),
        banner=_picture(title.banner, api),
        screenshots=tuple(p for x in (title.screenshots or ())[:MAX_SCREENSHOTS] if (p := _picture(x, api))),
        credits=tuple((c.about, c.source, c.url, c.license) for c in title.credits or ()),
    )
